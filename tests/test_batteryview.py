import asyncio
import json
import os
import tempfile
from datetime import datetime

import pytest

os.environ.setdefault("DATA_DIR", tempfile.mkdtemp())

from app import batterycontrol, batteryplan, batteryview, batterywatch
from app.batteryplan import QUARTER, Battery
from app.config import config
from app.db import DB
from app.integrations import aecc
from app.state import Source, state

B = Battery()
T0 = int(datetime(2027, 1, 12, 0, 0, tzinfo=config.tz).timestamp())
NOW = T0 + 6 * 3600


def slots(t0, n, price, net):
    return [{"ts": t0 + i * QUARTER, "all_in": price(i / 4), "export": 0.10, "net_wh": net(i / 4)} for i in range(n)]


def winter():
    return batteryplan.plan(slots(T0, 96, lambda h: 0.14 if h < 6 else 0.34 if 17 <= h < 21 else 0.26, lambda h: 125.0), 10, B)["slots"]


def test_steps_say_what_the_battery_does():
    q = batteryview.forecast(winter(), 10, B)
    st = batteryview.steps(q, 10)
    does = [s["does"] for s in st]
    assert "net" in does and "levert" in does and does.index("net") < does.index("levert")
    assert set(does) <= {"net", "zon", "levert", "bewaart", "stil"}
    assert st[0]["start"] == T0 and st[-1]["end"] == T0 + 86400
    assert all(a["end"] == b["start"] for a, b in zip(st, st[1:]))
    charge = next(s for s in st if s["does"] == "net")
    assert charge["soc"] > charge["from"] and charge["low"] == 0.14
    # vermogen past bij de grenzen van de batterij, en laden is positief
    assert all(-B.discharge_w - 1 <= x["w"] <= B.charge_w + 1 for x in q)


def test_sun_and_empty():
    s = slots(T0, 8, lambda h: 0.30, lambda h: -200.0 if h < 1 else 100.0)
    p = [{**x, "action": "auto"} for x in s]
    _, lv = batteryplan.simulate(s, ["auto"] * 8, B.lo, B)
    q = batteryview.forecast([{**x, "soc": w / B.capacity_wh * 100} for x, w in zip(p, lv)], 10, B)
    assert q[0]["does"] == "zon" and q[4]["does"] == "levert"
    assert batteryview._does("hold", 0, 10, B) == "stil"  # leeg valt er niets te bewaren
    assert batteryview._does("hold", 0, 60, B) == "bewaart"


def test_savings_match_the_plan(monkeypatch):
    monkeypatch.setattr(config, "contract_start", "2027-01-01")
    p = winter()
    d = batteryview.savings(batteryview.forecast(p, 10, B), 10, B)
    none = sum(batteryplan.cost(s, s["net_wh"]) for s in p)
    smart, levels = batteryplan.simulate(p, [s["action"] for s in p], B.lo, B)
    left = 0.14 / 1000 * B.one_way
    assert len(d) == 1 and d[0]["day"] == "2027-01-12"
    assert d[0]["saved"] == pytest.approx(none - smart + (levels[-1] - B.lo) * left, abs=0.02)
    monkeypatch.setattr(config, "contract_start", "2027-02-01")
    assert batteryview.savings(batteryview.forecast(p, 10, B), 10, B) == []


@pytest.fixture
def rig(monkeypatch, tmp_path):
    db = DB(str(tmp_path / "t.db"))
    for m in (batterycontrol, batterywatch, batteryview):
        monkeypatch.setattr(m, "get_db", lambda: db)
    monkeypatch.setattr(config, "contract_start", "2027-01-01")
    monkeypatch.setattr(config, "battery_control", "proef")
    src = Source("battery", configured=True)
    src.values.update(soc=60.0, battery_ac_w=0.0)
    src.updated = NOW
    monkeypatch.setattr(state, "battery", src)
    c = batterycontrol.Controller()
    c.plan = {"slots": winter()}
    monkeypatch.setattr(batterycontrol, "controller", c)
    for i in range(6 * 60):
        ts = T0 + i * 60
        db.x("INSERT INTO minute(ts, day, hour, soc, battery_w, solar_w, house_w, charge_wh, import_wh, "
             "discharge_wh, export_wh, solar_wh) VALUES(?,?,?,?,?,?,?,?,?,0,0,0)",
             (ts, "2027-01-12", i // 60, 10 + i / 360 * 50, 800.0, 0.0, 300.0, 7.95, 13.0))
    db.save_prices([(T0 + i * QUARTER, "2027-01-12", 0.05, 0.14) for i in range(96)])
    src.db = db
    return src


def test_view_joins_measured_and_planned(rig, monkeypatch):
    v = batteryview.view(NOW)
    assert len(v["past"]) == 24 and {q["does"] for q in v["past"]} == {"net"}
    assert v["plan"][0]["ts"] == NOW and v["now"]["soc"] == 60.0
    assert v["steps"] and v["savings"] and v["savings_from"] is None
    assert abs(v["saved_today"]) < 0.2  # geladen voor 14 cent, en die stroom zit er nog in
    monkeypatch.setattr(config, "battery_control", "uit")
    v = batteryview.view(NOW)
    assert v["past"] and v["plan"] == [] and v["steps"] == []


def test_view_before_the_contract_and_without_battery(rig, monkeypatch):
    monkeypatch.setattr(config, "contract_start", "2027-02-01")
    v = batteryview.view(NOW)
    assert v["saved_today"] is None and v["savings"] == [] and v["savings_from"] == "2027-02-01"
    rig.values["soc"] = None
    assert batteryview.view(NOW)["plan"] == []


def test_maker_slots_are_logged_on_change(rig):
    w = batterywatch.Watch()
    for i, v in enumerate(("a", "a", "b")):
        rig.values["slots"] = {"3003": v}
        w.record_slots(NOW + i)
    w = batterywatch.Watch()  # herstart: geen dubbele regel
    w.record_slots(NOW + 3)
    assert [r["ts"] for r in rig.db.q("SELECT ts FROM battery_slots ORDER BY ts")] == [NOW, NOW + 2]


def test_reads_maker_slots_only_in_ai_mode_and_rarely(monkeypatch):
    asked = []
    ai = {"3000": "1", "3003": "1,00:00,05:59,0,5500,1,0,0,0,65,10", "3020": "3", "3021": "1", "3022": "1", "3030": "0"}

    class Client:
        def __init__(self, *_):
            self.n = 0

        async def get(self, *_):
            self.n += 1
            if self.n > 4:
                raise asyncio.CancelledError
            return {"SSumInfoList": {"AverageBatteryAverageSOC": 50, "TotalGridOutputPower": 100}}

        async def read_registers(self, regs):
            asked.append(len(regs))
            return {r: ai.get(r, "0") for r in regs}

        async def close(self):
            pass

    monkeypatch.setattr(aecc, "AeccClient", Client)
    monkeypatch.setattr(config, "battery_poll_s", 0.01)
    src = Source("battery", configured=True)
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(aecc.run(src))
    assert asked == [len(aecc.WATCH_REGS), 16]  # één keer de stand, één keer alle tijdvakken
    assert src.values["steering"] == "ai" and src.values["slots"]["3003"] == ai["3003"]
    asked.clear()
    ai["3021"] = "0"
    src = Source("battery", configured=True)
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(aecc.run(src))
    assert len(asked) == 1 and src.values["slots"] is None


# ---------------- geschiedenis ----------------

SLOTS = {"3003": "1,00:00,05:59,0,5500,1,0,0,0,65,10", "3004": "1,06:00,07:59,0,5500,1,0,0,0,100,10",
         "3005": "1,08:00,22:59,0,0,0,0,0,0,99,10", "3006": "1,23:00,23:59,0,0,3,0,0,0,99,10",
         "3007": "0,00:00,00:00,1000,500,0,0,0,0,100,10"}


def put(db, table, ts, value):
    if table == "battery_slots":
        db.x("INSERT INTO battery_slots(ts, regs) VALUES(?,?)", (ts, json.dumps(value)))
    else:
        db.x("INSERT INTO battery_modes(ts, mode, regs) VALUES(?,?,'{}')", (ts, value))


def test_maker_plan_next_to_what_happened(rig):
    put(rig.db, "battery_modes", T0 - 86400, "ai")
    put(rig.db, "battery_slots", T0 - 86400, SLOTS)
    d = batteryview.day_view("2027-01-12", NOW)
    assert [(w["kind"], w["target"]) for w in d["maker"]] == [("laden", 65), ("laden", 100), ("leveren", 10), ("zon", None)]
    assert d["maker"][0]["start"] == T0 and d["maker"][0]["end"] == NOW and d["maker"][-1]["end"] == T0 + 86400
    done = d["maker"][0]["done"]
    assert done["from"] == 10 and 59 < done["to"] <= 60 and done["in_wh"] == round(360 * 7.95) and not done["busy"]
    assert d["maker"][1]["done"] is None and len(d["past"]) == 24


def test_maker_plan_only_when_known_and_steering(rig):
    assert batteryview.day_view("2027-01-12", NOW)["maker"] == []
    put(rig.db, "battery_modes", T0, "ai")
    put(rig.db, "battery_slots", T0 + 2 * 3600, SLOTS)  # pas vanaf 02:00 bekend
    put(rig.db, "battery_slots", T0 + 4 * 3600, {**SLOTS, "3003": "1,00:00,05:59,0,5500,1,0,0,0,80,10"})
    put(rig.db, "battery_modes", T0 + 5 * 3600, "zelf")  # vanaf 05:00 stuurt de AI-stand niet meer
    w = batteryview.day_view("2027-01-12", NOW)["maker"]
    assert [(x["start"] - T0, x["end"] - T0, x["target"]) for x in w] == [(7200, 14400, 65), (14400, 18000, 80)]
    assert batteryview._window({"3003": "1,00:00,23:59,0,0,7,0,0,0,99,10"}, "12:00") == ("onbekend", None)
    assert batteryview._window({"3003": "rommel"}, "12:00") is None


def test_maker_plan_of_today_comes_just_after_midnight(rig):
    put(rig.db, "battery_modes", T0 - 86400, "ai")
    put(rig.db, "battery_slots", T0 - 86400, {"3003": "1,00:00,23:59,0,0,3,0,0,0,99,10"})
    assert batteryview.day_view("2027-01-12", T0 + 300)["maker"] == []  # nog het plan van gisteren
    put(rig.db, "battery_slots", T0 + 16 * 60, SLOTS)
    w = batteryview.day_view("2027-01-12", NOW)["maker"][0]
    assert (w["start"], w["kind"], w["target"]) == (T0, "laden", 65)


def test_odd_percentage_is_noticed(rig):
    assert not batteryview.day_view("2027-01-12", NOW)["odd_soc"]
    rig.db.x("UPDATE minute SET soc = 10 WHERE ts >= ?", (T0,))  # laadt uren, percentage staat stil
    assert batteryview.day_view("2027-01-12", NOW)["odd_soc"]


def test_first_plan_of_the_day_is_kept(rig, monkeypatch):
    c = batterycontrol.controller
    rig.updated = T0 + 30
    c.plan = {"slots": [{**s, "ts": s["ts"] - 86400} for s in winter()]}
    assert not batteryview.save_plan(T0 + 30)  # nog het plan van gisteren
    c.plan = {"slots": winter()}
    assert batteryview.save_plan(T0 + 30)
    first = batteryview.day_view("2027-01-12", NOW)["plan"]
    assert len(first) == 96 and first[0]["ts"] == T0
    c.plan = {"slots": winter()[8:]}
    rig.updated = T0 + 7200
    assert not batteryview.save_plan(T0 + 7200)
    assert batteryview.day_view("2027-01-12", NOW)["plan"] == first
    monkeypatch.setattr(config, "battery_control", "uit")
    rig.db.x("DELETE FROM battery_plan_day")
    assert not batteryview.save_plan(T0 + 7200)
