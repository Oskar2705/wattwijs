"""Slim laadplan voor de thuisbatterij bij kwartierprijzen. Alleen rekenen, geen apparaten.

Per kwartier zijn er drie standen:

    auto    de batterij regelt zichzelf: laden van zonoverschot, leveren wat het huis vraagt
    charge  laden van het net, omdat stroom nu goedkoop is
    hold    niets doen: de lading is straks meer waard

Zonnestroom gaat voor de prijs: is er zon over, dan is `hold` geen keuze en gaat het overschot de batterij
in zolang die niet vol is, ook als stroom op dat moment duur is.

Terugleveren vanuit de batterij zit er bewust niet bij. Over stroom van het net is energiebelasting
betaald, en die krijg je bij verkoop niet terug.

`plan` zoekt de goedkoopste reeks standen met dynamisch programmeren: van achter naar voren, voor een
raster van laadniveaus. Wat aan het eind nog in de batterij zit, telt mee tegen de laagste prijs.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable

QUARTER = 900
LEVELS = 41
# Zo weinig verschil per kwartier is het omschakelen niet waard.
HOLD_COST = 0.0005
# Minder voordeel dan dit over het hele plan: laat de batterij met rust.
MIN_GAIN_EUR = 0.03
# Een uitstapje van hooguit een uur vervalt als het minder dan dit oplevert: rustiger voor de batterij.
SHORT_RUN = 4
SMOOTH_EUR = 0.005


@dataclass(frozen=True)
class Battery:
    capacity_wh: float = 5120.0
    min_soc: float = 10.0  # %
    max_soc: float = 100.0
    charge_w: float = 800.0  # aan de kant van het huis (AC)
    discharge_w: float = 800.0
    efficiency: float = 0.80  # heen en terug
    grid_soc: float = 100.0  # tot hier laden van het net; zonnestroom mag tot max_soc
    margin_eur: float = 0.02  # slijtage en onzekerheid, per kWh van het net geladen

    @property
    def lo(self) -> float:
        return self.capacity_wh * self.min_soc / 100

    @property
    def hi(self) -> float:
        return self.capacity_wh * self.max_soc / 100

    @property
    def grid_hi(self) -> float:
        return min(self.hi, self.capacity_wh * self.grid_soc / 100)

    @property
    def one_way(self) -> float:
        return self.efficiency ** 0.5


def step(action: str, wh: float, net_wh: float, b: Battery) -> tuple[float, float]:
    """Eén kwartier. `net_wh` = verbruik min zon. Geeft (nieuwe inhoud, Wh van het net; - = terug)."""
    eff, h = b.one_way, QUARTER / 3600
    room = max(b.hi - wh, 0.0) / eff
    if action == "charge":
        ac = min(b.charge_w * h, max(b.grid_hi - wh, 0.0) / eff)
    elif action == "hold":
        ac = 0.0
    elif net_wh < 0:
        ac = min(-net_wh, b.charge_w * h, room)
    else:
        ac = -min(net_wh, b.discharge_w * h, max(wh - b.lo, 0.0) * eff)
    return wh + (ac * eff if ac > 0 else ac / eff), net_wh + ac


def cost(slot: dict[str, Any], grid_wh: float) -> float:
    return grid_wh / 1000 * (slot["all_in"] if grid_wh > 0 else slot["export"])


def _penalty(action: str, before: float, after: float, b: Battery) -> float:
    if action == "hold":
        return HOLD_COST
    if action == "charge":
        return HOLD_COST + (after - before) / 1000 * b.margin_eur
    return 0.0


def simulate(slots: list[dict[str, Any]], actions: list[str], wh: float, b: Battery) -> tuple[float, list[float]]:
    """Kosten (EUR) en inhoud na elk kwartier als `actions` wordt uitgevoerd."""
    total, levels = 0.0, []
    for s, a in zip(slots, actions):
        wh, grid = step(a, wh, s["net_wh"], b)
        total += cost(s, grid)
        levels.append(wh)
    return total, levels


def _smooth(actions: list[str], value: Callable[[list[str]], float], sunny: list[bool]) -> list[str]:
    """Haalt korte uitstapjes weg die (bijna) niets opleveren. `value` = kosten van een reeks standen.
    `sunny`: kwartieren met zon over; daar mag geen `hold` komen."""
    now = value(actions)
    i = 0
    while i < len(actions):
        j = i
        while j < len(actions) and actions[j] == actions[i]:
            j += 1
        if j - i <= SHORT_RUN and len(actions) > j - i:
            near = {actions[k] for k in (i - 1, j) if 0 <= k < len(actions)}
            if any(sunny[i:j]):
                near.discard("hold")
            tries = [(value(t), t) for t in (actions[:i] + [a] * (j - i) + actions[j:] for a in sorted(near))]
            c, t = min(tries, default=(float("inf"), actions))
            if c <= now + SMOOTH_EUR:
                actions, now = t, c
                while i > 0 and actions[i - 1] == actions[i]:
                    i -= 1  # het blok is nu langer: bekijk het opnieuw vanaf het begin
                continue
        i = j
    return actions


def plan(slots: list[dict[str, Any]], soc: float, b: Battery) -> dict[str, Any]:
    """`slots`: per kwartier ts, all_in, export (EUR/kWh) en net_wh. `soc` in %.

    Geeft per kwartier de stand en het verwachte laadniveau, en het voordeel tegenover alleen 'auto'."""
    if not slots:
        return {"slots": [], "gain": 0.0}
    span = (b.hi - b.lo) / (LEVELS - 1)
    left = max(min(s["all_in"] for s in slots), 0.0) / 1000 * b.one_way  # EUR per Wh die overblijft
    grid_levels = [b.lo + i * span for i in range(LEVELS)]
    start = min(max(soc / 100 * b.capacity_wh, 0.0), b.capacity_wh)

    def future(v: list[float], wh: float) -> float:
        x = min(max((wh - b.lo) / span, 0.0), LEVELS - 1)
        i = min(int(x), LEVELS - 2)
        return v[i] + (x - i) * (v[i + 1] - v[i])

    def best(s: dict[str, Any], wh: float, v: list[float]) -> tuple[float, str]:
        out = None
        for a in ("auto", "charge") if s["net_wh"] < 0 else ("auto", "hold", "charge"):
            nxt, g = step(a, wh, s["net_wh"], b)
            c = cost(s, g) + _penalty(a, wh, nxt, b) + future(v, nxt)
            if out is None or c < out[0] - 1e-9:
                out = (c, a)
        return out

    values = [[-w * left for w in grid_levels]]
    for s in reversed(slots):
        values.append([best(s, wh, values[-1])[0] for wh in grid_levels])
    values.reverse()

    wh, actions = start, []
    for i, s in enumerate(slots):
        a = best(s, wh, values[i + 1])[1]
        actions.append(a)
        wh = step(a, wh, s["net_wh"], b)[0]

    def value(todo: list[str]) -> float:
        c, lv = simulate(slots, todo, start, b)
        return c - lv[-1] * left

    actions = _smooth(actions, value, [s["net_wh"] < 0 for s in slots])
    auto = ["auto"] * len(slots)
    c_auto, l_auto = simulate(slots, auto, start, b)
    c_plan, levels = simulate(slots, actions, start, b)
    gain = (c_auto - l_auto[-1] * left) - (c_plan - levels[-1] * left)
    if gain < MIN_GAIN_EUR:
        actions, levels, gain = auto, l_auto, 0.0
    return {"gain": round(gain, 3),
            "slots": [{**s, "action": a, "soc": round(w / b.capacity_wh * 100, 1)}
                      for s, a, w in zip(slots, actions, levels)]}


def charged_wh(slots: list[dict[str, Any]], soc: float, b: Battery) -> float:
    """Hoeveel (Wh, in de batterij) het plan van het net laadt."""
    total = 0.0
    for s in slots:
        if s["action"] == "charge":
            total += max(s["soc"] - soc, 0.0)
        soc = s["soc"]
    return total / 100 * b.capacity_wh


def blocks(slots: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Kwartieren met dezelfde stand samengevoegd, voor de app."""
    out: list[dict[str, Any]] = []
    for s in slots:
        last = out[-1] if out else None
        if last and last["action"] == s["action"] and last["end"] == s["ts"]:
            last.update(end=s["ts"] + QUARTER, soc=s["soc"],
                        low=min(last["low"], s["all_in"]), high=max(last["high"], s["all_in"]))
        else:
            out.append({"action": s["action"], "start": s["ts"], "end": s["ts"] + QUARTER, "soc": s["soc"],
                        "low": s["all_in"], "high": s["all_in"]})
    return out


def replay(slots: list[dict[str, Any]], forecast: Callable[[int, int], list[dict[str, Any]]], b: Battery,
           every: int = 4) -> dict[str, float]:
    """Speelt een afgelopen periode na: kosten zonder batterij, met alleen 'auto' en met het slimme plan.

    `slots` bevat wat er echt gebeurde. `forecast(i, n)` geeft wat de app op kwartier i had kunnen weten
    voor de n kwartieren erna, zodat het plan niet met kennis achteraf wordt gemaakt."""
    wh = wh_auto = b.lo
    none = auto = smart = from_grid = 0.0
    todo: list[str] = []
    for i, s in enumerate(slots):
        if i % every == 0 or not todo:
            todo = [x["action"] for x in plan(forecast(i, every), wh / b.capacity_wh * 100, b)["slots"][:every]]
        a = todo.pop(0) if todo else "auto"
        none += cost(s, s["net_wh"])
        wh_auto, g = step("auto", wh_auto, s["net_wh"], b)
        auto += cost(s, g)
        before = wh
        wh, g = step(a, wh, s["net_wh"], b)
        smart += cost(s, g)
        if a == "charge":
            from_grid += (wh - before) / b.one_way
    return {"none": none, "auto": auto, "smart": smart, "grid_charge_kwh": from_grid / 1000}
