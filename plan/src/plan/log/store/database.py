"""Opens the flight log's database, SQLite or MariaDB, and copies between
the two"""

import logging
import os
import sqlite3
from pathlib import Path

from sqlalchemy import URL
from sqlalchemy import Engine
from sqlalchemy import create_engine
from sqlalchemy import event
from sqlalchemy import func
from sqlalchemy import insert
from sqlalchemy import select
from sqlalchemy.exc import OperationalError
from sqlalchemy.pool import ConnectionPoolEntry
from sqlalchemy.pool import StaticPool

from ...core.paths import DATA_DIR
from ...core.xplane import XPlanePaths
from . import schema
from .base import Base
from .schema import FlightLogError
from .tables.flight import Flight
from .tables.schema_version import SchemaVersion

logger = logging.getLogger(__name__)

DB_FILE = "flights.sqlite"
# Rows copied at a time between databases
COPY_ROWS = 1000


def _foreign_keys_on(connection: sqlite3.Connection, _record: ConnectionPoolEntry):
    """SQLite enforces foreign keys, and so the cascades, only when asked"""
    connection.setconfig(sqlite3.SQLITE_DBCONFIG_ENABLE_FKEY, True)


def mariadb_url() -> str | None:
    """The MariaDB server's URL, None to use SQLite; from the environment, as
    the arguments of a running program can be read by others"""
    return os.environ.get("PLAN_DB_URL")


def _sqlite(path: str | Path | None = None, mode: str = "rw") -> Engine:
    """mode is rw, or rwc to create the file; path defaults to the app's
    own log"""
    if str(path) == ":memory:":
        # The database is its connection, so every thread shares the one
        engine = create_engine(
            "sqlite://",
            poolclass=StaticPool,
            connect_args={"check_same_thread": False},
        )
    else:
        engine = create_engine(
            URL.create(
                "sqlite",
                database=Path(path or DATA_DIR / DB_FILE).resolve().as_uri(),
                query={"mode": mode, "uri": "true"},
            )
        )
    event.listen(engine, "connect", _foreign_keys_on)
    return engine


def _mariadb() -> Engine:
    url = mariadb_url()
    if not url:
        raise FlightLogError("Set PLAN_DB_URL to the MariaDB server's URL")
    # The server closes idle connections, so each is checked before use
    engine = create_engine(url, pool_pre_ping=True)
    # Never the whole URL, which has the password
    server = f"{engine.url.host}:{engine.url.port or 3306}"
    logger.info(f"Flight log database: connecting to MariaDB at {server}")
    engine.connect().close()
    logger.info("Flight log database: connected")
    return engine


def create_tables():
    """Creates the tables of the app's log, which must not have any yet"""
    if mariadb_url():
        engine = _mariadb()
    else:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        engine = _sqlite(mode="rwc")
    if schema.has_tables(engine):
        raise FlightLogError("The flight log database already has its tables")
    schema.create(engine)


def migrate_tables(paths: XPlanePaths):
    """Brings the tables of the app's log up to date, reading the X-Plane
    files in paths"""
    if mariadb_url():
        schema.migrate(_mariadb_with_tables(), paths)
    else:
        open_sqlite(paths)


def open_sqlite(paths: XPlanePaths, path: str | Path | None = None) -> Engine:
    """The SQLite log at path, first created, or brought up to date with the
    X-Plane files in paths"""
    engine = _sqlite(path)
    if str(path) == ":memory:":
        schema.create(engine)
        return engine
    logger.info(f"Flight log database: opening {path or DATA_DIR / DB_FILE}")
    try:
        exists = schema.has_tables(engine)
    except OperationalError:
        exists = False
    if not exists:
        logger.warning("Flight log database: creating its tables")
        if path is None:
            DATA_DIR.mkdir(parents=True, exist_ok=True)
        writable = _sqlite(path, "rwc")
        schema.create(writable)
        writable.dispose()
    elif schema.outstanding(engine):
        writable = _sqlite(path)
        schema.migrate(writable, paths)
        writable.dispose()
    return engine


def _mariadb_with_tables() -> Engine:
    engine = _mariadb()
    if not schema.has_tables(engine):
        raise FlightLogError(
            "The MariaDB flight log database has no tables: create them with plan-ui --create"
        )
    return engine


def open_mariadb() -> Engine:
    """The MariaDB log, whose tables are only created by create_tables() and
    changed by migrate_tables()"""
    engine = _mariadb_with_tables()
    if filenames := schema.outstanding(engine):
        raise FlightLogError(
            "The MariaDB flight log database is older than this app, and needs"
            f" {', '.join(filenames)}: update it with plan-ui --migrate"
        )
    return engine


def copy_log(
    paths: XPlanePaths, to_mariadb: bool, path: str | Path | None = None
) -> int:
    """Copies every flight between the SQLite log at path, the app's own by
    default, and MariaDB, keeping their ids; returns how many. The log copied
    to has to be empty."""
    if to_mariadb:
        if not Path(path or DATA_DIR / DB_FILE).exists():
            raise FlightLogError(
                f"No flight log database at {path or DATA_DIR / DB_FILE}"
            )
        source, target = open_sqlite(paths, path), open_mariadb()
    else:
        source, target = open_mariadb(), open_sqlite(paths, path)
    count = select(func.count()).select_from(Flight.__table__)
    with source.connect() as read, target.begin() as write:
        if there := write.scalar(count):
            raise FlightLogError(
                f"The flight log database to copy to already has {there} flights"
            )
        for table in Base.metadata.sorted_tables:
            # Each database has its own
            if table is SchemaVersion.__table__:
                continue
            rows = read.execution_options(yield_per=COPY_ROWS).execute(select(table))
            for part in rows.mappings().partitions():
                write.execute(insert(table), [dict(row) for row in part])
        return write.scalar(count)
