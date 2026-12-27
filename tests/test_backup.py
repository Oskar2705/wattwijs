import asyncio
import gzip
import sqlite3
from datetime import date, datetime

import pytest

from app import backup, push
from app.config import config
from app.db import DB


@pytest.fixture
def data(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "data_dir", str(tmp_path))
    db = DB(str(tmp_path / "energie.sqlite"))
    db.set_kv("proef", "1")
    yield db
    db.conn.close()


def test_backup_holds_recent_writes_and_can_be_restored(data, tmp_path):
    p = backup.make(date(2026, 12, 28))  # de app heeft de database nog open, met verse regels in de -wal
    assert p.name == "energie-2026-12-28.sqlite.gz"
    assert [x.name for x in p.parent.iterdir()] == [p.name]  # geen losse tussenbestanden
    back = tmp_path / "terug.sqlite"
    back.write_bytes(gzip.decompress(p.read_bytes()))
    conn = sqlite3.connect(back)
    assert conn.execute("SELECT v FROM kv WHERE k='proef'").fetchone()[0] == "1"
    conn.close()


def test_keeps_the_newest_and_leaves_other_files(data, monkeypatch):
    monkeypatch.setattr(config, "backup_keep_days", 2)
    backup.folder().mkdir()
    (backup.folder() / "eigen-kopie.sqlite").write_text("x")
    for d in (26, 27, 28):
        backup.make(date(2026, 12, d))
    assert sorted(p.name for p in backup.folder().iterdir()) == [
        "eigen-kopie.sqlite", "energie-2026-12-27.sqlite.gz", "energie-2026-12-28.sqlite.gz"]


def test_full_disk_makes_no_backup(data, monkeypatch):
    monkeypatch.setattr(backup, "SPARE_BYTES", 10**18)
    with pytest.raises(OSError, match="vrije ruimte"):
        backup.make(date(2026, 12, 28))
    assert list(backup.folder().iterdir()) == []


@pytest.mark.parametrize("hour,made", [(2, 0), (3, 1), (14, 1)])
def test_runs_once_after_three(data, monkeypatch, hour, made):
    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime(2026, 12, 28, hour, 5, tzinfo=tz)

    calls, sleeps, real = [], [], backup.make

    async def sleep(s):
        sleeps.append(s)
        if len(sleeps) == 4:
            raise asyncio.CancelledError

    monkeypatch.setattr(backup, "datetime", Clock)
    monkeypatch.setattr(backup, "make", lambda d: calls.append(d) or real(d))
    monkeypatch.setattr(backup.asyncio, "sleep", sleep)
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(backup.run())
    assert len(calls) == made


def test_failure_is_reported_once_and_retried(data, monkeypatch):
    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime(2026, 12, 28, 4, 0, tzinfo=tz)

    sent, sleeps = [], []

    async def broadcast(kind, title, body, **kw):
        sent.append((kind, body))

    async def sleep(s):
        sleeps.append(s)
        if len(sleeps) == 4:
            raise asyncio.CancelledError

    def fail(d):
        raise OSError("te weinig vrije ruimte op de schijf")

    monkeypatch.setattr(backup, "datetime", Clock)
    monkeypatch.setattr(backup, "make", fail)
    monkeypatch.setattr(backup.asyncio, "sleep", sleep)
    monkeypatch.setattr(push, "broadcast", broadcast)
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(backup.run())
    assert sleeps[1:] == [backup.RETRY_S] * 3
    assert len(sent) == 1 and sent[0][0] == "tech" and "vrije ruimte" in sent[0][1]
