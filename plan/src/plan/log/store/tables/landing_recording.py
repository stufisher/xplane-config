from sqlalchemy import ForeignKey
from sqlalchemy import UniqueConstraint
from sqlalchemy import and_
from sqlalchemy.orm import Mapped
from sqlalchemy.orm import foreign
from sqlalchemy.orm import mapped_column
from sqlalchemy.orm import relationship

from ..base import TABLE_OPTIONS
from ..base import Base
from .gate import Gate
from .landing_check import LandingCheck
from .landing_sample import LandingSample


class LandingRecording(Base):
    """A recorded landing approach"""

    __tablename__ = "landing_replays"
    __table_args__ = (UniqueConstraint("flight_id", "approach"), TABLE_OPTIONS)

    id: Mapped[int] = mapped_column(primary_key=True, init=False, repr=False)
    flight_id: Mapped[int] = mapped_column(
        ForeignKey("flights.id", ondelete="CASCADE"), init=False, repr=False
    )
    approach: Mapped[int] = mapped_column(init=False, comment="As Gate.approach")
    samples: Mapped[list[LandingSample]] = relationship(
        order_by=LandingSample.id,
        cascade="all, delete-orphan",
        passive_deletes=True,
        lazy="selectin",
        repr=False,
    )
    checks: Mapped[list[LandingCheck]] = relationship(
        default_factory=list,
        order_by=LandingCheck.id,
        cascade="all, delete-orphan",
        passive_deletes=True,
        lazy="raise",
        repr=False,
        compare=False,
    )
    # The approach's gates, saved with the flight
    gates: Mapped[list[Gate]] = relationship(
        primaryjoin=lambda: and_(
            LandingRecording.flight_id == foreign(Gate.flight_id),
            LandingRecording.approach == foreign(Gate.approach),
        ),
        order_by=Gate.gate_ft.desc(),
        viewonly=True,
        lazy="raise",
        init=False,
        repr=False,
        compare=False,
    )
    # Monotonic time of first contact, to match it with the touchdown logged
    contact_at: float | None = None
    thr_idle: Mapped[float | None] = mapped_column(
        default=None, comment="ToLiss's detent on the lever ratio"
    )
    thr_cl: Mapped[float | None] = mapped_column(default=None, comment="As thr_idle")
    thr_mct: Mapped[float | None] = mapped_column(default=None, comment="As thr_idle")
