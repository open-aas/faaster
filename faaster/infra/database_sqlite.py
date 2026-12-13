"""
HDA backend on SQLite, for edge gateways (Raspberry Pi and similar) without a TimescaleDB.

Same tables and columns as TimescaleDatabase; timestamps are INTEGER microseconds since the Unix
epoch (UTC). One connection lives in one dedicated thread: every call runs there, so SQLite is
used single-threaded and the event loop never blocks on disk I/O.
"""
import asyncio
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, TypeVar

from faaster.hda.buffer import WindowResult
from faaster.hda.policies import AggregationPolicy, HDAFunction, retention_text
from faaster.interfaces.idatabase import IDatabase
from faaster.log import get_logger

logger = get_logger(__name__)

T = TypeVar("T")

_EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)
_MICROSECOND = timedelta(microseconds=1)

_URL_PREFIX = "sqlite://"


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

    async def _run(self, fn: Callable[..., T], *args: Any) -> T:
        """Run fn(*args) in the database thread."""
        return await asyncio.get_running_loop().run_in_executor(self._executor, fn, *args)

    async def connect(self) -> None:
        self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="faaster-sqlite")
        await self._run(self._open)
        await self.bootstrap()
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
        await self._run(self._close)
        self._executor.shutdown(wait=True)
        self._executor = None
        logger.info("sqlite.disconnected")

    def _close(self) -> None:
        if self._conn is not None:
            self._conn.close()
            self._conn = None

    async def bootstrap(self) -> None:
        """Create the faaster_nodes metadata table."""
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
        if policy is not None and policy.is_aggregate:
            raise NotImplementedError("SQLite HDA backend: aggregate mode is not implemented yet")
        await self._run(
            self._create_node_table,
            table_name, index, id_short, submodel, submodel_id, path, semantic_id, policy,
        )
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
        raise NotImplementedError("SQLite HDA backend: aggregate mode is not implemented yet")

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
            raise NotImplementedError(f"SQLite HDA backend: level '{level}' is not implemented yet")
        rows = await self._run(self._fetch_raw, table_name, start, end, limit, reverse)
        return [
            {"source_timestamp": from_micros(ts), "value": value, "variant_type": vtype}
            for ts, value, vtype in rows
        ]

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
        raise NotImplementedError("SQLite HDA backend: aggregate mode is not implemented yet")
