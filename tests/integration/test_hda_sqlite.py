"""SQLite-specific behaviour of SqliteDatabase: URL, file setup, metadata and time conversion."""
import sqlite3
import threading
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from faaster.hda.policies import extract_policy
from faaster.hda.storage import HDAStorage
from faaster.infra.database_sqlite import (
    database_path,
    from_micros,
    to_micros,
)
from faaster.parser.node_registry import NodeRegistry
from tests.unit.test_hda_storage import Clock, at, node_id, register, sample

from .test_hda_backends import TABLE, create


def ext(name, value):
    return SimpleNamespace(name=name, value=value)


@pytest.mark.parametrize("url, path", [
    ("sqlite:///var/lib/faaster/hda.db", "/var/lib/faaster/hda.db"),
    ("SQLITE:///tmp/x.db", "/tmp/x.db"),
    ("sqlite://relative/hda.db", "relative/hda.db"),
])
def test_database_path(url, path):
    assert str(database_path(url)) == path


@pytest.mark.parametrize("url", ["postgresql://localhost", "sqlite://", "sqlite:///"])
def test_database_path_rejects(url):
    with pytest.raises(ValueError):
        database_path(url)


def test_micros_round_trip():
    stamp = datetime(2026, 12, 12, 10, 30, 15, 987654, tzinfo=timezone.utc)
    assert from_micros(to_micros(stamp)) == stamp
    assert to_micros(datetime(1970, 1, 1, tzinfo=timezone.utc)) == 0
    # naive is UTC, other offsets are converted
    assert to_micros(stamp.replace(tzinfo=None)) == to_micros(stamp)
    assert to_micros(stamp.astimezone(timezone(timedelta(hours=-4)))) == to_micros(stamp)


async def test_file_is_in_wal_mode(sqlite_db, tmp_path):
    await create(sqlite_db)
    conn = sqlite3.connect(tmp_path / "hda.db")
    try:
        assert conn.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
    finally:
        conn.close()


async def test_metadata_follows_the_policy(sqlite_db, tmp_path):
    policy = extract_policy([
        ext("faaster:hda:levels", "1min,1hour"),
        ext("faaster:hda:retention:raw", "7 days"),
    ])
    await create(sqlite_db, policy)
    await create(sqlite_db, None)  # policy removed on a later start

    conn = sqlite3.connect(tmp_path / "hda.db")
    try:
        row = conn.execute(
            "SELECT hda_mode, hda_levels, hda_retention, updated_at FROM faaster_nodes WHERE table_name = ?",
            (TABLE,),
        ).fetchone()
    finally:
        conn.close()
    assert row[:3] == (None, None, None)
    assert row[3] is not None


async def test_calls_run_in_one_dedicated_thread(sqlite_db):
    names = {await sqlite_db._run(lambda: threading.current_thread().name) for _ in range(5)}
    assert len(names) == 1
    assert names.pop().startswith("faaster-sqlite")


async def test_aggregate_mode_is_not_implemented_yet(sqlite_db):
    policy = extract_policy([
        ext("faaster:hda:mode", "aggregate"),
        ext("faaster:hda:window", "15min"),
        ext("faaster:hda:function", "mean"),
    ])
    with pytest.raises(NotImplementedError):
        await create(sqlite_db, policy)


async def test_storage_writes_and_reads_history_through_sqlite(sqlite_db):
    """HDAStorage end to end on SQLite: OPC UA DataValues in, HistoryRead (raw) out."""
    registry = NodeRegistry()
    hda = HDAStorage(db=sqlite_db, registry=registry, clock=Clock(at(20)))
    await hda.init()
    try:
        plain = register(registry, "Plain")
        await hda.new_historized_node(node_id(plain), period=None)
        for minute in range(5):
            await hda.save_node_value(node_id(plain), sample(float(minute), at(minute)))
        await hda.drain()

        data_values, cont = await hda.read_node_history(node_id(plain), at(1), at(3), 0)
        assert [dv.Value.Value for dv in data_values] == [1.0, 2.0, 3.0]
        assert [dv.SourceTimestamp for dv in data_values] == [at(1), at(2), at(3)]
        assert cont is None
    finally:
        for task in [*hda._tasks, hda._writer]:
            task.cancel()
