from sqlalchemy import ForeignKey
from sqlalchemy.orm import Mapped
from sqlalchemy.orm import mapped_column

from ..base import Base


class Touchdown(Base):
    __tablename__ = "touchdowns"

    flight_id: Mapped[int] = mapped_column(
        ForeignKey("flights.id", ondelete="CASCADE"),
        primary_key=True,
        init=False,
        repr=False,
    )
    vs_fpm: Mapped[float] = mapped_column(
        comment="Descent rate at first contact, fpm, positive down"
    )
    g: Mapped[float] = mapped_column(comment="Peak normal load after contact")
    bounces: Mapped[int] = mapped_column(
        comment="Times back in the air before settling"
    )
    lat: Mapped[float]
    lon: Mapped[float]
    # Filled by touchdown.locate()
    icao: Mapped[str | None] = mapped_column(default=None)
    runway: Mapped[str | None] = mapped_column(
        default=None, comment="Runway end name, 27L"
    )
    past_threshold_ft: Mapped[float | None] = mapped_column(default=None)
    off_centre_ft: Mapped[float | None] = mapped_column(
        default=None, comment="Positive right of the centreline"
    )
    float_s: Mapped[float] = mapped_column(
        default=0.0, comment="Seconds from FLOAT_AGL_M to touchdown"
    )
    flare_q: Mapped[float] = mapped_column(
        default=0.0, comment="Pitch rate at touchdown, deg/s"
    )
    flare_qrad: Mapped[float] = mapped_column(
        default=0.0, comment="Pitch rate at touchdown, rad/s"
    )
    nose_rate: Mapped[float] = mapped_column(
        default=0.0, comment="Pitch rate when all wheels came down, deg/s"
    )
    pitch: Mapped[float | None] = mapped_column(default=None)
    bank: Mapped[float | None] = mapped_column(default=None)
    groundspeed_kt: Mapped[float | None] = mapped_column(default=None)
    # Filled after locate()
    vapp: Mapped[float | None] = mapped_column(
        default=None, comment="VAPP for the runway, kt"
    )
    headwind: Mapped[float | None] = mapped_column(
        default=None, comment="Headwind on the runway from its METAR, kt"
    )
    crab: Mapped[float | None] = mapped_column(
        default=None,
        comment="Heading less ground track at contact, deg, positive nose right",
    )
    wind_dir: Mapped[float | None] = mapped_column(
        default=None, comment="Sim wind at contact, from deg true"
    )
    wind_kt: Mapped[float | None] = mapped_column(default=None)
    wind_head_kt: Mapped[float | None] = mapped_column(
        default=None, comment="Sim wind along the track"
    )
    wind_cross_kt: Mapped[float | None] = mapped_column(
        default=None, comment="Sim wind across the track, positive from the right"
    )
    score: Mapped[int | None] = mapped_column(
        default=None, comment="Out of 100, worked out once when recorded"
    )
