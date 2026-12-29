"""Wie stuurt de batterij, wat deed hij, en klopt dat? Plus: rekent het eigen plan goed met de zon?"""

import asyncio
import json
from datetime import datetime

import pytest
from fastapi.testclient import TestClient

from app import batterycontrol, batteryplan, batterywatch, main
from app.batteryplan import QUARTER, Battery
from app.config import config
from app.db import DB
from app.integrations import aecc
from app.state import Source, state

B = Battery()
T0 = int(datetime(2027, 1, 12, 0, 0, tzinfo=config.tz).timestamp())
AI = {"3000": "1", "3003": "1,00:00,05:59,0,5500,1,0,0,0,85,10", "3020": "3", "3021": "1", "3022": "1", "3030": "0"}


def test_steering_from_registers():
    assert aecc.steering(AI) == "ai"
    assert aecc.steering(aecc.command("auto")) == "zelf"
    assert aecc.steering(aecc.command("hold")) == "eigen"
    assert aecc.steering({**AI, "3000": "0"}) == "uit"
    assert aecc.steering({"3000": "1"}) == "onbekend"


@pytest.fixture
def rig(monkeypatch, tmp_path):
    db = DB(str(tmp_path / "t.db"))
    for m in (batterycontrol, batterywatch, batterycontrol.solarforecast):
        monkeypatch.setattr(m, "get_db", lambda: db)
    sent = []

    async def broadcast(kind, title, body, **_):
        sent.append((kind, title, body))

    monkeypatch.setattr(batterywatch.push, "broadcast", broadcast)
    monkeypatch.setattr(config, "battery_control", "uit")
    monkeypatch.setattr(config, "contract_start", "2027-01-01")
    src = Source("battery", configured=True)
    monkeypatch.setattr(state, "battery", src)
    monkeypatch.setattr(state, "grid", Source("grid"))
    monkeypatch.setattr(batterycontrol, "controller", batterycontrol.Controller())

    class Rig:
        w = batterywatch.Watch()

        def tick(self, now, regs=AI, soc=80.0, ac=0.0, grid=100.0):
            src.values.update(settings=regs, steering=aecc.steering(regs), soc=soc, battery_ac_w=ac, battery_w=-ac, grid_w=grid)
            src.updated = now
            asyncio.run(self.w.tick(now))

    r = Rig()
    r.db, r.sent, r.src = db, sent, src
    return r


def test_mode_changes_are_logged_once(rig):
    rig.tick(T0)
    rig.tick(T0 + 60)
    rig.w = batterywatch.Watch()  # herstart van de app: geen dubbele regel
    rig.tick(T0 + 120)
    rig.tick(T0 + 180, {**AI, "3000": "0"})
    rows = rig.db.q("SELECT * FROM battery_modes ORDER BY ts")
    assert [(r["ts"], r["mode"]) for r in rows] == [(T0, "ai"), (T0 + 180, "uit")]
    assert json.loads(rows[0]["regs"]) == AI


def test_warns_when_someone_switches_it_off_or_fixed(rig):
    off = {**AI, "3000": "0"}
    rig.tick(T0, off)
    rig.tick(T0 + 60)  # maar even: geen bericht
    rig.tick(T0 + 120, off)
    assert rig.sent == []
    for k in range(3, 12):
        rig.tick(T0 + 60 * k, off)
    assert [s[:2] for s in rig.sent] == [("tech", "De batterij staat stil")]  # één keer per dag
    assert "staat uit" in rig.w.view(T0 + 660)["warning"]
    for k in range(12, 20):
        rig.tick(T0 + 60 * k, aecc.command("hold"))
    assert rig.sent[-1][1] == "De batterij staat op een vaste stand" and len(rig.sent) == 2


def test_warns_when_two_apps_control(rig, monkeypatch):
    monkeypatch.setattr(config, "battery_control", "aan")
    c = batterycontrol.controller
    c.sent, c.sent_at = "hold", T0
    rig.tick(T0 + 200, aecc.command("hold"))
    assert rig.w.view(T0 + 200)["who"] == "app" and rig.w.view(T0 + 200)["warning"] is None
    for k in range(4, 10):
        rig.tick(T0 + 60 * k)  # de AI-stand is weer aangezet
    assert [s[1] for s in rig.sent] == ["Twee apps sturen de batterij"]


def _prices(db):
    db.save_prices([(T0 + i * QUARTER, "2027-01-12", 0.05, 0.30 if 68 <= i < 80 else 0.18 if i < 24 else 0.22)
                    for i in range(96)])


def test_warns_when_idle_at_the_dear_hours(rig, monkeypatch):
    _prices(rig.db)
    six, quiet = T0 + 18 * 3600, []
    for k in range(25):
        rig.tick(six + 60 * k, soc=80, ac=0, grid=900)
    assert [s[1] for s in rig.sent] == ["De batterij levert niet"] and "30 cent" in rig.sent[0][2]
    rig.sent.clear()
    for start, kw in ((T0 + 86400 * 0 + 12 * 3600, {}), (six, {"ac": 500}), (six, {"soc": 15}), (six, {"grid": 50})):
        rig.db.x("DELETE FROM kv")
        rig.w = batterywatch.Watch()
        for k in range(25):
            rig.tick(start + 60 * k, **{"soc": 80, "ac": 0, "grid": 900, **kw})
        quiet += rig.sent
    assert quiet == []
    monkeypatch.setattr(config, "contract_start", "2027-02-01")  # vaste prijs: niets te melden
    for k in range(25):
        rig.tick(six + 60 * k, soc=80, ac=0, grid=900)
    assert rig.sent == []


def _minutes(db, start, n, **energy):
    for i in range(n):
        db.write_minute(start + i * 60, energy, {})


def test_today_and_month(rig, monkeypatch):
    _prices(rig.db)
    _minutes(rig.db, T0, 60, import_wh=20, charge_wh=15, house_wh=5)  # 0,9 kWh voor 18 cent
    _minutes(rig.db, T0 + 12 * 3600, 60, solar_wh=15, charge_wh=10, house_wh=5)  # 0,6 kWh zon
    _minutes(rig.db, T0 + 18 * 3600, 60, discharge_wh=12, house_wh=12)  # 0,72 kWh toen stroom 30 cent was
    now = T0 + 20 * 3600
    rig.tick(now)
    t = rig.w.view(now)["today"]
    assert (t["grid_wh"], t["sun_wh"], t["out_wh"]) == (900, 600, 720)
    assert t["grid_price"] == pytest.approx(0.18) and t["out_price"] == pytest.approx(0.30)
    exp = 0.05 * config.export_multiplier + config.export_fee_eur
    assert t["month"] == pytest.approx(0.72 * 0.30 - 0.9 * 0.18 - 0.6 * exp, abs=0.001)
    monkeypatch.setattr(config, "contract_start", "2027-02-01")
    rig.w = batterywatch.Watch()
    t = rig.w.view(now)["today"]
    assert t["grid_wh"] == 900 and t["month"] is None and t["grid_price"] is None


def test_reading_goes_on_when_the_battery_hides_its_settings(monkeypatch):
    """De stand lezen mislukt: de gewone metingen gaan door en we vragen niet elke keer opnieuw."""
    asked = []

    class Client:
        def __init__(self, *_):
            self.n = 0

        async def get(self, *_):
            self.n += 1
            if self.n > 3:
                raise asyncio.CancelledError
            return {"SSumInfoList": {"AverageBatteryAverageSOC": 50, "TotalGridOutputPower": 100}}

        async def read_registers(self, regs):
            asked.append(regs)
            raise asyncio.TimeoutError

        async def close(self):
            pass

    monkeypatch.setattr(aecc, "AeccClient", Client)
    monkeypatch.setattr(config, "battery_poll_s", 0.01)
    src = Source("battery", configured=True)
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(aecc.run(src))
    assert len(asked) == 1 and src.values["soc"] == 50 and src.values["steering"] is None and src.last_error is None


def test_api_shows_card_without_control_and_guards_limits(rig, monkeypatch):
    client = TestClient(main.app)  # zonder 'with': er start geen enkele taak
    import time
    rig.tick(time.time())
    d = client.get("/api/battery").json()
    assert d["mode"] == "uit" and d["watch"]["who"] == "ai"
    assert client.post("/api/battery", json={"min_soc": 30}).status_code == 403
    monkeypatch.setattr(config, "battery_control", "proef")
    for bad in ({}, {"min_soc": 3}, {"min_soc": "30"}, {"min_soc": True}, {"grid_max_soc": 101}, {"on": 1}):
        assert client.post("/api/battery", json=bad).status_code == 400
    d = client.post("/api/battery", json={"min_soc": 30, "grid_max_soc": 70}).json()
    assert (d["limits"]["min_soc"], d["limits"]["grid_max_soc"]) == (30, 70)


# ---------------- grenzen ----------------


def slots(price, net=125.0, n=96, export=0.05):
    f = net if callable(net) else lambda h: net
    return [{"ts": T0 + i * QUARTER, "all_in": price(i / 4), "export": export, "net_wh": f(i / 4)} for i in range(n)]


def test_grid_limit_leaves_room_but_sun_may_fill():
    b = Battery(grid_soc=60)
    p = batteryplan.plan(slots(lambda h: 0.10 if h < 6 else 0.40), 10, b)
    assert 58 < max(s["soc"] for s in p["slots"]) <= 60.1
    assert batteryplan.step("auto", b.capacity_wh * 0.6, -200, b)[0] > b.capacity_wh * 0.6


def test_reserve_from_the_app(rig, monkeypatch):
    monkeypatch.setattr(config, "battery_control", "aan")
    c = batterycontrol.controller
    c.plan = {"slots": [{**s, "action": "auto"} for s in slots(lambda h: 0.2)]}
    want = lambda soc, grid=100.0: (rig.src.values.update(soc=soc, grid_w=grid, battery_ac_w=0, battery_w=0), c.wanted(T0 + 5))[1]  # noqa: E731
    rig.src.updated = T0
    assert want(9) == "auto"  # de eigen grens van de batterij geldt al
    rig.db.set_kv(batterycontrol.KV_MIN, "30")
    assert [want(40), want(30), want(31), want(33)] == ["auto", "hold", "hold", "auto"]
    assert want(30, grid=-900) == "auto" and want(30) == "auto"  # zon laadt hem op, niet heen en weer schakelen


# ---------------- zon ----------------


def test_plan_expects_sun_and_leaves_room(rig, monkeypatch):
    """Zonnige dag: 's nachts minder laden van het net dan op dezelfde dag zonder zon, en dat ook vertellen."""
    now = T0 + 86400
    rig.db.save_prices([(now + i * QUARTER, "2027-01-13", 0.05, 0.14 if i < 24 else 0.34 if i >= 68 else 0.26) for i in range(96)])
    noon = lambda ts: 11 <= datetime.fromtimestamp(ts, config.tz).hour < 15  # noqa: E731
    hours = {now - k * 3600: {"solar_wh": 1500.0 if noon(now - k * 3600) else 0.0, "house_wh": 400.0, "minutes": 60}
             for k in range(1, 24 * 8)}
    monkeypatch.setattr(batterycontrol.solarforecast, "hourly_actuals", lambda a, b: hours)
    rad = {h: (300.0 if noon(h) else 0.0) for h in range(now - 8 * 86400, now + 86400, 3600)}
    dull = {h: (r if h < now else r / 30) for h, r in rad.items()}
    charged = lambda p: batteryplan.charged_wh(p["slots"], 10, batterycontrol.battery())  # noqa: E731
    sunny, grey = (batterycontrol.make_plan(now, 10, r) for r in (rad, dull))
    assert sum(s["sun_wh"] for s in sunny["slots"]) == pytest.approx(6000, rel=0.02)
    assert charged(sunny) < charged(grey) - 500 and sunny["room_wh"] > 500 > grey["room_wh"]
    text = batterycontrol.sun_text(sunny["slots"], now, sunny["room_wh"])
    assert "vandaag nog ongeveer 6,0 kWh" in text and "vrij in de batterij" in text
    assert "vrijwel geen" in batterycontrol.sun_text(grey["slots"], now, 0)


def test_cloudier_than_forecast_corrects_the_rest_of_today():
    h0 = T0 + 9 * 3600
    rad = {h0 + k * 3600: 300.0 for k in range(6)}
    cal = {"overall": 5.0, "factors": {}, "peak_w": 3000}
    act = lambda wh: {h0 + k * 3600: {"solar_wh": wh, "minutes": 60} for k in range(3)}  # noqa: E731
    f = lambda wh: batterycontrol.sun_correction(rad, cal, act(wh), h0 + 3 * 3600)  # noqa: E731
    assert f(1500) == 1.0 and f(750) == pytest.approx(0.7) and f(0) == pytest.approx(0.64)
    assert batterycontrol.sun_correction(rad, cal, {}, h0) == 1.0  # 's ochtends vroeg nog niets te vergelijken


def test_sun_goes_before_price(rig, monkeypatch):
    """Zon over gaat altijd de batterij in: ook bij dure stroom, en ook als wachten iets meer zou opleveren."""
    dear_noon = slots(lambda h: 0.45 if 10 <= h < 16 else 0.12, net=lambda h: -400 if 11 <= h < 15 else 80)
    later = slots(lambda h: 0.25 if h < 12 or h >= 16 else 0.05, net=lambda h: -500 if 9 <= h < 16 else 60)
    for i, s in enumerate(later):
        s["export"] = -0.10 if 48 <= i < 64 else 0.12  # vanmiddag kost terugleveren geld
    flicker = slots(lambda h: 0.2 if h < 8 else 0.4, net=lambda h: -100 if int(h * 4) % 3 == 0 else 90)
    for day in (dear_noon, later, flicker):
        for soc in (10, 40, 60, 90):
            p = batteryplan.plan(day, soc, B)["slots"]
            assert all(s["action"] != "hold" for s in p if s["net_wh"] < 0)
            for before, s in zip([soc] + [x["soc"] for x in p], p):
                assert s["net_wh"] >= 0 or s["soc"] > before or s["soc"] >= 99.9  # het laadniveau stijgt


def test_unexpected_sun_is_stored_and_does_not_flap(rig, monkeypatch):
    monkeypatch.setattr(config, "battery_control", "aan")
    c = batterycontrol.controller
    c.plan = {"slots": [{**s, "action": "hold", "soc": 50.0} for s in slots(lambda h: 0.45)]}

    def want(now, grid, ac):
        rig.src.values.update(soc=50, grid_w=grid, battery_ac_w=ac, battery_w=-ac)
        rig.src.updated = now
        return c.wanted(now)

    assert want(T0 + 5, 300, 0) == "hold"
    assert want(T0 + 20, -900, 0) == "auto"
    assert want(T0 + QUARTER + 5, 0, -900) == "auto"  # nieuw kwartier: de batterij slaat de zon op, dus dat blijft zo
    text = c.view(T0 + QUARTER + 5)
    c.sent = "auto"
    assert "wat stroom ook kost" in c.view(T0 + QUARTER + 5)["text"], text
    assert want(T0 + 2 * QUARTER + 5, 300, 0) == "hold"  # zon weg


def test_more_sun_than_the_charge_command_takes(rig, monkeypatch):
    c = batterycontrol.controller
    c.plan = {"slots": [{**s, "action": "charge"} for s in slots(lambda h: 0.2)]}
    rig.src.values.update(soc=50, grid_w=-1200, battery_ac_w=-800, battery_w=800)
    rig.src.updated = T0
    assert c.wanted(T0 + 5) == "auto"


def test_charging_goes_on_when_the_command_takes_all_the_sun(rig):
    c = batterycontrol.controller
    c.plan = {"slots": [{**s, "action": "charge"} for s in slots(lambda h: 0.2)]}
    rig.src.values.update(soc=50, grid_w=300, battery_ac_w=-800, battery_w=800)
    rig.src.updated = T0
    assert c.wanted(T0 + 5) == "charge"
