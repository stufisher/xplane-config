from datetime import datetime

from sqlalchemy import String
from sqlalchemy import UniqueConstraint
from sqlalchemy.orm import Mapped
from sqlalchemy.orm import mapped_column

from ..base import TABLE_OPTIONS
from ..base import Base


class PlannedRoute(Base):
    """A route to fly some time, planned once in each direction"""

    __tablename__ = "planned_routes"
    __table_args__ = (UniqueConstraint("dep", "arr"), TABLE_OPTIONS)

    id: Mapped[int] = mapped_column(primary_key=True, init=False)
    # MariaDB needs a length to index text
    dep: Mapped[str] = mapped_column(String(8), comment="ICAO")
    arr: Mapped[str] = mapped_column(String(8), comment="ICAO")
    block_min: Mapped[int] = mapped_column(comment="Estimated block time, minutes")
    created: Mapped[datetime] = mapped_column(comment="UTC")
