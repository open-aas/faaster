"""
HDA backend on SQLite, for edge gateways (Raspberry Pi and similar) without a TimescaleDB.

Same tables and columns as TimescaleDatabase; timestamps are INTEGER microseconds since the Unix
epoch (UTC). One connection lives in one dedicated thread: every call runs there, so SQLite is
used single-threaded and the event loop never blocks on disk I/O.

Sample-mode levels replace TimescaleDB's continuous aggregates: one table per level
("{table}_{level}") holds sum, sum of squares, max, min and count per bucket, always computed from
the raw table. A materializer task fills complete buckets on each level's schedule and re-reads
the recent refresh window (LEVEL_REFRESH.start_offset) to pick up late samples. A query joins the
materialized buckets with buckets computed live from raw data after faaster_aggregates.
materialized_until, like a real-time continuous aggregate (materialized_only = false).

Retention replaces TimescaleDB's retention policies: once an hour, rows older than the retention
of their table (raw, each level, the aggregate table) are deleted. Months count 30 days and years
365 (retention_seconds). Deleted pages are reused by SQLite; the file does not shrink.

Aggregate mode writes one row per window into "{table}_agg", merged with the row already stored
for that window by the same rules as TimescaleDatabase.
"""
import asyncio
import hashlib
import math
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple, TypeVar

from faaster.hda.buffer import WindowResult
from faaster.hda.policies import (
    LEVEL_REFRESH, WINDOW_SECONDS, AggregationPolicy, HDAFunction, retention_seconds, retention_text,
)
from faaster.interfaces.idatabase import IDatabase
from faaster.log import get_logger

logger = get_logger(__name__)

T = TypeVar("T")

_EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)
_MICROSECOND = timedelta(microseconds=1)

_URL_PREFIX = "sqlite://"

# how often the materializer wakes up; each level still runs on its own schedule_interval
_MATERIALIZER_TICK = 30.0

# how often expired rows are deleted
_RETENTION_INTERVAL = timedelta(hours=1)

# backfill and catch-up run in slices of about one day of raw data per transaction, so
# inserts and reads are not held up for long
_SLICE = timedelta(days=1)

# one level row per bucket, computed from the raw table
_LEVEL_SQL = """
    INSERT OR REPLACE INTO "{level_table}"
        (bucket, sum_value, sum2_value, max_value, min_value, sample_count)
    SELECT (source_timestamp / {bucket}) * {bucket}, SUM(value), SUM(value * value),
           MAX(value), MIN(value), COUNT(value)
    FROM "{table}"
    WHERE source_timestamp >= ? AND source_timestamp < ? AND value IS NOT NULL
    GROUP BY 1
"""


# aggregate-mode table of a node; lives next to its raw table, so switching modes in the model
# does not delete the other mode's history (same suffix as TimescaleDatabase)
_AGGREGATE_SUFFIX = "_agg"

# how to merge a window with the one already stored (late samples); TimescaleDB's rules, with
# GREATEST/LEAST as SQLite's scalar max()/min()
_MERGE_VALUE: Dict[HDAFunction, str] = {
    HDAFunction.mean: (
        "(current.value * current.sample_count + excluded.value * excluded.sample_count)"
        " / (current.sample_count + excluded.sample_count)"
    ),
    HDAFunction.sum: "current.value + excluded.value",
    HDAFunction.max: "max(current.value, excluded.value)",
    HDAFunction.min: "min(current.value, excluded.value)",
    HDAFunction.last: (
        "CASE WHEN excluded.last_timestamp >= current.last_timestamp"
        " THEN excluded.value ELSE current.value END"
    ),
}


def aggregate_table_name(table_name: str) -> str:
    return f"{table_name}{_AGGREGATE_SUFFIX}"


def level_table_name(table_name: str, level: str) -> str:
    return f"{table_name}_{level}"


def _bucket_micros(level: str) -> int:
    return WINDOW_SECONDS[level] * 1_000_000


def level_definition(level: str) -> str:
    """Fingerprint of a level table: changes with the bucket or the SQL, then it is rebuilt."""
    sql = _LEVEL_SQL.format(level_table="", table="", bucket=_bucket_micros(level))
    return hashlib.sha1(" ".join(sql.split()).encode()).hexdigest()


def _stddev(total: float, total2: float, count: int) -> Optional[float]:
    """Sample standard deviation (PostgreSQL STDDEV) from sum, sum of squares and count."""
    if count < 2:
        return None
    return math.sqrt(max(total2 - total * total / count, 0.0) / (count - 1))


def database_path(url: str) -> Path:
    """Database file of a sqlite:// URL: sqlite:///var/lib/faaster/hda.db -> /var/lib/faaster/hda.db."""
    if not url.lower().startswith(_URL_PREFIX):
        raise ValueError(f"not a sqlite:// URL: '{url}'")
    path = url[len(_URL_PREFIX):]
    if not path or path == "/":
        raise ValueError(f"sqlite URL without a file path: '{url}'")
    return Path(path)


def to_micros(timestamp: datetime) -> int:
    """Microseconds since the Unix epoch; a naive datetime is taken as UTC."""
    if timestamp.tzinfo is None:
        timestamp = timestamp.replace(tzinfo=timezone.utc)
    return (timestamp - _EPOCH) // _MICROSECOND


def from_micros(micros: int) -> datetime:
    return _EPOCH + timedelta(microseconds=micros)


class SqliteDatabase(IDatabase):

    def __init__(self, path: Path) -> None:
        self._path = Path(path)
        self._executor: Optional[ThreadPoolExecutor] = None
        self._conn: Optional[sqlite3.Connection] = None
        # (table, level) -> last materializer run; filled by create_node_table
        self._levels: Dict[Tuple[str, str], Optional[datetime]] = {}
        self._materializer: Optional[asyncio.Task] = None
        # table -> (time column, retention in seconds); filled by create_node_table
        self._retention: Dict[str, Tuple[str, int]] = {}
        self._retention_run: Optional[datetime] = None

    async def _run(self, fn: Callable[..., T], *args: Any) -> T:
        """Run fn(*args) in the database thread."""
        return await asyncio.get_running_loop().run_in_executor(self._executor, fn, *args)

    async def connect(self) -> None:
        self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="faaster-sqlite")
        await self._run(self._open)
        await self.bootstrap()
        self._materializer = asyncio.create_task(
            self._materializer_loop(), name="faaster.hda.sqlite.materializer"
        )
        logger.info("sqlite.connected", path=str(self._path))

    def _open(self) -> None:
        # autocommit (isolation_level=None): each statement commits unless wrapped in BEGIN
        self._conn = sqlite3.connect(self._path, isolation_level=None)
        mode = self._conn.execute("PRAGMA journal_mode=WAL").fetchone()[0]
        if mode != "wal":
            raise RuntimeError(f"SQLite refused WAL mode for {self._path} (got '{mode}')")
        self._conn.execute("PRAGMA synchronous=NORMAL")

    async def disconnect(self) -> None:
        if self._executor is None:
            return
        # an interrupted materialization resumes from materialized_until on the next start
        if self._materializer is not None:
            self._materializer.cancel()
            await asyncio.gather(self._materializer, return_exceptions=True)
            self._materializer = None
        self._levels.clear()
        self._retention.clear()
        self._retention_run = None
        await self._run(self._close)
        self._executor.shutdown(wait=True)
        self._executor = None
        logger.info("sqlite.disconnected")

    def _close(self) -> None:
        if self._conn is not None:
            self._conn.close()
            self._conn = None

    async def bootstrap(self) -> None:
        """Create the faaster_nodes and faaster_aggregates metadata tables."""
        await self._run(self._conn.executescript, """
            CREATE TABLE IF NOT EXISTS faaster_nodes (
                table_name    TEXT     PRIMARY KEY,
                index_path    TEXT     NOT NULL,
                id_short      TEXT     NOT NULL,
                submodel      TEXT     NOT NULL,
                submodel_id   TEXT     NOT NULL,
                path          TEXT     NOT NULL,
                semantic_id   TEXT,
                hda_mode      TEXT,
                hda_window    TEXT,
                hda_function  TEXT,
                hda_levels    TEXT,
                hda_retention TEXT,
                created_at    INTEGER  NOT NULL,
                updated_at    INTEGER
            );

            CREATE TABLE IF NOT EXISTS faaster_aggregates (
                view_name           TEXT     PRIMARY KEY,
                table_name          TEXT     NOT NULL,
                level               TEXT     NOT NULL,
                definition          TEXT     NOT NULL,
                created_at          INTEGER  NOT NULL,
                materialized_until  INTEGER
            );
        """)
        logger.info("sqlite.bootstrap.done")

    async def create_node_table(
        self,
        table_name: str,
        index: str,
        id_short: str,
        submodel: str,
        submodel_id: str,
        path: str,
        semantic_id: Optional[str],
        policy: Optional[AggregationPolicy],
    ) -> None:
        await self._run(
            self._create_node_table,
            table_name, index, id_short, submodel, submodel_id, path, semantic_id, policy,
        )
        for key in [k for k in self._levels if k[0] == table_name]:
            del self._levels[key]
        if policy is not None and policy.is_sample:
            for level in policy.levels:
                self._levels[(table_name, level)] = None
        self._set_retention(table_name, policy)
        logger.info(
            "sqlite.node_table.ready",
            table_name=table_name,
            path=path,
            mode=policy.mode.value if policy else None,
        )

    def _create_node_table(
        self,
        table_name: str,
        index: str,
        id_short: str,
        submodel: str,
        submodel_id: str,
        path: str,
        semantic_id: Optional[str],
        policy: Optional[AggregationPolicy],
    ) -> None:
        now = to_micros(datetime.now(timezone.utc))
        self._conn.execute("BEGIN")
        try:
            self._conn.execute("""
                INSERT INTO faaster_nodes (
                    table_name, index_path, id_short, submodel,
                    submodel_id, path, semantic_id,
                    hda_mode, hda_window, hda_function, hda_levels, hda_retention, created_at
                ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)
                ON CONFLICT (table_name) DO UPDATE SET
                    id_short      = excluded.id_short,
                    submodel      = excluded.submodel,
                    semantic_id   = excluded.semantic_id,
                    hda_mode      = excluded.hda_mode,
                    hda_window    = excluded.hda_window,
                    hda_function  = excluded.hda_function,
                    hda_levels    = excluded.hda_levels,
                    hda_retention = excluded.hda_retention,
                    updated_at    = ?
            """, (
                table_name, index, id_short, submodel, submodel_id, path, semantic_id,
                policy.mode.value if policy else None,
                policy.window if policy else None,
                policy.function.value if policy and policy.is_aggregate else None,
                ",".join(policy.levels) if policy and policy.is_sample else None,
                retention_text(policy),
                now,
                now,
            ))
            if policy is not None and policy.is_aggregate:
                # level tables stay untouched, like the views in TimescaleDatabase
                self._create_aggregate_table(aggregate_table_name(table_name))
                self._conn.execute("COMMIT")
                return
            # like the hypertable: duplicate timestamps are kept, the index serves the range reads
            self._conn.execute(f"""
                CREATE TABLE IF NOT EXISTS "{table_name}" (
                    source_timestamp  INTEGER  NOT NULL,
                    value             REAL,
                    variant_type      INTEGER  NOT NULL
                )
            """)
            self._conn.execute(
                f'CREATE INDEX IF NOT EXISTS "{table_name}_ts" ON "{table_name}" (source_timestamp)'
            )
            levels = policy.levels if policy is not None and policy.is_sample else []
            self._sync_levels(table_name, levels, now)
            self._conn.execute("COMMIT")
        except BaseException:
            self._conn.execute("ROLLBACK")
            raise

    def _set_retention(self, table_name: str, policy: Optional[AggregationPolicy]) -> None:
        """Retention of the node's tables in the current mode (no policy -> raw kept forever)."""
        for relation in [r for r in self._retention if r.startswith(table_name)]:
            del self._retention[relation]
        if policy is None:
            return
        if policy.is_aggregate:
            kept = {aggregate_table_name(table_name): ("bucket", policy.retention_aggregate)}
        else:
            kept = {table_name: ("source_timestamp", policy.retention.get("raw"))}
            kept.update({
                level_table_name(table_name, level): ("bucket", policy.retention.get(level))
                for level in policy.levels
            })
        for relation, (column, retention) in kept.items():
            if retention is not None:
                self._retention[relation] = (column, retention_seconds(retention))

    async def apply_retention(self, now: Optional[datetime] = None) -> None:
        """Delete the rows older than the retention of their table."""
        now = now or datetime.now(timezone.utc)
        for relation, (column, seconds) in list(self._retention.items()):
            cutoff = to_micros(now - timedelta(seconds=seconds))
            deleted = await self._run(self._delete_before, relation, column, cutoff)
            if deleted:
                logger.info("sqlite.retention.deleted", table_name=relation, rows=deleted)
        self._retention_run = now

    def _delete_before(self, relation: str, column: str, cutoff: int) -> int:
        return self._conn.execute(f'DELETE FROM "{relation}" WHERE {column} < ?', (cutoff,)).rowcount

    def _create_aggregate_table(self, aggregate_table: str) -> None:
        self._conn.execute(f"""
            CREATE TABLE IF NOT EXISTS "{aggregate_table}" (
                bucket                INTEGER  NOT NULL,
                aggregation_window    TEXT     NOT NULL,
                aggregation_function  TEXT     NOT NULL,
                value                 REAL     NOT NULL,
                sample_count          INTEGER  NOT NULL,
                last_timestamp        INTEGER  NOT NULL,
                PRIMARY KEY (bucket, aggregation_window, aggregation_function)
            )
        """)

    def _sync_levels(self, table_name: str, levels: List[str], now: int) -> None:
        """
        Reconcile the level tables with the policy of the model:

            new level or changed definition → (re)create the table; the materializer then
                                              backfills it from the raw table
            unchanged level                 → keep the table and its data
            level removed from the model    → drop the table

        Aggregates older than the raw retention cannot be recomputed, so a level table is only
        rebuilt when its definition really changes.
        """
        desired = {level_table_name(table_name, level): level for level in levels}
        recorded = dict(self._conn.execute(
            "SELECT view_name, definition FROM faaster_aggregates WHERE table_name = ?",
            (table_name,),
        ).fetchall())

        for view in sorted(set(recorded) - set(desired)):
            self._drop_level(view)
            logger.warning("sqlite.level.dropped", view_name=view, reason="level removed")

        for view, level in desired.items():
            definition = level_definition(level)
            if recorded.get(view) == definition:
                continue
            if view in recorded:
                self._drop_level(view)
                logger.warning("sqlite.level.dropped", view_name=view, reason="definition changed")
            self._conn.execute(f"""
                CREATE TABLE "{view}" (
                    bucket        INTEGER  PRIMARY KEY,
                    sum_value     REAL     NOT NULL,
                    sum2_value    REAL     NOT NULL,
                    max_value     REAL     NOT NULL,
                    min_value     REAL     NOT NULL,
                    sample_count  INTEGER  NOT NULL
                )
            """)
            self._conn.execute(
                "INSERT INTO faaster_aggregates (view_name, table_name, level, definition, created_at)"
                " VALUES (?, ?, ?, ?, ?)",
                (view, table_name, level, definition, now),
            )
            logger.info("sqlite.level.created", view_name=view, level=level)

    def _drop_level(self, view: str) -> None:
        self._conn.execute(f'DROP TABLE IF EXISTS "{view}"')
        self._conn.execute("DELETE FROM faaster_aggregates WHERE view_name = ?", (view,))

    async def _materializer_loop(self) -> None:
        while True:
            try:
                await self.materialize()
                now = datetime.now(timezone.utc)
                if self._retention_run is None or now - self._retention_run >= _RETENTION_INTERVAL:
                    await self.apply_retention(now)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.error("sqlite.materializer.failed", error=str(exc))
            await asyncio.sleep(_MATERIALIZER_TICK)

    async def materialize(self, now: Optional[datetime] = None, force: bool = False) -> None:
        """
        Materialize every level whose schedule_interval has elapsed (all of them with force).
        The loop calls it on each tick; tests and tools call it to materialize at once.
        """
        now = now or datetime.now(timezone.utc)
        for (table_name, level), last in list(self._levels.items()):
            if not force and last is not None and now - last < LEVEL_REFRESH[level].schedule_interval:
                continue
            await self._materialize_level(table_name, level, now)
            if (table_name, level) in self._levels:
                self._levels[(table_name, level)] = now

    async def _materialize_level(self, table_name: str, level: str, now: datetime) -> None:
        bucket = _bucket_micros(level)
        refresh = LEVEL_REFRESH[level]
        # only complete buckets that ended at least end_offset ago
        upper = (to_micros(now - refresh.end_offset) // bucket) * bucket
        lower = await self._run(self._materialize_start, table_name, level, upper, refresh.start_offset)
        if lower is None or lower >= upper:
            return
        step = max(1, (_SLICE // _MICROSECOND) // bucket) * bucket
        for start in range(lower, upper, step):
            await self._run(self._materialize_slice, table_name, level, start, min(start + step, upper))
        logger.debug("sqlite.level.materialized", table_name=table_name, level=level, until=upper)

    def _materialize_start(
        self, table_name: str, level: str, upper: int, start_offset: timedelta
    ) -> Optional[int]:
        """First bucket to (re)compute: the whole raw history at first, then the refresh window."""
        bucket = _bucket_micros(level)
        row = self._conn.execute(
            "SELECT materialized_until FROM faaster_aggregates WHERE view_name = ?",
            (level_table_name(table_name, level),),
        ).fetchone()
        if row is None:
            return None
        if row[0] is None:
            first = self._conn.execute(f'SELECT MIN(source_timestamp) FROM "{table_name}"').fetchone()[0]
            return None if first is None else (first // bucket) * bucket
        window_start = ((upper - start_offset // _MICROSECOND) // bucket) * bucket
        return min(row[0], window_start)

    def _materialize_slice(self, table_name: str, level: str, start: int, end: int) -> None:
        view = level_table_name(table_name, level)
        self._conn.execute("BEGIN")
        try:
            self._conn.execute(
                _LEVEL_SQL.format(level_table=view, table=table_name, bucket=_bucket_micros(level)),
                (start, end),
            )
            self._conn.execute(
                "UPDATE faaster_aggregates SET materialized_until = MAX(COALESCE(materialized_until, ?), ?)"
                " WHERE view_name = ?",
                (end, end, view),
            )
            self._conn.execute("COMMIT")
        except BaseException:
            self._conn.execute("ROLLBACK")
            raise

    async def insert(
        self,
        table_name: str,
        value: Any,
        source_timestamp: datetime,
        variant_type: int,
    ) -> None:
        await self._run(
            self._conn.execute,
            f'INSERT INTO "{table_name}" (source_timestamp, value, variant_type) VALUES (?, ?, ?)',
            (to_micros(source_timestamp), float(value), variant_type),
        )

    async def insert_aggregate(
        self,
        table_name: str,
        result: WindowResult,
        window: str,
        function: HDAFunction,
    ) -> None:
        await self._run(
            self._conn.execute,
            f"""
            INSERT INTO "{aggregate_table_name(table_name)}" AS current
                (bucket, aggregation_window, aggregation_function,
                 value, sample_count, last_timestamp)
            VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT (bucket, aggregation_window, aggregation_function) DO UPDATE SET
                value          = {_MERGE_VALUE[function]},
                sample_count   = current.sample_count + excluded.sample_count,
                last_timestamp = max(current.last_timestamp, excluded.last_timestamp)
            """,
            (
                to_micros(result.bucket), window, function.value,
                float(result.value), result.sample_count, to_micros(result.last_timestamp),
            ),
        )

    async def query(
        self,
        table_name: str,
        start: Optional[datetime],
        end: Optional[datetime],
        limit: int,
        level: str = "raw",
        reverse: bool = False,
    ) -> List[Dict]:
        if level != "raw":
            rows = await self._run(self._fetch_level, table_name, level, start, end, limit, reverse)
            return [
                {
                    "bucket": from_micros(bucket),
                    "avg_value": total / count,
                    "max_value": max_value,
                    "min_value": min_value,
                    "stddev_value": _stddev(total, total2, count),
                    "sample_count": count,
                }
                for bucket, total, total2, max_value, min_value, count in rows
            ]
        rows = await self._run(self._fetch_raw, table_name, start, end, limit, reverse)
        return [
            {"source_timestamp": from_micros(ts), "value": value, "variant_type": vtype}
            for ts, value, vtype in rows
        ]

    def _fetch_level(
        self,
        table_name: str,
        level: str,
        start: Optional[datetime],
        end: Optional[datetime],
        limit: int,
        reverse: bool,
    ) -> List[tuple]:
        """Buckets with start <= bucket <= end: materialized ones, then live ones from raw data."""
        view = level_table_name(table_name, level)
        bucket = _bucket_micros(level)
        row = self._conn.execute(
            "SELECT materialized_until FROM faaster_aggregates WHERE view_name = ?", (view,)
        ).fetchone()
        if row is None:
            return []
        until = row[0] if row[0] is not None else -(2 ** 62)  # nothing materialized yet

        bucket_conditions: List[str] = []
        raw_conditions = ["source_timestamp >= ?", "value IS NOT NULL"]
        params: List[Any] = [until]
        bounds: List[Any] = []
        if start is not None:
            bucket_conditions.append("bucket >= ?")
            bounds.append(to_micros(start))
            raw_conditions.append("source_timestamp >= ?")
            params.append(to_micros(start) - bucket)
        if end is not None:
            bucket_conditions.append("bucket <= ?")
            bounds.append(to_micros(end))
            raw_conditions.append("source_timestamp < ?")
            params.append(to_micros(end) + bucket)
        where = f"WHERE {' AND '.join(bucket_conditions)}" if bucket_conditions else ""
        order = "DESC" if reverse else "ASC"
        return self._conn.execute(f"""
            SELECT bucket, sum_value, sum2_value, max_value, min_value, sample_count FROM (
                SELECT bucket, sum_value, sum2_value, max_value, min_value, sample_count
                FROM "{view}"
                WHERE bucket < ?
                UNION ALL
                SELECT (source_timestamp / {bucket}) * {bucket}, SUM(value), SUM(value * value),
                       MAX(value), MIN(value), COUNT(value)
                FROM "{table_name}"
                WHERE {' AND '.join(raw_conditions)}
                GROUP BY 1
            )
            {where}
            ORDER BY bucket {order}
            LIMIT ?
        """, [until, *params, *bounds, limit]).fetchall()

    def _fetch_raw(
        self,
        table_name: str,
        start: Optional[datetime],
        end: Optional[datetime],
        limit: int,
        reverse: bool,
    ) -> List[tuple]:
        """Rows with start <= time <= end (optional bounds), ascending or reversed."""
        conditions: List[str] = []
        params: List[Any] = []
        if start is not None:
            conditions.append("source_timestamp >= ?")
            params.append(to_micros(start))
        if end is not None:
            conditions.append("source_timestamp <= ?")
            params.append(to_micros(end))
        params.append(limit)
        where = f"WHERE {' AND '.join(conditions)}" if conditions else ""
        order = "DESC" if reverse else "ASC"
        return self._conn.execute(f"""
            SELECT source_timestamp, value, variant_type
            FROM "{table_name}"
            {where}
            ORDER BY source_timestamp {order}
            LIMIT ?
        """, params).fetchall()

    async def query_aggregate(
        self,
        table_name: str,
        start: Optional[datetime],
        end: Optional[datetime],
        limit: int,
        window: str,
        function: HDAFunction,
        reverse: bool = False,
    ) -> List[Dict]:
        rows = await self._run(
            self._fetch_aggregate, table_name, start, end, limit, window, function, reverse
        )
        return [
            {
                "bucket": from_micros(bucket),
                "value": value,
                "sample_count": count,
                "last_timestamp": from_micros(last),
            }
            for bucket, value, count, last in rows
        ]

    def _fetch_aggregate(
        self,
        table_name: str,
        start: Optional[datetime],
        end: Optional[datetime],
        limit: int,
        window: str,
        function: HDAFunction,
        reverse: bool,
    ) -> List[tuple]:
        """Windows of one window/function with start <= bucket <= end, ascending or reversed."""
        conditions = ["aggregation_window = ?", "aggregation_function = ?"]
        params: List[Any] = [window, function.value]
        if start is not None:
            conditions.append("bucket >= ?")
            params.append(to_micros(start))
        if end is not None:
            conditions.append("bucket <= ?")
            params.append(to_micros(end))
        params.append(limit)
        order = "DESC" if reverse else "ASC"
        return self._conn.execute(f"""
            SELECT bucket, value, sample_count, last_timestamp
            FROM "{aggregate_table_name(table_name)}"
            WHERE {' AND '.join(conditions)}
            ORDER BY bucket {order}
            LIMIT ?
        """, params).fetchall()
