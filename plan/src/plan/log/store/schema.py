"""Creates the flight log's tables, and brings those of an older log up to
date with migrations/"""

import logging
import os
import pkgutil
from datetime import UTC
from datetime import datetime
from importlib import import_module

from sqlalchemy import Engine
from sqlalchemy import inspect
from sqlalchemy import select
from sqlalchemy.orm import Session

from ...core.xplane import XPlanePaths
from . import migrations
from .base import Base
from .tables.flight import Flight
from .tables.schema_version import SchemaVersion

logger = logging.getLogger(__name__)


class FlightLogError(Exception):
    """The database can't be used as it is; the message says what to do"""


def _now() -> datetime:
    """UTC, to the second as MariaDB keeps it"""
    return datetime.now(UTC).replace(tzinfo=None, microsecond=0)


def _filenames() -> list[str]:
    """Every migration, oldest first"""
    return sorted(f"{m.name}.py" for m in pkgutil.iter_modules(migrations.__path__))


def has_tables(engine: Engine) -> bool:
    return inspect(engine).has_table(Flight.__tablename__)


def create(engine: Engine):
    """Creates the tables as they are now, at the latest version"""
    Base.metadata.create_all(engine)
    now = _now()
    with Session(engine) as db, db.begin():
        db.add(SchemaVersion(_filenames()[-1], now, now, "finished"))


def outstanding(engine: Engine) -> list[str]:
    """The migrations newer than the log, oldest first"""
    if not inspect(engine).has_table(SchemaVersion.__tablename__):
        return _filenames()
    with Session(engine) as db:
        latest = db.scalar(
            select(SchemaVersion).order_by(SchemaVersion.filename.desc()).limit(1)
        )
    if latest is None:
        return _filenames()
    if latest.status != "finished":
        raise FlightLogError(
            f"The flight log database's migration {latest.filename} is"
            f" {latest.status}, not finished:"
            " see log/store/migrations/README.md"
        )
    filenames = _filenames()
    if latest.filename > filenames[-1]:
        raise FlightLogError(
            f"The flight log database is at {latest.filename}, newer than this app's"
            f" {filenames[-1]}: update the app"
        )
    return [name for name in filenames if name > latest.filename]


def migrate(engine: Engine, paths: XPlanePaths):
    """Runs the outstanding migrations, logging each in schema_version; paths
    for those that read the X-Plane files"""
    # A migration that fails halfway has to be undone by hand
    if not os.path.exists(paths.apt):
        raise FlightLogError(
            f"The flight log database's update needs X-Plane's files, and {paths.apt}"
            " isn't there: give the X-Plane folder with --xplane-dir"
        )
    SchemaVersion.__table__.create(engine, checkfirst=True)
    for filename in outstanding(engine):
        logger.warning(f"Flight log database: running migration {filename}")
        with Session(engine, expire_on_commit=False) as db:
            version = SchemaVersion(filename, _now())
            db.add(version)
            db.commit()
            module = import_module(
                f"{migrations.__name__}.{filename.removesuffix('.py')}"
            )
            version.status = "running"
            db.commit()
            with engine.begin() as connection:
                module.migrate(connection, paths)
            version.status, version.end_date = "finished", _now()
            db.commit()
