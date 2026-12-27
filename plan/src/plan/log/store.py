"""Flights recorded by the flight log, kept in SQLite beside NiceGUI's storage
or in MariaDB"""

import logging
import os
import sqlite3
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from sqlalchemy import JSON
from sqlalchemy import URL
from sqlalchemy import ColumnElement
from sqlalchemy import Double
from sqlalchemy import Engine
from sqlalchemy import ForeignKey
from sqlalchemy import Index
from sqlalchemy import Integer
from sqlalchemy import Select
from sqlalchemy import and_
from sqlalchemy import case
from sqlalchemy import cast
from sqlalchemy import create_engine
from sqlalchemy import delete
from sqlalchemy import event
from sqlalchemy import exists
from sqlalchemy import false
from sqlalchemy import func
from sqlalchemy import insert
from sqlalchemy import inspect
from sqlalchemy import null
from sqlalchemy import or_
from sqlalchemy import select
from sqlalchemy import true
from sqlalchemy import union
from sqlalchemy.exc import OperationalError
from sqlalchemy.ext.compiler import compiles
from sqlalchemy.orm import Mapped
from sqlalchemy.orm import aliased
from sqlalchemy.orm import column_property
from sqlalchemy.orm import foreign
from sqlalchemy.orm import mapped_column
from sqlalchemy.orm import relationship
from sqlalchemy.orm import selectinload
from sqlalchemy.orm import sessionmaker
from sqlalchemy.orm.attributes import set_committed_value
from sqlalchemy.orm.interfaces import ORMOption
from sqlalchemy.pool import ConnectionPoolEntry
from sqlalchemy.pool import StaticPool
from sqlalchemy.sql.compiler import SQLCompiler
from sqlalchemy.sql.functions import FunctionElement

from ..checklist.model import AuditItem
from ..core.database import TABLE_OPTIONS
from ..core.database import Base
from ..core.paths import DATA_DIR
from ..touchdown.grades import FAIR_SHARE
from ..touchdown.grades import GOOD_SHARE

logger = logging.getLogger(__name__)

DB_FILE = "flights.sqlite"
DAY_S = 86400
# Rows copied at a time between databases
COPY_ROWS = 1000
# A taxi-out longer than this means the off-block time came after takeoff,
# as when a situation loaded in the air is read as leaving the stand; the
# off-block then counts as the takeoff. Times are seconds of the day, so a
# real taxi across midnight still has a short taxi-out.
LATE_OFF_BLOCK_S = DAY_S // 2


class missed_count(FunctionElement):
    """The missed items in a checklist column; each database unpacks JSON
    its own way"""

    type = Integer()
    inherit_cache = True


@compiles(missed_count, "sqlite")
def _missed_sqlite(element: missed_count, compiler: SQLCompiler, **kwargs) -> str:
    (checklist,) = element.clauses
    item = func.json_each(checklist).table_valued("value")
    query = (
        select(func.count())
        .select_from(item)
        .where(func.json_extract(item.c.value, "$.status") == "missed")
        .correlate_except(item)
    )
    return compiler.process(query.scalar_subquery(), **kwargs)


@compiles(missed_count, "mysql", "mariadb")
def _missed_mariadb(element: missed_count, compiler: SQLCompiler, **kwargs) -> str:
    (checklist,) = element.clauses
    # The paths of the missed items, NULL without any
    paths = func.json_search(checklist, "all", "missed", null(), "$[*].status")
    return compiler.process(func.coalesce(func.json_length(paths), 0), **kwargs)


def _span(start: ColumnElement, end: ColumnElement) -> ColumnElement[float]:
    """Seconds from start to end, zulu seconds of the day, across midnight"""
    return case((end >= start, end - start), else_=end - start + DAY_S)


def _at_off_block(
    out_z: ColumnElement, off_z: ColumnElement, out: ColumnElement, off: ColumnElement
) -> ColumnElement:
    """The value at off-block, as fix_off_block() gives it: out, or that of
    the takeoff, off, when off-block came after takeoff"""
    return case((_span(out_z, off_z) > LATE_OFF_BLOCK_S, off), else_=out)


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
        _span(_at_off_block(out_z, off_z, out_z, off_z), in_z), init=False
    )
    air_s: Mapped[float | None] = column_property(_span(off_z, on_z), init=False)
    taxi_out_s: Mapped[float | None] = column_property(
        _span(_at_off_block(out_z, off_z, out_z, off_z), off_z), init=False
    )
    taxi_in_s: Mapped[float | None] = column_property(_span(on_z, in_z), init=False)
    trip_used_kg: Mapped[float | None] = column_property(
        fob_off_kg - fob_on_kg, init=False
    )
    # From off-block to on-block
    used_kg: Mapped[float | None] = column_property(
        _at_off_block(out_z, off_z, fob_out_kg, fob_off_kg) - fob_in_kg, init=False
    )
    # Where it landed: the diversion airport when it diverted
    landed_at: Mapped[str | None] = column_property(
        func.coalesce(diverted_to, arr), init=False, repr=False
    )
    departed_z: Mapped[float | None] = column_property(
        func.coalesce(_at_off_block(out_z, off_z, out_z, off_z), off_z),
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


@dataclass
class LogTotals:
    """The whole log summed up; None for what no flight recorded"""

    flights: int
    airports: int
    first_date: str | None
    block_s: float | None
    air_s: float | None
    flown_nm: float | None
    # Per flight, over the flights that recorded each
    avg_block_s: float | None
    avg_air_s: float | None
    avg_flown_nm: float | None
    avg_trip_used_kg: float | None
    planned_nm: float | None
    trip_used_kg: float | None
    # Planned trip fuel of the flights whose trip fuel used is known
    trip_planned_kg: float | None
    go_arounds: int
    landings: int
    mean_score: float | None
    best_score: int | None
    # Flights with a checklist record, those with nothing missed, and the
    # items missed across them
    checked: int
    clean: int
    missed: int
    # Approaches with gates, and those stable at every gate
    approaches: int
    stable_approaches: int


@dataclass
class Landing:
    """One scored landing, as the landings chart plots it"""

    flight_id: int
    date: str | None
    dep: str | None
    # Where it landed: the diversion airport when it diverted
    arr: str | None
    score: int
    vs_fpm: float
    g: float
    # The last approach was stable at every gate; None without gates
    stable: bool | None = None


@dataclass
class RouteFlown:
    """A route and how many flights flew it; dest is where they landed,
    the diversion airport for a diverted flight"""

    dep: str
    dest: str | None
    flights: int


@dataclass(frozen=True)
class ListFilter:
    """The flights the log's list shows; the default matches all of them"""

    # (dep, where they landed), as routes() groups them
    route: tuple[str, str] | None = None
    # The start of an ICAO code or date, or part of a flight number
    text: str = ""
    # Airports text names otherwise, as by city or IATA code; flights to or
    # from them match too
    icaos: tuple[str, ...] = ()
    # (icao, runway 27L) of the touchdown
    runway: tuple[str, str] | None = None
    replay: bool = False
    # Last approach unstable at a gate
    unstable: bool = False
    # Checklist items missed
    missed: bool = False
    # Landing scored in this grade, as share_grade() gives it
    grade: str | None = None


# The list's order, newest first
LIST_ORDER = (Flight.date.desc(), Flight.departed_z.desc(), Flight.id.desc())

# A touchdown's score in each grade, as share_grade() grades it out of 100:
# the share is divided out as it is there, so a score on a bound grades the same
SCORE_SHARE = Touchdown.score / 100.0
GRADES = {
    "good": SCORE_SHARE >= GOOD_SHARE,
    "fair": and_(SCORE_SHARE >= FAIR_SHARE, SCORE_SHARE < GOOD_SHARE),
    "bad": SCORE_SHARE < FAIR_SHARE,
}


def _conditions(find: ListFilter | None) -> list[ColumnElement[bool]]:
    """What a flight must meet for find to match it"""
    if find is None:
        return []
    conditions = []
    if find.route:
        # Grouped as routes() groups them: where they landed
        dep, dest = find.route
        conditions += [Flight.dep == dep, Flight.landed_at == dest]
    text = find.text.strip().upper()
    if text:
        airports = (Flight.dep, Flight.arr, Flight.diverted_to)
        matches = [
            column.startswith(text, autoescape=True)
            for column in (*airports, Flight.date)
        ]
        matches.append(func.upper(Flight.flight_no).contains(text, autoescape=True))
        if find.icaos:
            matches += [column.in_(find.icaos) for column in airports]
        conditions.append(or_(*matches))
    if find.runway:
        icao, runway = find.runway
        conditions.append(
            Flight.touchdown.has(
                and_(Touchdown.icao == icao, Touchdown.runway == runway)
            )
        )
    if find.replay:
        conditions.append(Flight.has_replay)
    if find.unstable:
        conditions.append(Flight.stable.is_(false()))
    if find.missed:
        conditions.append(Flight.missed > 0)
    if find.grade in GRADES:
        conditions.append(Flight.touchdown.has(GRADES[find.grade]))
    return conditions


def _count(column: ColumnElement) -> ColumnElement[int]:
    """The column's sum as an int, 0 without any; MariaDB sums integers as
    decimals"""
    return cast(func.coalesce(func.sum(column), 0), Integer)


def _mean(column: ColumnElement) -> ColumnElement[float]:
    return func.avg(column, type_=Double())


def _totals() -> Select:
    """LogTotals' fields over the whole log"""
    score = Touchdown.score
    visited = union(select(Flight.dep.label("icao")), select(Flight.landed_at))
    visited = visited.subquery()
    # One row per approach with gates, stable when all its gates are
    approaches = (
        select(func.min(Gate.stable).label("stable"))
        .group_by(Gate.flight_id, Gate.approach)
        .subquery()
    )
    approach_count = select(func.count()).select_from(approaches)
    columns = {
        "flights": func.count(Flight.id),
        "airports": select(func.count(visited.c.icao)).scalar_subquery(),
        "first_date": func.min(Flight.date),
        "block_s": func.sum(Flight.block_s),
        "air_s": func.sum(Flight.air_s),
        "flown_nm": func.sum(Flight.flown_nm),
        "avg_block_s": _mean(Flight.block_s),
        "avg_air_s": _mean(Flight.air_s),
        "avg_flown_nm": _mean(Flight.flown_nm),
        "avg_trip_used_kg": _mean(Flight.trip_used_kg),
        "planned_nm": func.sum(Flight.planned_nm),
        "trip_used_kg": func.sum(Flight.trip_used_kg),
        "trip_planned_kg": func.sum(
            case((Flight.trip_used_kg.is_not(None), Flight.trip_planned_kg))
        ),
        "go_arounds": _count(Flight.go_arounds),
        "landings": func.count(score),
        "mean_score": _mean(score),
        "best_score": func.max(score),
        "checked": func.count(Flight.checklist),
        "clean": _count(case((Flight.missed == 0, 1), else_=0)),
        "missed": _count(Flight.missed),
        "approaches": approach_count.scalar_subquery(),
        "stable_approaches": approach_count.where(
            approaches.c.stable.is_(true())
        ).scalar_subquery(),
    }
    return (
        select(*(c.label(name) for name, c in columns.items()))
        .select_from(Flight)
        .outerjoin(Flight.touchdown)
    )


def _foreign_keys_on(connection: sqlite3.Connection, _record: ConnectionPoolEntry):
    """SQLite enforces foreign keys, and so the cascades, only when asked"""
    connection.setconfig(sqlite3.SQLITE_DBCONFIG_ENABLE_FKEY, True)


class FlightLogError(Exception):
    """The database can't be used as it is; the message says what to do"""


def _mariadb_url() -> str | None:
    """The MariaDB server's URL, None to use SQLite; from the environment, as
    the arguments of a running program can be read by others"""
    return os.environ.get("PLAN_DB_URL")


def _sqlite(path: str | Path | None = None, mode: str = "rw") -> Engine:
    """mode is ro, rw, or rwc to create the file; path defaults to the app's
    own log"""
    if str(path) == ":memory:":
        # The database is its connection, so every thread shares the one
        engine = create_engine(
            "sqlite://",
            poolclass=StaticPool,
            connect_args={"check_same_thread": False},
        )
    else:
        engine = create_engine(
            URL.create(
                "sqlite",
                database=Path(path or DATA_DIR / DB_FILE).resolve().as_uri(),
                query={"mode": mode, "uri": "true"},
            )
        )
    event.listen(engine, "connect", _foreign_keys_on)
    return engine


def _mariadb() -> Engine:
    url = _mariadb_url()
    if not url:
        raise FlightLogError("Set PLAN_DB_URL to the MariaDB server's URL")
    # The server closes idle connections, so each is checked before use
    return create_engine(url, pool_pre_ping=True)


def _create_sqlite_tables(path: str | Path | None):
    if path is None:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
    engine = _sqlite(path, "rwc")
    Base.metadata.create_all(engine)
    engine.dispose()


def create_tables():
    """Creates the tables the app's database lacks, leaving the others as they
    are"""
    if _mariadb_url():
        Base.metadata.create_all(_mariadb())
    else:
        _create_sqlite_tables(None)


def _missing_tables(engine: Engine) -> str:
    """The names of the tables the database lacks, empty without any"""
    present = inspect(engine).get_table_names()
    return ", ".join(sorted(Base.metadata.tables.keys() - set(present)))


def _open_sqlite(path: str | Path | None = None, read_only: bool = False) -> Engine:
    """The SQLite log, first creating what it lacks"""
    engine = _sqlite(path, "ro" if read_only else "rw")
    if str(path) == ":memory:":
        Base.metadata.create_all(engine)
        return engine
    try:
        missing = _missing_tables(engine)
    except OperationalError:
        missing = "database"
    if missing:
        logger.warning(f"Flight log: creating missing {missing}")
        _create_sqlite_tables(path)
    return engine


def _open_mariadb() -> Engine:
    """The MariaDB log, whose tables are only created by create_tables()"""
    engine = _mariadb()
    if missing := _missing_tables(engine):
        raise FlightLogError(
            f"The MariaDB flight log has no {missing}: create with plan-ui --create"
        )
    return engine


def copy_log(to_mariadb: bool, path: str | Path | None = None) -> int:
    """Copies every flight between the SQLite log at path, the app's own by
    default, and MariaDB, keeping their ids; returns how many. The log copied
    to has to be empty."""
    if to_mariadb:
        if not Path(path or DATA_DIR / DB_FILE).exists():
            raise FlightLogError(f"No flight log at {path or DATA_DIR / DB_FILE}")
        source, target = _open_sqlite(path), _open_mariadb()
    else:
        source, target = _open_mariadb(), _open_sqlite(path)
    count = select(func.count()).select_from(Flight.__table__)
    with source.connect() as read, target.begin() as write:
        if there := write.scalar(count):
            raise FlightLogError(f"The log to copy to already has {there} flights")
        for table in Base.metadata.sorted_tables:
            rows = read.execution_options(yield_per=COPY_ROWS).execute(select(table))
            for part in rows.mappings().partitions():
                write.execute(insert(table), [dict(row) for row in part])
        return write.scalar(count)


class FlightStore:
    """Sessions never leave the store: what it returns is fully loaded, but
    for the track and replays, which raise unless asked for"""

    def __init__(self, path: str | Path | None = None, read_only: bool = False):
        """path: a SQLite log; by default PLAN_DB_URL's MariaDB, or the app's
        own SQLite log without one. read_only is for SQLite: on MariaDB the
        user's rights decide."""
        if path is None and _mariadb_url():
            engine = _open_mariadb()
        else:
            engine = _open_sqlite(path, read_only)
        # Objects stay readable once their session is closed
        self._session = sessionmaker(engine, expire_on_commit=False)

    def save(self, flight: Flight):
        """Saves what changed on the flight and everything it holds"""
        new = flight.id is None
        with self._session.begin() as db:
            db.add(flight)
            db.flush()
            # The values the query works out
            db.refresh(flight, inspect(Flight).column_attrs.keys())
            if new:
                # What it doesn't hold yet is empty, not left to be loaded
                for name in inspect(flight).unloaded:
                    relation = inspect(Flight).relationships[name]
                    set_committed_value(flight, name, [] if relation.uselist else None)

    def delete(self, flight_id: int):
        """The flight and everything it holds"""
        with self._session.begin() as db:
            db.execute(delete(Flight).where(Flight.id == flight_id))

    def flight(
        self, flight_id: int, *, load_tracks: bool = False, load_replays: bool = False
    ) -> Flight | None:
        """One flight; load_tracks and load_replays for its track and replays"""
        query = select(Flight).where(Flight.id == flight_id)
        found = self._flights(query, load_tracks, load_replays)
        return found[0] if found else None

    def flights(
        self,
        find: ListFilter | None = None,
        limit: int | None = None,
        offset: int = 0,
        *,
        load_tracks: bool = False,
    ) -> list[Flight]:
        """The flights find matches, or all of them, newest first;
        load_tracks for their tracks"""
        query = (
            select(Flight)
            .where(*_conditions(find))
            .order_by(*LIST_ORDER)
            .limit(limit)
            .offset(offset)
        )
        return self._flights(query, load_tracks)

    def _flights(
        self, query: Select, load_tracks: bool, load_replays: bool = False
    ) -> list[Flight]:
        options: list[ORMOption] = []
        if load_tracks:
            options.append(selectinload(Flight.track))
        if load_replays:
            options.append(selectinload(Flight.replays))
        with self._session() as db:
            found = db.scalars(query.options(*options)).all()
        return [fix_off_block(flight) for flight in found]

    def _scalars(self, query: Select) -> list[Any]:
        with self._session() as db:
            return list(db.scalars(query))

    def count(self, find: ListFilter | None = None) -> int:
        """Flights, or those find matches"""
        return self._scalars(select(func.count(Flight.id)).where(*_conditions(find)))[0]

    def neighbours(
        self, flight_id: int, find: ListFilter | None = None
    ) -> tuple[int | None, int | None]:
        """The ids of the flights listed just before and after this one, the
        newer and the older, among those find matches; None at either end"""
        listed = (
            select(
                Flight.id,
                func.lag(Flight.id).over(order_by=LIST_ORDER).label("newer"),
                func.lead(Flight.id).over(order_by=LIST_ORDER).label("older"),
            )
            .where(*_conditions(find))
            .subquery()
        )
        query = select(listed.c.newer, listed.c.older).where(listed.c.id == flight_id)
        with self._session() as db:
            row = db.execute(query).first()
        return (row.newer, row.older) if row else (None, None)

    def totals(self) -> LogTotals:
        with self._session() as db:
            return LogTotals(**db.execute(_totals()).one()._mapping)

    def airports(self) -> list[str]:
        """Every airport a flight left from, was planned to or landed at"""
        query = union(
            select(Flight.dep), select(Flight.arr), select(Flight.diverted_to)
        )
        return [icao for icao in self._scalars(query) if icao]

    def routes(self) -> list[RouteFlown]:
        """Each distinct route flown with its number of flights, without
        loading the flights"""
        dest = Flight.landed_at.label("dest")
        query = (
            select(Flight.dep, dest, func.count(Flight.id))
            .where(Flight.dep.is_not(None))
            .group_by(Flight.dep, dest)
        )
        with self._session() as db:
            return [RouteFlown(*row) for row in db.execute(query)]

    def recent_missed(self, limit: int) -> list[int]:
        """Checklist items missed on the last flights with a checklist
        record, oldest first"""
        query = (
            select(Flight.missed)
            .where(Flight.missed.is_not(None))
            .order_by(*LIST_ORDER)
            .limit(limit)
        )
        return self._scalars(query)[::-1]

    def landings(self) -> list[Landing]:
        """Scored landings, oldest first"""
        query = (
            select(
                Flight.id,
                Flight.date,
                Flight.dep,
                Flight.landed_at,
                Touchdown.score,
                Touchdown.vs_fpm,
                Touchdown.g,
                Flight.stable,
            )
            .join(Flight.touchdown)
            .order_by(Flight.date, Flight.departed_z)
        )
        with self._session() as db:
            return [Landing(*row) for row in db.execute(query)]
