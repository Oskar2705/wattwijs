"""Houdt de thuisbatterij in de gaten. Leest alleen en werkt ook als de app hem niet stuurt.

* wie stuurt de batterij: de app van de fabrikant, de batterij zelf of deze app;
* elke verandering van de instellingen komt in de tabel `battery_modes`;
* een bericht (soort "tech", voor de beheerder) als de regeling uit staat, als iemand een vaste stand aanzet,
  als twee apps tegelijk sturen, of als de batterij niet levert terwijl stroom duur is;
* wat de batterij vandaag deed en wat hij deze maand opleverde.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from datetime import date, datetime, time as dtime, timedelta
from typing import Any

from . import batterycontrol, push
from .config import config
from .db import get_db
from .state import state

log = logging.getLogger(__name__)

EVERY_S = 30
CONFIRM_S = 180  # zo lang moet iets duren voordat er een bericht uitgaat
IDLE_S = 20 * 60
IDLE_MIN_SOC = 15  # zoveel procent boven de ondergrens is leveren zinvol
IDLE_MIN_GRID_W = 300
MONEY_CACHE_S = 300

TEXTS = {
    "app": "{app} kiest de beste momenten om te laden en te bewaren, op basis van de stroomprijs en de zon.",
    "ai": "De batterij volgt het plan van zijn eigen app (de AI-stand).",
    "zelf": "De batterij bewaart zonnestroom en geeft die aan het huis zodra dat nodig is.",
    "eigen": "In de app van de batterij staat een vaste stand aan. Hij let nu niet op de prijs of de zon.",
    "uit": "De regeling van de batterij staat uit. Hij laadt en levert nu niet vanzelf.",
}


def contract_active(day: date) -> bool:
    """Geldt het dynamische contract al? Daarvoor zeggen bedragen niets."""
    try:
        return not config.contract_start or day >= date.fromisoformat(config.contract_start)
    except ValueError:
        return False


def problem(steering: str | None, controlling: bool, sent: str) -> tuple[str, str, str] | None:
    """(soort, titel, tekst) als de stand niet klopt, anders None."""
    if steering == "uit":
        return ("uit", "De batterij staat stil", "De regeling van de batterij staat uit. Zet in de app van de batterij "
                "de gewenste stand weer aan.")
    if controlling:
        # Zelf sturen: bij laden of bewaren hoort een vaste stand, anders regelt de batterij zichzelf.
        if steering in ("ai", "zelf", "eigen") and steering != ("zelf" if sent == "auto" else "eigen"):
            return ("dubbel", "Twee apps sturen de batterij", f"De stand is veranderd buiten {config.app_name} om. "
                    "Zet sturen op prijs (AI) uit in de app van de batterij, of zet slim laden uit.")
    elif steering == "eigen":
        return ("eigen", "De batterij staat op een vaste stand", "In de app van de batterij is een vaste stand aangezet. "
                "Hij let nu niet op de prijs of de zon.")
    return None


def dear_now(rows: list[dict[str, Any]], now: float) -> float | None:
    """De prijs van nu, als die bij de duurste van vandaag hoort en later vandaag niet veel hoger wordt."""
    q = int(now) - int(now) % batterycontrol.QUARTER
    cur = next((r["all_in"] for r in rows if r["ts"] == q), None)
    known = sorted(r["all_in"] for r in rows if r["all_in"] is not None)
    if cur is None or len(known) < 48:
        return None
    later = max(r["all_in"] for r in rows if r["ts"] >= q and r["all_in"] is not None)
    ok = cur >= known[len(known) * 3 // 4] and cur - known[0] >= 0.06 and later - cur < 0.02
    return cur if ok else None


class Watch:
    def __init__(self) -> None:
        self.last_regs: str | None = None
        self.last_slots: str | None = None
        self.since: dict[str, float] = {}  # sinds wanneer een probleem bestaat
        self.money: tuple[float, dict[str, Any]] | None = None

    # ---- vastleggen ----

    def record(self, now: float) -> None:
        regs = state.battery.get("settings", now)
        if not regs:
            return
        text = json.dumps(regs, sort_keys=True)
        if self.last_regs is None:
            last = get_db().q("SELECT regs FROM battery_modes ORDER BY ts DESC LIMIT 1")
            self.last_regs = last[0]["regs"] if last else ""
        if text != self.last_regs:
            mode = state.battery.get("steering", now) or "onbekend"
            get_db().x("INSERT OR REPLACE INTO battery_modes(ts, mode, regs) VALUES(?,?,?)", (int(now), mode, text))
            log.info("Batterij: instellingen veranderd, stand %s", mode)
            self.last_regs = text

    def record_slots(self, now: float) -> None:
        """De tijdvakken van de fabrikant, zodat we leren wat zijn app van plan is."""
        slots = state.battery.get("slots", now)
        if not slots:
            return
        text = json.dumps(slots, sort_keys=True)
        if self.last_slots is None:
            last = get_db().q("SELECT regs FROM battery_slots ORDER BY ts DESC LIMIT 1")
            self.last_slots = last[0]["regs"] if last else ""
        if text != self.last_slots:
            get_db().x("INSERT OR REPLACE INTO battery_slots(ts, regs) VALUES(?,?)", (int(now), text))
            self.last_slots = text

    # ---- berichten ----

    async def _report(self, key: str, active: bool, now: float, after_s: float, title: str, body: str) -> None:
        """Bericht als iets lang genoeg duurt, hooguit één keer per dag per soort."""
        if not active:
            self.since.pop(key, None)
            return
        if now - self.since.setdefault(key, now) < after_s:
            return
        kv = f"battery_watch_{key}_{datetime.fromtimestamp(now, config.tz).date()}"
        if get_db().get_kv(kv):
            return
        get_db().set_kv(kv, "1")
        log.warning("Batterij: %s", title)
        await push.broadcast("tech", title, body)

    def controlling(self) -> bool:
        return config.battery_control == "aan" and not batterycontrol.controller.paused()

    def idle_price(self, now: float) -> float | None:
        """Staat de batterij stil terwijl hij vol genoeg is en stroom nu duur is? Dan de prijs, anders None."""
        t = datetime.fromtimestamp(now, config.tz)
        soc, ac = state.battery.get("soc", now), state.battery.get("battery_ac_w", now)
        grid = state.snapshot(now)["grid_w"]
        if not contract_active(t.date()) or None in (soc, ac, grid):
            return None
        if self.controlling() and batterycontrol.controller.sent != "auto":
            return None  # wij vragen hem zelf om te wachten
        if soc < batterycontrol.limits()["min_soc"] + IDLE_MIN_SOC or grid < IDLE_MIN_GRID_W or ac > 50:
            return None
        start = int(datetime.combine(t.date(), dtime.min, tzinfo=config.tz).timestamp())
        end = int(datetime.combine(t.date() + timedelta(days=1), dtime.min, tzinfo=config.tz).timestamp())
        return dear_now(get_db().prices_between(start, end), now)

    async def tick(self, now: float | None = None) -> None:
        now = now or time.time()
        if not state.battery.fresh(now):  # weg is weg: daar waarschuwt de bewaking al voor
            self.since.clear()
            return
        self.record(now)
        self.record_slots(now)
        c = batterycontrol.controller
        settled = now - c.sent_at > CONFIRM_S  # na een opdracht loopt de gelezen stand even achter
        found = problem(state.battery.get("steering", now), self.controlling(), c.sent) if settled else None
        for key in ("uit", "dubbel", "eigen"):
            hit = found is not None and found[0] == key
            await self._report(key, hit, now, CONFIRM_S, *(found[1:] if hit else ("", "")))
        price = self.idle_price(now)
        await self._report("stil", price is not None, now, IDLE_S, "De batterij levert niet",
                           f"Stroom kost nu {(price or 0) * 100:.0f} cent en de batterij is "
                           f"{state.battery.get('soc', now) or 0:.0f}% vol, maar hij levert niet aan het huis. "
                           "Kijk in de app van de batterij of de juiste stand aan staat.")

    # ---- voor de app ----

    def _money(self, now: float) -> dict[str, Any]:
        if self.money and now - self.money[0] < MONEY_CACHE_S:
            return self.money[1]
        today = datetime.fromtimestamp(now, config.tz).date()
        d = get_db().battery_day(today.isoformat())
        out: dict[str, Any] = {k: round(d[k] or 0.0) for k in ("grid_wh", "sun_wh", "out_wh")}
        out.update(grid_price=None, out_price=None, month=None)
        if contract_active(today):
            first = max(today.replace(day=1).isoformat(), config.contract_start or "")
            out.update(grid_price=d["grid_price"], out_price=d["out_price"],
                       month=get_db().battery_value(first, today.isoformat()))
        self.money = (now, out)
        return out

    def view(self, now: float | None = None) -> dict[str, Any]:
        now = now or time.time()
        steering = state.battery.get("steering", now)
        who = "app" if self.controlling() else steering if steering in TEXTS else None
        c = batterycontrol.controller
        hit = problem(steering, self.controlling(), c.sent) if now - c.sent_at > CONFIRM_S else None
        return {
            "online": state.battery.fresh(now),
            "who": who,
            "text": TEXTS[who].format(app=config.app_name) if who else None,
            "warning": hit[2] if hit else None,
            "today": self._money(now),
        }


watch = Watch()


async def run() -> None:
    while True:
        try:
            await watch.tick()
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001
            log.exception("Batterijwacht")
        await asyncio.sleep(EVERY_S)
