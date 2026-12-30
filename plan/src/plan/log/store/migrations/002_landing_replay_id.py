"""Gives landing replays an id, which their samples now link to rather than to
the flight"""

from sqlalchemy import DDL
from sqlalchemy import Column
from sqlalchemy import Connection
from sqlalchemy import ForeignKey
from sqlalchemy import Index
from sqlalchemy import Integer
from sqlalchemy import MetaData
from sqlalchemy import Table
from sqlalchemy import UniqueConstraint
from sqlalchemy import insert
from sqlalchemy import select
from sqlalchemy import update

from ....core.xplane import XPlanePaths

# The first two are the replay's; the others were never filled
DROPPED = {"flight_id", "approach", "rev1", "rev2"}


def _copy(column: Column) -> Column:
    return Column(column.name, column.type, nullable=column.nullable)


def migrate(connection: Connection, paths: XPlanePaths):
    if connection.dialect.name == "sqlite":
        _rebuild(connection)
    else:
        _alter(connection)


def _alter(connection: Connection):
    connection.execute(
        DDL(
            "ALTER TABLE landing_replays DROP PRIMARY KEY,"
            " ADD COLUMN id INTEGER NOT NULL AUTO_INCREMENT PRIMARY KEY FIRST,"
            " ADD UNIQUE (flight_id, approach)"
        )
    )
    connection.execute(
        DDL("ALTER TABLE landing_samples ADD COLUMN replay_id INTEGER AFTER id")
    )
    metadata = MetaData()
    samples = Table("landing_samples", metadata, autoload_with=connection)
    replays = Table("landing_replays", metadata, autoload_with=connection)
    replay_id = select(replays.c.id).where(
        replays.c.flight_id == samples.c.flight_id,
        replays.c.approach == samples.c.approach,
    )
    connection.execute(update(samples).values(replay_id=replay_id.scalar_subquery()))
    (flight_key,) = samples.foreign_key_constraints
    connection.execute(
        DDL(
            f"ALTER TABLE landing_samples DROP FOREIGN KEY {flight_key.name},"
            " DROP INDEX landing_samples_flight,"
            " DROP COLUMN flight_id, DROP COLUMN approach"
        )
    )
    connection.execute(
        DDL(
            "ALTER TABLE landing_samples MODIFY replay_id INTEGER NOT NULL,"
            " ADD INDEX landing_samples_replay (replay_id),"
            " ADD FOREIGN KEY (replay_id) REFERENCES landing_replays (id)"
            " ON DELETE CASCADE"
        )
    )


def _rebuild(connection: Connection):
    """SQLite can't change a table's keys, so both tables are made anew"""
    metadata = MetaData()
    old_samples = Table("landing_samples", metadata, autoload_with=connection)
    old_replays = Table("landing_replays", metadata, autoload_with=connection)
    kept = [c for c in old_samples.c if c.name != "id" and c.name not in DROPPED]

    replays = Table(
        "new_landing_replays",
        metadata,
        Column("id", Integer, primary_key=True),
        Column(
            "flight_id", ForeignKey("flights.id", ondelete="CASCADE"), nullable=False
        ),
        *(_copy(c) for c in old_replays.c if c.name != "flight_id"),
        UniqueConstraint("flight_id", "approach"),
    )
    samples = Table(
        "new_landing_samples",
        metadata,
        Column("id", Integer, primary_key=True),
        Column(
            "replay_id",
            ForeignKey("new_landing_replays.id", ondelete="CASCADE"),
            nullable=False,
        ),
        *(_copy(c) for c in kept),
        Index("landing_samples_replay", "replay_id"),
    )
    metadata.create_all(connection, tables=[replays, samples])

    names = [c.name for c in old_replays.c]
    connection.execute(
        insert(replays).from_select(
            names,
            select(old_replays).order_by(
                old_replays.c.flight_id, old_replays.c.approach
            ),
        )
    )
    connection.execute(
        insert(samples).from_select(
            ["id", "replay_id", *(c.name for c in kept)],
            select(old_samples.c.id, replays.c.id, *kept).join(
                replays,
                (replays.c.flight_id == old_samples.c.flight_id)
                & (replays.c.approach == old_samples.c.approach),
            ),
        )
    )

    metadata.drop_all(connection, tables=[old_samples, old_replays])
    # The samples' key follows its table to the new name
    for table in (replays, samples):
        name = table.name.removeprefix("new_")
        connection.execute(DDL(f"ALTER TABLE {table.name} RENAME TO {name}"))
