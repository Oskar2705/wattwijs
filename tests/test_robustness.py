"""Dingen die in huis echt gebeuren: de omvormer slaapt, internet valt weg, een taak loopt vast."""

import asyncio
import os
import tempfile
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

os.environ.setdefault("DATA_DIR", tempfile.mkdtemp())

import pytest
from fastapi.testclient import TestClient

from app import daylight, exportwatch, notifier, prices, push, solarforecast
from app import main as M
from app.config import config
from app.db import get_db
from app.integrations import tado
from app.state import LiveState

NL = ZoneInfo("Europe/Amsterdam")
ts = lambda *a: datetime(*a, tzinfo=NL).timestamp()  # noqa: E731


def test_dark_follows_the_sun():
    # Utrecht: 27 december op 8:47 / onder 16:34, 21 juni op 5:18 / onder 22:03
    assert daylight.sun_elevation(ts(2026, 12, 27, 8, 47), 52.09, 5.12) == pytest.approx(-0.8, abs=0.5)
    assert daylight.sun_elevation(ts(2026, 6, 21, 22, 3), 52.09, 5.12) == pytest.approx(-0.8, abs=0.5)
    assert daylight.is_dark(ts(2026, 12, 27, 17, 0)) and not daylight.is_dark(ts(2026, 12, 27, 12, 0))
    assert not daylight.is_dark(ts(2026, 6, 21, 20, 0))


def test_sleeping_inverter_is_no_outage():
    def house(now):
        s = LiveState()
        s.solar.configured = s.grid.configured = True
        s.grid.update(grid_w=420)
        s.grid.updated = now
        return s.snapshot(now)

    night = house(ts(2026, 12, 27, 23, 0))
    assert night["house_w"] == 420 and night["solar_w"] == 0
    assert house(ts(2026, 12, 27, 12, 0))["house_w"] is None  # overdag is het wel een storing


def test_watchdog_quiet_at_night_but_not_by_day(monkeypatch):
    sent = []

    async def fake(kind, title, *a, **k):
        sent.append(title)

    monkeypatch.setattr(M.push, "broadcast", fake)
    s = LiveState()
    s.solar.configured = True
    monkeypatch.setattr(M, "state", s)
    off, notified = {}, set()
    night = ts(2026, 12, 27, 19, 0)
    for h in range(12):
        asyncio.run(M.watch_sources(night + h * 3600, off, notified))
    assert sent == []
    for h in range(4):
        asyncio.run(M.watch_sources(ts(2026, 12, 28, 10, 0) + h * 3600, off, notified))
    assert sent == ["zonnepanelen geeft geen gegevens"]


def test_crashed_task_starts_again(monkeypatch):
    monkeypatch.setattr(M, "RESTART_AFTER_S", 0)
    runs = []

    async def task():
        runs.append(1)
        if len(runs) < 3:
            raise RuntimeError("onverwacht")

    asyncio.run(M.keep_running("proef", task))
    assert len(runs) == 3


def test_stale_panel_data_is_reported(monkeypatch):
    monkeypatch.setitem(M.SELECTED, "panels", "demo")
    now = ts(2026, 12, 27, 12, 0)
    old = get_db().get_kv("panel_fetched_at")
    try:
        get_db().set_kv("panel_fetched_at", datetime(2026, 12, 26, 21, 30, tzinfo=NL).isoformat())
        assert M.panels_stale_since(now) is None
        get_db().set_kv("panel_fetched_at", datetime(2026, 12, 25, 16, 0, tzinfo=NL).isoformat())
        assert M.panels_stale_since(now).startswith("2026-12-25")
    finally:
        get_db().set_kv("panel_fetched_at", old or "")


def test_push_is_retried_when_the_internet_is_down(monkeypatch):
    sub = {"endpoint": "https://push.example/retry", "keys": {"p256dh": "x", "auth": "y"}}
    push.subscribe(sub, None, "test")
    answers = [(False, "Connection refused"), (False, "503 druk"), (True, "ok")]
    calls = []

    def fake(s, payload):
        if s["endpoint"] != sub["endpoint"]:
            return True, "ok"
        calls.append(payload["title"])
        return answers[len(calls) - 1]

    monkeypatch.setattr(push, "_send_sync", fake)
    monkeypatch.setattr(push, "RETRY_AFTER_S", (0, 0, 0, 0))

    async def go():
        await push.broadcast("morning", "Goedemorgen", "tekst")
        await asyncio.gather(*push._retries)

    try:
        asyncio.run(go())
        assert calls == ["Goedemorgen"] * 3  # twee keer mislukt, daarna aangekomen en niet nog eens
        assert not push._temporary("400 BadRequest") and push._temporary("429 rustig") and push._temporary("APNs onbereikbaar")
    finally:
        push.unsubscribe(sub["endpoint"])


def test_one_failing_message_does_not_block_the_others(monkeypatch):
    done = []

    async def boom(*a):
        raise RuntimeError("kapot")

    async def ok(now):
        done.append(1)

    monkeypatch.setattr(notifier, "check_export", boom)
    monkeypatch.setattr(notifier, "_morning", ok)
    asyncio.run(notifier.tick(exportwatch.ExportWatcher(), datetime(2026, 12, 27, 8, 0, tzinfo=NL)))
    assert done == [1]


def test_other_websites_cannot_operate_the_house():
    c = TestClient(M.app)
    r = c.post("/api/heating/comfort", content="{}", headers={"Sec-Fetch-Site": "cross-site"})
    assert r.status_code == 403
    assert c.post("/api/heating/comfort", content="{}", headers={"Sec-Fetch-Site": "same-origin"}).status_code != 403
    assert c.post("/api/heating/comfort", content="{}").status_code != 403  # opdracht op de iPhone


def _negative_day(d: date, all_in: float) -> None:
    start = int(datetime.combine(d, datetime.min.time(), tzinfo=config.tz).timestamp())
    get_db().save_prices([(start + q * 900, d.isoformat(), -0.02 if 48 <= q < 56 else 0.1, all_in if 48 <= q < 56 else 0.3)
                          for q in range(96)])


def test_negative_price_text_is_true_and_waits_for_the_contract(monkeypatch):
    sent = []

    async def fake(kind, title, body, **k):
        sent.append(body)

    monkeypatch.setattr(push, "broadcast", fake)
    monkeypatch.setattr(config, "contract_start", "2033-01-01")
    for d, all_in in ((date(2032, 12, 31), 0.1), (date(2033, 1, 2), 0.1), (date(2033, 1, 3), -0.05)):
        _negative_day(d, all_in)
        asyncio.run(prices._negative_mail(d))
    assert len(sent) == 2  # niet voor de dag onder het oude contract
    assert "extra goedkoop" in sent[0] and "levert dan geld op" not in sent[0]  # met belasting betaal je nog
    assert "levert dan geld op" in sent[1]


def _seed(d: date, wh_per_min: float, upto_hour: int = 24) -> None:
    start = int(datetime.combine(d, datetime.min.time(), tzinfo=config.tz).timestamp())
    rows = []
    for m in range(upto_hour * 60):
        sun = wh_per_min if 600 <= m < 960 else 0.0
        rows.append((start + m * 60, d.isoformat(), m // 60, 5.0, 0.0, sun, 0.0, 0.0, 0.0, 5.0 + sun, 0.0,
                     None, None, None, None, None, None, None))
    get_db().write_minutes(rows)


def test_day_report_says_so_far_while_the_day_is_busy():
    d = date(2034, 3, 3)
    _seed(d, 10.0, 13)
    get_db().set_kv(f"solar_expected_{d}", "8.0")
    busy = "\n".join(notifier.story(d, datetime(2034, 3, 3, 13, 0, tzinfo=NL)))
    assert "wekten tot nu toe 1,8 kWh op; vanochtend werd 8,0 kWh verwacht voor de hele dag." in busy and "minder" not in busy
    later = "\n".join(notifier.story(d, datetime(2034, 3, 5, 13, 0, tzinfo=NL)))
    assert "minder dan de 8,0 kWh die 's ochtends verwacht werd" in later
    assert "vandaag" not in later.lower() and "vanochtend" not in later


def test_milestone_belongs_to_its_own_day():
    a, b = date(1999, 5, 1), date(1999, 5, 2)  # vóór alle andere testdagen
    _seed(a, 1200.0)  # 432 kWh
    _seed(b, 300.0)  # 108 kWh, samen 540: mijlpaal van 500
    try:
        assert notifier._record(a.isoformat(), {"solar_wh": 432_000.0}) is None
        assert "500 kWh" in notifier._record(b.isoformat(), {"solar_wh": 108_000.0})
    finally:
        get_db().x("DELETE FROM minute WHERE day LIKE '1999-%'")


def test_test_message_keeps_the_morning_forecast(monkeypatch):
    now = datetime(2035, 6, 1, 15, 0, tzinfo=NL)
    monkeypatch.setattr(config, "latitude", 52.0)
    monkeypatch.setattr(config, "longitude", 5.0)

    async def data():
        return {"rad": {}, "sun": {int(now.timestamp()): 3600.0}}

    monkeypatch.setattr(solarforecast, "refresh", data)
    asyncio.run(solarforecast.day_outlook(now, save=False))
    assert solarforecast.saved_outlook("2035-06-01") is None
    asyncio.run(solarforecast.day_outlook(now))
    assert solarforecast.saved_outlook("2035-06-01")["sun_hours"] == 1.0


def test_back_to_schedule_shows_the_schedule_temperature():
    until = datetime.now().timestamp() + 3600
    room = {"id": 1, "mode": "schedule", "on": True, "target": 17.0, "next_change_at": until}
    [known] = tado.keep_schedule([room], [])
    manual = tado.apply_change(known, {"target": 21.0}, "next_block")
    [polled] = tado.keep_schedule([{**room, "mode": "manual", "target": 21.0}], [manual])
    back = tado.apply_change(polled, {"mode": "schedule"}, "next_block")
    assert back["mode"] == "schedule" and back["target"] == 17.0
    assert tado.scheduled(polled, now=until + 1) == {}  # volgende blok begonnen: niet gokken
