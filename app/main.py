"""Webserver en achtergrondtaken van de app."""

from __future__ import annotations

import asyncio
import base64
import csv
import io
import json
import logging
import secrets
import time
from contextlib import asynccontextmanager
from datetime import date, datetime, timedelta
from functools import partial
from html import escape as html_escape
from pathlib import Path
from typing import Any, Awaitable, Callable

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles

from . import aircontimer, backup, batterycontrol, batteryview, batterywatch, daylight, heating_stats, integrations, mailer, notifier, panels, prices, push, recorder, weather
from .config import config
from .db import ENERGY_COLS, consumption_wh, get_db, month_days, self_sufficiency
from .state import state
from . import comparelog

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("wattwijs")
logging.getLogger("solaredge_web").setLevel(logging.CRITICAL)  # fouten loggen we zelf, zonder lange traceback
STATIC = Path(__file__).parent / "static"


# ---------------- achtergrond ----------------


async def watch_sources(now: float, offline_since: dict[str, float], notified: set[str]) -> None:
    """Eén ronde van de bewaking: meldt een bron die lang niets geeft, en als hij weer terug is."""
    names = ROLE_NAMES
    for key, src in state.sources().items():
        if not src.configured:
            continue
        if key == "heating" and not (src.values.get("tado") or {}).get("linked"):
            continue  # nog niet gekoppeld: dat is geen storing
        if src.fresh(now):
            offline_since.pop(key, None)
            if key in notified:
                notified.discard(key)
                await push.broadcast("tech", f"{names[key]} is weer bereikbaar", "Er komen weer gegevens binnen.")
                await mailer.send(config.split(config.admin_to), f"{config.app_name}: {names[key]} is weer bereikbaar",
                                  f"{names[key]} levert weer gegevens." + mailer.footer())
            continue
        if key == "solar" and daylight.is_dark(now):
            offline_since.pop(key, None)  # de omvormer slaapt; tel pas vanaf het licht wordt
            continue
        offline_since.setdefault(key, now)
        if key not in notified and now - offline_since[key] > config.offline_alert_minutes * 60:
            notified.add(key)
            await push.broadcast("tech", f"{names[key]} geeft geen gegevens",
                                 f"Al {config.offline_alert_minutes} minuten niets ontvangen. {src.last_error or ''}".strip())
            await mailer.send(
                config.split(config.admin_to),
                f"{config.app_name}: {names[key]} geeft geen gegevens",
                f"Al {config.offline_alert_minutes} minuten geen gegevens van {names[key]}.\n"
                f"Laatste foutmelding: {src.last_error or 'onbekend'}" + mailer.footer(),
            )


async def watchdog() -> None:
    """Waarschuwt de beheerder als een bron lang onbereikbaar is (en weer terug is)."""
    offline_since: dict[str, float] = {}
    notified: set[str] = set()
    await asyncio.sleep(120)
    while True:
        try:
            await watch_sources(time.time(), offline_since, notified)
            await watch_panels(time.time(), notified)
        except Exception:  # noqa: BLE001
            log.exception("Bewaking van de apparaten")
        await asyncio.sleep(60)


PANELS_STALE_S = 26 * 3600  # 's nachts wordt er niets opgehaald, dus pas na ruim een dag


def panels_stale_since(now: float) -> str | None:
    """Moment van de laatste paneelgegevens als die te oud zijn voor de controle, anders None."""
    at = get_db().get_kv("panel_fetched_at") if SELECTED.get("panels") else None
    return at if at and now - datetime.fromisoformat(at).timestamp() > PANELS_STALE_S else None


async def watch_panels(now: float, notified: set[str]) -> None:
    """Zonder nieuwe paneelgegevens kan de avondcontrole niets vinden. Dat moet de beheerder weten."""
    since = panels_stale_since(now)
    if since is None:
        notified.discard("panels")
    elif "panels" not in notified:
        notified.add("panels")
        await push.broadcast("tech", "Geen nieuwe paneelgegevens",
                             "De controle per zonnepaneel ligt al ruim een dag stil. " + (get_db().get_kv("panel_error") or ""))


RESTART_AFTER_S = 60


async def keep_running(name: str, start: Callable[[], Awaitable[None]]) -> None:
    """Een taak die onverwacht stopt met een fout begint na een minuut opnieuw, zodat één fout
    niet ongemerkt een onderdeel stillegt tot iemand de app herstart."""
    while True:
        try:
            await start()
            return  # netjes klaar (bijvoorbeeld niets ingesteld)
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001
            log.exception("Taak %s gestopt door een fout, opnieuw over %d s", name, RESTART_AFTER_S)
        await asyncio.sleep(RESTART_AFTER_S)


ROLE_NAMES = {"grid": "slimme meter", "battery": "thuisbatterij", "solar": "zonnepanelen", "heatpump": "warmtepomp",
              "aircon": "airco's", "heating": "verwarming"}
SELECTED: dict[str, str | None] = {}


def start_tasks() -> list[asyncio.Task]:
    """Start per rol de gekozen integratie (zie app/integrations)."""
    tasks: list[tuple[str, Callable[[], Awaitable[None]]]] = [("opslag", recorder.run), ("bewaking", watchdog)]
    for role in integrations.ROLES:
        key = integrations.selected(role)
        SELECTED[role] = key
        if not key:
            continue
        integ = integrations.get(role, key)
        if role in integrations.LIVE_ROLES:
            src = state.sources()[role]
            src.configured = True
            src.mode = integ.title
            tasks.append((key, partial(integ.run, src)))
        elif role == "panels":
            tasks.append(("panelen", partial(panels.run, integ.factory())))
        elif role == "prices":
            tasks.append(("prijzen", partial(prices.run, integ.factory())))
    if SELECTED.get("aircon"):
        tasks.append(("airco-timers", aircontimer.run))
    if SELECTED.get("battery"):
        tasks.append(("slim laden", batterycontrol.run))
        tasks.append(("batterijwacht", batterywatch.run))
        tasks.append(("batterijplan bewaren", batteryview.run))
    if config.push_enabled:
        tasks.append(("meldingen", notifier.run))
    if weather.enabled() and not config.demo:
        tasks.append(("weer", weather.run))
    if SELECTED.get("battery") and not config.demo:
        tasks.append(("vergelijking", comparelog.run))
    if config.backup_keep_days > 0 and not config.demo:
        tasks.append(("back-up", backup.run))
    return [asyncio.create_task(keep_running(name, start)) for name, start in tasks]


@asynccontextmanager
async def lifespan(app: FastAPI):
    get_db()
    tasks = start_tasks()
    log.info(
        "Start: demo=%s %s mail=%s push=%s",
        config.demo, " ".join(f"{r}={k or '-'}" for r, k in SELECTED.items()), config.mail_enabled, config.push_enabled,
    )
    yield
    try:  # vóór het stoppen van de taken: de verbinding met de batterij is dan nog open
        await asyncio.wait_for(batterycontrol.controller.release(), timeout=6)
    except Exception:  # noqa: BLE001
        log.exception("Batterij terugzetten bij afsluiten")
    for t in tasks:
        t.cancel()
    recorder.recorder.flush()


app = FastAPI(title=config.app_name, lifespan=lifespan)


def _realm() -> str:
    """Naam voor het inlogvenster van de browser (alleen tekens die in een header mogen)."""
    name = config.app_name.replace('"', "").encode("latin-1", "ignore").decode("latin-1")
    return name or "Wattwijs"


@app.middleware("http")
async def basic_auth(request: Request, call_next):
    if config.basic_auth_user and request.url.path != "/healthz":
        header = request.headers.get("authorization", "")
        ok = False
        if header.startswith("Basic "):
            try:
                user, _, pw = base64.b64decode(header[6:]).decode().partition(":")
                ok = secrets.compare_digest(user, config.basic_auth_user) and secrets.compare_digest(
                    pw, config.basic_auth_pass
                )
            except Exception:  # noqa: BLE001
                ok = False
        if not ok:
            return Response(status_code=401, headers={"WWW-Authenticate": f'Basic realm="{_realm()}"'})
    return await call_next(request)


@app.middleware("http")
async def same_site_only(request: Request, call_next):
    """Een andere website mag de verwarming of airco niet bedienen via de browser van iemand die hier
    toegang heeft. Browsers sturen dit kenmerk zelf mee; de iOS-app en opdrachten sturen het niet."""
    if request.method not in ("GET", "HEAD", "OPTIONS") and request.headers.get("sec-fetch-site") == "cross-site":
        return JSONResponse({"detail": "Niet toegestaan vanaf een andere website."}, status_code=403)
    return await call_next(request)


# ---------------- API ----------------


def today() -> date:
    return datetime.now(config.tz).date()


def _parse_day(day: str | None) -> str:
    if not day:
        return today().isoformat()
    try:
        return date.fromisoformat(day).isoformat()
    except ValueError as exc:
        raise HTTPException(400, "ongeldige datum") from exc


COST_COLS = ["cost_import", "revenue_export", "battery_value"]


def _with_ratios(t: dict[str, float]) -> dict[str, Any]:
    out: dict[str, Any] = {c: round(t.get(c, 0.0) or 0.0, 1) for c in ENERGY_COLS}
    priced = t.get("priced_minutes") or 0
    if priced:
        for c in COST_COLS:
            out[c] = round(t.get(c) or 0.0, 4)
        out["net_cost"] = round(out["cost_import"] - out["revenue_export"], 4)
        out["price_coverage"] = round(priced / max(t.get("minutes") or 1, 1), 3)
    else:
        for c in [*COST_COLS, "net_cost", "price_coverage"]:
            out[c] = None
    out["house_wh"] = round(consumption_wh(out), 1)
    ss = self_sufficiency(out)
    out["self_sufficiency"] = None if ss is None else round(ss, 0)
    solar, exp = out["solar_wh"], out["export_wh"]
    out["self_consumption"] = round(max(0.0, 1 - exp / solar) * 100, 0) if solar > 50 else None
    return out


@app.get("/healthz")
def healthz() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/api/live")
def live() -> dict[str, Any]:
    db = get_db()
    snap = state.snapshot()
    t = db.totals_for_day(today().isoformat())
    for k, v in recorder.recorder.pending_energy().items():
        t[k] = (t.get(k) or 0.0) + v
    # Laden is geen verbruik, maar zit wel in de afname van het net: laat zien hoeveel.
    to_batt = db.solar_split(today().isoformat())["grid_to_batt_wh"] if t.get("charge_wh") else 0.0
    return {
        "now": snap,
        "price": prices.price_info() if SELECTED.get("prices") else None,
        "price_error": (db.get_kv("price_error") or None) if SELECTED.get("prices") else None,
        "contract_start": config.contract_start,
        "today": {**_with_ratios(t), "grid_to_batt_wh": round(to_batt, 1)},
        "sources": {k: s.status() for k, s in state.sources().items()},
        "solar_asleep": state.solar.configured and not state.solar.fresh() and daylight.is_dark(time.time()),
        "version": ASSET_VERSION,  # een open app herlaadt zichzelf als er een nieuwe versie draait
        "open_alerts": db.open_alerts(),
        "site_name": config.site_name,
        "demo": config.demo,
    }


# ---------------- airco's ----------------


@app.get("/api/report")
def day_report(day: str | None = None) -> dict[str, Any]:
    """Dagrapport: het verhaal van de dag, de cijfers, de verwachting van die ochtend en per uur
    de opwek tegenover de verwachting. Zonder `day`: vandaag (tot nu toe)."""
    from . import solarforecast

    d = today().isoformat() if not day else day
    try:
        dd = date.fromisoformat(d)
    except ValueError:
        raise HTTPException(400, "Ongeldige datum.") from None
    db = get_db()
    t = notifier._totals(d)
    has_data = (t.get("minutes") or 0) >= 60
    o = solarforecast.saved_outlook(d)
    fc = {datetime.fromtimestamp(h["start"], config.tz).hour: h["solar_w"] for h in (o or {}).get("hours") or []}
    hours = []
    for r in db.by_hour(d):
        hours.append({"hour": int(r["bucket"]), "solar_wh": round(r.get("solar_wh") or 0.0),
                      "house_wh": round(consumption_wh(r)), "forecast_wh": fc.get(int(r["bucket"]))})
    seen = {h["hour"] for h in hours}
    hours += [{"hour": h, "solar_wh": None, "house_wh": None, "forecast_wh": w} for h, w in fc.items() if h not in seen]
    hours.sort(key=lambda h: h["hour"])
    first = db.first_day()
    return {
        "day": d,
        "is_today": d == today().isoformat(),
        "first_day": first,
        "has_data": has_data,
        "title": notifier.evening_title(t) if has_data else "Nog geen gegevens",
        "story": notifier.story(dd) if has_data else [],
        "totals": _with_ratios(t) if has_data else None,
        "money": notifier.net_metering_over(dd),
        "forecast": None if not o else {k: o.get(k) for k in ("sun_hours", "sun_window", "solar_kwh", "block")},
        "hours": hours,
    }


@app.get("/api/aircon")
async def aircon_view() -> dict[str, Any]:
    src = state.aircon
    return {
        "configured": src.configured,
        "control": bool(config.airco_control and src.control),
        "units": aircontimer.with_timers(src.values.get("units", [])),
        "timer_minutes": config.airco_timer_minutes,
        "power_w": src.get("power_w"),
        "error": src.last_error,
    }


def _aircon_controllable() -> Any:
    src = state.aircon
    if not src.configured or src.control is None:
        raise HTTPException(404, "Er zijn geen airco's om te bedienen.")
    if not config.airco_control:
        raise HTTPException(403, "Bedienen staat uit (AIRCO_CONTROL=0).")
    return src


async def _json_body(request: Request) -> dict[str, Any]:
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001
        raise HTTPException(400, "Ongeldig verzoek.") from None
    if not isinstance(body, dict):
        raise HTTPException(400, "Ongeldig verzoek.")
    return body


def _off_at(body: dict[str, Any]) -> float:
    try:
        return aircontimer.resolve_off_at(body, time.time())
    except ValueError as exc:
        raise HTTPException(400, f"Kan niet: {exc}.") from None


# Let op: deze twee routes staan vóór /api/aircon/{unit_id}, anders wordt "timer" als airco gezien.
@app.post("/api/aircon/timer")
async def aircon_timer_all(request: Request) -> dict[str, Any]:
    """Timer voor alle airco's die nu aan staan."""
    src = _aircon_controllable()
    off_at = _off_at(await _json_body(request))
    ids = [u["id"] for u in src.values.get("units", []) if u.get("online") and u.get("on")]
    if not ids:
        raise HTTPException(409, "Er staat geen airco aan.")
    now = time.time()
    for uid in ids:
        aircontimer.timers.set(uid, off_at, now)
    log.info("Airco-timer voor %s: uit om %s", ", ".join(ids), datetime.fromtimestamp(off_at, config.tz).strftime("%H:%M"))
    return {"off_at": off_at, "units": ids}


@app.delete("/api/aircon/timer")
async def aircon_timer_all_cancel() -> dict[str, Any]:
    _aircon_controllable()
    n = aircontimer.timers.clear_all()
    if n:
        log.info("Alle airco-timers gestopt (%d)", n)
    return {"cleared": n}


@app.post("/api/aircon/{unit_id}/timer")
async def aircon_timer_set(unit_id: str, request: Request) -> dict[str, Any]:
    src = _aircon_controllable()
    off_at = _off_at(await _json_body(request))
    unit = next((u for u in src.values.get("units", []) if u.get("id") == unit_id), None)
    if unit is None:
        raise HTTPException(404, "Deze airco bestaat niet.")
    if not unit.get("on"):
        raise HTTPException(409, "Deze airco staat uit; zet hem eerst aan.")
    aircontimer.timers.set(unit_id, off_at)
    log.info("Airco %s: timer, uit om %s", unit_id, datetime.fromtimestamp(off_at, config.tz).strftime("%H:%M"))
    return {**unit, "off_at": off_at}


@app.delete("/api/aircon/{unit_id}/timer")
async def aircon_timer_cancel(unit_id: str) -> dict[str, Any]:
    src = _aircon_controllable()
    aircontimer.timers.clear(unit_id)
    unit = next((u for u in src.values.get("units", []) if u.get("id") == unit_id), None)
    if unit is None:
        raise HTTPException(404, "Deze airco bestaat niet.")
    log.info("Airco %s: timer gestopt", unit_id)
    return {**unit, "off_at": None}


@app.post("/api/aircon/{unit_id}")
async def aircon_set(unit_id: str, request: Request) -> dict[str, Any]:
    src = _aircon_controllable()
    body = await _json_body(request)
    changes = {k: body.get(k) for k in ("on", "mode", "target", "fan", "air") if body.get(k) is not None}
    log.info("Airco %s: %s", unit_id, changes)
    try:
        # Houdt de app van iemand anders de unit net vast, dan wacht pywfrac tot 60 s.
        unit = await asyncio.wait_for(src.control(unit_id, changes), timeout=90)
    except KeyError:
        raise HTTPException(404, "Deze airco bestaat niet.") from None
    except ValueError as exc:
        raise HTTPException(400, f"Kan niet: {exc}.") from None
    except PermissionError as exc:
        raise HTTPException(403, str(exc)) from None
    except asyncio.TimeoutError:
        raise HTTPException(504, "De airco reageert niet. Probeer het zo nog eens.") from None
    except Exception as exc:  # noqa: BLE001
        log.warning("Airco %s bedienen mislukt: %s", unit_id, exc)
        raise HTTPException(502, f"De airco nam de opdracht niet aan: {exc}") from None
    if not unit.get("on"):
        aircontimer.timers.clear(unit_id)  # met de hand uitgezet: de timer is niet meer nodig
    return {**unit, "off_at": aircontimer.timers.off_at(unit_id)}


# ---------------- thuisbatterij (slim laden) ----------------


@app.get("/api/battery")
def battery_view() -> dict[str, Any]:
    return _battery_view()


def _battery_view() -> dict[str, Any]:
    view = batterycontrol.controller.view()
    if state.battery.configured:
        view["watch"] = batterywatch.watch.view()
        view["chart"] = batteryview.view()
    return view


@app.get("/api/battery/day")
def battery_day(day: str | None = None) -> dict[str, Any]:
    """Voor Geschiedenis: wat de batterij die dag deed, naast het plan."""
    return batteryview.day_view(_parse_day(day))


@app.post("/api/battery")
async def battery_set(request: Request) -> dict[str, Any]:
    """{"on": false} zet slim laden uit; de batterij regelt zichzelf dan weer.
    {"min_soc": 20, "grid_max_soc": 80} zet de grenzen voor slim laden."""
    if config.battery_control == "uit" or not state.battery.configured:
        raise HTTPException(403, "Slim laden staat niet ingesteld (BATTERY_CONTROL).")
    body = await _json_body(request)
    choices = {"min_soc": batterycontrol.MIN_CHOICES, "grid_max_soc": batterycontrol.GRID_MAX_CHOICES}
    changes = {k: body[k] for k in choices if k in body}
    on = body.get("on")
    if (on is None and not changes) or (on is not None and not isinstance(on, bool)) or any(
            type(v) is not int or v not in choices[k] for k, v in changes.items()):
        raise HTTPException(400, "Ongeldig verzoek.")
    if changes:
        await batterycontrol.set_limits(changes)
    if on is not None:
        await batterycontrol.set_on(on)
    view = await asyncio.to_thread(_battery_view)
    if on is False and view["doing"] != "auto":
        raise HTTPException(502, "De batterij antwoordt niet. We blijven het proberen.")
    return view


# ---------------- verwarming (tado) ----------------


@app.get("/api/heating")
def heating_view() -> dict[str, Any]:
    src = state.heating
    return {
        "configured": src.configured,
        "rooms": src.values.get("rooms", []),
        "tado": src.values.get("tado") or {},
        "comfort": {"temp": config.tado_comfort_temp, "hours": config.tado_comfort_hours},
        "away": {"temp": config.tado_away_temp, "lead_hours": config.tado_away_lead_hours},
        "error": src.last_error,
        "updated": src.updated,
    }


@app.post("/api/heating/login")
async def heating_login() -> dict[str, Any]:
    act = state.heating.actions.get("login")
    if not state.heating.configured or act is None:
        raise HTTPException(404, "tado staat niet aan (TADO_ENABLED=1).")
    try:
        return await act()
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(502, f"Koppelen starten lukte niet: {exc}") from None


@app.post("/api/heating/logout")
async def heating_logout() -> dict[str, Any]:
    act = state.heating.actions.get("logout")
    if act is None:
        raise HTTPException(404, "tado staat niet aan.")
    return await act()


@app.post("/api/heating/comfort")
async def heating_comfort(request: Request) -> dict[str, Any]:
    """Alle kamers (of {"room": id}) opwarmen. Handig voor een iPhone-opdracht "ik kom naar huis"."""
    src = state.heating
    if not src.configured or src.control is None:
        raise HTTPException(404, "Er is geen verwarming om te bedienen.")
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001
        body = {}
    rooms = src.values.get("rooms") or []
    ids = [str(body["room"])] if body.get("room") is not None else [str(r["id"]) for r in rooms]
    if not ids:
        raise HTTPException(409, "Nog geen kamers bekend; is tado gekoppeld?")
    changes = {"mode": "comfort", "target": body.get("target"), "hours": body.get("hours")}
    out = []
    for rid in ids:
        try:
            out.append(await asyncio.wait_for(src.control(rid, dict(changes)), timeout=30))
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(502, f"Opwarmen lukte niet: {exc}") from None
    log.info("Verwarming opwarmen: %s", ", ".join(r["name"] for r in out))
    return {"rooms": out, "text": " ".join(f"{r['name']} warmt op naar {r['target']:g} °C." for r in out)}


@app.post("/api/heating/{room_id}")
async def heating_set(room_id: str, request: Request) -> dict[str, Any]:
    src = state.heating
    if not src.configured or src.control is None:
        raise HTTPException(404, "Er is geen verwarming om te bedienen.")
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001
        raise HTTPException(400, "Ongeldig verzoek.") from None
    changes = {k: body.get(k) for k in ("target", "mode", "hours", "until") if body.get(k) is not None}
    if changes.get("mode") not in (None, "schedule", "off", "comfort", "away"):
        raise HTTPException(400, "Onbekende stand.")
    if changes.get("mode") == "away":
        try:
            changes["until"] = float(changes["until"])
        except (KeyError, TypeError, ValueError):
            raise HTTPException(400, "Vul in hoe laat je terug bent.") from None
    log.info("Verwarming kamer %s: %s", room_id, changes)
    try:
        return await asyncio.wait_for(src.control(room_id, changes), timeout=30)
    except KeyError:
        raise HTTPException(404, "Deze kamer bestaat niet.") from None
    except ValueError as exc:
        raise HTTPException(400, f"Kan niet: {exc}.") from None
    except asyncio.TimeoutError:
        raise HTTPException(504, "tado reageert niet. Probeer het zo nog eens.") from None
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(502, str(exc)) from None


# ---------------- verwarming per week en gas ----------------


def _num_field(body: dict[str, Any], key: str, lo: float, hi: float) -> float:
    try:
        v = float(str(body.get(key, "")).replace(",", "."))
    except ValueError:
        raise HTTPException(400, "Vul een getal in.") from None
    if not lo <= v <= hi:
        raise HTTPException(400, f"Dat getal klopt niet (tussen {lo:g} en {hi:g}).")
    return v


@app.get("/api/heatstats")
def heatstats(weeks: int = 10) -> dict[str, Any]:
    n = max(1, min(weeks, 60))
    return {
        "weeks": heating_stats.weeks(today(), n),
        "gas": get_db().gas_periods(limit=50),
        "gas_base_m3_day": heating_stats.gas_base_m3_day(),
        "fire_days": get_db().fire_days((today() - timedelta(days=13)).isoformat(), today().isoformat()),
        "base_temp": 18,
        "temp_source": "open-meteo" if weather.enabled() else "warmtepomp",
    }


@app.post("/api/heatstats/gas")
async def gas_add(request: Request) -> dict[str, Any]:
    body = await _json_body(request)
    s, e = _parse_day(body.get("start")), _parse_day(body.get("end"))
    if e < s:
        raise HTTPException(400, "De einddatum ligt voor de begindatum.")
    if date.fromisoformat(e) > today():
        raise HTTPException(400, "De einddatum ligt in de toekomst.")
    m3 = _num_field(body, "m3", 0, 500)
    gid = get_db().add_gas(s, e, m3)
    log.info("Gas ingevuld: %s t/m %s, %.2f m3", s, e, m3)
    return {"id": gid}


@app.delete("/api/heatstats/gas/{gid}")
def gas_delete(gid: int) -> dict[str, Any]:
    get_db().delete_gas(gid)
    return {"deleted": gid}


@app.post("/api/heatstats/gas-base")
async def gas_base(request: Request) -> dict[str, Any]:
    v = _num_field(await _json_body(request), "m3", 0, 10)
    get_db().set_kv("gas_base_m3_day", str(v))
    return {"gas_base_m3_day": v}


@app.get("/api/fire")
def fire_list(start: str | None = None, end: str | None = None) -> dict[str, Any]:
    e = _parse_day(end)
    s = _parse_day(start) if start else (date.fromisoformat(e) - timedelta(days=13)).isoformat()
    return {"days": get_db().fire_days(s, e)}


@app.post("/api/fire")
async def fire_set(request: Request) -> dict[str, Any]:
    body = await _json_body(request)
    d = _parse_day(body.get("day"))
    if date.fromisoformat(d) > today():
        raise HTTPException(400, "Die dag is nog niet geweest.")
    on = bool(body.get("on"))
    get_db().set_fire_day(d, on)
    log.info("Vuurtje %s: %s", d, "aan" if on else "uit")
    return {"day": d, "on": on}


@app.post("/api/heatstats/note")
async def heat_note(request: Request) -> dict[str, Any]:
    body = await _json_body(request)
    ws = _parse_day(body.get("week_start"))
    if date.fromisoformat(ws).weekday() != 0:
        raise HTTPException(400, "Een week begint op maandag.")
    text = str(body.get("text") or "").strip()[:200]
    get_db().set_kv(f"heating_note_{ws}", text)
    return {"week_start": ws, "text": text}


@app.get("/api/curve")
def curve(day: str | None = None) -> dict[str, Any]:
    d = _parse_day(day)
    return {"day": d, "points": get_db().curve(d)}


@app.get("/api/history")
def history(mode: str = "hour", key: str | None = None) -> dict[str, Any]:
    db = get_db()
    t = today()
    if mode == "hour":
        key = _parse_day(key)
        rows = {r["bucket"]: r for r in db.by_hour(key)}
        buckets = list(range(24))
    elif mode == "day":
        key = key or t.strftime("%Y-%m")
        rows = {r["bucket"]: r for r in db.by_day(key)}
        buckets = month_days(key)
    elif mode == "month":
        key = key or str(t.year)
        rows = {r["bucket"]: r for r in db.by_month(key)}
        buckets = [f"{key}-{m:02d}" for m in range(1, 13)]
    else:
        raise HTTPException(400, "mode moet hour, day of month zijn")
    out = []
    for b in buckets:
        r = rows.get(b)
        out.append({"bucket": b, **(_with_ratios(r) if r else {c: None for c in [*ENERGY_COLS, *COST_COLS, "net_cost"]})})
    sum_cols = [*ENERGY_COLS, *COST_COLS, "priced_minutes", "minutes"]
    total = {c: sum((r.get(c) or 0.0) for r in rows.values()) for c in sum_cols}
    return {
        "mode": mode, "key": key, "rows": out, "total": _with_ratios(total), "first_day": db.first_day(),
        "contract_start": config.contract_start,
    }


@app.get("/api/prices")
def price_list(day: str | None = None) -> dict[str, Any]:
    """Kwartierprijzen voor een dag en de dag erna."""
    d = date.fromisoformat(_parse_day(day))
    start = int(datetime.combine(d, datetime.min.time(), tzinfo=config.tz).timestamp())
    end = int(datetime.combine(d + timedelta(days=2), datetime.min.time(), tzinfo=config.tz).timestamp())
    db = get_db()
    return {
        "day": d.isoformat(),
        "start": start,
        "end": end,
        "prices": db.prices_between(start, end),
        "error": db.get_kv("price_error") or None,
        "enabled": bool(SELECTED.get("prices")),
    }


@app.get("/api/panels")
def panel_view(day: str | None = None) -> dict[str, Any]:
    db = get_db()
    days = db.panel_days()
    d = day or (days[-1] if days else today().isoformat())
    rows = db.panel_day(d)
    ev = panels.evaluate_stored_day(d) if rows else {}
    alerts = {a["serial"] for a in db.open_alerts()}
    final = bool(rows and all(r["final"] for r in rows))
    # Overdag, met nog weinig opbrengst: geen oordeel per paneel (behalve bij een open melding).
    refs = panels.peer_reference(rows) if rows and not final else {}
    for r in rows:
        r.update(ev.get(r["serial"], {}))
        if r.get("status") == panels.ALIVE:
            r["status"] = panels.SKIP  # voor het scherm: een donkere dag blijft een donkere dag
        if refs and r["serial"] not in alerts and refs[r["serial"]][0] < config.panel_daytime_min_wh:
            r.update(status="pending", deviation=None, reason=None)
        r["name"] = panels.display_name(r["name"] or r["serial"])
        r["alert"] = r["serial"] in alerts
    rows.sort(key=lambda r: (r["grp"] or "", panels.natural_key(r["name"])))
    fetched_at = db.get_kv("panel_fetched_at") or None
    if d == today().isoformat() and SELECTED.get("panels"):
        panels.request_refresh()  # the loop throttles this to once per few minutes
    return {
        "fetched_at": fetched_at if d == today().isoformat() else None,
        "day": d,
        "layout": panels.parse_layout(),
        "days": days,
        "panels": rows,
        "final": final,
        "daytime_min_wh": config.panel_daytime_min_wh,
        "threshold_pct": config.panel_threshold_pct,
        "consecutive_days": config.panel_consecutive_days,
        "check_time": config.panel_check_time,
        "open_alerts": [{**a, "name": panels.display_name(a["name"] or "")} for a in db.open_alerts()],
        "recent_alerts": [{**a, "name": panels.display_name(a["name"] or "")} for a in db.recent_alerts()],
        "configured": bool(SELECTED.get("panels")),
        "dead_share": panels.DEAD_SHARE,
        "error": db.get_kv("panel_error") or None,
        "stale_since": panels_stale_since(time.time()),
    }


# ---------------- pushmeldingen ----------------


@app.get("/api/push/config")
def push_config() -> dict[str, Any]:
    from . import apns

    return {"enabled": config.push_enabled, "public_key": push.public_key() if config.push_enabled else None,
            "kinds": push.KINDS, "apns": apns.configured()}


@app.post("/api/push/apns")
async def push_apns(request: Request) -> dict[str, Any]:
    """De iOS-app meldt zijn apparaattoken aan; daarna werkt hij als elk ander abonnement."""
    body = await _json_body(request)
    try:
        endpoint, prefs = push.subscribe_apns(str(body.get("token") or ""), bool(body.get("sandbox")),
                                              body.get("prefs"), body.get("label") or "iPhone-app")
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from None
    return {"endpoint": endpoint, "prefs": prefs}


@app.post("/api/push/subscribe")
async def push_subscribe(request: Request) -> dict[str, Any]:
    body = await request.json()
    try:
        prefs = push.subscribe(body.get("subscription"), body.get("prefs"), body.get("label"))
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    return {"prefs": prefs}


@app.post("/api/push/status")
async def push_status(request: Request) -> dict[str, Any]:
    body = await request.json()
    return {"prefs": push.get_prefs(body.get("endpoint") or "")}


@app.post("/api/push/prefs")
async def push_prefs(request: Request) -> dict[str, Any]:
    body = await request.json()
    prefs = push.set_prefs(body.get("endpoint") or "", body.get("prefs") or {})
    if prefs is None:
        raise HTTPException(404, "onbekend abonnement")
    return {"prefs": prefs}


@app.post("/api/push/unsubscribe")
async def push_unsubscribe(request: Request) -> dict[str, str]:
    body = await request.json()
    push.unsubscribe(body.get("endpoint") or "")
    return {"status": "ok"}


@app.post("/api/push/test")
async def push_test(request: Request) -> dict[str, Any]:
    body = await request.json()
    endpoint = body.get("endpoint") or ""
    kind = body.get("kind")
    msg = None
    if kind == "morning":
        from . import solarforecast

        now = datetime.now(config.tz)
        msg = notifier.build_morning(now, await solarforecast.day_outlook(now, save=False))
    elif kind == "evening":
        msg = notifier.build_evening(datetime.now(config.tz).date())
    elif kind == "export":
        from . import exportwatch

        now_price = ((prices.price_info() or {}).get("now") or {}).get("export")
        msg = exportwatch.build_message(-1400, 12, now_price, True if SELECTED.get("battery") else None, True,
                                        config.push_heat_back_time)
        msg = (msg[0] + " (voorbeeld)", msg[1])
    title, text = msg or ("👋 Het werkt!", f"Je krijgt voortaan meldingen van {config.app_name} op deze telefoon.")
    ok, detail = await push.send_to(endpoint, title, text, url="/#nu", tag="test")
    if not ok:
        raise HTTPException(502, f"versturen mislukt: {detail}")
    return {"status": "verstuurd"}


@app.get("/api/export.csv")
def export_csv(start: str, end: str) -> Response:
    s, e = _parse_day(start), _parse_day(end)
    rows = get_db().hourly_export(s, e)
    buf = io.StringIO()
    w = csv.writer(buf, delimiter=";")
    labels = ["datum", "uur", "afname_kwh", "teruglevering_kwh", "opwek_kwh", "batterij_geladen_kwh",
              "batterij_ontladen_kwh", "warmtepomp_kwh", "verbruik_huis_kwh", "airco_kwh_geschat",
              "kosten_afname_eur", "opbrengst_teruglevering_eur", "netto_eur"]
    w.writerow(labels)
    nl = lambda v, n: "" if v is None else f"{v:.{n}f}".replace(".", ",")  # noqa: E731
    for r in rows:
        priced = bool(r.get("priced_minutes"))
        cost = r["cost_import"] if priced else None
        rev = r["revenue_export"] if priced else None
        net = None if cost is None else cost - (rev or 0)
        vals = {c: (r[c] or 0.0) for c in ENERGY_COLS}
        vals["house_wh"] = consumption_wh(vals)  # zelfde verbruik als in de app
        w.writerow([r["day"], r["hour"], *[nl(vals[c] / 1000, 3) for c in ENERGY_COLS], nl(cost, 4), nl(rev, 4), nl(net, 4)])
    return Response(
        buf.getvalue(),
        media_type="text/csv",
        headers={"Content-Disposition": f'attachment; filename="energie_{s}_{e}.csv"'},
    )


@app.get("/api/status")
def status() -> JSONResponse:
    return JSONResponse({
        "sources": {k: s.status() for k, s in state.sources().items()},
        "integrations": SELECTED,
    })


@app.get("/api/integrations")
def integrations_list() -> list[dict[str, Any]]:
    """Alle beschikbare integraties, per rol (handig voor de README en voor bijdragers)."""
    return [{"role": i.role, "key": i.key, "title": i.title, "env": list(i.env), "description": i.description}
            for i in integrations.available()]


app.mount("/static", StaticFiles(directory=STATIC), name="static")


@app.get("/sw.js")
def service_worker() -> Response:
    js = (STATIC / "sw.js").read_text(encoding="utf-8").replace('"Wattwijs"', json.dumps(config.app_name))
    return Response(js, media_type="text/javascript",
                    headers={"Cache-Control": "no-cache", "Service-Worker-Allowed": "/"})


@app.get("/manifest.webmanifest")
def manifest() -> Response:
    """Het manifest met de naam uit APP_NAME / APP_SHORT_NAME (bepaalt de naam onder het icoon)."""
    data = json.loads((STATIC / "manifest.webmanifest").read_text(encoding="utf-8"))
    data["name"] = config.app_name
    data["short_name"] = config.app_short_name or config.app_name
    return Response(json.dumps(data, ensure_ascii=False, indent=2), media_type="application/manifest+json",
                    headers={"Cache-Control": "no-cache"})


def _asset_version() -> str:
    """Verandert zodra app.js of style.css verandert, zodat browsers geen oude versie gebruiken."""
    import hashlib

    h = hashlib.sha1()
    for name in ("app.js", "style.css"):
        h.update((STATIC / name).read_bytes())
    return h.hexdigest()[:10]


ASSET_VERSION = _asset_version()


@app.middleware("http")
async def static_cache_headers(request: Request, call_next):
    response = await call_next(request)
    if request.url.path.startswith("/static/") and not request.url.path.startswith("/static/fonts/"):
        response.headers["Cache-Control"] = "no-cache"  # altijd even controleren (goedkoop dankzij ETag)
    return response


@app.get("/")
def index() -> Response:
    html = (STATIC / "index.html").read_text(encoding="utf-8")
    html = html.replace("/static/style.css", f"/static/style.css?v={ASSET_VERSION}")
    html = html.replace("/static/app.js", f"/static/app.js?v={ASSET_VERSION}")
    html = html.replace("Wattwijs", html_escape(config.app_name))
    return Response(html, media_type="text/html", headers={"Cache-Control": "no-cache"})
