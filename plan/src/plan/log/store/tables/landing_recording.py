from sqlalchemy import ForeignKey
from sqlalchemy import and_
from sqlalchemy.orm import Mapped
from sqlalchemy.orm import foreign
from sqlalchemy.orm import mapped_column
from sqlalchemy.orm import relationship

from ..base import Base
from .landing_sample import LandingSample


class LandingRecording(Base):
    """A recorded landing approach"""

    __tablename__ = "landing_replays"

    flight_id: Mapped[int] = mapped_column(
        ForeignKey("flights.id", ondelete="CASCADE"),
        primary_key=True,
        init=False,
        repr=False,
    )
    approach: Mapped[int] = mapped_column(
        primary_key=True, init=False, comment="As Gate.approach"
    )
    samples: Mapped[list[LandingSample]] = relationship(
        primaryjoin=lambda: and_(
            LandingRecording.flight_id == foreign(LandingSample.flight_id),
            LandingRecording.approach == foreign(LandingSample.approach),
        ),
        order_by=LandingSample.id,
        cascade="all, delete-orphan",
        passive_deletes=True,
        lazy="selectin",
        repr=False,
    )
    # Monotonic time of first contact, to match it with the touchdown logged
    contact_at: float | None = None
    thr_idle: Mapped[float | None] = mapped_column(
        default=None, comment="ToLiss's detent on the lever ratio"
    )
    thr_cl: Mapped[float | None] = mapped_column(default=None, comment="As thr_idle")
    thr_mct: Mapped[float | None] = mapped_column(default=None, comment="As thr_idle")
