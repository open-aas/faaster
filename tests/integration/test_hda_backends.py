"""
Contract of IDatabase run on every HDA backend: SQLite always, TimescaleDB when Docker or
FAASTER_TEST_TIMESCALE_URL is available. Backend-specific behaviour lives in
test_hda_timescale.py and test_hda_sqlite.py.
"""
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from faaster.hda.buffer import WindowResult
from faaster.hda.policies import HDAFunction, extract_policy

TABLE = "0f3a9c1d2e4b5a6978c0d1e2f3a4b5c6"  # like build_table_name: md5, may start with a digit
DOUBLE = 11


@pytest.fixture(params=["sqlite", "timescaledb"])
def hda_db(request):
    if request.param == "sqlite":
        return request.getfixturevalue("sqlite_db")
    return request.getfixturevalue("timescale_db")


async def create(db, policy=None, table=TABLE):
    await db.create_node_table(
        table_name=table,
        index=f"urn:sm::{table}",
        id_short="Voltage",
        submodel="Energy",
        submodel_id="urn:sm",
        path="Energy/Voltage/Value",
        semantic_id=None,
        policy=policy,
    )


def hour_ago() -> datetime:
    now = datetime.now(timezone.utc).replace(minute=0, second=0, microsecond=0)
    return now - timedelta(hours=2)


def values(rows):
    return [row["value"] for row in rows]


async def test_query_ranges_and_order(hda_db):
    await create(hda_db)
    start = hour_ago()
    for second in range(5):
        await hda_db.insert(TABLE, float(second), start + timedelta(seconds=second), DOUBLE)

    assert values(await hda_db.query(TABLE, start + timedelta(seconds=3), None, 10)) == [3.0, 4.0]
    assert values(await hda_db.query(TABLE, None, start + timedelta(seconds=1), 10, reverse=True)) == [1.0, 0.0]
    assert values(await hda_db.query(TABLE, start, start + timedelta(seconds=4), 2, reverse=True)) == [4.0, 3.0]
    assert values(await hda_db.query(TABLE, None, None, 10)) == [0.0, 1.0, 2.0, 3.0, 4.0]


async def test_row_keeps_timestamp_value_and_type(hda_db):
    await create(hda_db)
    stamp = hour_ago() + timedelta(microseconds=123456)
    await hda_db.insert(TABLE, 7, stamp, DOUBLE)

    [row] = await hda_db.query(TABLE, None, None, 10)
    assert row["source_timestamp"] == stamp
    assert row["source_timestamp"].utcoffset() == timedelta(0)
    assert row["value"] == 7.0
    assert row["variant_type"] == DOUBLE


async def test_duplicate_timestamps_are_kept(hda_db):
    await create(hda_db)
    stamp = hour_ago()
    await hda_db.insert(TABLE, 1.0, stamp, DOUBLE)
    await hda_db.insert(TABLE, 2.0, stamp, DOUBLE)

    assert sorted(values(await hda_db.query(TABLE, None, None, 10))) == [1.0, 2.0]


async def test_restart_keeps_table_and_data(hda_db):
    await create(hda_db)
    start = hour_ago()
    await hda_db.insert(TABLE, 1.0, start, DOUBLE)

    await hda_db.disconnect()
    await hda_db.connect()
    await create(hda_db)

    assert values(await hda_db.query(TABLE, None, None, 10)) == [1.0]


# -----------------------------------------------------------------------------
# Sample mode levels
# -----------------------------------------------------------------------------

def sample_policy(levels="1min,1hour"):
    return extract_policy([SimpleNamespace(name="faaster:hda:levels", value=levels)])


async def settle(db):
    """Materialize everything: SQLite materializer pass, TimescaleDB backfills."""
    if hasattr(db, "materialize"):
        await db.materialize(force=True)
    else:
        await db.wait_backfills()


async def insert_two_minutes(db, start):
    """Values 0..119, one per second."""
    for second in range(120):
        await db.insert(TABLE, float(second), start + timedelta(seconds=second), DOUBLE)


async def test_levels_are_exact_aggregates_of_raw_data(hda_db):
    await create(hda_db)
    start = hour_ago()
    await insert_two_minutes(hda_db, start)
    await create(hda_db, sample_policy())

    async def check():
        minutes = await hda_db.query(TABLE, start, start + timedelta(hours=1), 10, level="1min")
        assert [(r["bucket"], r["avg_value"], r["max_value"], r["min_value"], r["sample_count"]) for r in minutes] == [
            (start, 29.5, 59.0, 0.0, 60),
            (start + timedelta(minutes=1), 89.5, 119.0, 60.0, 60),
        ]
        assert minutes[0]["stddev_value"] == pytest.approx(17.4642491965729)  # sqrt(305)
        [hour] = await hda_db.query(TABLE, start, start + timedelta(hours=1), 10, level="1hour")
        # real max/min/count, not those of the per-minute averages
        assert (hour["avg_value"], hour["max_value"], hour["min_value"], hour["sample_count"]) == (59.5, 119.0, 0.0, 120)

    await check()          # live and/or materialized
    await settle(hda_db)
    await check()          # whole history materialized


async def test_level_query_order_and_limit(hda_db):
    await create(hda_db, sample_policy("1min"))
    start = hour_ago()
    for minute in range(4):
        await hda_db.insert(TABLE, float(minute), start + timedelta(minutes=minute), DOUBLE)
    await settle(hda_db)

    rows = await hda_db.query(TABLE, start, start + timedelta(minutes=10), 2, level="1min", reverse=True)
    assert [r["avg_value"] for r in rows] == [3.0, 2.0]
    assert rows[0]["stddev_value"] is None  # a single sample


# -----------------------------------------------------------------------------
# Aggregate mode
# -----------------------------------------------------------------------------

def aggregate_policy(function="mean", window="15min"):
    return extract_policy([
        SimpleNamespace(name="faaster:hda:mode", value="aggregate"),
        SimpleNamespace(name="faaster:hda:window", value=window),
        SimpleNamespace(name="faaster:hda:function", value=function),
    ])


def window(bucket, value, count, last):
    return WindowResult(bucket=bucket, value=value, sample_count=count, last_timestamp=last)


@pytest.mark.parametrize("function, merged", [
    (HDAFunction.mean, 4.0),    # (2.0 * 1 + 5.0 * 2) / 3
    (HDAFunction.sum, 7.0),
    (HDAFunction.max, 5.0),
    (HDAFunction.min, 2.0),
    (HDAFunction.last, 2.0),    # the first write holds the most recent sample
])
async def test_late_window_is_merged(hda_db, function, merged):
    await create(hda_db, aggregate_policy(function.value))
    bucket = hour_ago()

    await hda_db.insert_aggregate(TABLE, window(bucket, 2.0, 1, bucket + timedelta(minutes=14)), "15min", function)
    await hda_db.insert_aggregate(TABLE, window(bucket, 5.0, 2, bucket + timedelta(minutes=3)), "15min", function)

    [row] = await hda_db.query_aggregate(
        TABLE, bucket, bucket + timedelta(hours=1), 10, window="15min", function=function
    )
    assert row["value"] == pytest.approx(merged)
    assert row["sample_count"] == 3
    assert row["last_timestamp"] == bucket + timedelta(minutes=14)


async def test_aggregate_mode_keeps_one_row_per_window_and_function(hda_db):
    await create(hda_db, aggregate_policy("sum"))
    bucket = hour_ago()
    later = bucket + timedelta(minutes=15)

    await hda_db.insert_aggregate(TABLE, window(bucket, 1.0, 1, bucket), "15min", HDAFunction.sum)
    await hda_db.insert_aggregate(TABLE, window(later, 2.0, 1, later), "15min", HDAFunction.sum)
    await hda_db.insert_aggregate(TABLE, window(bucket, 9.0, 1, bucket), "15min", HDAFunction.max)

    rows = await hda_db.query_aggregate(
        TABLE, None, later, 10, window="15min", function=HDAFunction.sum, reverse=True
    )
    assert [(row["bucket"], row["value"]) for row in rows] == [(later, 2.0), (bucket, 1.0)]


async def test_mode_switch_keeps_the_other_mode_data(hda_db):
    await create(hda_db)
    start = hour_ago()
    await insert_two_minutes(hda_db, start)
    await create(hda_db, sample_policy("1min"))
    bucket = start.replace(minute=0)

    await create(hda_db, aggregate_policy())
    await hda_db.insert_aggregate(TABLE, window(bucket, 1.0, 1, bucket), "15min", HDAFunction.mean)
    await create(hda_db, sample_policy("1min"))
    await create(hda_db, aggregate_policy())

    assert len(await hda_db.query(TABLE, start, start + timedelta(hours=1), 1000)) == 120
    minutes = await hda_db.query(TABLE, start, start + timedelta(hours=1), 10, level="1min")
    assert [r["sample_count"] for r in minutes] == [60, 60]
    windows = await hda_db.query_aggregate(
        TABLE, None, None, 10, window="15min", function=HDAFunction.mean
    )
    assert [r["value"] for r in windows] == [1.0]
