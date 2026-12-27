"""Opens the flight log's database, SQLite or MariaDB, creates its tables and
copies between the two"""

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
from sqlalchemy import inspect
from sqlalchemy import select
from sqlalchemy.exc import OperationalError
from sqlalchemy.pool import ConnectionPoolEntry
from sqlalchemy.pool import StaticPool

from ...core.paths import DATA_DIR
from .base import Base
from .tables.flight import Flight

logger = logging.getLogger(__name__)

DB_FILE = "flights.sqlite"
# Rows copied at a time between databases
COPY_ROWS = 1000


def _foreign_keys_on(connection: sqlite3.Connection, _record: ConnectionPoolEntry):
    """SQLite enforces foreign keys, and so the cascades, only when asked"""
    connection.setconfig(sqlite3.SQLITE_DBCONFIG_ENABLE_FKEY, True)


class FlightLogError(Exception):
    """The database can't be used as it is; the message says what to do"""


def mariadb_url() -> str | None:
    """The MariaDB server's URL, None to use SQLite; from the environment, as
    the arguments of a running program can be read by others"""
    return os.environ.get("PLAN_DB_URL")


def _sqlite(path: str | Path | None = None, mode: str = "rw") -> Engine:
    """mode is ro, rw, or rwc to create the file; path defaults to the app's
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
    return create_engine(url, pool_pre_ping=True)


def _create_sqlite_tables(path: str | Path | None):
    if path is None:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
    engine = _sqlite(path, "rwc")
    Base.metadata.create_all(engine)
    engine.dispose()


def create_tables():
    """Creates the tables the app's database lacks, leaving the others as they
    are"""
    if mariadb_url():
        Base.metadata.create_all(_mariadb())
    else:
        _create_sqlite_tables(None)


def _missing_tables(engine: Engine) -> str:
    """The names of the tables the database lacks, empty without any"""
    present = inspect(engine).get_table_names()
    return ", ".join(sorted(Base.metadata.tables.keys() - set(present)))


def open_sqlite(path: str | Path | None = None, read_only: bool = False) -> Engine:
    """The SQLite log, first creating what it lacks"""
    engine = _sqlite(path, "ro" if read_only else "rw")
    if str(path) == ":memory:":
        Base.metadata.create_all(engine)
        return engine
    try:
        missing = _missing_tables(engine)
    except OperationalError:
        missing = "database"
    if missing:
        logger.warning(f"Flight log: creating missing {missing}")
        _create_sqlite_tables(path)
    return engine


def open_mariadb() -> Engine:
    """The MariaDB log, whose tables are only created by create_tables()"""
    engine = _mariadb()
    if missing := _missing_tables(engine):
        raise FlightLogError(
            f"The MariaDB flight log has no {missing}: create with plan-ui --create"
        )
    return engine


def copy_log(to_mariadb: bool, path: str | Path | None = None) -> int:
    """Copies every flight between the SQLite log at path, the app's own by
    default, and MariaDB, keeping their ids; returns how many. The log copied
    to has to be empty."""
    if to_mariadb:
        if not Path(path or DATA_DIR / DB_FILE).exists():
            raise FlightLogError(f"No flight log at {path or DATA_DIR / DB_FILE}")
        source, target = open_sqlite(path), open_mariadb()
    else:
        source, target = open_mariadb(), open_sqlite(path)
    count = select(func.count()).select_from(Flight.__table__)
    with source.connect() as read, target.begin() as write:
        if there := write.scalar(count):
            raise FlightLogError(f"The log to copy to already has {there} flights")
        for table in Base.metadata.sorted_tables:
            rows = read.execution_options(yield_per=COPY_ROWS).execute(select(table))
            for part in rows.mappings().partitions():
                write.execute(insert(table), [dict(row) for row in part])
        return write.scalar(count)
