from sqlalchemy import ForeignKey
from sqlalchemy import Index
from sqlalchemy.orm import Mapped
from sqlalchemy.orm import mapped_column

from ..base import TABLE_OPTIONS
from ..base import Base


class TrackPoint(Base):
    """One track sample, every TRACK_S seconds from off-block to on-block"""

    __tablename__ = "track_points"
    __table_args__ = (Index("track_points_flight", "flight_id"), TABLE_OPTIONS)

    # The track's order, as z wraps at midnight
    id: Mapped[int] = mapped_column(primary_key=True, init=False, repr=False)
    flight_id: Mapped[int] = mapped_column(
        ForeignKey("flights.id", ondelete="CASCADE"), init=False, repr=False
    )
    z: Mapped[float] = mapped_column(comment="Sim zulu seconds of the day")
    lat: Mapped[float]
    lon: Mapped[float]
    alt_ft: Mapped[int | None] = mapped_column(default=None)
    gs_kt: Mapped[int | None] = mapped_column(default=None)
    fob_kg: Mapped[int | None] = mapped_column(default=None)
    ias_kt: Mapped[int | None] = mapped_column(default=None)
