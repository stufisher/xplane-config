from typing import Any

from sqlalchemy import JSON
from sqlalchemy import ForeignKey
from sqlalchemy import Index
from sqlalchemy.orm import Mapped
from sqlalchemy.orm import mapped_column

from ..base import TABLE_OPTIONS
from ..base import Base


class LandingCheck(Base):
    """One check of a landing, worked out when its replay is saved. The
    approach's gates have their own table, Gate"""

    __tablename__ = "landing_checks"
    __table_args__ = (Index("landing_checks_replay", "replay_id"), TABLE_OPTIONS)

    id: Mapped[int] = mapped_column(primary_key=True, init=False, repr=False)
    replay_id: Mapped[int] = mapped_column(
        ForeignKey("landing_replays.id", ondelete="CASCADE"), init=False, repr=False
    )
    check_name: Mapped[str] = mapped_column(comment="Key of TITLES, td_sink")
    t: Mapped[float] = mapped_column(comment="Seconds into the replay")
    grade: Mapped[int | None] = mapped_column(
        comment="0 ok, 1 warn, 2 bad; empty when it can't be graded"
    )
    measures: Mapped[dict[str, Any]] = mapped_column(
        JSON, comment="What was flown, by name"
    )
    faults: Mapped[list[Any]] = mapped_column(JSON, comment="Keys of FAULTS")
