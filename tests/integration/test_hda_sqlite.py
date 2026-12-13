"""SQLite-specific behaviour of SqliteDatabase: URL, file setup, metadata and time conversion."""
import sqlite3
import threading
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from faaster.hda.buffer import WindowResult
from faaster.hda.policies import HDAFunction, extract_policy
from faaster.hda.storage import HDAStorage
from faaster.infra.database_sqlite import (
    database_path,
    SqliteDatabase,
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


async def test_storage_writes_and_reads_history_through_sqlite(tmp_path):
    """HDAStorage end to end on SQLite: OPC UA DataValues in, HistoryRead (raw) out."""
    registry = NodeRegistry()
    hda = HDAStorage(db=SqliteDatabase(path=tmp_path / "hda.db"), registry=registry, clock=Clock(at(20)))
    await hda.init()  # connects the database, as in production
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
        await hda.stop()


# -----------------------------------------------------------------------------
# Sample mode levels
# -----------------------------------------------------------------------------

def sample_policy(levels):
    return extract_policy([ext("faaster:hda:levels", levels)])


def tables(path):
    conn = sqlite3.connect(path)
    try:
        return {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    finally:
        conn.close()


def materialized_until(path, level):
    conn = sqlite3.connect(path)
    try:
        return conn.execute(
            "SELECT materialized_until FROM faaster_aggregates WHERE view_name = ?", (f"{TABLE}_{level}",)
        ).fetchone()[0]
    finally:
        conn.close()


START = datetime(2026, 12, 12, 10, 0, tzinfo=timezone.utc)


async def insert_minutes(db, minutes, offset=0):
    for minute in range(minutes):
        await db.insert(TABLE, float(minute + offset), START + timedelta(minutes=minute), 11)


async def test_levels_follow_the_policy_across_starts(sqlite_db, tmp_path):
    db_file = tmp_path / "hda.db"
    await create(sqlite_db, sample_policy("1min,1hour"))
    assert {f"{TABLE}_1min", f"{TABLE}_1hour"} <= tables(db_file)

    await insert_minutes(sqlite_db, 3)
    await sqlite_db.materialize(now=START + timedelta(hours=2), force=True)
    await create(sqlite_db, sample_policy("1min,1day"))  # 1hour removed, 1day added, 1min kept

    names = tables(db_file)
    assert f"{TABLE}_1hour" not in names
    assert f"{TABLE}_1day" in names
    assert materialized_until(db_file, "1min") is not None   # kept with its data
    assert materialized_until(db_file, "1day") is None       # new: backfilled by the materializer

    await create(sqlite_db, None)
    assert not any(name.startswith(f"{TABLE}_") for name in tables(db_file))


async def test_materializer_closes_only_complete_buckets(sqlite_db, tmp_path):
    await create(sqlite_db, sample_policy("1min"))
    await insert_minutes(sqlite_db, 5)

    # 10:05:30 - end_offset (1 min) -> buckets up to 10:04 are complete
    await sqlite_db.materialize(now=START + timedelta(minutes=5, seconds=30), force=True)
    assert materialized_until(tmp_path / "hda.db", "1min") == to_micros(START + timedelta(minutes=4))

    rows = await sqlite_db.query(TABLE, START, START + timedelta(hours=1), 10, level="1min")
    assert [r["avg_value"] for r in rows] == [0.0, 1.0, 2.0, 3.0, 4.0]  # 10:04 computed live


async def test_late_samples_inside_the_refresh_window_are_rematerialized(sqlite_db):
    await create(sqlite_db, sample_policy("1min"))
    await insert_minutes(sqlite_db, 5)
    now = START + timedelta(minutes=6)
    await sqlite_db.materialize(now=now, force=True)

    await sqlite_db.insert(TABLE, 10.0, START + timedelta(minutes=2, seconds=30), 11)  # late sample
    await sqlite_db.materialize(now=now, force=True)

    [bucket] = await sqlite_db.query(
        TABLE, START + timedelta(minutes=2), START + timedelta(minutes=2), 10, level="1min"
    )
    assert (bucket["avg_value"], bucket["sample_count"]) == (6.0, 2)


async def test_materializer_respects_each_level_schedule(sqlite_db, tmp_path):
    await create(sqlite_db, sample_policy("1min,1hour"))
    await insert_minutes(sqlite_db, 3)
    await sqlite_db.materialize(now=START + timedelta(hours=3))
    first = materialized_until(tmp_path / "hda.db", "1hour")

    await insert_minutes(sqlite_db, 3)
    # 1hour runs every hour: 10 minutes later it is skipped, 1min runs
    await sqlite_db.materialize(now=START + timedelta(hours=3, minutes=10))
    assert materialized_until(tmp_path / "hda.db", "1hour") == first
    assert materialized_until(tmp_path / "hda.db", "1min") == to_micros(START + timedelta(hours=3, minutes=9))


async def test_restart_keeps_materialized_levels(tmp_path):
    db = SqliteDatabase(path=tmp_path / "hda.db")
    await db.connect()
    await create(db, sample_policy("1min"))
    await insert_minutes(db, 3)
    await db.materialize(now=START + timedelta(hours=1), force=True)
    await db.disconnect()

    await db.connect()
    await create(db, sample_policy("1min"))
    rows = await db.query(TABLE, START, START + timedelta(hours=1), 10, level="1min")
    await db.disconnect()
    assert [r["avg_value"] for r in rows] == [0.0, 1.0, 2.0]


# -----------------------------------------------------------------------------
# Retention
# -----------------------------------------------------------------------------

async def test_retention_deletes_expired_raw_and_keeps_levels(sqlite_db):
    policy = extract_policy([
        ext("faaster:hda:levels", "1min"),
        ext("faaster:hda:retention:raw", "7 days"),
        ext("faaster:hda:retention:1min", "1 year"),
    ])
    await create(sqlite_db, policy)
    now = START + timedelta(days=10)
    await sqlite_db.insert(TABLE, 1.0, START, 11)                      # 10 days old
    await sqlite_db.insert(TABLE, 2.0, now - timedelta(days=1), 11)    # 1 day old
    await sqlite_db.materialize(now=now, force=True)

    await sqlite_db.apply_retention(now)

    assert values_of(await sqlite_db.query(TABLE, None, None, 10)) == [2.0]
    minutes = await sqlite_db.query(TABLE, None, None, 10, level="1min")
    assert [r["avg_value"] for r in minutes] == [1.0, 2.0]   # the old bucket outlives its raw data


async def test_retention_on_levels(sqlite_db):
    policy = extract_policy([
        ext("faaster:hda:levels", "1min"),
        ext("faaster:hda:retention:raw", "1 day"),
        ext("faaster:hda:retention:1min", "7 days"),
    ])
    await create(sqlite_db, policy)
    now = START + timedelta(days=10)
    await sqlite_db.insert(TABLE, 1.0, START, 11)
    await sqlite_db.materialize(now=now, force=True)

    await sqlite_db.apply_retention(now)

    assert await sqlite_db.query(TABLE, None, None, 10, level="1min") == []


async def test_no_policy_keeps_raw_forever(sqlite_db):
    await create(sqlite_db, extract_policy([
        ext("faaster:hda:levels", "1min"),
        ext("faaster:hda:retention:raw", "1 day"),
    ]))
    await create(sqlite_db, None)  # policy removed: retention goes with it
    await sqlite_db.insert(TABLE, 1.0, START, 11)

    await sqlite_db.apply_retention(START + timedelta(days=3650))

    assert values_of(await sqlite_db.query(TABLE, None, None, 10)) == [1.0]


async def test_retention_on_aggregate_windows(sqlite_db):
    policy = extract_policy([
        ext("faaster:hda:mode", "aggregate"),
        ext("faaster:hda:window", "15min"),
        ext("faaster:hda:function", "sum"),
        ext("faaster:hda:retention", "1 month"),
    ])
    await create(sqlite_db, policy)
    now = START + timedelta(days=40)
    for bucket in (START, now - timedelta(days=1)):
        await sqlite_db.insert_aggregate(
            TABLE, WindowResult(bucket=bucket, value=1.0, sample_count=1, last_timestamp=bucket),
            "15min", HDAFunction.sum,
        )

    await sqlite_db.apply_retention(now)

    rows = await sqlite_db.query_aggregate(TABLE, None, None, 10, window="15min", function=HDAFunction.sum)
    assert [r["bucket"] for r in rows] == [now - timedelta(days=1)]


def values_of(rows):
    return [row["value"] for row in rows]
