"""De vergelijking tussen de echte regeling en ons eigen plan, op een nagebootste week."""

from __future__ import annotations

from dataclasses import replace
from datetime import date, timedelta

import pytest

from app import batteryplan, comparebattery as cb, comparelog, solarforecast
from app.config import config
from app.db import DB
from app.state import Source, state

FIRST = date(2027, 1, 4)
TRUE = batteryplan.Battery(charge_w=2500, efficiency=0.74)  # de instelling is 0.80


@pytest.fixture
def db(monkeypatch, tmp_path):
    d = DB(str(tmp_path / "t.db"))
    for m in (cb, comparelog, solarforecast):
        monkeypatch.setattr(m, "get_db", lambda: d)
    monkeypatch.setattr(config, "export_multiplier", 1.0)
    monkeypatch.setattr(config, "export_fee_eur", 0.0)
    return d


def price(hour):
    return 0.15 if hour < 6 else 0.45 if 17 <= hour < 21 else 0.28


def fill(db, days, wanted, before=7, skip=(), broken=False):
    """Vaste dagen van 400 W (avond 900 W) met een echte batterij die `wanted(uur, wh)` volgt."""
    start, end = cb.midnight(FIRST - timedelta(days=before)), cb.midnight(FIRST + timedelta(days=days))
    begin = cb.midnight(FIRST)
    db.save_prices([(t, cb.local(t).date().isoformat(), price(cb.local(t).hour) - 0.15, price(cb.local(t).hour))
                    for t in range(start, end + 86400, 900)])
    wh, rows, wrong = 0.4 * TRUE.capacity_wh, [], 0.0
    mini = replace(TRUE, charge_w=TRUE.charge_w / 15, discharge_w=TRUE.discharge_w / 15)
    for t in range(start, end, 60):
        d = cb.local(t)
        net = (900 if 17 <= d.hour < 21 else 400) / 60
        ac = 0.0
        if t >= begin:
            wh, grid = batteryplan.step(wanted(d.hour, wh), wh, net, mini)
            ac = grid - net
        if t in skip:
            continue
        soc = wh / TRUE.capacity_wh * 100
        if broken:  # telt te veel tijdens het laden en springt pas terug als hij leeg is
            wrong = 0.0 if soc < 10.5 else min(wrong + 0.3, 30) if ac > 0 else wrong
            soc = min(soc + wrong, 89)
        rows.append((t, d.date().isoformat(), d.hour, max(net + ac, 0), max(-net - ac, 0), 0, max(ac, 0), max(-ac, 0), 0,
                     net, 0, (net + ac) * 60, 0, ac * 60, net * 60, 0, round(soc), 0))
    db.write_minutes(rows)


def night(hour, wh):
    return "charge" if hour < 6 else "hold" if hour < 17 else "auto"


@pytest.mark.parametrize("broken", [False, True])
def test_measures_the_real_battery(db, broken):
    fill(db, 4, night, broken=broken)
    rows = cb.minutes(cb.midnight(FIRST), cb.midnight(FIRST + timedelta(days=4)))
    real = cb.measure(rows, replace(TRUE, efficiency=0.80))
    assert real.measured and real.battery.efficiency == pytest.approx(0.74, abs=0.03) and real.idle < 0.1
    level, drift = cb.levels(rows, real)
    assert level[0] / TRUE.capacity_wh == pytest.approx(0.4, abs=0.06) and drift < 5  # begon op 40%
    few = cb.measure(rows[:200], replace(TRUE, efficiency=0.80))
    assert not few.measured and few.battery.efficiency == 0.80


def test_good_steering_is_a_tie_and_bad_steering_shows(db):
    fill(db, 4, night, broken=True)
    last = FIRST + timedelta(days=3)
    good = cb.compare(FIRST, last, replace(TRUE, efficiency=0.80))
    t = good["total"]
    assert len(good["good"]) == 4 and not good["bad"]
    assert t["nagespeeld"] == pytest.approx(t["werkelijk"], abs=0.05) and good["drift"] <= 3
    assert t["feithpaleis"] == pytest.approx(t["werkelijk"], abs=0.25)  # 's nachts laden is hier het beste
    assert sum(good["days"]["feithpaleis"].values()) == pytest.approx(t["feithpaleis"])
    assert good["rest"]["laag"] < good["rest"]["midden"] < good["rest"]["hoog"]
    assert t["achteraf ideaal"] <= t["feithpaleis"] + 0.05 and t["werkelijk"] < t["zonder batterij"] - 1
    assert good["size"] > 5 and "leeg op" in cb.report(good) and "Feithpaleis was" in cb.report(good)

    db.x("DELETE FROM minute")
    fill(db, 4, lambda hour, wh: "charge" if 17 <= hour < 21 else "auto")  # laden als stroom het duurst is
    bad = cb.compare(FIRST, last, replace(TRUE, efficiency=0.80))["total"]
    assert bad["werkelijk"] > bad["zonder batterij"] and bad["werkelijk"] - bad["feithpaleis"] > 2


def test_day_with_gaps_does_not_count(db):
    t0 = cb.midnight(FIRST + timedelta(days=1))
    fill(db, 3, night, skip=set(range(t0 + 3600, t0 + 3 * 3600, 60)))
    res = cb.compare(FIRST, FIRST + timedelta(days=2), TRUE)
    assert res["bad"] == ["2027-01-05"] and len(res["good"]) == 2
    assert "overgeslagen: 2027-01-05" in cb.report(res)
    assert "Geen dagen" in cb.report(cb.compare(date(2027, 3, 1), date(2027, 3, 2), TRUE))


def test_plan_does_not_know_tomorrows_prices_before_the_afternoon():
    noon = cb.midnight(FIRST) + 12 * 3600
    assert cb.known_until(noon) == cb.midnight(FIRST + timedelta(days=1))
    assert cb.known_until(noon + 5400) == cb.midnight(FIRST + timedelta(days=2))


def test_log_keeps_the_first_forecast_of_the_hour(db, monkeypatch):
    now = cb.midnight(FIRST) + 60.0
    grid = Source("grid", configured=True, values={"import_kwh": 100.0, "export_kwh": 50.0}, updated=now)
    monkeypatch.setattr(state, "grid", grid)
    comparelog.save(now, {int(now) - 60: 120.4})
    comparelog.save(now + 600, {int(now) - 60: 999})
    h = int(now) - 60
    assert comparelog.saved_rad(h, h + 3600) == {h: {h: 120.0}}
    grid.values.update(import_kwh=103.0, export_kwh=50.5)
    grid.updated = now + 3600
    comparelog.save(now + 3600, {})
    m = cb.meter_check(h, h + 7200)
    assert m["meter_import"] == pytest.approx(3.0) and m["meter_export"] == pytest.approx(0.5)
    assert list(comparelog.saved_rad(h, h + 7200)) == [h]  # zonder verwachting: niets verzonnen


def test_charge_left_in_the_battery_counts_on_the_day_it_was_bought():
    bought = cb.settle({"a": 1.0, "b": 0.0}, {"a": 3000.0, "b": 1000.0}, 1000.0, 0.20)
    assert bought == pytest.approx({"a": 0.60, "b": 0.40})
