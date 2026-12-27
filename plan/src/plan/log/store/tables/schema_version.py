from datetime import datetime
from typing import Literal

from sqlalchemy import String
from sqlalchemy.orm import Mapped
from sqlalchemy.orm import mapped_column

from ..base import Base


class SchemaVersion(Base):
    """A migration run on this database; the newest is its version"""

    __tablename__ = "schema_version"

    # MariaDB needs a length to index text
    filename: Mapped[str] = mapped_column(
        String(255), primary_key=True, comment="In migrations/"
    )
    start_date: Mapped[datetime] = mapped_column(comment="UTC")
    end_date: Mapped[datetime | None] = mapped_column(default=None, comment="UTC")
    status: Mapped[Literal["started", "running", "finished"]] = mapped_column(
        default="started"
    )
