from sqlalchemy import JSON
from sqlalchemy import case
from sqlalchemy import exists
from sqlalchemy import func
from sqlalchemy import select
from sqlalchemy.orm import Mapped
from sqlalchemy.orm import aliased
from sqlalchemy.orm import column_property
from sqlalchemy.orm import mapped_column
from sqlalchemy.orm import relationship

from ....checklist.model import AuditItem
from ..base import TABLE_OPTIONS
from ..base import Base
from ..expressions import DAY_S
from ..expressions import LATE_OFF_BLOCK_S
from ..expressions import at_off_block
from ..expressions import missed_count
from ..expressions import span
from .gate import Gate
from .landing_recording import LandingRecording
from .touchdown import Touchdown
from .track_point import TrackPoint

_LastGate = aliased(Gate)


class Flight(Base):
    """One flight; times are sim zulu seconds of the day, fuel and weights
    kg; None for what wasn't seen, like the off-block of a flight the app
    joined in the air"""

    __tablename__ = "flights"
    # A deleted flight's id is never given to another
    __table_args__ = {"sqlite_autoincrement": True, **TABLE_OPTIONS}

    id: Mapped[int] = mapped_column(primary_key=True, init=False)
    date: Mapped[str | None] = mapped_column(
        default=None, comment="Zulu date, YYYY-MM-DD, of the first event seen"
    )
    dep: Mapped[str | None] = mapped_column(default=None)
    dep_runway: Mapped[str | None] = mapped_column(default=None)
    sid: Mapped[str | None] = mapped_column(default=None)
    arr: Mapped[str | None] = mapped_column(default=None)
    arr_runway: Mapped[str | None] = mapped_column(default=None)
    star: Mapped[str | None] = mapped_column(default=None)
    approach: Mapped[str | None] = mapped_column(default=None)
    diverted_to: Mapped[str | None] = mapped_column(
        default=None, comment="Where the aircraft landed when diverting"
    )
    out_z: Mapped[float | None] = mapped_column(default=None, comment="Off-block")
    off_z: Mapped[float | None] = mapped_column(default=None, comment="Takeoff")
    on_z: Mapped[float | None] = mapped_column(default=None, comment="Landing")
    in_z: Mapped[float | None] = mapped_column(default=None, comment="On-block")
    block_planned_kg: Mapped[float | None] = mapped_column(default=None)
    trip_planned_kg: Mapped[float | None] = mapped_column(default=None)
    taxi_planned_kg: Mapped[float | None] = mapped_column(default=None)
    fob_out_kg: Mapped[float | None] = mapped_column(default=None)
    fob_off_kg: Mapped[float | None] = mapped_column(default=None)
    fob_on_kg: Mapped[float | None] = mapped_column(default=None)
    fob_in_kg: Mapped[float | None] = mapped_column(default=None)
    landing_weight_kg: Mapped[float | None] = mapped_column(default=None)
    flight_no: Mapped[str | None] = mapped_column(
        default=None, comment="MCDU INIT input"
    )
    cost_index: Mapped[str | None] = mapped_column(
        default=None, comment="MCDU INIT input"
    )
    cruise_fl: Mapped[int | None] = mapped_column(
        default=None, comment="MCDU INIT input"
    )
    alternate: Mapped[str | None] = mapped_column(default=None)
    zfw_kg: Mapped[float | None] = mapped_column(default=None, comment="At off-block")
    zfwcg_mac: Mapped[float | None] = mapped_column(
        default=None, comment="At off-block, % MAC"
    )
    tow_kg: Mapped[float | None] = mapped_column(default=None, comment="At takeoff")
    tocg_mac: Mapped[float | None] = mapped_column(
        default=None, comment="At takeoff, % MAC"
    )
    pax: Mapped[int | None] = mapped_column(
        default=None, comment="As ToLiss's loading page sets it"
    )
    cargo_fwd_kg: Mapped[float | None] = mapped_column(
        default=None, comment="Hold cargo as ToLiss's loading page sets it"
    )
    cargo_aft_kg: Mapped[float | None] = mapped_column(
        default=None, comment="Hold cargo as ToLiss's loading page sets it"
    )
    to_flaps: Mapped[int | None] = mapped_column(
        default=None, comment="Takeoff calculation"
    )
    v1: Mapped[int | None] = mapped_column(default=None)
    vr: Mapped[int | None] = mapped_column(default=None)
    v2: Mapped[int | None] = mapped_column(default=None)
    flex: Mapped[int | None] = mapped_column(default=None)
    trim: Mapped[str | None] = mapped_column(default=None)
    to_required_ft: Mapped[float | None] = mapped_column(
        default=None, comment="Takeoff runway length needed"
    )
    to_available_ft: Mapped[float | None] = mapped_column(
        default=None, comment="Takeoff runway length available"
    )
    dep_metar: Mapped[str | None] = mapped_column(
        default=None, comment="Raw, at off-block"
    )
    arr_metar: Mapped[str | None] = mapped_column(
        default=None, comment="Raw, at landing"
    )
    landing_conf: Mapped[str | None] = mapped_column(default=None, comment="3 or FULL")
    vls: Mapped[float | None] = mapped_column(
        default=None, comment="The aircraft's VLS in landing_conf"
    )
    autobrake: Mapped[str | None] = mapped_column(
        default=None, comment="Armed at landing"
    )
    autoland: Mapped[bool | None] = mapped_column(
        default=None, comment="AP2 engaged into the touchdown"
    )
    ap_off_ft: Mapped[float | None] = mapped_column(
        default=None,
        comment="Height above ground the autopilot was last disconnected at in the air; 0 for a single autopilot kept to touchdown, None when none was engaged in the air or for an autoland",
    )
    planned_nm: Mapped[float | None] = mapped_column(
        default=None, comment="Ground distance"
    )
    planned_tailwind_kt: Mapped[float | None] = mapped_column(
        default=None, comment="Mean over the planned route"
    )
    flown_nm: Mapped[float | None] = mapped_column(default=None)
    go_arounds: Mapped[int | None] = mapped_column(default=None)
    max_alt_ft: Mapped[float | None] = mapped_column(default=None)
    max_gs_kt: Mapped[float | None] = mapped_column(default=None)
    anti_ice: Mapped[bool | None] = mapped_column(
        default=None, comment="Engine anti-ice was on at any time"
    )
    # None is stored as SQL NULL, so a flight without a checklist record can
    # be told from one with nothing missed
    checklist: Mapped[list[AuditItem] | None] = mapped_column(
        "checklist_json",
        JSON(none_as_null=True),
        default=None,
        comment="Checklist items left unticked at on-block",
    )

    touchdown: Mapped[Touchdown | None] = relationship(
        default=None,
        cascade="all, delete-orphan",
        passive_deletes=True,
        lazy="joined",
        compare=False,
    )
    # 1000 ft before 500 ft
    gates: Mapped[list[Gate]] = relationship(
        default_factory=list,
        order_by=(Gate.approach, Gate.gate_ft.desc()),
        cascade="all, delete-orphan",
        passive_deletes=True,
        lazy="selectin",
        repr=False,
        compare=False,
    )
    # Only loaded when asked for
    track: Mapped[list[TrackPoint]] = relationship(
        default_factory=list,
        order_by=TrackPoint.id,
        cascade="all, delete-orphan",
        passive_deletes=True,
        lazy="raise",
        repr=False,
        compare=False,
    )
    replays: Mapped[list[LandingRecording]] = relationship(
        default_factory=list,
        order_by=LandingRecording.approach,
        cascade="all, delete-orphan",
        passive_deletes=True,
        lazy="raise",
        repr=False,
        compare=False,
    )

    # Worked out by the query, so up to date once loaded or saved
    block_s: Mapped[float | None] = column_property(
        span(at_off_block(out_z, off_z, out_z, off_z), in_z), init=False
    )
    air_s: Mapped[float | None] = column_property(span(off_z, on_z), init=False)
    taxi_out_s: Mapped[float | None] = column_property(
        span(at_off_block(out_z, off_z, out_z, off_z), off_z), init=False
    )
    taxi_in_s: Mapped[float | None] = column_property(span(on_z, in_z), init=False)
    trip_used_kg: Mapped[float | None] = column_property(
        fob_off_kg - fob_on_kg, init=False
    )
    # From off-block to on-block
    used_kg: Mapped[float | None] = column_property(
        at_off_block(out_z, off_z, fob_out_kg, fob_off_kg) - fob_in_kg, init=False
    )
    # Where it landed: the diversion airport when it diverted
    landed_at: Mapped[str | None] = column_property(
        func.coalesce(diverted_to, arr), init=False, repr=False
    )
    departed_z: Mapped[float | None] = column_property(
        func.coalesce(at_off_block(out_z, off_z, out_z, off_z), off_z),
        init=False,
        repr=False,
    )
    # Checklist items missed, None without a checklist record
    missed: Mapped[int | None] = column_property(
        case((checklist.is_not(None), missed_count(checklist.column))), init=False
    )
    # The last approach was stable at every gate, None without gates
    stable: Mapped[bool | None] = column_property(
        select(func.min(Gate.stable))
        .where(
            Gate.flight_id == id,
            Gate.approach
            == select(func.max(_LastGate.approach))
            .where(_LastGate.flight_id == id)
            .correlate_except(_LastGate)
            .scalar_subquery(),
        )
        .correlate_except(Gate)
        .scalar_subquery(),
        init=False,
    )
    has_replay: Mapped[bool] = column_property(
        exists()
        .where(LandingRecording.flight_id == id)
        .correlate_except(LandingRecording),
        init=False,
    )


def fix_off_block(flight: Flight) -> Flight:
    """The flight with its off-block time and fuel those of its takeoff when
    off-block came after takeoff"""
    if flight.out_z is not None and flight.off_z is not None:
        if (flight.off_z - flight.out_z) % DAY_S > LATE_OFF_BLOCK_S:
            flight.out_z, flight.fob_out_kg = flight.off_z, flight.fob_off_kg
    return flight
