"""Had Feithpaleis de batterij beter gestuurd dan de regeling die nu echt aan staat? Leest alleen de database.

docker compose exec wattwijs python -m app.comparebattery 2027-01-01 2027-01-13

Zeven manieren om dezelfde dagen door te komen, met hetzelfde verbruik, dezelfde zon en dezelfde prijzen:

    werkelijk        wat de slimme meter mat, met de batterij zoals die echt werd gestuurd (nu: de AI-stand)
    nagespeeld       dezelfde opdrachten in ons rekenmodel; dit hoort bijna gelijk te zijn aan "werkelijk"
    zonder batterij  het huis alleen
    zelfregelend     alleen zonoverschot bewaren en het huis voeden
    feithpaleis      ons eigen plan, met alleen wat de app op dat moment kon weten
    foute laadstand  ons plan, als het laadpercentage dat het krijgt er zo ver naast zit als bij de echte batterij
    achteraf ideaal  hetzelfde plan met kennis vooraf

De nagebootste batterij krijgt de eigenschappen die in deze periode echt zijn gemeten: het verlies bij laden en
leveren, en de stroom die bij het volgen van het verbruik toch even van of naar het net lekt. Zo wint ons plan
niet doordat het met een mooiere batterij rekent dan er hangt. We rekenen per minuut, omdat afname en
teruglevering binnen een kwartier niet tegen elkaar wegvallen.
"""

from __future__ import annotations

import sys
from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta
from typing import Any, Callable

from . import batterycontrol, batteryplan, comparelog
from .batteryplan import Battery
from .config import config
from .db import get_db

QUARTER = batteryplan.QUARTER
HOUR = 3600
DAY = 86400
MEASURE_DAYS = 7
MIN_CYCLE_WH = 500  # zoveel moet er geladen zijn voor een nieuwe ronde van leeg tot leeg
MIN_COVER = 0.95  # een dag telt mee als zoveel van de minuten compleet is
PRICES_KNOWN = 13 * HOUR + 1800  # de prijzen van morgen zijn er rond 13:00; reken veilig met 13:30


@dataclass(frozen=True)
class Real:
    """De batterij zoals gemeten."""

    battery: Battery
    idle: float  # Wh per minuut die de batterij zelf gebruikt
    leak_in: float  # Wh per minuut die van het net komt terwijl de batterij het verbruik volgt
    leak_out: float
    measured: bool  # False = te weinig geladen om te meten, dan geldt de instelling


def local(ts: float) -> datetime:
    return datetime.fromtimestamp(ts, config.tz)


def midnight(d: date) -> int:
    return int(datetime(d.year, d.month, d.day, tzinfo=config.tz).timestamp())


# ---------------- gegevens ----------------


def minutes(start: int, end: int) -> list[dict[str, Any]]:
    """Alleen minuten waarin meter én batterij zijn gemeten, met de prijs erbij."""
    rows = get_db().q(
        "SELECT m.ts, m.day, m.import_wh, m.export_wh, m.charge_wh, m.discharge_wh, m.solar_wh, m.soc, p.all_in,"
        " p.market * ? + ? AS export FROM minute m JOIN price p ON p.ts = m.ts - m.ts % 900"
        " WHERE m.ts >= ? AND m.ts < ? AND m.grid_w IS NOT NULL AND m.battery_w IS NOT NULL AND m.soc IS NOT NULL"
        " AND p.all_in IS NOT NULL ORDER BY m.ts",
        (config.export_multiplier, config.export_fee_eur, start, end))
    for r in rows:
        r["net_wh"] = r["import_wh"] - r["export_wh"] + r["discharge_wh"] - r["charge_wh"]
    return rows


def split_days(rows: list[dict[str, Any]], first: date, last: date) -> tuple[list[str], list[str]]:
    """(dagen die meetellen, dagen met te veel gaten)"""
    count: dict[str, int] = {}
    for r in rows:
        count[r["day"]] = count.get(r["day"], 0) + 1
    good, bad, d = [], [], first
    while d <= last:
        length = (midnight(d + timedelta(days=1)) - midnight(d)) / 60
        (good if count.get(d.isoformat(), 0) >= MIN_COVER * length else bad).append(d.isoformat())
        d += timedelta(days=1)
    return good, bad


# ---------------- de batterij meten ----------------


def empties(rows: list[dict[str, Any]], b: Battery) -> list[int]:
    """Momenten waarop de batterij echt leeg was: het huis vraagt stroom en hij levert niets meer.

    Het laadpercentage zelf is niet te vertrouwen: het blijft tijdens laden soms uren staan en springt daarna.
    Onderaan klopt het weer, want daar stopt de batterij op spanning. Van leeg tot leeg is dus wel te rekenen."""
    out: list[int] = []
    charged = float("inf")
    for i, r in enumerate(rows):
        charged += r["charge_wh"]
        if charged > MIN_CYCLE_WH and r["soc"] <= b.min_soc + 1 and r["discharge_wh"] < 0.5 and r["net_wh"] > 1:
            out.append(i)
            charged = 0.0
    return out


def cycles(rows: list[dict[str, Any]], at: list[int]) -> list[tuple[float, float, int]]:
    """(Wh geladen, Wh geleverd, minuten) tussen twee momenten waarop hij leeg was."""
    return [(sum(r["charge_wh"] for r in rows[i + 1:j + 1]), sum(r["discharge_wh"] for r in rows[i + 1:j + 1]),
             (rows[j]["ts"] - rows[i]["ts"]) // 60) for i, j in zip(at, at[1:])]


def fit(parts: list[tuple[float, float, int]], b: Battery) -> tuple[Battery, float] | None:
    """Rendement en eigen verbruik (Wh per minuut) waarmee elke ronde van leeg tot leeg het beste uitkomt."""
    c, d = sum(p[0] for p in parts), sum(p[1] for p in parts)
    if d < b.capacity_wh or not 0.4 <= d / c <= 1.0:
        return None
    if len(parts) < 3:  # te weinig om het eigen verbruik apart te zien: dat zit dan in het rendement
        return replace(b, efficiency=d / c), 0.0
    best = None
    for pct in range(60, 100):
        e = (pct / 100) ** 0.5
        left = [(x * e - y / e, t) for x, y, t in parts]
        idle = min(max(sum(w * t for w, t in left) / sum(t * t for _, t in left), 0.0), 1.0)  # hooguit 60 W
        err = sum((w - idle * t) ** 2 for w, t in left)
        if best is None or err < best[0]:
            best = err, replace(b, efficiency=pct / 100), idle
    return best[1], best[2]


def measure(rows: list[dict[str, Any]], b: Battery) -> Real:
    """Rendement, eigen verbruik en lek uit de metingen zelf."""
    found = fit(cycles(rows, empties(rows, b)), b)
    b, idle = found or (b, 0.0)
    follow = [r for r in rows if 0 < r["discharge_wh"] < 0.9 * b.discharge_w / 60 and r["soc"] > b.min_soc + 3
              and r["net_wh"] > 0]
    n = len(follow)
    # Alleen wat heen en weer gaat is lek; staat de batterij bewust lager, dan is er alleen afname.
    leak = [min(r["import_wh"], 3.0) for r in follow], [min(r["export_wh"], 3.0) for r in follow]
    return Real(b, idle, sorted(leak[0])[n // 2] if n > 60 else 0.0,
                sorted(leak[1])[n // 2] if n > 60 else 0.0, found is not None)


def levels(rows: list[dict[str, Any]], real: Real) -> tuple[list[float], float]:
    """Hoeveel er echt in de batterij zat (Wh) na elke minuut, en de grootste fout (%) bij een volgend leeg moment."""
    b = real.battery
    step = [r["charge_wh"] * b.one_way - r["discharge_wh"] / b.one_way - real.idle for r in rows]
    at = empties(rows, b)
    if at:
        wh = b.lo - sum(step[:at[0] + 1])  # terugrekenen vanaf het eerste moment dat hij leeg was
    else:
        wh = rows[0]["soc"] / 100 * b.capacity_wh - step[0]
    wh, worst, out, empty = min(max(wh, 0.0), b.capacity_wh), 0.0, [], set(at)
    for i, x in enumerate(step):
        wh += x
        if i in empty:
            worst = max(worst, abs(wh - b.lo) / b.capacity_wh * 100)
            wh = b.lo
        out.append(wh)
    return out, worst


# ---------------- rekenen ----------------


def cost(r: dict[str, Any], imp: float, exp: float) -> float:
    return (imp * r["all_in"] - exp * r["export"]) / 1000


class Sim:
    """Een nagebootste batterij die per minuut meeloopt."""

    def __init__(self, real: Real, wh: float) -> None:
        b = real.battery
        self.real, self.wh = real, wh
        self.b = replace(b, charge_w=b.charge_w * 60 / QUARTER, discharge_w=b.discharge_w * 60 / QUARTER)
        self.days: dict[str, float] = {}
        self.level: dict[str, float] = {}  # lading (Wh) aan het eind van de dag

    def minute(self, r: dict[str, Any], action: str) -> None:
        before = self.wh
        self.wh, grid = batteryplan.step(action, self.wh, r["net_wh"], self.b)
        imp, exp = max(grid, 0.0), max(-grid, 0.0)
        if action == "auto" and self.wh != before:
            imp, exp = imp + self.real.leak_in, exp + self.real.leak_out
        self.wh = max(self.wh - self.real.idle, 0.0)
        self.days[r["day"]] = self.days.get(r["day"], 0.0) + cost(r, imp, exp)
        self.level[r["day"]] = self.wh


def replay_actual(rows: list[dict[str, Any]], real: Real) -> dict[str, float]:
    """De echte opdrachten in ons model: kosten per dag."""
    b, days = real.battery, {}
    for r in rows:
        g = r["net_wh"] + r["charge_wh"] - r["discharge_wh"]
        follows = 0 < r["discharge_wh"] < 0.9 * b.discharge_w / 60
        imp, exp = max(g, 0.0) + real.leak_in * follows, max(-g, 0.0) + real.leak_out * follows
        days[r["day"]] = days.get(r["day"], 0.0) + cost(r, imp, exp)
    return days


def known_until(now: int) -> int:
    d = local(now)
    seconds = d.hour * HOUR + d.minute * 60
    return midnight(d.date() + timedelta(days=2 if seconds >= PRICES_KNOWN else 1))


def our_forecast(rads: dict[int, dict[int, float]]) -> Callable[[int, int], dict[int, float]]:
    """{uur: W} met de code van de app zelf en de zonverwachting die toen bekend was."""
    cache: dict[tuple[int, int], dict[int, float]] = {}

    def forecast(now: int, end: int) -> dict[int, float]:
        hour = now - now % HOUR
        if (hour, end) not in cache:
            cache.clear()
            cache[hour, end] = batterycontrol.expected_net(now, end, rads.get(hour) or rads.get(hour - HOUR) or {})
        return cache[hour, end]

    return forecast


def run_plan(rows: list[dict[str, Any]], prices: list[dict[str, Any]], real: Real,
             forecast: Callable[[int, int], dict[int, float]], begin: float, off: float = 0.0) -> Sim:
    """Elk kwartier een nieuw plan, net als de app, voor een eigen nagebootste batterij.

    `off`: zoveel procentpunt zit het laadpercentage ernaast dat het plan te zien krijgt, behalve als hij leeg is."""
    sim = Sim(real, begin)
    by_quarter: dict[int, list[dict[str, Any]]] = {}
    for r in rows:
        by_quarter.setdefault(r["ts"] - r["ts"] % QUARTER, []).append(r)
    at = {p["ts"]: i for i, p in enumerate(prices)}
    for q, mins in by_quarter.items():
        end = known_until(q)
        net = forecast(q, end)
        slots = []
        for p in prices[at[q]:]:
            if p["ts"] >= end or p["ts"] - p["ts"] % HOUR not in net:
                break
            slots.append({**p, "net_wh": net[p["ts"] - p["ts"] % HOUR] / 4})
        soc = sim.wh / real.battery.capacity_wh * 100
        if soc > real.battery.min_soc + 2:
            soc = min(max(soc + off, real.battery.min_soc), 100.0)
        plan = batteryplan.plan(slots, soc, real.battery)["slots"]
        action = plan[0]["action"] if plan else "auto"
        used = 0.0
        for r in mins:
            # Zon over gaat altijd eerst de batterij in: de app laat hem dan zelf regelen.
            if used < -40 and action in ("charge", "hold"):
                action = "auto"
            used += r["net_wh"]
            sim.minute(r, action)
    return sim


def run_auto(rows: list[dict[str, Any]], real: Real, begin: float) -> Sim:
    sim = Sim(real, begin)
    for r in rows:
        sim.minute(r, "auto")
    return sim


def run_ideal(rows: list[dict[str, Any]], prices: list[dict[str, Any]], real: Real, begin: float) -> Sim:
    net: dict[int, float] = {}
    for r in rows:
        q = r["ts"] - r["ts"] % QUARTER
        net[q] = net.get(q, 0.0) + r["net_wh"]
    slots = [{**p, "net_wh": net[p["ts"]]} for p in prices if p["ts"] in net]
    plan = batteryplan.plan(slots, begin / real.battery.capacity_wh * 100, replace(real.battery, margin_eur=0.0))["slots"]
    action = {s["ts"]: s["action"] for s in plan}
    sim = Sim(real, begin)
    for r in rows:
        sim.minute(r, action.get(r["ts"] - r["ts"] % QUARTER, "auto"))
    return sim


def rest_values(prices: list[dict[str, Any]], b: Battery) -> dict[str, float]:
    """Wat 1 kWh in de batterij waard is (EUR). Dat hangt af van wat ermee gebeurt na de laatste dag.

    laag    het huis gebruikt hem op goedkope uren
    midden  hij bespaart bijladen op goedkope uren; hiermee rekenen we
    hoog    het huis gebruikt hem op de duurste uren"""
    days: dict[str, list[float]] = {}
    for p in prices:
        days.setdefault(p["day"], []).append(p["all_in"])
    full = [sorted(v) for v in days.values() if len(v) >= 16]
    if not full:
        return {"laag": 0.0, "midden": 0.0, "hoog": 0.0}
    cheap = sum(sum(v[:8]) / 8 for v in full) / len(full)
    dear = sum(sum(v[-8:]) / 8 for v in full) / len(full)
    return {"laag": cheap * b.one_way, "midden": cheap / b.one_way, "hoog": dear * b.one_way}


def settle(days: dict[str, float], level: dict[str, float], begin: float, worth: float) -> dict[str, float]:
    """Kosten per dag, met wat er die dag in de batterij bij kwam (of uit ging) verrekend."""
    out = {}
    for d in sorted(days):
        out[d] = days[d] - (level[d] - begin) / 1000 * worth
        begin = level[d]
    return out


# ---------------- samen ----------------


def compare(first: date, last: date, b: Battery) -> dict[str, Any]:
    start, end = midnight(first), midnight(last + timedelta(days=1))
    rows = minutes(start, end)
    good, bad = split_days(rows, first, last)
    if not good:
        return {"good": good, "bad": bad}
    prices = [p for p in get_db().prices_between(start, end + DAY) if p["all_in"] is not None]
    wide = minutes(start - MEASURE_DAYS * DAY, end)  # meer dagen geeft een betere meting van de batterij zelf
    real = measure(wide, b)
    b = real.battery
    inside, drift = levels(wide, real)
    n = len(wide) - len(rows)
    begin = inside[n - 1] if n else inside[0]
    err = [r["soc"] - x / b.capacity_wh * 100 for r, x in zip(wide, inside) if x > b.lo + 0.1 * b.capacity_wh]
    off = sum(err) / len(err) if err else 0.0
    rads = comparelog.saved_rad(start - HOUR, end)
    forecast = our_forecast(rads)
    ours, auto, ideal = run_plan(rows, prices, real, forecast, begin), run_auto(rows, real, begin), run_ideal(rows, prices, real, begin)
    size = sum(abs(x) for x in err) / len(err) if err else 0.0
    misled = run_plan(rows, prices, real, forecast, begin, size if off >= 0 else -size)
    model = replay_actual(rows, real)
    actual: dict[str, float] = {}
    none: dict[str, float] = {}
    for r in rows:
        d = r["day"]
        actual[d] = actual.get(d, 0.0) + cost(r, r["import_wh"], r["export_wh"])
        none[d] = none.get(d, 0.0) + cost(r, max(r["net_wh"], 0.0), max(-r["net_wh"], 0.0))
    real_level = {r["day"]: x for r, x in zip(wide, inside) if r["ts"] >= start}
    flat = dict.fromkeys(none, begin)
    ways = {"werkelijk": (actual, real_level), "nagespeeld": (model, real_level), "zonder batterij": (none, flat),
            "zelfregelend": (auto.days, auto.level), "feithpaleis": (ours.days, ours.level),
            "foute laadstand": (misled.days, misled.level), "achteraf ideaal": (ideal.days, ideal.level)}
    values = rest_values([p for p in prices if p["ts"] < end], b)
    by_value = {name: {k: settle(c, lv, begin, w) for k, (c, lv) in ways.items()} for name, w in values.items()}
    days = by_value["midden"]
    total = {k: sum(v[d] for d in good) for k, v in days.items()}
    left = {k: lv[max(lv)] for k, (_, lv) in ways.items()}
    gap = {name: sum(v["werkelijk"][d] - v["feithpaleis"][d] for d in good) for name, v in by_value.items()}
    return {"good": good, "bad": bad, "real": real, "days": days, "total": total, "drift": drift,
            "cycles": [(wide[i]["ts"], *p) for i, p in zip(empties(wide, b), cycles(wide, empties(wide, b)))],
            "size": size, "rest": values, "gap": gap,
            "left": {k: v / b.capacity_wh * 100 for k, v in left.items()}, "forecasts": len(rads),
            "hours": (end - start) // HOUR, "max_charge_w": max(r["charge_wh"] for r in rows) * 60,
            "max_discharge_w": max(r["discharge_wh"] for r in rows) * 60, "meter": meter_check(start, end)}


def meter_check(start: int, end: int) -> dict[str, float] | None:
    """Onze opgetelde metingen naast de meterstanden van de slimme meter (kWh)."""
    r = get_db().q("SELECT made, import_kwh AS i, export_kwh AS e FROM compare_log WHERE ts >= ? AND ts <= ?"
                   " AND import_kwh IS NOT NULL AND export_kwh IS NOT NULL ORDER BY ts", (start, end))
    if len(r) < 2:
        return None
    own = get_db().q("SELECT SUM(import_wh) AS i, SUM(export_wh) AS e FROM minute WHERE ts >= ? AND ts < ?",
                     (r[0]["made"], r[-1]["made"]))[0]
    return {"import": (own["i"] or 0) / 1000, "export": (own["e"] or 0) / 1000,
            "meter_import": r[-1]["i"] - r[0]["i"], "meter_export": r[-1]["e"] - r[0]["e"]}


def report(res: dict[str, Any]) -> str:
    if not res["good"]:
        return "Geen dagen met genoeg metingen van meter én batterij in deze periode."
    out, t, n, b = [], res["total"], len(res["good"]), res["real"].battery
    out.append(f"{n} dagen tellen mee" + (f", overgeslagen: {', '.join(res['bad'])}" if res["bad"] else ""))
    out.append(f"batterij {b.capacity_wh / 1000:.1f} kWh, rendement {b.efficiency:.0%} "
               + ("(gemeten)" if res["real"].measured else "(ingesteld; te weinig geladen om te meten)")
               + f", eigen verbruik {res['real'].idle * 60:.0f} W, laadde hooguit {res['max_charge_w']:.0f} W, leverde hooguit {res['max_discharge_w']:.0f} W")
    out.append(f"ons plan houdt minstens {b.min_soc:.0f}% in de batterij en laadt van het net tot "
               f"{getattr(b, 'grid_soc', b.max_soc):.0f}%")
    if res["max_charge_w"] > 1.1 * b.charge_w or res["max_discharge_w"] > 1.1 * b.discharge_w:
        out.append("LET OP: de batterij deed meer dan BATTERY_CHARGE_W / BATTERY_DISCHARGE_W. Pas die eerst aan.")
    if res["forecasts"] < 0.9 * res["hours"]:
        out.append(f"LET OP: van {res['forecasts']} van de {res['hours']} uur is de zonverwachting bewaard.")
    out.append("\nControle")
    out.append(f"  op momenten dat de batterij leeg was, zat het model er hooguit {res['drift']:.0f} procentpunt naast")
    out.append(f"  het laadpercentage van de batterij zelf zit er gemiddeld {res['size']:.0f} procentpunt naast")
    for ts, c, d, m in res["cycles"]:
        out.append(f"    leeg op {local(ts):%d-%m %H:%M}, daarna {c / 1000:5.2f} kWh geladen, {d / 1000:5.2f} geleverd "
                   f"({d / c if c else 0:.0%}) in {m / 60:.1f} uur")
    out.append(f"  werkelijk € {t['werkelijk']:.2f}, dezelfde opdrachten in het model € {t['nagespeeld']:.2f}")
    if res["meter"]:
        m = res["meter"]
        out.append(f"  afname {m['import']:.1f} kWh (meterstand {m['meter_import']:.1f}), "
                   f"teruglevering {m['export']:.1f} kWh (meterstand {m['meter_export']:.1f})")
    out.append(f"\n{'':18}{'kosten':>10}{'bespaard':>10}{'lading eind':>13}")
    for k in ("zonder batterij", "zelfregelend", "werkelijk", "feithpaleis", "foute laadstand", "achteraf ideaal"):
        out.append(f"{k:18}{t[k]:>10.2f}{t['zonder batterij'] - t[k]:>10.2f}{res['left'][k]:>12.0f}%")
    v, g = res["rest"], res["gap"]
    out.append(f"(wat er in de batterij bij kwam of uit ging is verrekend tegen {v['midden'] * 100:.0f} cent per kWh)")
    d = g["midden"]
    out.append(f"\nFeithpaleis was € {abs(d):.2f} {'goedkoper' if d >= 0 else 'duurder'} dan de echte regeling, "
               f"dat is € {abs(d) / n * 30:.2f} per 30 dagen.")
    out.append(f"Met {v['laag'] * 100:.0f} cent per kWh voor de lading is het verschil € {g['laag']:.2f}, "
               f"met {v['hoog'] * 100:.0f} cent € {g['hoog']:.2f} (+ = Feithpaleis goedkoper).")
    if min(g.values()) < 0 < max(g.values()):
        out.append("LET OP: wie er wint hangt af van de waarde van de lading. Dit is dus gelijkspel.")
    out.append(f"\nPer dag, met de lading verrekend\n{'dag':12}{'werkelijk':>10}{'feithpaleis':>13}{'verschil':>10}")
    for day in res["good"]:
        a, f = res["days"]["werkelijk"][day], res["days"]["feithpaleis"][day]
        out.append(f"{day:12}{a:>10.2f}{f:>13.2f}{a - f:>10.2f}")
    return "\n".join(out)


def main(args: list[str]) -> None:
    if len(args) != 2:
        print(__doc__)
        return
    print(report(compare(date.fromisoformat(args[0]), date.fromisoformat(args[1]), batterycontrol.battery())))


if __name__ == "__main__":
    main(sys.argv[1:])
