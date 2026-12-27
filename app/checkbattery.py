"""Zoek de thuisbatterij op het lokale netwerk en controleer of de waarden kloppen. Leest alleen.

docker compose exec wattwijs python -m app.checkbattery          zoekt in het netwerk van P1_HOST
docker compose exec wattwijs python -m app.checkbattery <ip>     vraagt één adres

De batterij accepteert maar één lokale verbinding. Is BATTERY_HOST al ingevuld, dan houdt de app die
verbinding vast en kijken we daarom naar wat de app zelf ziet.
"""

from __future__ import annotations

import asyncio
import ipaddress
import json
import sys
import urllib.request
from typing import Any

from .config import config
from .integrations.aecc import AeccClient, parse_energy_parameter

LIVE_URL = "http://127.0.0.1:8000/api/live"


def hosts_near(ip: str) -> list[str]:
    """Alle adressen in hetzelfde /24-netwerk als `ip`; leeg als `ip` geen privéadres is."""
    try:
        addr = ipaddress.ip_address(ip.split(":")[0])
    except ValueError:
        return []
    if addr.version != 4 or not addr.is_private or addr.is_loopback:
        return []
    return [str(h) for h in ipaddress.ip_network(f"{addr}/24", strict=False).hosts() if h != addr]


def verdict(batt: dict[str, Any], live: dict[str, Any]) -> list[str]:
    """Regels met OK of LET OP. `batt` komt van de batterij, `live` is 'now' uit /api/live."""
    out = []
    soc, w, ac = batt.get("soc"), batt.get("battery_w"), batt.get("battery_ac_w")
    if soc is None or not 0 <= soc <= 100:
        out.append(f"LET OP  laadniveau is {soc}, dat kan niet kloppen")
    else:
        out.append(f"OK      laadniveau {soc:.0f}%: vergelijk dit met de app van de batterij")
    if w is not None:
        doing = "laadt" if w > 25 else "levert" if w < -25 else "staat stil"
        out.append(f"        de batterij {doing} ({abs(w):.0f} W): vergelijk ook dit")

    grid, own = live.get("grid_w"), batt.get("grid_w")
    if grid is not None and own is not None:
        if abs(grid - own) <= max(200.0, 0.25 * abs(grid)):
            out.append(f"OK      de batterij ziet dezelfde meterstand als de app ({own:.0f} en {grid:.0f} W)")
        elif abs(grid + own) <= max(200.0, 0.25 * abs(grid)):
            out.append(f"LET OP  afname en teruglevering zijn omgewisseld ({own:.0f} en {grid:.0f} W)")
        else:
            out.append(f"LET OP  de meterstand verschilt ({own:.0f} en {grid:.0f} W); probeer het nog eens")
    solar = live.get("solar_inverter_w")
    if grid is not None and ac is not None and solar is not None:
        house = grid + solar + ac
        if house < -100:
            out.append(f"LET OP  het huis zou {house:.0f} W gebruiken; een teken staat dan verkeerd")
        else:
            out.append(f"OK      het huis gebruikt {house:.0f} W (net {grid:.0f}, zon {solar:.0f}, batterij {ac:.0f})")
    else:
        out.append("LET OP  net of zon is nu onbekend, dus het huisverbruik is niet te controleren")
    return out


def app_live() -> dict[str, Any]:
    """Wat de draaiende app nu ziet, of {} als die niet antwoordt."""
    try:
        with urllib.request.urlopen(LIVE_URL, timeout=10) as r:
            return json.loads(r.read())
    except (OSError, ValueError):
        return {}


async def _open(host: str, port: int, slots: asyncio.Semaphore) -> bool:
    async with slots:
        try:
            _, writer = await asyncio.wait_for(asyncio.open_connection(host, port), timeout=1.5)
        except (OSError, asyncio.TimeoutError):
            return False
        writer.close()
        return True


async def ask(host: str, port: int) -> dict[str, float | None] | None:
    """De waarden van de batterij op dit adres, of None als er geen batterij antwoordt."""
    client = AeccClient(host, port, timeout=8.0)
    try:
        raw = await client.get("EnergyParameter")
    except (OSError, asyncio.TimeoutError):
        return None
    finally:
        await client.close()
    if not (raw.get("SSumInfoList") or raw.get("Storage_list")):
        return None
    return parse_energy_parameter(raw, config.grid_invert)


async def find(hosts: list[str], port: int) -> list[tuple[str, dict[str, float | None]]]:
    slots = asyncio.Semaphore(64)
    is_open = await asyncio.gather(*(_open(h, port, slots) for h in hosts))
    found = []
    for host in (h for h, o in zip(hosts, is_open) if o):
        vals = await ask(host, port)
        if vals:
            found.append((host, vals))
    return found


async def main(args: list[str]) -> None:
    port = config.battery_port
    live = await asyncio.to_thread(app_live)
    now = live.get("now") or {}
    if not live:
        print("De app zelf antwoordt niet, dus net en zon zijn onbekend.")

    if config.battery_host:
        src = (live.get("sources") or {}).get("battery") or {}
        print(f"BATTERY_HOST={config.battery_host} is al ingevuld; dit ziet de app:\n")
        if not src.get("online"):
            print(f"LET OP  geen verbinding met de batterij: {src.get('error') or 'nog geen antwoord'}")
            print("        Zet de batterij uit en weer aan; de app verbindt daarna vanzelf.")
            return
        # battery_ac_w en de meter van de batterij staan niet in /api/live; het teken volgt uit het huisverbruik.
        batt = {"soc": now.get("soc"), "battery_w": now.get("battery_w"),
                "battery_ac_w": None if now.get("battery_w") is None else (now.get("solar_battery_w") or 0) - now["battery_w"]}
        print("\n".join(verdict(batt, now)))
        return

    hosts = args[:1] or hosts_near(config.p1_host)
    if not hosts:
        print("Geef het adres van de batterij op: python -m app.checkbattery <ip>")
        return
    print(f"Zoeken op poort {port} ({len(hosts)} adres{'sen' if len(hosts) > 1 else ''})...\n")
    found = await find(hosts, port)
    if not found:
        print("Geen batterij gevonden. Staat hij aan, op dezelfde wifi, en is er niets anders mee verbonden?")
        return
    for host, vals in found:
        print(f"Batterij gevonden op {host}")
        print("\n".join(verdict(vals, now)))
        print(f"\nIn .env: BATTERY_HOST={host}")


if __name__ == "__main__":
    asyncio.run(main(sys.argv[1:]))
