"""Wat had slim laden opgeleverd met de eigen geschiedenis? Leest alleen de database.

docker compose exec wattwijs python -m app.checkplan [dagen]

Speelt de afgelopen dagen na met het echte verbruik, de echte zon en de echte kwartierprijzen, alsof het
dynamische contract al liep. Het plan ziet alleen wat het toen kon weten: het gemiddelde van de week ervoor.
"""

from __future__ import annotations

import sys
import time
from datetime import datetime, timedelta
from typing import Any

from . import batteryplan
from .batterycontrol import battery
from .config import config
from .db import consumption_wh, get_db

QUARTER = batteryplan.QUARTER
DAY = 86400


def history(start: int, end: int) -> list[dict[str, Any]]:
    """Per kwartier de prijs en het verbruik min zon; alleen kwartieren die (bijna) helemaal gemeten zijn."""
    rows = get_db().q(
        "SELECT (ts/900)*900 AS q, COUNT(*) AS n, SUM(import_wh) AS import_wh, SUM(export_wh) AS export_wh,"
        " SUM(solar_wh) AS solar_wh, SUM(charge_wh) AS charge_wh, SUM(discharge_wh) AS discharge_wh,"
        " SUM(house_wh) AS house_wh FROM minute WHERE ts >= ? AND ts < ? GROUP BY q", (start, end))
    net = {int(r["q"]): consumption_wh(r) - (r["solar_wh"] or 0.0) for r in rows if r["n"] >= 13}
    return [{"ts": p["ts"], "all_in": p["all_in"], "export": p["export"], "net_wh": net[p["ts"]]}
            for p in get_db().prices_between(start, end) if p["ts"] in net and p["all_in"] is not None]


def forecaster(slots: list[dict[str, Any]]):
    net = {s["ts"]: s["net_wh"] for s in slots}

    def forecast(i: int, _n: int) -> list[dict[str, Any]]:
        now = datetime.fromtimestamp(slots[i]["ts"], config.tz)
        last = now.date() + timedelta(days=1 if now.hour >= 13 else 0)  # de prijzen van morgen komen om 13:00
        out = []
        for s in slots[i:i + 192]:
            if datetime.fromtimestamp(s["ts"], config.tz).date() > last:
                break
            # Eén of twee dagen terug mag alleen als dat kwartier op dit moment al geweest is.
            past = [net[t] for t in (s["ts"] - k * DAY for k in range(1, 8)) if t in net and t < slots[i]["ts"]]
            out.append({**s, "net_wh": sum(past) / len(past) if past else 0.0})
        return out

    return forecast


def main(args: list[str]) -> None:
    days = int(args[0]) if args else 30
    end = int(time.time()) // QUARTER * QUARTER
    slots = history(end - days * DAY, end)
    if len(slots) < 8 * 96:
        print("Er is nog te weinig geschiedenis met prijzen (minstens 8 dagen nodig).")
        return
    b = battery()
    r = batteryplan.replay(slots, forecaster(slots), b)
    n = len(slots) / 96
    print(f"{n:.0f} dagen nagespeeld, batterij {b.capacity_wh / 1000:.1f} kWh, {b.charge_w:.0f} W laden, "
          f"{b.discharge_w:.0f} W leveren, rendement {b.efficiency:.0%}\n")
    print(f"zonder batterij                  € {r['none']:8.2f}")
    print(f"batterij regelt zichzelf         € {r['auto']:8.2f}   scheelt € {r['none'] - r['auto']:.2f}")
    print(f"slim laden                       € {r['smart']:8.2f}   scheelt nog € {r['auto'] - r['smart']:.2f}")
    print(f"van het net geladen              {r['grid_charge_kwh']:8.1f} kWh")


if __name__ == "__main__":
    main(sys.argv[1:])
