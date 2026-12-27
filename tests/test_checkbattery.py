import asyncio
import json
import os
import tempfile

os.environ.setdefault("DATA_DIR", tempfile.mkdtemp())

from app import checkbattery
from app.checkbattery import find, hosts_near, main, verdict

ANSWER = {
    "Storage_list": [{"BatterySoc": 55}],
    "SSumInfoList": {"MeterTotalActivePower": -320, "AverageBatteryAverageSOC": 55, "TotalGridOutputPower": -1200,
                     "TotalPVPower": 0, "TotalBackUpPower": 0},
}


def test_hosts_near():
    hosts = hosts_near("192.168.7.5")
    assert len(hosts) == 253 and "192.168.7.1" in hosts and "192.168.7.5" not in hosts
    assert hosts_near("192.168.7.5:8080") == hosts
    assert hosts_near("") == hosts_near("8.8.8.8") == hosts_near("127.0.0.1") == hosts_near("meter.local") == []


def test_verdict():
    batt = {"soc": 55.0, "battery_w": 1200.0, "battery_ac_w": -1200.0, "grid_w": -320.0}
    good = "\n".join(verdict(batt, {"grid_w": -300, "solar_inverter_w": 2000}))
    assert "LET OP" not in good and "55%" in good and "laadt (1200 W)" in good and "gebruikt 500 W" in good
    swapped = "\n".join(verdict({**batt, "grid_w": 900.0}, {"grid_w": -900, "solar_inverter_w": 2600}))
    assert "omgewisseld" in swapped
    # verkeerd teken van de batterij: het huis zou dan stroom opwekken
    wrong = "\n".join(verdict(batt, {"grid_w": 100, "solar_inverter_w": 0}))
    assert "teken staat dan verkeerd" in wrong
    assert "onbekend" in "\n".join(verdict(batt, {}))
    assert "kan niet kloppen" in "\n".join(verdict({**batt, "soc": None}, {}))


def _serve(answer):
    async def handle(reader, writer):
        try:
            while line := await reader.readline():
                req = json.loads(line)
                assert "Set" not in req  # alleen lezen
                writer.write(json.dumps({**answer, "SerialNumber": req["SerialNumber"]}).encode())
                await writer.drain()
        finally:
            writer.close()

    return asyncio.start_server(handle, "127.0.0.1", 0)


def test_finds_battery_and_skips_other_devices():
    async def scenario(answer):
        async with await _serve(answer) as server:
            return await find(["127.0.0.1"], server.sockets[0].getsockname()[1])

    found = asyncio.run(scenario(ANSWER))
    assert [h for h, _ in found] == ["127.0.0.1"] and found[0][1]["battery_w"] == 1200
    assert asyncio.run(scenario({"iets": "anders"})) == []


def test_uses_the_app_when_battery_is_configured(monkeypatch, capsys):
    live = {"now": {"grid_w": 100, "solar_inverter_w": 0, "solar_battery_w": 0, "soc": 40, "battery_w": -500},
            "sources": {"battery": {"online": True}}}
    monkeypatch.setattr(checkbattery, "app_live", lambda: live)
    monkeypatch.setattr(checkbattery.config, "battery_host", "192.168.7.9")

    async def never(*_):
        raise AssertionError("de batterij kan maar één verbinding aan")

    monkeypatch.setattr(checkbattery, "find", never)
    asyncio.run(main([]))
    out = capsys.readouterr().out
    assert "40%" in out and "levert (500 W)" in out and "gebruikt 600 W" in out and "LET OP" not in out
    live["sources"]["battery"] = {"online": False, "error": "TimeoutError: "}
    asyncio.run(main([]))
    assert "geen verbinding met de batterij" in capsys.readouterr().out


def test_no_battery_found(monkeypatch, capsys):
    monkeypatch.setattr(checkbattery, "app_live", lambda: {})
    monkeypatch.setattr(checkbattery.config, "battery_host", "")
    monkeypatch.setattr(checkbattery.config, "p1_host", "")
    asyncio.run(main([]))
    assert "Geef het adres" in capsys.readouterr().out
