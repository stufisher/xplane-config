"""Each landing's checks, worked out for the replays already saved"""

import logging

from sqlalchemy import JSON
from sqlalchemy import Column
from sqlalchemy import Connection
from sqlalchemy import Double
from sqlalchemy import ForeignKey
from sqlalchemy import Index
from sqlalchemy import Integer
from sqlalchemy import MetaData
from sqlalchemy import Table
from sqlalchemy import Text
from sqlalchemy import select
from sqlalchemy.orm import Session
from sqlalchemy.orm import selectinload

from ....core.xplane import XPlanePaths
from ....planner.generate import Generator
from ....touchdown.replays import landing_checks
from ..tables.flight import Flight
from ..tables.landing_recording import LandingRecording

logger = logging.getLogger(__name__)

# SQLAlchemy reads the options of the URL's own scheme, mariadb:// or mysql://
OPTIONS = {
    f"{scheme}_{option}": value
    for scheme in ("mariadb", "mysql")
    for option, value in (
        ("engine", "InnoDB"),
        ("charset", "utf8mb4"),
        ("collate", "utf8mb4_bin"),
    )
}


def migrate(connection: Connection, paths: XPlanePaths):
    metadata = MetaData()
    # For the foreign key
    Table("landing_replays", metadata, autoload_with=connection)
    checks = Table(
        "landing_checks",
        metadata,
        Column("id", Integer, primary_key=True),
        Column(
            "replay_id",
            Integer,
            ForeignKey("landing_replays.id", ondelete="CASCADE"),
            nullable=False,
        ),
        Column("check_name", Text, nullable=False, comment="Key of TITLES, td_sink"),
        Column("t", Double, nullable=False, comment="Seconds into the replay"),
        Column(
            "grade",
            Integer,
            comment="0 ok, 1 warn, 2 bad; empty when it can't be graded",
        ),
        Column(
            "measures",
            JSON,
            nullable=False,
            comment="What was flown, by name",
        ),
        Column("faults", JSON, nullable=False, comment="Keys of FAULTS"),
        Index("landing_checks_replay", "replay_id"),
        **OPTIONS,
    )
    checks.create(connection)
    _fill(connection, paths)


def _fill(connection: Connection, paths: XPlanePaths):
    with Session(connection) as db:
        flight_ids = db.scalars(select(LandingRecording.flight_id).distinct()).all()
        if not flight_ids:
            return
        generator = Generator(paths)
        # A flight at a time, as each replay has about 1,100 samples
        for flight_id in flight_ids:
            flight = db.scalars(
                select(Flight)
                .where(Flight.id == flight_id)
                .options(
                    selectinload(Flight.replays).selectinload(LandingRecording.checks)
                )
            ).one()
            for recording in flight.replays:
                try:
                    recording.checks = landing_checks(
                        flight, recording, paths, generator
                    )
                except (ArithmeticError, LookupError, TypeError, ValueError):
                    logger.exception(
                        f"Flight {flight_id}: its landing couldn't be checked"
                    )
            db.flush()
            db.expunge_all()
        db.commit()
