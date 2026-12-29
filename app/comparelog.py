"""Bewaart elk uur wat achteraf niet meer op te zoeken is, zodat app/comparebattery.py eerlijk kan vergelijken.

* de zonverwachting zoals die op dat moment was: later is alleen nog bekend hoeveel zon er echt scheen;
* de meterstanden van de slimme meter, om de eigen metingen mee na te kijken.

Alleen lezen en opschrijven: dit stuurt niets en werkt ook als slim laden uit staat.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from typing import Any

from . import solarforecast
from .db import get_db
from .state import state

log = logging.getLogger(__name__)
HOUR = 3600
CHECK_S = 60


def save(now: float, rad: dict[int, float]) -> None:
    """Eén regel per uur. De straling van de afgelopen weken staat erbij, want daarop wordt geijkt."""
    grid = state.grid
    get_db().x(
        "INSERT OR IGNORE INTO compare_log(ts, made, import_kwh, export_kwh, soc, rad) VALUES(?,?,?,?,?,?)",
        (int(now) - int(now) % HOUR, now, grid.get("import_kwh", now), grid.get("export_kwh", now),
         state.battery.get("soc", now), json.dumps({str(t): round(v) for t, v in rad.items()}) if rad else None))


def saved_rad(start: int, end: int) -> dict[int, dict[int, float]]:
    """{uur: zonverwachting zoals die in dat uur bekend was}"""
    rows = get_db().q("SELECT ts, rad FROM compare_log WHERE ts >= ? AND ts < ? AND rad IS NOT NULL", (start, end))
    return {r["ts"]: {int(t): float(v) for t, v in json.loads(r["rad"]).items()} for r in rows}


async def run() -> None:
    last: Any = None
    while True:
        try:
            now = time.time()
            hour = int(now) // HOUR
            if hour != last and state.grid.fresh(now):
                data = await solarforecast.refresh()
                await asyncio.to_thread(save, now, (data or {}).get("rad") or {})
                last = hour
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001
            log.exception("Vastleggen voor de vergelijking")
        await asyncio.sleep(CHECK_S)
