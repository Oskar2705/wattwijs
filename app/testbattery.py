"""Probeer de opdrachten voor slim laden op de echte batterij en zet daarna alles terug.

docker compose exec wattwijs python -m app.testbattery <ip>        leest de instellingen, stuurt niets
docker compose exec wattwijs python -m app.testbattery <ip> --ja   de proef, ongeveer 8 minuten

De batterij accepteert maar één verbinding: BATTERY_HOST moet nog leeg zijn. Laat ook de app van de
fabrikant even dicht. De proef laadt een paar minuten met weinig vermogen en kijkt vooral of het laden
vanzelf stopt als de app wegvalt. De oude instellingen staan ook in DATA_DIR/batterij_voor_proef.json.
"""

from __future__ import annotations

import asyncio
import json
import sys
import time
from pathlib import Path

from .config import config
from .integrations.aecc import MODE_REGS, OTHER_SLOTS, SLOT, AeccClient, command, parse_energy_parameter, time_slot

POWER_W = 300
READ_ONLY = ("3023", "3024", "3039")  # grenzen van de batterij: alleen tonen


class Trial:
    def __init__(self, client: AeccClient, minute: float = 60.0, poll: float = 5.0) -> None:
        self.client, self.minute, self.poll = client, minute, poll
        self.ok: dict[str, bool] = {}

    async def watch(self, minutes: float, done) -> bool:
        """Kijkt tot `done(waarden)` twee keer achter elkaar klopt, of tot de tijd om is."""
        end, hits = time.monotonic() + minutes * self.minute, 0
        while time.monotonic() < end:
            v = parse_energy_parameter(await self.client.get("EnergyParameter"), config.grid_invert)
            hits = hits + 1 if done(v) else 0
            if hits >= 2:
                return True
            await asyncio.sleep(self.poll)
        return False

    def report(self, name: str, ok: bool, good: str, bad: str) -> None:
        self.ok[name] = ok
        print(f"{'OK    ' if ok else 'LET OP'}  {good if ok else bad}")

    async def run(self) -> dict[str, bool]:
        raw = await self.client.get("EnergyParameter")
        field7 = 5 if raw.get("Storage_list") else 4
        now = time.time()
        slot, until = time_slot(POWER_W, now, now + 3 * self.minute, field7)
        print(f"\n1. Laden met {POWER_W} W, tijdvak {slot.split(',')[1]} tot {slot.split(',')[2]}")
        await self.client.write_registers(command("charge", slot=slot, clear=True))
        self.report("laden", await self.watch(2, lambda v: v["battery_ac_w"] < -POWER_W / 2),
                    "de batterij laadt", "de batterij laadt niet (vol, of zijn klok loopt niet gelijk)")
        if self.ok["laden"]:
            print("2. Wachten tot het tijdvak voorbij is, zonder nieuwe opdracht")
            await asyncio.sleep(max(0.0, until - time.time()))
            self.report("stopt vanzelf", await self.watch(3, lambda v: abs(v["battery_ac_w"]) < 60),
                        "het laden stopt vanzelf", "het laden loopt door; gebruik BATTERY_CONTROL=1 dan niet")
        print("3. Niets doen")
        await self.client.write_registers(command("hold"))
        self.report("bewaren", await self.watch(1.5, lambda v: abs(v["battery_ac_w"]) < 60),
                    "de batterij staat stil", "de batterij blijft laden of leveren")
        print("4. Zichzelf laten regelen")
        await self.client.write_registers(command("auto"))
        self.report("zelf regelen", await self.watch(
            2, lambda v: v["grid_w"] is not None and abs(v["battery_ac_w"]) > 60 and abs(v["grid_w"]) < 150),
            "de batterij houdt de meter rond nul",
            "niet te zien; dat kan kloppen als het huis meer vraagt dan de batterij mag leveren, of als hij leeg is")
        return self.ok


async def main(args: list[str]) -> int:
    if config.battery_host:
        print("BATTERY_HOST is ingevuld: de app houdt de verbinding vast. Maak die regel eerst leeg.")
        return 1
    hosts = [a for a in args if not a.startswith("-")]
    if not hosts:
        print("Geef het adres van de batterij op: python -m app.testbattery <ip> [--ja]")
        return 1
    client = AeccClient(hosts[0], config.battery_port)
    regs = [*MODE_REGS, SLOT, *OTHER_SLOTS]
    try:
        before = await client.read_registers([*regs, *READ_ONLY])
        vals = parse_energy_parameter(await client.get("EnergyParameter"), config.grid_invert)
        print(f"Laadniveau {vals['soc']}%, vermogen {vals['battery_ac_w']} W, meter {vals['grid_w']} W")
        print("Instellingen: " + ", ".join(f"{k}={v}" for k, v in sorted(before.items()) if k not in OTHER_SLOTS))
        if "--ja" not in args:
            print("\nEr is niets gestuurd. Zet --ja erachter voor de proef.")
            return 0
        missing = [r for r in (*MODE_REGS, SLOT) if r not in before]
        if missing:
            print(f"LET OP  register {', '.join(missing)} is niet te lezen, dus ook niet terug te zetten. We stoppen.")
            return 1
        Path(config.data_dir, "batterij_voor_proef.json").write_text(json.dumps(before, indent=1))
        trial = Trial(client)
        try:
            await trial.run()
        finally:
            await restore(client, {r: before[r] for r in regs if r in before})
        return 0 if all(trial.ok.values()) else 2
    except (OSError, ValueError, asyncio.TimeoutError) as exc:
        print(f"LET OP  gestopt: {exc or type(exc).__name__}")
        return 1
    finally:
        await client.close()


async def restore(client: AeccClient, before: dict[str, str]) -> None:
    for attempt in range(5):
        try:
            await client.write_registers(before)
            print("\nDe oude instellingen staan er weer in.")
            return
        except (OSError, ValueError, asyncio.TimeoutError) as exc:
            print(f"Terugzetten lukte nog niet: {exc or type(exc).__name__}")
            await asyncio.sleep(5 * (attempt + 1))
    print("LET OP  terugzetten is niet gelukt. Kies in de app van de batterij weer de oude stand.")


if __name__ == "__main__":
    sys.exit(asyncio.run(main(sys.argv[1:])))
