"""Routes to fly some time, picked on the review server's planner page"""

from sqlalchemy import Column
from sqlalchemy import Connection
from sqlalchemy import DateTime
from sqlalchemy import Integer
from sqlalchemy import MetaData
from sqlalchemy import String
from sqlalchemy import Table
from sqlalchemy import UniqueConstraint

from ....core.xplane import XPlanePaths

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
    routes = Table(
        "planned_routes",
        MetaData(),
        Column("id", Integer, primary_key=True),
        Column("dep", String(8), nullable=False, comment="ICAO"),
        Column("arr", String(8), nullable=False, comment="ICAO"),
        Column(
            "block_min",
            Integer,
            nullable=False,
            comment="Estimated block time, minutes",
        ),
        Column("created", DateTime, nullable=False, comment="UTC"),
        UniqueConstraint("dep", "arr"),
        **OPTIONS,
    )
    routes.create(connection)
