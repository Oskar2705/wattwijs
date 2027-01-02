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

import asyncio
import json
import logging
import time
from datetime import date, datetime, timedelta
from typing import Any

from . import batterycontrol, batteryplan
from .batterywatch import contract_active
from .config import config
from .db import get_db
from .state import state

log = logging.getLogger(__name__)

QUARTER = batteryplan.QUARTER
SAVE_EVERY_S = 60
# Soort tijdvak in de app van de fabrikant, afgeleid uit zijn app en wat de batterij daarna deed.
MAKER_KINDS = {"1": "laden", "0": "leveren", "3": "zon"}
MAKER_WRITES_S = 1800  # zijn app schrijft het plan van de dag kort na middernacht; wij lezen elk kwartier
ODD_SOC = 20  # zoveel procentpunt mag het laadpercentage afwijken van wat erin en eruit ging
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


def measured(day: str) -> list[dict[str, Any]]:
    """Per kwartier hoe vol de batterij was en wat hij deed."""
    return [{"ts": r["ts"], "soc": r["soc"], "w": r["battery_w"], "does": _did(r)}
            for r in get_db().curve(day, QUARTER) if r["soc"] is not None]


def view(now: float | None = None) -> dict[str, Any]:
    now = now or time.time()
    past = measured(_day(now))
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


# ---------------- geschiedenis: plan en werkelijkheid ----------------


def _bounds(day: str) -> tuple[int, int]:
    d = date.fromisoformat(day)
    a, b = (datetime(x.year, x.month, x.day, tzinfo=config.tz) for x in (d, d + timedelta(days=1)))
    return int(a.timestamp()), int(b.timestamp())


def save_plan(now: float) -> bool:
    """Bewaart het eerste plan van vandaag, zodat later te zien is wat we van plan waren. Eén keer per dag:
    latere plannen beginnen steeds bij wat de batterij intussen deed en zeggen dus minder."""
    c, day = batterycontrol.controller, _day(now)
    soc = state.battery.get("soc", now)
    slots = (c.plan or {}).get("slots") or []
    # Net na middernacht ligt er soms nog het plan van gisteren.
    if config.battery_control == "uit" or c.paused() or soc is None or not slots or _day(slots[0]["ts"]) != day:
        return False
    if get_db().q("SELECT 1 FROM battery_plan_day WHERE day = ?", (day,)):
        return False
    quarters = [{k: q[k] for k in ("ts", "soc", "w", "does")}
                for q in forecast(slots, soc, batterycontrol.battery()) if _day(q["ts"]) == day]
    get_db().x("INSERT OR IGNORE INTO battery_plan_day(day, made, quarters) VALUES(?,?,?)",
               (day, int(now), json.dumps(quarters)))
    return True


def _window(regs: dict[str, str], hhmm: str) -> tuple[str, int | None] | None:
    """(soort, streefniveau) van het tijdvak van de fabrikant waar dit tijdstip in valt."""
    for text in regs.values():
        f = str(text).split(",")
        if len(f) < 11 or f[0] != "1" or not f[1] <= hhmm <= f[2]:
            continue
        kind = MAKER_KINDS.get(f[5], "onbekend")
        try:
            return kind, int(float(f[9 if kind == "laden" else 10])) if kind in ("laden", "leveren") else None
        except ValueError:
            return "onbekend", None
    return None


def maker_windows(day: str, now: float) -> list[dict[str, Any]]:
    """Het plan van de app van de fabrikant op deze dag, met wat de batterij in elk tijdvak echt deed.
    Alleen voor kwartieren waarvan we het plan kenden en waarin zijn AI-stand aan stond.
    Het eerste half uur hoort bij het plan dat kort na middernacht komt, niet bij dat van gisteren."""
    a, b = _bounds(day)
    db = get_db()

    def history(table: str, col: str) -> list[tuple[int, str]]:
        old = db.q(f"SELECT ts, {col} AS v FROM {table} WHERE ts < ? ORDER BY ts DESC LIMIT 1", (a,))
        return [(r["ts"], r["v"]) for r in old + db.q(
            f"SELECT ts, {col} AS v FROM {table} WHERE ts >= ? AND ts < ? ORDER BY ts", (a, b))]

    plans = [(ts, json.loads(v)) for ts, v in history("battery_slots", "regs")]
    modes = history("battery_modes", "mode")
    out: list[dict[str, Any]] = []
    if a <= now < a + MAKER_WRITES_S and not any(ts >= a for ts, _ in plans):
        return []  # het plan van vandaag is er nog niet
    for q in range(a, b, QUARTER):
        known = max(q + QUARTER, a + MAKER_WRITES_S)
        at = lambda rows: next((v for ts, v in reversed(rows) if ts < known), None)  # noqa: B023, E731
        regs = at(plans)
        if not regs or at(modes) != "ai":
            continue
        w = _window(regs, datetime.fromtimestamp(q, config.tz).strftime("%H:%M"))
        if w is None:
            continue
        if out and out[-1]["end"] == q and (out[-1]["kind"], out[-1]["target"]) == w:
            out[-1]["end"] = q + QUARTER
        else:
            out.append({"start": q, "end": q + QUARTER, "kind": w[0], "target": w[1]})
    for w in out:
        rows = db.q("SELECT soc, charge_wh, discharge_wh FROM minute WHERE ts >= ? AND ts < ? AND soc IS NOT NULL "
                    "ORDER BY ts", (w["start"], w["end"]))
        w["done"] = None if not rows else {
            "from": rows[0]["soc"], "to": rows[-1]["soc"], "busy": w["end"] > now,
            "in_wh": round(sum(r["charge_wh"] or 0 for r in rows)), "out_wh": round(sum(r["discharge_wh"] or 0 for r in rows))}
    return out


def odd_soc(day: str) -> bool:
    """Past het laadpercentage van deze dag niet bij wat er in en uit de batterij ging? De batterij schat het zelf:
    het kan verspringen of uren stilstaan terwijl hij laadt."""
    b = batterycontrol.battery()
    flow, drift = 0.0, []
    for r in get_db().q("SELECT soc, charge_wh, discharge_wh FROM minute WHERE day = ? ORDER BY ts", (day,)):
        flow += (r["charge_wh"] or 0) * b.one_way - (r["discharge_wh"] or 0) / b.one_way
        if r["soc"] is not None:
            drift.append(r["soc"] - flow / b.capacity_wh * 100)
    return bool(drift) and max(drift) - min(drift) > ODD_SOC


def day_view(day: str, now: float | None = None) -> dict[str, Any]:
    """Eén dag: gemeten, het plan van de fabrikant en ons eigen plan van die ochtend."""
    a, b = _bounds(day)
    own = get_db().q("SELECT made, quarters FROM battery_plan_day WHERE day = ?", (day,))
    return {"day": day, "start": a, "end": b, "past": measured(day), "maker": maker_windows(day, now or time.time()),
            "plan": json.loads(own[0]["quarters"]) if own else [], "plan_made": own[0]["made"] if own else None,
            "mode": config.battery_control, "odd_soc": odd_soc(day)}


async def run() -> None:
    while True:
        try:
            await asyncio.to_thread(save_plan, time.time())
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001
            log.exception("Batterijplan bewaren")
        await asyncio.sleep(SAVE_EVERY_S)
