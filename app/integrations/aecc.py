"""Voltdeer SR5000 (AECC-platform) via lokale TCP, poort 8080.

Protocol (overgenomen van StekkerDeal/aecc-battery-local): JSON-commando's per
regel, bv. {"Get": "EnergyParameter", "SerialNumber": 1, "CommandSource": "HA"}.
Het antwoord bevat "SSumInfoList" (systeemtotalen) en "Storage_list" (per unit).

De batterij leest zelf de P1-meter (SMeter-RS06) uit en geeft die waarde terug
als SSumInfoList.MeterTotalActivePower: + = afname, - = teruglevering.

Lezen gaat vanzelf. Aansturen (`control`) doet alleen app/batterycontrol.py, en alleen met
BATTERY_CONTROL=1. De registers komen uit hetzelfde project:

    3000 EMS aan      3020 schema (3 = zelf regelen, 6 = eigen)    3021/3022 AI laden/ontladen
    3030 eigen stand  3003 tijdvak "aan,van,tot,W,0,6,x,0,0,max%,min%"; W < 0 = laden
    3004-3018 overige tijdvakken

Elke minuut lezen we ook in welke stand de batterij staat (`steering`), zodat de app laat zien wie hem stuurt.
Stuurt de app van de fabrikant (ai), dan lezen we elk kwartier ook alle tijdvakken (`slots`): daar staat zijn plan in.

Een laadopdracht krijgt altijd een eindtijd. Valt de app of de Pi uit, dan stopt het laden vanzelf.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from datetime import datetime, timedelta
from typing import Any

from ..config import config
from ..state import Source
from . import register

log = logging.getLogger(__name__)
_DECODER = json.JSONDecoder()
# Kort: na een herstart neemt de batterij soms maar een halve minuut een nieuwe verbinding aan.
MAX_BACKOFF_S = 10.0


MODE_REGS = ("3000", "3020", "3021", "3022", "3030")
SLOT = "3003"
OTHER_SLOTS = tuple(str(r) for r in range(3004, 3019))
# Hieruit blijkt wie de batterij stuurt. 3023/3024 = laagste en hoogste laadstand, 3039 = leververmogen.
WATCH_REGS = ("3000", SLOT, "3020", "3021", "3022", "3023", "3024", "3030", "3039")
WATCH_EVERY_S = 60
WATCH_RETRY_S = 900  # lukt het niet, dan zelden opnieuw: een mislukte vraag kost de verbinding
PLAN_EVERY_S = 900  # de tijdvakken van de fabrikant: alleen om te zien wat zijn app van plan is
PLAN_RETRY_S = 6 * 3600
CLOCK_SLACK = timedelta(minutes=5)  # de klok van de batterij kan iets achterlopen


class AeccClient:
    def __init__(self, host: str, port: int, timeout: float = 10.0) -> None:
        self.host = host
        self.port = port
        self.timeout = timeout
        self._reader: asyncio.StreamReader | None = None
        self._writer: asyncio.StreamWriter | None = None
        self._buf = b""
        self._serial = 0
        self._lock = asyncio.Lock()  # uitlezen en aansturen delen één verbinding

    async def connect(self) -> None:
        await self.close()
        self._reader, self._writer = await asyncio.wait_for(
            asyncio.open_connection(self.host, self.port), timeout=self.timeout
        )
        self._buf = b""

    async def close(self) -> None:
        if self._writer is not None:
            try:
                self._writer.close()
                await self._writer.wait_closed()
            except Exception:  # noqa: BLE001
                pass
        self._reader = self._writer = None

    async def get(self, command: str, **extra: Any) -> dict[str, Any]:
        return await self._request("Get", command, extra)

    async def read_registers(self, registers: list[str]) -> dict[str, str]:
        raw = await self.get("Energycontrolparameters", RegControlAddr=[int(r) for r in registers])
        info = raw.get("ControlInfo") or raw.get("GetParameters") or raw.get("Parameters")
        if not isinstance(info, dict):
            raise ValueError("de batterij gaf zijn instellingen niet terug")
        return {str(k): str(v).strip() for k, v in info.items()}

    async def write_registers(self, values: dict[str, str]) -> None:
        """Schrijft en leest daarna terug: sommige firmware zegt ja en doet niets."""
        await self._request("Set", "Energycontrolparameters", {"SetControlInfo": values})
        await asyncio.sleep(0.5)
        seen = await self.read_registers([r for r in values if r in MODE_REGS])
        wrong = [r for r in values if r in MODE_REGS and r in seen and seen[r] != values[r]]
        if wrong:
            raise ValueError(f"de batterij nam de opdracht niet over (register {', '.join(wrong)})")

    async def _request(self, verb: str, command: str, extra: dict[str, Any]) -> dict[str, Any]:
        async with self._lock:
            try:
                return await self._exchange(verb, command, extra)
            except BaseException:
                await self.close()  # een half antwoord mag niet bij de volgende vraag terechtkomen
                raise

    async def _exchange(self, verb: str, command: str, extra: dict[str, Any]) -> dict[str, Any]:
        if self._writer is None:
            await self.connect()
        assert self._reader and self._writer
        self._serial += 1
        serial = self._serial
        payload = {verb: command, "SerialNumber": serial, "CommandSource": "HA", **extra}
        self._writer.write((json.dumps(payload) + "\n").encode())
        await self._writer.drain()
        async with asyncio.timeout(self.timeout):
            while True:
                # Haal complete JSON-objecten uit de buffer (antwoorden kunnen over regels lopen).
                while True:
                    text = self._buf.decode("utf-8", errors="ignore").lstrip()
                    try:
                        data, end = _DECODER.raw_decode(text)
                    except json.JSONDecodeError:
                        break
                    self._buf = text[end:].encode()
                    if isinstance(data, dict) and data.get("SerialNumber") in (None, serial):
                        return data
                chunk = await self._reader.read(4096)
                if not chunk:
                    raise ConnectionResetError("batterij sloot de verbinding")
                self._buf += chunk


def _f(d: dict[str, Any], key: str, scale: float = 1.0) -> float | None:
    v = d.get(key)
    try:
        return None if v is None or v == "" else float(v) * scale
    except (TypeError, ValueError):
        return None


def _sum_units(units: list[dict[str, Any]], key: str, scale: float) -> float | None:
    vals = [x for x in (_f(u, key, scale) for u in units) if x is not None]
    return sum(vals) if vals else None


def parse_energy_parameter(raw: dict[str, Any], grid_invert: bool = False) -> dict[str, float | None]:
    """Zet een EnergyParameter-antwoord om naar onze waarden (W en %)."""
    s = raw.get("SSumInfoList") or {}
    units = raw.get("Storage_list") or []

    soc = _f(s, "AverageBatteryAverageSOC")
    if soc is None and units:
        socs = [x for x in (_f(u, "BatterySoc") for u in units) if x is not None]
        soc = sum(socs) / len(socs) if socs else None

    grid = _f(s, "MeterTotalActivePower")
    if grid is not None and grid_invert:
        grid = -grid

    pv = _f(s, "TotalPVPower")
    if pv is None:
        pv = _sum_units(units, "PvChargingPower", 0.1)
    pv = pv or 0.0

    backup = _f(s, "TotalBackUpPower", 10.0)  # dit veld is in eenheden van 10 W
    if backup is None:
        backup = _sum_units(units, "OffGridLoadPower", 1.0)
    backup = backup or 0.0

    grid_out = _f(s, "TotalGridOutputPower")  # + = batterij levert aan huis
    if grid_out is not None:
        battery_ac = grid_out + backup
        battery_w = pv - grid_out - backup
    else:
        # Terugval op de per-unit velden (deciwatt).
        charge = _sum_units(units, "AcChargingPower", 0.1) or 0.0
        discharge = _sum_units(units, "BatteryDischargingPower", 0.1) or 0.0
        battery_ac = discharge - charge
        battery_w = charge - discharge + pv

    return {"soc": soc, "grid_w": grid, "pv_w": pv, "battery_w": battery_w, "battery_ac_w": battery_ac}


def steering(regs: dict[str, str]) -> str:
    """Welke stand staat er aan? uit, eigen (vaste stand), ai (plan van de fabrikant) of zelf."""
    if regs.get("3000") == "0":
        return "uit"
    if regs.get("3030") == "1" or regs.get("3020") == "6":
        return "eigen"
    if regs.get("3000") != "1" or regs.get("3020") != "3":
        return "onbekend"
    return "ai" if regs.get("3021") == "1" and regs.get(SLOT, "").startswith("1,") else "zelf"


def time_slot(power_w: float, now: float, until: float, field7: int, max_soc: int | None = None) -> tuple[str, float]:
    """Tijdvak waarin de batterij laadt (power_w > 0), plus het moment waarop het echt eindigt.

    Een tijdvak kan niet over middernacht heen; het stopt dan om 23:59 en wordt daarna vernieuwd."""
    t0, t1 = datetime.fromtimestamp(now, config.tz), datetime.fromtimestamp(until, config.tz)
    start = max(t0 - CLOCK_SLACK, t0.replace(hour=0, minute=0, second=0, microsecond=0))
    if t1.date() != t0.date():
        t1 = t0.replace(hour=23, minute=59, second=0, microsecond=0)
    limits = f"{max_soc or config.battery_max_soc},{config.battery_min_soc}"
    return f"1,{start:%H:%M},{t1:%H:%M},{-round(power_w)},0,6,{field7},0,0,{limits}", t1.timestamp()


def command(mode: str, *, slot: str = "", clear: bool = False) -> dict[str, str]:
    """Registers voor een stand: auto (zelf regelen), hold (niets doen) of charge (met tijdvak)."""
    empty = f"0,00:00,00:00,0,0,0,0,0,0,{config.battery_max_soc},{config.battery_min_soc}"
    if mode == "auto":
        return {"3000": "1", "3020": "3", "3021": "1", "3022": "1", "3030": "0", SLOT: empty}
    if mode not in ("hold", "charge"):
        raise ValueError(f"onbekende stand {mode!r}")
    regs = {"3000": "1", "3020": "6", "3021": "0", "3022": "0", "3030": "1", SLOT: slot or empty}
    if clear:  # tijdvakken van de app van de fabrikant zouden anders meedoen
        regs.update(dict.fromkeys(OTHER_SLOTS, empty))
    return regs


@register(
    "battery", "aecc", "AECC-platform (Voltdeer, Sunpura, Lunergy, AEG, ...)",
    env=("BATTERY_HOST", "BATTERY_PORT", "BATTERY_POLL_SECONDS", "BATTERY_CONTROL"),
    description="Lokaal via TCP poort 8080. Alleen lezen, tenzij BATTERY_CONTROL=1. Geeft ook de P1-meterwaarde door als de batterij een meter heeft.",
)
async def run(src: Source) -> None:
    client = AeccClient(config.battery_host, config.battery_port)
    backoff = 2.0
    last_soc: float | None = None
    field7 = 5

    async def control(_id: str, changes: dict[str, Any]) -> dict[str, Any]:
        mode, now = changes["mode"], time.time()
        slot, until = "", 0.0
        if mode == "charge":
            slot, until = time_slot(changes["power_w"], now, changes["until"], field7, changes.get("max_soc"))
        await client.write_registers(command(mode, slot=slot, clear=bool(changes.get("clear"))))
        return {"mode": mode, "until": until}

    next_watch, watch_fails = 0.0, 0
    next_plan = 0.0

    async def read_plan() -> None:
        """Leest alle tijdvakken zolang de AI-stand stuurt. Lukt dat niet, dan pas uren later opnieuw."""
        nonlocal next_plan
        if src.values.get("steering") != "ai":
            src.values["slots"] = None
            return
        if time.time() < next_plan:
            return
        try:
            wanted = (SLOT, *OTHER_SLOTS)
            regs = await client.read_registers(list(wanted))
            src.values["slots"] = {r: regs[r] for r in wanted if r in regs}
            next_plan = time.time() + PLAN_EVERY_S
        except Exception as exc:  # noqa: BLE001
            next_plan = time.time() + PLAN_RETRY_S
            src.values["slots"] = None
            log.info("Tijdvakken van de batterij lezen mislukt: %s", exc or type(exc).__name__)

    async def watch() -> None:
        """Leest de stand. Mislukt dat, dan gaan de gewone metingen gewoon door."""
        nonlocal next_watch, watch_fails
        if time.time() < next_watch:
            return
        try:
            regs = await client.read_registers(list(WATCH_REGS))
            src.values.update(settings={r: regs[r] for r in WATCH_REGS if r in regs}, steering=steering(regs))
            next_watch, watch_fails = time.time() + WATCH_EVERY_S, 0
        except Exception as exc:  # noqa: BLE001
            watch_fails += 1
            next_watch = time.time() + min(WATCH_RETRY_S * 2 ** (watch_fails - 1), 6 * 3600)
            src.values.update(settings=None, steering=None)  # liever onbekend dan een oude stand
            log.info("Stand van de batterij lezen mislukt: %s", exc or type(exc).__name__)

    src.control = control
    while True:
        try:
            raw = await client.get("EnergyParameter")
            field7 = 5 if raw.get("Storage_list") else 4
            if not (raw.get("SSumInfoList") or raw.get("Storage_list")):
                raise ValueError(f"onverwacht antwoord: {str(raw)[:200]}")
            vals = parse_energy_parameter(raw, config.grid_invert)
            # Bekende firmware-glitch: SOC kort 0 terwijl de batterij gewoon werkt.
            if vals["soc"] == 0 and last_soc and abs(vals["battery_w"] or 0) > 200:
                vals["soc"] = last_soc
            last_soc = vals["soc"] if vals["soc"] is not None else last_soc
            src.update(**vals)
            backoff = 2.0
            await watch()
            await read_plan()
            await asyncio.sleep(config.battery_poll_s)
        except asyncio.CancelledError:
            await client.close()
            raise
        except Exception as exc:  # noqa: BLE001
            msg = f"{type(exc).__name__}: {exc}"
            if src.last_error != msg:
                log.warning("Batterij: %s (opnieuw over %.0fs)", msg, backoff)
            src.error(msg)
            await client.close()
            await asyncio.sleep(backoff)
            backoff = min(backoff * 2, MAX_BACKOFF_S)
