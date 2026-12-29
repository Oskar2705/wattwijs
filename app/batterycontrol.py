"""Stuurt de thuisbatterij op kwartierprijzen (BATTERY_CONTROL). Rekenen gebeurt in batteryplan.py.

    uit    (standaard) de app leest alleen
    proef  de app maakt en toont het plan, maar stuurt niets
    aan    de app stuurt de batterij; iemand kan dat in de app altijd uitzetten

Vangnetten:
* de gewone stand is altijd "de batterij regelt zichzelf"; zonder prijzen, metingen of plan blijft het daarbij;
* een laadopdracht geldt hooguit een half uur en wordt steeds verlengd, dus zonder app stopt het laden;
* bij afsluiten krijgt de batterij zijn eigen regeling terug;
* doet de batterij niet wat is gevraagd, dan laten we hem een uur met rust.
"""

from __future__ import annotations

import asyncio
import logging
import time
from datetime import datetime, timedelta
from typing import Any

from . import batteryplan, push, solarforecast
from .config import config
from .db import get_db
from .state import state

log = logging.getLogger(__name__)

QUARTER = batteryplan.QUARTER
HOUR = 3600
EVERY_S = 15
SLOT_S = 30 * 60  # zo lang geldt een laadopdracht
SURPLUS_W = 150  # zoveel zon over telt als overschot
FOLLOW_AFTER_S = 180  # zo lang mag de batterij erover doen
FOLLOW_MISSES = 4
REST_S = HOUR
HISTORY_DAYS = 7
KV_OFF = "battery_smart_off"  # "1" = iemand heeft slim laden in de app uitgezet
KV_MIN = "battery_min_soc"  # zoveel bewaart de batterij altijd (%), in de app ingesteld
KV_GRID_MAX = "battery_grid_max_soc"  # tot zover laden van het net (%); zonnestroom mag erbovenop
MIN_CHOICES = range(5, 51)
GRID_MAX_CHOICES = range(50, 101)
KV_CMD = "battery_command"  # laatste stand die wij hebben gestuurd ("" = eigen regeling)


def limits() -> dict[str, int]:
    """De grenzen uit de app, anders die uit de instellingen (.env). Nooit ruimer dan de instellingen."""
    def kv(key: str, default: int) -> int:
        try:
            return int(get_db().get_kv(key) or default)
        except ValueError:
            return default

    return {"min_soc": max(kv(KV_MIN, config.battery_min_soc), config.battery_min_soc),
            "grid_max_soc": min(kv(KV_GRID_MAX, config.battery_max_soc), config.battery_max_soc)}


def battery() -> batteryplan.Battery:
    lim = limits()
    return batteryplan.Battery(
        capacity_wh=config.battery_capacity_kwh * 1000, min_soc=lim["min_soc"], max_soc=config.battery_max_soc,
        grid_soc=lim["grid_max_soc"],
        charge_w=config.battery_charge_w, discharge_w=config.battery_discharge_w, efficiency=config.battery_efficiency)


# ---------------- verwachting ----------------


def sun_correction(rad: dict[int, float], cal: dict[str, Any], actual: dict[int, dict[str, float]],
                   this_hour: int) -> float:
    """Schijnt de zon vandaag meer of minder dan voorspeld, dan geldt dat deels ook voor de rest van de dag.

    Vergelijkt de laatste drie hele uren met de voorspelling. 1.0 = niets bijstellen."""
    past = {h["start"]: h["solar_w"] for h in solarforecast.predict(rad, cal, {}, this_hour - 3 * HOUR, this_hour)
            if h["solar_w"] >= 100 and actual.get(h["start"], {}).get("minutes", 0) >= solarforecast.MIN_MINUTES}
    predicted = sum(past.values())
    if predicted < 300:
        return 1.0
    ratio = min(max(sum(actual[h]["solar_wh"] for h in past) / predicted, 0.4), 1.6)
    return 1 + 0.6 * (ratio - 1)


def expected(now: float, end: int, rad: dict[int, float]) -> dict[int, dict[str, float]]:
    """{begin van het uur: {"house", "sun"}}: verwacht verbruik en verwachte zonnestroom in W, vanaf nu.
    Leeg als er nog geen geschiedenis is.

    Verbruik: gemiddelde van de afgelopen week op dat uur. Zon: de zonverwachting als die er is,
    anders ook het gemiddelde van de afgelopen week."""
    this_hour = int(now) - int(now) % HOUR
    actual = solarforecast.hourly_actuals(this_hour - solarforecast.PAST_DAYS * 86400, this_hour)
    week: dict[int, list[dict[str, float]]] = {}
    for h, a in actual.items():
        if h >= this_hour - HISTORY_DAYS * 86400 and a["minutes"] >= solarforecast.MIN_MINUTES:
            week.setdefault(solarforecast.local_hour(h), []).append(a)
    if len(week) < 24:
        return {}
    mean = {hr: {k: sum(a[k] for a in v) / len(v) for k in ("house_wh", "solar_wh")} for hr, v in week.items()}
    cal = solarforecast.calibrate(rad, actual) if rad else None
    sun = {h["start"]: h["solar_w"] for h in solarforecast.predict(rad, cal, {}, this_hour, end)} if cal else {}
    factor = sun_correction(rad, cal, actual, this_hour) if cal else 1.0
    today = datetime.fromtimestamp(now, config.tz).date()
    out = {}
    for h in range(this_hour, end, HOUR):
        m = mean[solarforecast.local_hour(h)]
        w = sun.get(h)
        if w is not None and datetime.fromtimestamp(h, config.tz).date() == today:
            w *= factor
        out[h] = {"house": m["house_wh"], "sun": m["solar_wh"] if w is None else w}
    return out


def expected_net(now: float, end: int, rad: dict[int, float]) -> dict[int, float]:
    """{begin van het uur: verwacht verbruik min zon, in W} vanaf nu. Zie `expected`."""
    return {h: e["house"] - e["sun"] for h, e in expected(now, end, rad).items()}


def make_plan(now: float, soc: float, rad: dict[int, float]) -> dict[str, Any] | None:
    """Het plan vanaf dit kwartier tot waar de prijzen bekend zijn, of None als dat niet kan."""
    start = int(now) - int(now) % QUARTER
    rows = get_db().prices_between(start, start + 2 * 86400)
    if config.battery_control == "aan" and config.contract_start:
        rows = [r for r in rows if r["day"] >= config.contract_start]  # met een vaste prijs valt er niets te schuiven
    if not rows or rows[0]["ts"] != start:
        return None
    exp = expected(now, rows[-1]["ts"] + QUARTER, rad)
    if not exp:
        return None
    slots = []
    for i, r in enumerate(rows):
        if r["ts"] != start + i * QUARTER or r["all_in"] is None:
            break  # een gat in de prijzen: plan alleen tot daar
        e = exp[r["ts"] - r["ts"] % HOUR]
        slots.append({"ts": r["ts"], "all_in": r["all_in"], "export": r["export"],
                      "net_wh": (e["house"] - e["sun"]) / 4, "sun_wh": e["sun"] / 4})
    b = battery()
    p = batteryplan.plan(slots, soc, b)
    # Laat het plan ruimte vrij voor de zon? Vergelijk met hetzelfde plan zonder zonnestroom.
    p["room_wh"] = 0.0
    if sum(s["sun_wh"] for s in slots) > 1000:
        dark = batteryplan.plan([{**s, "net_wh": s["net_wh"] + s["sun_wh"]} for s in slots], soc, b)
        p["room_wh"] = max(batteryplan.charged_wh(dark["slots"], soc, b) - batteryplan.charged_wh(p["slots"], soc, b), 0.0)
    return p


# ---------------- aansturen ----------------


class Controller:
    def __init__(self) -> None:
        self.plan: dict[str, Any] | None = None
        self.planned_for = 0  # kwartier waarvoor het plan is gemaakt
        self.retry_plan = 0.0
        self.sent = "auto"
        self.sent_at = 0.0
        self.until = 0.0
        self.misses = 0
        self.failures = 0
        self.next_try = 0.0
        self.rest_until = 0.0
        self.auto_until = 0.0
        self.reserve = False  # de batterij zit op de ondergrens uit de app
        self.error: str | None = None
        self.lock = asyncio.Lock()

    # ---- wat is de bedoeling ----

    def paused(self) -> bool:
        return get_db().get_kv(KV_OFF) == "1"

    def slot(self, now: float) -> dict[str, Any] | None:
        q = int(now) - int(now) % QUARTER
        return next((s for s in (self.plan or {}).get("slots", []) if s["ts"] == q), None)

    def wanted(self, now: float) -> str:
        if self.paused() or now < self.rest_until or now < self.auto_until:
            return "auto"
        s = self.slot(now)
        if s is None:
            return "auto"
        # Zon over gaat altijd eerst de batterij in, wat stroom nu ook kost. Zelf regelen pakt al het overschot.
        # Een laadopdracht pakt de zon ook, behalve als er meer over is dan die opdracht aankan.
        surplus = self.surplus(now)
        exporting = (state.snapshot(now)["grid_w"] or 0) < -SURPLUS_W
        if (surplus and s["action"] == "hold") or (exporting and s["action"] == "charge"):
            self.auto_until = s["ts"] + QUARTER
            return "auto"
        if s["action"] == "auto" and self.at_reserve(now):
            if not surplus:
                return "hold"
            self.auto_until = s["ts"] + QUARTER  # zon laadt hem weer op
        return s["action"]

    def surplus(self, now: float) -> bool:
        """Is er zon over? Wat de batterij nu al opneemt telt mee, anders lijkt het overschot weg zodra hij laadt."""
        grid = state.snapshot(now)["grid_w"]
        return grid is not None and grid + (state.battery.get("battery_ac_w", now) or 0.0) < -SURPLUS_W

    def at_reserve(self, now: float) -> bool:
        """Is de batterij gezakt tot de ondergrens uit de app? Met wat speling, tegen heen en weer schakelen."""
        low, soc = limits()["min_soc"], state.battery.get("soc", now)
        if soc is None or low <= config.battery_min_soc:  # de grens van de batterij zelf geldt altijd al
            self.reserve = False
        else:
            self.reserve = soc <= low + (2 if self.reserve else 0)
        return self.reserve

    async def refresh_plan(self, now: float) -> None:
        q = int(now) - int(now) % QUARTER
        soc = state.battery.get("soc", now)
        if soc is None or (self.planned_for == q and (self.plan or now < self.retry_plan)):
            return
        data = None if config.demo else await solarforecast.refresh()
        self.plan = await asyncio.to_thread(make_plan, now, soc, (data or {}).get("rad") or {})
        self.planned_for, self.retry_plan = q, now + 300

    # ---- opdrachten ----

    async def send(self, mode: str, now: float, until: float = 0.0) -> bool:
        control = state.battery.control
        if control is None:
            return False
        changes: dict[str, Any] = {"mode": mode, "clear": self.sent not in ("hold", "charge")}
        if mode == "charge":
            changes.update(power_w=config.battery_charge_w, until=until, max_soc=limits()["grid_max_soc"])
        # Eerst opschrijven: ook een opdracht zonder antwoord kan zijn aangekomen.
        get_db().set_kv(KV_CMD, "unknown" if mode == "auto" else mode)
        try:
            res = await asyncio.wait_for(control("battery", changes), timeout=30)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            self.failures += 1
            self.next_try = now + min(30 * 2 ** self.failures, 900)
            self.error = f"De batterij nam de opdracht niet aan: {exc or type(exc).__name__}"
            log.warning("Batterij %s: %s", mode, self.error)
            if mode != "auto" and self.sent == "auto":
                self.sent = "unknown"  # misschien toch aangekomen; straks netjes terugzetten
            return False
        if mode != self.sent:
            log.info("Batterij: %s", mode)
            self.sent_at, self.misses = now, 0
        self.sent, self.until, self.failures = mode, float(res.get("until") or 0), 0
        if now >= self.rest_until:
            self.error = None
        get_db().set_kv(KV_CMD, "" if mode == "auto" else mode)
        return True

    def follows(self, now: float) -> bool:
        """Doet de batterij wat is gevraagd? Bijna vol of onbekend telt niet als weigeren."""
        ac, soc = state.battery.get("battery_ac_w", now), state.battery.get("soc", now)
        if ac is None or soc is None or now - self.sent_at < FOLLOW_AFTER_S:
            return True
        if self.sent == "charge":
            return soc >= limits()["grid_max_soc"] - 5 or ac < -0.3 * config.battery_charge_w
        return self.sent != "hold" or abs(ac) < 150

    async def apply(self, now: float) -> None:
        if not state.battery.fresh(now) or now < self.next_try:
            return
        self.misses = 0 if self.follows(now) else self.misses + 1
        if self.misses >= FOLLOW_MISSES:
            self.misses = 0
            self.rest_until = now + REST_S
            self.error = "De batterij deed niet wat we vroegen. Hij regelt zichzelf nu weer."
            log.warning("Batterij volgt %s niet; een uur met rust", self.sent)
            key = f"battery_refused_{datetime.fromtimestamp(now, config.tz).date()}"
            if not get_db().get_kv(key):
                get_db().set_kv(key, "1")
                await push.broadcast("tech", "Slim laden werkt nu niet", self.error)
        want = self.wanted(now)
        if want == "charge":
            until = now + SLOT_S
            if self.sent != "charge" or self.until < now + SLOT_S / 2:
                await self.send("charge", now, until)
        elif want != self.sent:
            await self.send(want, now)

    async def tick(self, now: float | None = None) -> None:
        now = now or time.time()
        async with self.lock:
            await self.refresh_plan(now)
            if config.battery_control == "aan":
                await self.apply(now)

    async def release(self) -> None:
        """Geef de batterij zijn eigen regeling terug (bij afsluiten of uitzetten)."""
        async with self.lock:
            if self.sent != "auto":
                await self.send("auto", time.time())

    # ---- voor de app ----

    def view(self, now: float | None = None) -> dict[str, Any]:
        now = now or time.time()
        mode = config.battery_control
        if mode == "uit" or not state.battery.configured:
            return {"mode": "uit"}
        paused = self.paused()
        slots = [s for s in (self.plan or {}).get("slots", []) if s["ts"] + QUARTER > now]
        doing = self.sent if mode == "aan" else self.wanted(now)
        storing = doing == "auto" and self.surplus(now) and (state.battery.get("soc", now) or 0) < config.battery_max_soc
        return {
            "mode": mode, "on": not paused, "doing": doing,
            "text": explain(doing, slots, now, paused, mode, storing),
            "sun": None if paused else sun_text(slots, now, (self.plan or {}).get("room_wh") or 0.0),
            "limits": {**limits(), "lowest": config.battery_min_soc, "highest": config.battery_max_soc},
            "blocks": [] if paused else batteryplan.blocks(slots),
            "gain": (self.plan or {}).get("gain") if slots else None,
            "error": self.error,
        }


def _clock(ts: float) -> str:
    return datetime.fromtimestamp(ts, config.tz).strftime("%H:%M")


def _when(ts: float, now: float) -> str:
    d, t = (datetime.fromtimestamp(x, config.tz).date() for x in (ts, now))
    return ("morgen " if d == t + timedelta(days=1) else "") + "om " + _clock(ts)


def _cent(eur: float) -> str:
    return f"{eur * 100:.0f} cent"


def sun_text(slots: list[dict[str, Any]], now: float, room_wh: float) -> str | None:
    """Hoeveel zon het plan verwacht, en of de batterij daar ruimte voor vrijlaat."""
    per_day: dict[Any, float] = {}
    for s in slots:
        d = datetime.fromtimestamp(s["ts"], config.tz).date()
        per_day[d] = per_day.get(d, 0.0) + s.get("sun_wh", 0.0)
    if not per_day:
        return None
    today = datetime.fromtimestamp(now, config.tz).date()
    tomorrow = today + timedelta(days=1)
    parts = []
    if per_day.get(today, 0.0) >= 300:
        parts.append(f"vandaag nog ongeveer {_kwh(per_day[today])}")
    if tomorrow in per_day:
        parts.append(f"morgen ongeveer {_kwh(per_day[tomorrow])}" if per_day[tomorrow] >= 300 else "morgen vrijwel geen zon")
    if not parts:
        return "Vandaag wordt er vrijwel geen zonnestroom meer verwacht."
    text = f"Verwachte zonnestroom: {' en '.join(parts)}."
    if room_wh >= 500:
        text += f" Daarom blijft er ongeveer {_kwh(room_wh)} vrij in de batterij."
    return text


def _kwh(wh: float) -> str:
    return f"{wh / 1000:.1f}".replace(".", ",") + " kWh"


def explain(doing: str, slots: list[dict[str, Any]], now: float, paused: bool, mode: str,
            storing: bool = False) -> str:
    if paused:
        return "Slim laden staat uit. De batterij bewaart zonnestroom en geeft die aan het huis."
    if not slots:
        return "Er is nog geen laadplan." + ("" if mode == "proef" else " Tot die tijd bewaart de batterij zonnestroom voor het huis.")
    # Het duurste moment waarop de batterij daarna levert.
    later = [s for i, s in enumerate(slots) if s["action"] == "auto" and s["net_wh"] > 0
             and any(x["action"] != "auto" for x in slots[:i])]
    top = max(later, key=lambda s: s["all_in"], default=None)
    dear = f" {_when(top['ts'], now).capitalize()} kost stroom {_cent(top['all_in'])}." if top else ""
    if doing == "charge":
        does = "zou nu laden" if mode == "proef" else "laadt nu"
        return f"De batterij {does} met stroom van het net, want die kost nu {_cent(slots[0]['all_in'])}.{dear}"
    if storing:
        does = "zou die nu opslaan" if mode == "proef" else "slaat die nu op"
        return f"Er is zonnestroom over. De batterij {does}, wat stroom ook kost.{dear}"
    if doing == "hold":
        does = "zou de stroom nu bewaren" if mode == "proef" else "bewaart zijn stroom nu"
        return f"De batterij {does} voor straks.{dear}"
    if slots[0]["net_wh"] < 0:
        text = "De batterij is vol."  # is er nog plek, dan staat hierboven al dat hij zonnestroom opslaat
        if slots[0]["soc"] < config.battery_max_soc - 2:
            text = "De batterij wacht op zonnestroom."
    elif slots[0]["soc"] <= limits()["min_soc"] + 1:
        text = "De batterij is leeg."
    else:
        text = f"De batterij {'zou nu stroom aan het huis geven' if mode == 'proef' else 'geeft nu stroom aan het huis'}."
    nxt = next((b for b in batteryplan.blocks(slots) if b["action"] == "charge" and b["start"] > now), None)
    if nxt:
        text += (f" {_when(nxt['start'], now).capitalize()} {'zou hij laden' if mode == 'proef' else 'laadt hij'} met goedkope stroom"
                 f" van {_cent(nxt['low'])}.")
    return text


controller = Controller()


async def set_on(on: bool) -> None:
    """Knop in de app: slim laden aan of uit. Uit geeft de batterij meteen zijn eigen regeling terug."""
    get_db().set_kv(KV_OFF, "" if on else "1")
    log.info("Slim laden %s", "aan" if on else "uit")
    controller.next_try = 0.0
    if on:
        controller.rest_until = 0.0
        controller.error = None
        await controller.tick()
    else:
        await controller.release()


async def set_limits(changes: dict[str, int]) -> None:
    """Grenzen uit de app: {"min_soc": 20, "grid_max_soc": 80}. Het plan wordt meteen opnieuw gemaakt."""
    for name, key in (("min_soc", KV_MIN), ("grid_max_soc", KV_GRID_MAX)):
        if name in changes:
            get_db().set_kv(key, str(changes[name]))
    log.info("Grenzen van de batterij: %s", limits())
    controller.planned_for, controller.until = 0, 0.0  # until: een lopende laadopdracht krijgt de nieuwe grens
    await controller.tick()


async def run() -> None:
    # Is de app eerder midden in een opdracht gestopt, dan staat de batterij misschien nog in die stand.
    controller.sent = get_db().get_kv(KV_CMD) or "auto"
    while True:
        try:
            if config.battery_control != "aan" and controller.sent != "auto":
                if state.battery.fresh() and time.time() >= controller.next_try:
                    await controller.release()
            if config.battery_control != "uit":
                await controller.tick()
            elif controller.sent == "auto":
                return
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001
            log.exception("Slim laden")
        await asyncio.sleep(EVERY_S)
