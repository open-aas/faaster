"""
Contract of IDatabase run on every HDA backend: SQLite always, TimescaleDB when Docker or
FAASTER_TEST_TIMESCALE_URL is available. Backend-specific behaviour lives in
test_hda_timescale.py and test_hda_sqlite.py.
"""
from datetime import datetime, timedelta, timezone

import pytest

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
