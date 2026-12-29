"""Wat de batterij vandaag deed en wat het plan verwacht, klaar om te tekenen. Leest alleen.

Het plan zelf komt ongewijzigd uit batterycontrol. Hier wordt per kwartier afgeleid wat de batterij dan
doet, want "regelt zichzelf" zegt niemand iets:

    net     laadt van het net
    zon     laadt met zonnestroom die over is
    levert  geeft stroom aan het huis
    bewaart zou kunnen leveren, maar wacht op een duurder moment
    stil    er valt niets te doen: leeg, of vol
"""

from __future__ import annotations

import time
from datetime import datetime
from typing import Any

from . import batterycontrol, batteryplan
from .batterywatch import contract_active
from .config import config
from .db import get_db
from .state import state

QUARTER = batteryplan.QUARTER
IDLE_W = 40  # minder dan dit is stilstaan
SHORT_S = 2 * QUARTER  # zo'n korte onderbreking hoort bij wat ervoor kwam


def _day(ts: float) -> str:
    return datetime.fromtimestamp(ts, config.tz).date().isoformat()


def _does(action: str, w: float, soc: float, b: batteryplan.Battery) -> str:
    if w > IDLE_W:
        return "net" if action == "charge" else "zon"
    if w < -IDLE_W:
        return "levert"
    return "bewaart" if action == "hold" and soc > b.min_soc + 2 else "stil"


def _did(r: dict[str, Any]) -> str | None:
    """Hetzelfde voor een gemeten kwartier. Zonnestroom telt als bron zodra die meer was dan het huis vroeg."""
    w = r["battery_w"]
    if w is None:
        return None
    if w > IDLE_W:
        return "zon" if (r["solar_w"] or 0) - (r["house_w"] or 0) > w / 2 else "net"
    return "levert" if w < -IDLE_W else "stil"


def forecast(slots: list[dict[str, Any]], soc: float, b: batteryplan.Battery) -> list[dict[str, Any]]:
    """Per kwartier van het plan: wat de batterij doet, met hoeveel W (+ = laden), het laadniveau aan het eind
    en hoeveel het scheelt tegenover een huis zonder batterij."""
    out = []
    for s in slots:
        # Zo volgt het vermogen uit dezelfde rekenregels als het plan.
        wh, grid = batteryplan.step(s["action"], soc / 100 * b.capacity_wh, s["net_wh"], b)
        w = (grid - s["net_wh"]) * 3600 / QUARTER
        out.append({"ts": s["ts"], "soc": s["soc"], "w": round(w), "does": _does(s["action"], w, s["soc"], b),
                    "price": s["all_in"], "saved": batteryplan.cost(s, s["net_wh"]) - batteryplan.cost(s, grid)})
        soc = s["soc"]
    return out


def steps(quarters: list[dict[str, Any]], soc: float) -> list[dict[str, Any]]:
    """Kwartieren waarin de batterij hetzelfde doet, samengevoegd tot regels voor de app."""
    runs: list[dict[str, Any]] = []
    for q in quarters:
        if runs and runs[-1]["does"] == q["does"]:
            runs[-1].update(end=q["ts"] + QUARTER, soc=q["soc"])
            runs[-1]["prices"].append(q["price"])
        else:
            runs.append({"does": q["does"], "start": q["ts"], "end": q["ts"] + QUARTER, "from": round(soc, 1),
                         "soc": q["soc"], "prices": [q["price"]]})
        soc = q["soc"]
    out: list[dict[str, Any]] = []
    for r in runs:
        last = out[-1] if out else None
        brief = r["end"] - r["start"] <= SHORT_S and abs(r["soc"] - r["from"]) < 3
        if last and (brief or last["does"] == r["does"]):
            last.update(end=r["end"], soc=r["soc"])
            if last["does"] == r["does"]:
                last["prices"] += r["prices"]
        else:
            out.append(r)
    for r in out:
        p = r.pop("prices")
        r.update(low=min(p), high=max(p))
    return out


def savings(quarters: list[dict[str, Any]], soc: float, b: batteryplan.Battery) -> list[dict[str, Any]]:
    """Verwachte besparing per dag tegenover geen batterij. Stroom die aan het eind van de dag nog in de batterij
    zit telt mee tegen de laagste prijs, anders lijkt een avond laden voor morgen verlies.
    Dagen voor het dynamische contract tellen niet: dan zegt het bedrag niets."""
    if not quarters:
        return []
    left = max(min(q["price"] for q in quarters), 0.0) / 1000 * b.one_way  # EUR per Wh
    days: dict[str, dict[str, Any]] = {}
    for q in quarters:
        d = days.setdefault(_day(q["ts"]), {"day": _day(q["ts"]), "saved": 0.0, "start": q["ts"]})
        d["saved"] += q["saved"] + (q["soc"] - soc) / 100 * b.capacity_wh * left
        soc = q["soc"]
    return [{**d, "saved": round(d["saved"], 2)} for d in days.values()
            if contract_active(datetime.fromisoformat(d["day"]).date())]


def saved_today(past: list[dict[str, Any]], soc: float, now: float, b: batteryplan.Battery) -> float | None:
    """Wat de batterij vandaag tot nu toe echt scheelde, op dezelfde manier geteld als de verwachting."""
    day = _day(now)
    if not past or not contract_active(datetime.fromisoformat(day).date()):
        return None
    value = get_db().battery_value(day, day)
    start = int(datetime.fromisoformat(day).replace(tzinfo=config.tz).timestamp())
    prices = [r["all_in"] for r in get_db().prices_between(start, int(now)) if r["all_in"] is not None]
    if value is None or not prices:
        return None
    return round(value + (soc - past[0]["soc"]) / 100 * b.capacity_wh * max(min(prices), 0.0) / 1000 * b.one_way, 2)


def view(now: float | None = None) -> dict[str, Any]:
    now = now or time.time()
    past = [{"ts": r["ts"], "soc": r["soc"], "w": r["battery_w"], "does": _did(r)}
            for r in get_db().curve(_day(now), QUARTER) if r["soc"] is not None]
    out: dict[str, Any] = {"past": past, "plan": [], "steps": [], "savings": [], "now": None,
                           "saved_today": None, "savings_from": None}
    c, soc = batterycontrol.controller, state.battery.get("soc", now)
    if soc is None:
        return out
    out["now"] = {"ts": int(now), "soc": round(soc, 1)}
    b = batterycontrol.battery()
    out["saved_today"] = saved_today(past, soc, now, b)
    if not contract_active(datetime.fromtimestamp(now, config.tz).date()):
        out["savings_from"] = config.contract_start
    if config.battery_control == "uit" or c.paused():
        return out
    slots = [s for s in (c.plan or {}).get("slots", []) if s["ts"] + QUARTER > now]
    quarters = forecast(slots, soc, b)
    out.update(plan=[{k: q[k] for k in ("ts", "soc", "w", "does")} for q in quarters],
               steps=steps(quarters, soc), savings=savings(quarters, soc, b))
    return out
