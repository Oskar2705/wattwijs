"""Elke nacht een back-up van de metingen, in DATA_DIR/backup.

Een kopie van de database via SQLite zelf, dus veilig terwijl de app doorschrijft. Het bestand is
gecontroleerd en ingepakt (gzip). De laatste BACKUP_KEEP_DAYS dagen blijven staan. De kopie staat op
dezelfde schijf: haal hem ook ergens anders op (zie README, "Backup").
Sleutels en wachtwoordbestanden (tado, meldingen) zitten er niet in.
"""

from __future__ import annotations

import asyncio
import gzip
import logging
import os
import re
import shutil
import sqlite3
from contextlib import closing
from datetime import date, datetime
from pathlib import Path

from .config import config

log = logging.getLogger(__name__)

HOUR = 3  # lokale tijd; stond de app toen uit, dan gebeurt het zodra hij weer draait
CHECK_S = 10 * 60
RETRY_S = 3600
SPARE_BYTES = 200 * 1024 * 1024  # zoveel moet er vrij blijven: een volle kaart legt de hele app stil
NAME = re.compile(r"energie-\d{4}-\d{2}-\d{2}\.sqlite\.gz")


def folder() -> Path:
    return Path(config.data_dir) / "backup"


def path_for(day: date) -> Path:
    return folder() / f"energie-{day.isoformat()}.sqlite.gz"


def make(day: date) -> Path:
    """Maak de back-up van vandaag. Pas als alles klopt krijgt het bestand zijn echte naam."""
    source = Path(config.data_dir) / "energie.sqlite"
    folder().mkdir(parents=True, exist_ok=True)
    copy, packed, target = folder() / "bezig.sqlite", folder() / "bezig.gz", path_for(day)
    wal = Path(f"{source}-wal")
    size = source.stat().st_size + (wal.stat().st_size if wal.exists() else 0)
    if shutil.disk_usage(folder()).free < 2 * size + SPARE_BYTES:
        raise OSError("te weinig vrije ruimte op de schijf")
    try:
        copy.unlink(missing_ok=True)
        with closing(sqlite3.connect(source)) as src, closing(sqlite3.connect(copy)) as dst:
            src.backup(dst)
            dst.execute("PRAGMA journal_mode=DELETE")  # één los bestand, zonder -wal ernaast
            result = dst.execute("PRAGMA quick_check").fetchone()[0]
        if result != "ok":
            raise sqlite3.DatabaseError(f"de kopie is beschadigd: {result}")
        with open(copy, "rb") as f, gzip.open(packed, "wb", compresslevel=6) as z:
            shutil.copyfileobj(f, z, 1024 * 1024)
        with open(packed, "rb") as f:
            os.fsync(f.fileno())
        os.replace(packed, target)
    finally:
        copy.unlink(missing_ok=True)
        packed.unlink(missing_ok=True)
    prune()
    return target


def prune() -> None:
    """Bewaar de nieuwste back-ups; andere bestanden in de map blijven staan."""
    files = sorted(p for p in folder().iterdir() if NAME.fullmatch(p.name))
    for p in files[: -config.backup_keep_days]:
        p.unlink()


async def run() -> None:
    from . import push

    reported: date | None = None
    await asyncio.sleep(60)  # eerst de app zelf laten opstarten
    while True:
        wait = CHECK_S
        now = datetime.now(config.tz)
        if now.hour >= HOUR and not path_for(now.date()).exists():
            try:
                p = await asyncio.to_thread(make, now.date())
                log.info("Back-up gemaakt: %s (%.1f MB)", p.name, p.stat().st_size / 1e6)
            except Exception as exc:  # noqa: BLE001
                log.exception("Back-up maken mislukt")
                wait = RETRY_S
                if reported != now.date():
                    reported = now.date()
                    await push.broadcast("tech", "Back-up maken lukte niet", f"De metingen van vannacht zijn niet gekopieerd: {exc}.")
        await asyncio.sleep(wait)
