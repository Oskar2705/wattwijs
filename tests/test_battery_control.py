import asyncio
import json
import os
import tempfile
import time
from datetime import datetime

import pytest

os.environ.setdefault("DATA_DIR", tempfile.mkdtemp())

from app import batterycontrol, batteryplan, checkplan, testbattery
from app.batteryplan import QUARTER, Battery
from app.config import battery_control_mode, config
from app.db import DB
from app.integrations import aecc
from app.state import Source, state

B = Battery()
T0 = int(datetime(2027, 1, 12, 0, 0, tzinfo=config.tz).timestamp())  # een dinsdag in de winter


def day(price, net=125.0, n=96, t0=T0):
    return [{"ts": t0 + i * QUARTER, "all_in": price(i / 4), "export": 0.10, "net_wh": net} for i in range(n)]


def dear_evening(h):
    return 0.14 if h % 24 < 6 else 0.34 if 17 <= h % 24 < 21 else 0.26


# ---------------- plan ----------------


def test_charges_cheap_and_delivers_dear():
    p = batteryplan.plan(day(dear_evening), 10, B)
    act = {s["ts"]: s["action"] for s in p["slots"]}
    charge = [i for i in range(96) if act[T0 + i * QUARTER] == "charge"]
    assert charge and max(charge) < 6 * 4  # alleen in de goedkope nacht
    assert p["gain"] > 0.1
    # op het duurste moment regelt de batterij zichzelf en levert dus aan het huis
    assert all(act[T0 + i * QUARTER] == "auto" for i in range(17 * 4, 21 * 4))
    assert p["slots"][21 * 4 - 1]["soc"] < p["slots"][17 * 4]["soc"]
    assert all(9.9 <= s["soc"] <= 100.1 for s in p["slots"])


def test_leaves_battery_alone_when_it_does_not_pay():
    # 6 cent verschil gaat op aan verlies en slijtage
    p = batteryplan.plan(day(lambda h: 0.25 if h < 6 else 0.31), 10, B)
    assert {s["action"] for s in p["slots"]} == {"auto"} and p["gain"] == 0
    assert batteryplan.plan([], 50, B)["slots"] == []


def test_saves_charge_for_the_dear_hours():
    # Halfvol, geen goedkoop moment meer: niet al bij 20 cent leegmaken als het straks 40 cent is.
    slots = day(lambda h: 0.20 if h < 5 else 0.40, net=200, n=40)
    p = batteryplan.plan(slots, 40, Battery(charge_w=100))
    assert p["slots"][0]["action"] in ("hold", "charge")
    assert p["slots"][20]["action"] == "auto"


def test_keeps_room_for_the_sun():
    slots = day(lambda h: 0.24 if h < 6 else 0.30)
    for s in slots[40:64]:
        s["net_wh"] = -250.0  # 's middags zes uur ruim zon
    assert not any(s["action"] == "charge" for s in batteryplan.plan(slots, 10, B)["slots"])


def test_negative_price_charges_and_step_keeps_energy():
    slots = day(lambda h: -0.05 if h < 3 else 0.25)
    assert batteryplan.plan(slots, 20, B)["slots"][0]["action"] == "charge"
    wh, grid = batteryplan.step("charge", 1000, 100, B)
    assert grid == pytest.approx(300) and wh == pytest.approx(1000 + 200 * B.one_way)
    wh, grid = batteryplan.step("auto", B.lo, 100, B)
    assert (wh, grid) == (B.lo, 100)  # leeg is leeg
    assert batteryplan.step("charge", B.hi, 100, B) == (B.hi, 100)


def test_plan_never_worse_than_leaving_it_alone():
    slots = day(dear_evening, n=144)
    p = batteryplan.plan(slots, 30, B)
    smart, a = batteryplan.simulate(slots, [s["action"] for s in p["slots"]], 0.3 * B.capacity_wh, B)
    alone, b = batteryplan.simulate(slots, ["auto"] * 144, 0.3 * B.capacity_wh, B)
    assert smart - a[-1] / 1000 * 0.14 * B.one_way < alone - b[-1] / 1000 * 0.14 * B.one_way


def test_replay_and_blocks():
    slots = day(dear_evening, n=96 * 4)
    r = batteryplan.replay(slots, checkplan.forecaster(slots), B)
    assert r["smart"] < r["auto"] <= r["none"] and r["grid_charge_kwh"] > 1
    bl = batteryplan.blocks(batteryplan.plan(slots[:96], 10, B)["slots"])
    assert bl[0]["start"] == T0 and bl[-1]["end"] == T0 + 86400
    assert all(x["end"] == y["start"] and x["action"] != y["action"] for x, y in zip(bl, bl[1:]))


def test_forecast_does_not_peek():
    slots = day(dear_evening, n=96 * 3)
    for s in slots[96 * 2:]:
        s["net_wh"] = 9999.0
    seen = checkplan.forecaster(slots)(96 * 2 - 8, 4)  # 22:00: morgen is al bekend, het verbruik niet
    assert seen[-1]["ts"] == slots[-1]["ts"] and all(s["net_wh"] < 9999 for s in seen)


def test_mode_setting():
    assert [battery_control_mode(x) for x in ("", "0", "nee", "proef", "1", "aan")] == ["uit", "uit", "uit", "proef", "aan", "aan"]


# ---------------- opdrachten aan de batterij ----------------


def test_time_slot_expires_and_stops_before_midnight():
    at = lambda h, m: datetime(2027, 1, 12, h, m, tzinfo=config.tz).timestamp()  # noqa: E731
    slot, until = aecc.time_slot(800, at(3, 0), at(3, 30), 5)
    assert slot == "1,02:55,03:30,-800,0,6,5,0,0,100,10" and until == at(3, 30)
    slot, until = aecc.time_slot(800, at(23, 45), at(23, 45) + 1800, 4)
    assert slot.startswith("1,23:40,23:59,-800,0,6,4") and until == at(23, 59)
    assert aecc.time_slot(800, at(0, 2), at(0, 32), 5)[0].startswith("1,00:00,00:32")


def test_command_registers():
    auto = aecc.command("auto")
    assert auto["3020"] == "3" and auto["3021"] == auto["3022"] == "1" and auto["3003"].startswith("0,")
    hold = aecc.command("hold", clear=True)
    assert hold["3020"] == "6" and hold["3030"] == "1" and hold["3003"].startswith("0,") and hold["3018"].startswith("0,")
    with pytest.raises(ValueError):
        aecc.command("sell")


class FakeBattery:
    """Een batterij op een echte TCP-poort die tijdvakken uitvoert."""

    def __init__(self, stuck=False, ignore_end=False):
        self.regs = {**aecc.command("auto"), **dict.fromkeys(aecc.OTHER_SLOTS, "0,00:00,00:00,0,0,0,0,0,0,100,10"),
                     "3023": "10", "3024": "98", "3039": "800"}
        self.before = dict(self.regs)
        self.stuck, self.ignore_end = stuck, ignore_end
        self.sets, self.charged_at = [], None

    def power(self):  # + = levert aan huis
        slot = self.regs["3003"].split(",")
        if self.regs["3030"] == "0":
            return 400
        if slot[0] != "1":
            return 0
        self.charged_at = self.charged_at or time.time()
        if not self.ignore_end and time.time() - self.charged_at > 0.4:  # het tijdvak is voorbij
            return 0
        return int(slot[3])

    async def handle(self, reader, writer):
        try:
            while line := await reader.readline():
                req = json.loads(line)
                if "Set" in req:
                    self.sets.append(req["SetControlInfo"])
                    if not self.stuck:
                        self.regs.update(req["SetControlInfo"])
                    ans = {"Result": "OK"}
                elif req["Get"] == "EnergyParameter":
                    ans = {"Storage_list": [{"BatterySoc": 50}],
                           "SSumInfoList": {"AverageBatteryAverageSOC": 50, "TotalGridOutputPower": self.power(),
                                            "MeterTotalActivePower": 0}}
                else:
                    ans = {"ControlInfo": {str(r): self.regs.get(str(r)) for r in req["RegControlAddr"]}}
                writer.write(json.dumps({**ans, "SerialNumber": req["SerialNumber"]}).encode())
                await writer.drain()
        finally:
            writer.close()


def with_battery(fake, scenario):
    async def go():
        async with await asyncio.start_server(fake.handle, "127.0.0.1", 0) as server:
            client = aecc.AeccClient("127.0.0.1", server.sockets[0].getsockname()[1], timeout=3)
            try:
                return await scenario(client)
            finally:
                await client.close()

    return asyncio.run(go())


def test_write_is_read_back():
    fake = FakeBattery()
    with_battery(fake, lambda c: c.write_registers(aecc.command("hold")))
    assert fake.regs["3030"] == "1"
    with pytest.raises(ValueError, match="niet over"):
        with_battery(FakeBattery(stuck=True), lambda c: c.write_registers(aecc.command("hold")))


def test_reading_and_control_share_one_connection():
    async def scenario(client):
        await asyncio.gather(client.get("EnergyParameter"), client.write_registers(aecc.command("hold")),
                             client.get("EnergyParameter"))

    with_battery(FakeBattery(), scenario)


def test_trial_on_a_battery_and_restore(monkeypatch, capsys):
    monkeypatch.setattr(testbattery, "time_slot", lambda *a: ("1,00:00,00:01,-300,0,6,5,0,0,100,10", time.time() + 0.6))

    def trial(fake):
        async def scenario(client):
            try:
                return await testbattery.Trial(client, minute=0.3, poll=0.02).run()
            finally:
                await testbattery.restore(client, {k: fake.before[k] for k in (*aecc.MODE_REGS, "3003", *aecc.OTHER_SLOTS)})

        return with_battery(fake, scenario), fake

    ok, fake = trial(FakeBattery())
    assert ok == {"laden": True, "stopt vanzelf": True, "bewaren": True, "zelf regelen": True}
    assert fake.regs == fake.before
    bad, fake = trial(FakeBattery(ignore_end=True))
    assert bad["stopt vanzelf"] is False and fake.regs == fake.before
    assert "gebruik BATTERY_CONTROL=1 dan niet" in capsys.readouterr().out


# ---------------- de regelaar ----------------


@pytest.fixture
def rig(monkeypatch, tmp_path):
    """Regelaar met een nepbatterij en een vast plan: eerst laden, dan bewaren, dan zelf regelen."""
    db = DB(str(tmp_path / "t.db"))
    for m in (batterycontrol,):
        monkeypatch.setattr(m, "get_db", lambda: db)
    monkeypatch.setattr(config, "battery_control", "aan")
    src = Source("battery", configured=True)
    monkeypatch.setattr(state, "battery", src)
    c = batterycontrol.Controller()
    calls = []

    class Rig:
        fail = False
        ac = -800.0

        async def control(self, _id, changes):
            calls.append(changes)
            if self.fail:
                raise ConnectionResetError("weg")
            return {"mode": changes["mode"], "until": changes.get("until") or 0}

        def tick(self, now, grid=300.0):
            src.values.update(soc=50.0, battery_ac_w=self.ac, battery_w=-self.ac, grid_w=grid)
            src.updated = now
            asyncio.run(c.tick(now))
            return c.sent

    r = Rig()
    r.c, r.calls, r.db, r.src = c, calls, db, src
    src.control = r.control
    actions = ["charge"] * 4 + ["hold"] * 4 + ["auto"] * 40
    slots = [{**s, "action": a, "soc": 50.0} for s, a in zip(day(dear_evening, n=48), actions)]
    r.plan = {"gain": 0.5, "slots": slots}

    async def refresh(now):
        c.plan = r.plan

    monkeypatch.setattr(c, "refresh_plan", refresh)
    monkeypatch.setattr(batterycontrol.push, "broadcast", _noop)
    return r


async def _noop(*a, **k):
    return None


def test_follows_plan_and_renews_charge(rig):
    assert rig.tick(T0) == "charge"
    assert rig.calls[0] == {"mode": "charge", "clear": True, "power_w": 800.0, "until": T0 + 1800,
                            "max_soc": 100}
    rig.tick(T0 + 60)
    assert len(rig.calls) == 1  # nog lang genoeg geldig
    rig.tick(T0 + 1000)
    assert len(rig.calls) == 2 and rig.calls[1]["until"] == T0 + 2800 and rig.calls[1]["clear"] is False
    rig.ac = 0.0
    assert rig.tick(T0 + 3600) == "hold"
    assert rig.tick(T0 + 7200) == "auto"
    n = len(rig.calls)
    rig.tick(T0 + 7300)
    assert len(rig.calls) == n and rig.db.get_kv(batterycontrol.KV_CMD) == ""


def test_solar_surplus_ends_holding(rig):
    rig.ac = 0.0
    rig.tick(T0 + 3600)
    assert rig.tick(T0 + 3700, grid=-900) == "auto"
    assert rig.tick(T0 + 3800, grid=20) == "auto"  # niet heen en weer binnen hetzelfde kwartier
    assert rig.tick(T0 + 4500, grid=20) == "hold"


def test_off_button_and_trial_mode(rig, monkeypatch):
    monkeypatch.setattr(batterycontrol, "controller", rig.c)
    rig.tick(T0)
    asyncio.run(batterycontrol.set_on(False))
    assert rig.c.sent == "auto" and rig.tick(T0 + 60) == "auto"
    assert "uit" in rig.c.view(T0)["text"] and rig.c.view(T0)["blocks"] == []
    n = len(rig.calls)
    monkeypatch.setattr(config, "battery_control", "proef")
    rig.db.set_kv(batterycontrol.KV_OFF, "")
    rig.tick(T0 + 120)
    v = rig.c.view(T0 + 120)
    assert len(rig.calls) == n and v["doing"] == "charge" and "zou nu laden" in v["text"]
    monkeypatch.setattr(config, "battery_control", "uit")
    assert rig.c.view(T0) == {"mode": "uit"}


def test_battery_that_refuses_gets_rest(rig):
    rig.ac = 0.0  # laadt niet, wat we ook vragen
    now = T0
    while now < T0 + 300:
        rig.tick(now)
        now += 15
    assert rig.c.sent == "auto" and "niet wat we vroegen" in rig.c.error
    rig.tick(now + 60)
    assert rig.c.sent == "auto"


def test_failed_command_backs_off_and_is_undone(rig):
    rig.fail = True
    rig.tick(T0)
    rig.tick(T0 + 15)
    assert len(rig.calls) == 1 and rig.c.error  # wacht voor de volgende poging
    assert rig.db.get_kv(batterycontrol.KV_CMD) == "charge"
    rig.fail = False
    asyncio.run(rig.c.release())  # misschien kwam hij toch aan: zet terug
    assert rig.calls[-1]["mode"] == "auto" and rig.c.sent == "auto"


def test_nothing_sent_without_fresh_reading_or_plan(rig):
    asyncio.run(rig.c.tick(T0))
    assert rig.calls == []
    rig.plan = None
    assert rig.tick(T0) == "auto" and rig.calls == []


def test_restart_with_control_off_gives_battery_back(rig, monkeypatch):
    rig.db.set_kv(batterycontrol.KV_CMD, "hold")
    rig.src.updated = time.time()
    monkeypatch.setattr(config, "battery_control", "uit")
    monkeypatch.setattr(batterycontrol, "controller", rig.c)
    asyncio.run(asyncio.wait_for(batterycontrol.run(), 3))
    assert [c["mode"] for c in rig.calls] == ["auto"]


# ---------------- plan uit de database ----------------


def test_make_plan_uses_history_and_contract_start(rig, monkeypatch):
    now = T0 + 86400
    monkeypatch.setattr(batterycontrol.solarforecast, "get_db", lambda: rig.db)
    rig.db.save_prices([(s["ts"], datetime.fromtimestamp(s["ts"], config.tz).date().isoformat(), 0.05, s["all_in"])
                        for s in day(dear_evening, t0=now)])
    assert batterycontrol.make_plan(now, 10, {}) is None  # nog geen geschiedenis
    hours = {now - k * 3600: {"solar_wh": 0.0, "house_wh": 500.0, "minutes": 60} for k in range(1, 73)}
    monkeypatch.setattr(batterycontrol.solarforecast, "hourly_actuals", lambda a, b: hours)
    monkeypatch.setattr(config, "contract_start", "2027-01-01")
    p = batterycontrol.make_plan(now, 10, {})
    assert len(p["slots"]) == 96 and p["slots"][0]["net_wh"] == 125 and p["gain"] > 0.1
    monkeypatch.setattr(config, "contract_start", "2027-02-01")
    assert batterycontrol.make_plan(now, 10, {}) is None  # nog een vaste prijs
    monkeypatch.setattr(config, "battery_control", "proef")
    assert batterycontrol.make_plan(now, 10, {})
