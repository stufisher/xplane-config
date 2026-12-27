from sqlalchemy import ForeignKey
from sqlalchemy.orm import Mapped
from sqlalchemy.orm import mapped_column

from ..base import Base


class Gate(Base):
    """The aircraft as it passed a gate; None for what the sim didn't send"""

    __tablename__ = "approach_gates"

    flight_id: Mapped[int] = mapped_column(
        ForeignKey("flights.id", ondelete="CASCADE"),
        primary_key=True,
        init=False,
        repr=False,
    )
    approach: Mapped[int] = mapped_column(
        primary_key=True, comment="1, then 2 after a go-around, ..."
    )
    gate_ft: Mapped[int] = mapped_column(primary_key=True)
    z: Mapped[float | None] = mapped_column(
        default=None, comment="Sim zulu seconds of the day"
    )
    airport: Mapped[str | None] = mapped_column(default=None)
    runway: Mapped[str | None] = mapped_column(default=None)
    landing_conf: Mapped[str | None] = mapped_column(
        default=None, comment="Planned landing config, 3 or FULL"
    )
    height_ft: Mapped[float | None] = mapped_column(
        default=None, comment="Above airport elevation, as measured at the sample"
    )
    agl_ft: Mapped[float | None] = mapped_column(default=None)
    ias_kt: Mapped[float | None] = mapped_column(default=None)
    vapp_kt: Mapped[float | None] = mapped_column(default=None)
    vls_kt: Mapped[float | None] = mapped_column(default=None)
    vs_fpm: Mapped[float | None] = mapped_column(default=None)
    flap_lever: Mapped[float | None] = mapped_column(default=None)
    gear_down: Mapped[bool | None] = mapped_column(default=None)
    gear_lever_down: Mapped[bool | None] = mapped_column(default=None)
    bank_deg: Mapped[float | None] = mapped_column(default=None)
    gs_dev_dots: Mapped[float | None] = mapped_column(
        default=None, comment="None off an ILS"
    )
    loc_dev_dots: Mapped[float | None] = mapped_column(
        default=None, comment="None off an ILS"
    )
    stable: Mapped[bool | None] = mapped_column(
        default=None, comment="Worked out once when recorded"
    )
