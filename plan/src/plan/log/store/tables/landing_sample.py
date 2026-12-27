from sqlalchemy import ForeignKey
from sqlalchemy import Index
from sqlalchemy.orm import Mapped
from sqlalchemy.orm import mapped_column

from ..base import TABLE_OPTIONS
from ..base import Base


class LandingSample(Base):
    """One sample as the sim gives it; None for what it didn't send"""

    __tablename__ = "landing_samples"
    __table_args__ = (
        Index("landing_samples_flight", "flight_id", "approach"),
        TABLE_OPTIONS,
    )

    id: Mapped[int] = mapped_column(primary_key=True, init=False, repr=False)
    flight_id: Mapped[int] = mapped_column(
        ForeignKey("flights.id", ondelete="CASCADE"), init=False, repr=False
    )
    approach: Mapped[int] = mapped_column(init=False, repr=False)
    t: Mapped[float] = mapped_column(comment="Seconds from the first sample")
    lat: Mapped[float]
    lon: Mapped[float]
    alt_ft: Mapped[float | None] = mapped_column(
        default=None, comment="Above mean sea level"
    )
    agl_ft: Mapped[float | None] = mapped_column(
        default=None, comment="Above the ground"
    )
    pitch: Mapped[float | None] = mapped_column(default=None)
    bank: Mapped[float | None] = mapped_column(default=None)
    heading: Mapped[float | None] = mapped_column(default=None, comment="Degrees true")
    track: Mapped[float | None] = mapped_column(default=None, comment="Degrees true")
    ias_kt: Mapped[float | None] = mapped_column(default=None)
    gs_kt: Mapped[float | None] = mapped_column(default=None)
    vs_fpm: Mapped[float | None] = mapped_column(default=None)
    g: Mapped[float | None] = mapped_column(default=None)
    flap: Mapped[float | None] = mapped_column(
        default=None, comment="Flap lever, 0 to 4 (FULL)"
    )
    spoiler_l: Mapped[float | None] = mapped_column(
        default=None, comment="One panel per wing as ToLiss animates it"
    )
    spoiler_r: Mapped[float | None] = mapped_column(
        default=None, comment="One panel per wing as ToLiss animates it"
    )
    speedbrake_lever: Mapped[float | None] = mapped_column(
        default=None, comment="-0.5 armed"
    )
    thr1: Mapped[float | None] = mapped_column(
        default=None,
        comment="Thrust lever ratio, 0 MAX REV, then idle, CL, MCT at ToLiss's detents, 1 TOGA",
    )
    thr2: Mapped[float | None] = mapped_column(default=None, comment="As thr1")
    ap: Mapped[int | None] = mapped_column(default=None)
    gear_lever: Mapped[int | None] = mapped_column(default=None, comment="1 down")
    gear_ind_n: Mapped[int | None] = mapped_column(
        default=None, comment="0 up, 1 in transit, 2 down and locked"
    )
    gear_ind_l: Mapped[int | None] = mapped_column(
        default=None, comment="As gear_ind_n"
    )
    gear_ind_r: Mapped[int | None] = mapped_column(
        default=None, comment="As gear_ind_n"
    )
    door_n: Mapped[float | None] = mapped_column(
        default=None, comment="Non zero while open"
    )
    door_l: Mapped[float | None] = mapped_column(
        default=None, comment="Non zero while open"
    )
    door_r: Mapped[float | None] = mapped_column(
        default=None, comment="Non zero while open"
    )
    strut0: Mapped[float | None] = mapped_column(
        default=None, comment="Nose strut compression, m; reads 0"
    )
    strut1: Mapped[float | None] = mapped_column(
        default=None,
        comment="Left main strut compression, m; non zero while the wheel carries weight",
    )
    strut2: Mapped[float | None] = mapped_column(
        default=None,
        comment="Right main strut compression, m; non zero while the wheel carries weight",
    )
    gs_dev_dots: Mapped[float | None] = mapped_column(
        default=None, comment="NAV1 deviation; None without a glideslope received"
    )
    loc_dev_dots: Mapped[float | None] = mapped_column(
        default=None, comment="NAV1 deviation; None without a glideslope received"
    )
