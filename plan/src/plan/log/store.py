"""Flights recorded by the flight log, kept in SQLite beside NiceGUI's storage"""

import sqlite3
import typing
from dataclasses import dataclass
from dataclasses import field
from dataclasses import fields
from pathlib import Path
from typing import Collection

from sqlalchemy import JSON
from sqlalchemy import URL
from sqlalchemy import Boolean
from sqlalchemy import Column
from sqlalchemy import ColumnElement
from sqlalchemy import Double
from sqlalchemy import Engine
from sqlalchemy import ForeignKey
from sqlalchemy import Index
from sqlalchemy import Integer
from sqlalchemy import MetaData
from sqlalchemy import Row
from sqlalchemy import Select
from sqlalchemy import Table
from sqlalchemy import Text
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
from sqlalchemy import or_
from sqlalchemy import select
from sqlalchemy import true
from sqlalchemy import union
from sqlalchemy import update
from sqlalchemy.ext.compiler import compiles
from sqlalchemy.pool import ConnectionPoolEntry
from sqlalchemy.pool import StaticPool
from sqlalchemy.sql.compiler import SQLCompiler
from sqlalchemy.sql.functions import FunctionElement

from ..approach.gate import Gate
from ..checklist.model import AuditItem
from ..core.paths import DATA_DIR
from ..touchdown.replay import LandingRecording
from ..touchdown.replay import LandingSample
from ..touchdown.touchdown import FAIR_SHARE
from ..touchdown.touchdown import GOOD_SHARE
from ..touchdown.touchdown import Touchdown

DB_FILE = "flights.sqlite"
DAY_S = 86400


@dataclass
class TrackPoint:
    """One track sample, every TRACK_S seconds from off-block to on-block"""

    # Sim zulu seconds of the day
    z: float
    lat: float
    lon: float
    alt_ft: int | None = None
    gs_kt: int | None = None
    fob_kg: int | None = None
    ias_kt: int | None = None


@dataclass
class Flight:
    """One flight; times are sim zulu seconds of the day, fuel and weights
    kg; None for what wasn't seen, like the off-block of a flight the app
    joined in the air"""

    id: int | None = None
    # Zulu date, YYYY-MM-DD, of the first event seen
    date: str | None = None
    dep: str | None = None
    dep_runway: str | None = None
    sid: str | None = None
    arr: str | None = None
    arr_runway: str | None = None
    star: str | None = None
    approach: str | None = None
    # Where the aircraft landed when diverting
    diverted_to: str | None = None
    out_z: float | None = None
    off_z: float | None = None
    on_z: float | None = None
    in_z: float | None = None
    block_planned_kg: float | None = None
    trip_planned_kg: float | None = None
    taxi_planned_kg: float | None = None
    fob_out_kg: float | None = None
    fob_off_kg: float | None = None
    fob_on_kg: float | None = None
    fob_in_kg: float | None = None
    landing_weight_kg: float | None = None
    # MCDU INIT inputs and the alternate
    flight_no: str | None = None
    cost_index: str | None = None
    cruise_fl: int | None = None
    alternate: str | None = None
    # Weights at off-block and takeoff; CG % MAC
    zfw_kg: float | None = None
    zfwcg_mac: float | None = None
    tow_kg: float | None = None
    tocg_mac: float | None = None
    # Passengers and hold cargo as ToLiss's loading page sets them
    pax: int | None = None
    cargo_fwd_kg: float | None = None
    cargo_aft_kg: float | None = None
    # Takeoff calculation, runway lengths ft
    to_flaps: int | None = None
    v1: int | None = None
    vr: int | None = None
    v2: int | None = None
    flex: int | None = None
    trim: str | None = None
    to_required_ft: float | None = None
    to_available_ft: float | None = None
    # Raw METARs at off-block for the departure and at landing for the arrival
    dep_metar: str | None = None
    arr_metar: str | None = None
    # Landing config, 3 or FULL, the aircraft's VLS in it, the autobrake
    # armed and whether it was an autoland, AP2 engaged into the touchdown
    landing_conf: str | None = None
    vls: float | None = None
    autobrake: str | None = None
    autoland: bool | None = None
    # Height above ground, ft, the autopilot was last disconnected at in the
    # air; 0 for a single autopilot kept to touchdown, None when none was
    # engaged in the air or for an autoland
    ap_off_ft: float | None = None
    # Planned ground distance and its mean tailwind, and the distance flown
    planned_nm: float | None = None
    planned_tailwind_kt: float | None = None
    flown_nm: float | None = None
    go_arounds: int | None = None
    max_alt_ft: float | None = None
    max_gs_kt: float | None = None
    # Engine anti-ice was on at any time
    anti_ice: bool | None = None
    # Checklist items left unticked at on-block
    checklist: list[AuditItem] | None = None
    # Kept in its own table, saved with save_touchdown()
    touchdown: Touchdown | None = field(default=None, compare=False)

    @property
    def block_s(self) -> float | None:
        return _span(self.out_z, self.in_z)

    @property
    def air_s(self) -> float | None:
        return _span(self.off_z, self.on_z)

    @property
    def taxi_out_s(self) -> float | None:
        return _span(self.out_z, self.off_z)

    @property
    def taxi_in_s(self) -> float | None:
        return _span(self.on_z, self.in_z)

    @property
    def missed(self) -> int | None:
        if self.checklist is None:
            return None
        return sum(1 for f in self.checklist if f["status"] == "missed")

    @property
    def trip_used_kg(self) -> float | None:
        if self.fob_off_kg is None or self.fob_on_kg is None:
            return None
        return self.fob_off_kg - self.fob_on_kg

    @property
    def used_kg(self) -> float | None:
        """Fuel used from off-block to on-block"""
        if self.fob_out_kg is None or self.fob_in_kg is None:
            return None
        return self.fob_out_kg - self.fob_in_kg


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
    replay: bool = False
    # Last approach unstable at a gate
    unstable: bool = False
    # Checklist items missed
    missed: bool = False
    # Landing scored in this grade, as share_grade() gives it
    grade: str | None = None


@dataclass
class FlightRow:
    """A flight as the log's list shows it: only the columns the list needs,
    the rest None, with its landing score, missed checklist items and
    whether its last approach was stable"""

    flight: Flight
    score: int | None
    missed: int | None
    stable: bool | None = None


def _span_sql(start: ColumnElement, end: ColumnElement) -> ColumnElement:
    """_span() as an SQL expression"""
    return case((end >= start, end - start), else_=end - start + DAY_S)


# A taxi-out longer than this means the off-block time came after takeoff,
# as when a situation loaded in the air is read as leaving the stand; the
# off-block then counts as the takeoff. Times are seconds of the day, so a
# real taxi across midnight still has a short taxi-out.
LATE_OFF_BLOCK_S = DAY_S // 2


def fix_off_block(flight: "Flight") -> "Flight":
    """The flight with its off-block time and fuel those of its takeoff when
    off-block came after takeoff"""
    taxi = _span(flight.out_z, flight.off_z)
    if taxi is not None and taxi > LATE_OFF_BLOCK_S:
        flight.out_z, flight.fob_out_kg = flight.off_z, flight.fob_off_kg
    return flight


def _span(start: float | None, end: float | None) -> float | None:
    """Seconds from start to end, zulu seconds of the day, across midnight"""
    if start is None or end is None:
        return None
    return (end - start) % DAY_S


# None is stored as SQL NULL, so a flight without a checklist record can be
# told from one with nothing missed
COLUMN_TYPES = {
    int: Integer(),
    float: Double(),
    str: Text(),
    bool: Boolean(),
    list: JSON(none_as_null=True),
}
# Text compares case-sensitively on MariaDB, as it does on SQLite
TABLE_OPTIONS = {
    "mysql_engine": "InnoDB",
    "mysql_charset": "utf8mb4",
    "mysql_collate": "utf8mb4_bin",
}


def _columns(
    cls: type,
    skip: Collection[str] = (),
    primary_key: Collection[str] = (),
    names: dict[str, str] | None = None,
) -> list[Column]:
    """A column for each of the dataclass's fields; names gives those stored
    under another name"""
    hints = typing.get_type_hints(cls)
    columns = []
    for f in fields(cls):
        if f.name in skip:
            continue
        kind = next(
            t
            for t in typing.get_args(hints[f.name]) or (hints[f.name],)
            if t is not type(None)
        )
        columns.append(
            Column(
                (names or {}).get(f.name, f.name),
                COLUMN_TYPES[typing.get_origin(kind) or kind],
                key=f.name,
                primary_key=f.name in primary_key,
            )
        )
    return columns


def _flight_id(**kwargs) -> Column:
    """The flight a row belongs to, deleted with it"""
    return Column(
        "flight_id",
        ForeignKey("flights.id", ondelete="CASCADE"),
        nullable=False,
        **kwargs,
    )


metadata = MetaData()

flights = Table(
    "flights",
    metadata,
    Column("id", Integer, primary_key=True),
    *_columns(Flight, skip=("id", "touchdown"), names={"checklist": "checklist_json"}),
    # A deleted flight's id is never given to another
    sqlite_autoincrement=True,
    **TABLE_OPTIONS,
)
# Ordered by id, as z wraps at midnight
track_points = Table(
    "track_points",
    metadata,
    Column("id", Integer, primary_key=True),
    _flight_id(),
    *_columns(TrackPoint),
    Index("track_points_flight", "flight_id"),
    **TABLE_OPTIONS,
)
# Touchdown's measured values, and the score worked out from them
touchdowns = Table(
    "touchdowns",
    metadata,
    _flight_id(primary_key=True),
    *_columns(Touchdown),
    Column("score", Integer),
    **TABLE_OPTIONS,
)
# Each approach's gates, 1000 and 500 ft, as recorded
approach_gates = Table(
    "approach_gates",
    metadata,
    _flight_id(primary_key=True),
    *_columns(Gate, primary_key=("approach", "gate_ft")),
    **TABLE_OPTIONS,
)
# Each recorded landing approach for the replay: the thrust detents, then
# its 10 Hz samples ordered by id
landing_replays = Table(
    "landing_replays",
    metadata,
    _flight_id(primary_key=True),
    Column("approach", Integer, primary_key=True),
    Column("thr_idle", Double),
    Column("thr_cl", Double),
    Column("thr_mct", Double),
    **TABLE_OPTIONS,
)
landing_samples = Table(
    "landing_samples",
    metadata,
    Column("id", Integer, primary_key=True),
    _flight_id(),
    Column("approach", Integer, nullable=False),
    *_columns(LandingSample),
    Index("landing_samples_flight", "flight_id", "approach"),
    **TABLE_OPTIONS,
)

# The dataclasses' own columns, in field order
POINT_COLUMNS = [track_points.c[f.name] for f in fields(TrackPoint)]
TOUCHDOWN_COLUMNS = [touchdowns.c[f.name] for f in fields(Touchdown)]
GATE_COLUMNS = [approach_gates.c[f.name] for f in fields(Gate)]
SAMPLE_COLUMNS = [landing_samples.c[f.name] for f in fields(LandingSample)]
# Flight columns the list shows
ROW_COLUMNS = [
    flights.c[name]
    for name in (
        "id",
        "date",
        "flight_no",
        "dep",
        "arr",
        "diverted_to",
        "out_z",
        "off_z",
        "on_z",
        "in_z",
        "fob_off_kg",
        "fob_on_kg",
        "trip_planned_kg",
    )
]


class missed_count(FunctionElement):
    """The missed items in a checklist column; each database unpacks JSON
    its own way"""

    type = Integer()
    inherit_cache = True


@compiles(missed_count, "sqlite")
def _missed_sqlite(element: missed_count, compiler: SQLCompiler, **kwargs) -> str:
    column = compiler.process(element.clauses, **kwargs)
    return (
        f"(SELECT COUNT(*) FROM json_each({column})"
        " WHERE json_extract(value, '$.status') = 'missed')"
    )


@compiles(missed_count, "mysql", "mariadb")
def _missed_mariadb(element: missed_count, compiler: SQLCompiler, **kwargs) -> str:
    column = compiler.process(element.clauses, **kwargs)
    return (
        f"(SELECT COUNT(*) FROM JSON_TABLE({column}, '$[*]'"
        " COLUMNS (status VARCHAR(16) PATH '$.status')) items"
        " WHERE items.status = 'missed')"
    )


# Where a flight landed: the diversion airport when it diverted
LANDED_AT = func.coalesce(flights.c.diverted_to, flights.c.arr)

# The off-block time as fix_off_block() gives it
OUT_Z = case(
    (_span_sql(flights.c.out_z, flights.c.off_z) > LATE_OFF_BLOCK_S, flights.c.off_z),
    else_=flights.c.out_z,
)
DEPARTED_Z = func.coalesce(OUT_Z, flights.c.off_z)

# The list's order, newest first
LIST_ORDER = (flights.c.date.desc(), DEPARTED_Z.desc(), flights.c.id.desc())

CHECKED = flights.c.checklist.is_not(None)
MISSED = missed_count(flights.c.checklist)


def _last_approach_stable() -> ColumnElement[bool]:
    """Whether the flight's last approach was stable at every gate, NULL
    without gates"""
    gates = approach_gates.alias()
    last = (
        select(func.max(gates.c.approach))
        .where(gates.c.flight_id == flights.c.id)
        .correlate(flights)
        .scalar_subquery()
    )
    return (
        select(func.min(approach_gates.c.stable))
        .where(
            approach_gates.c.flight_id == flights.c.id,
            approach_gates.c.approach == last,
        )
        .correlate(flights)
        .scalar_subquery()
    )


STABLE = _last_approach_stable()

# A touchdown's score in each grade, as share_grade() grades it out of 100:
# the share is divided out as it is there, so a score on a bound grades the same
SCORE_SHARE = touchdowns.c.score / 100.0
GRADES = {
    "good": SCORE_SHARE >= GOOD_SHARE,
    "fair": and_(SCORE_SHARE >= FAIR_SHARE, SCORE_SHARE < GOOD_SHARE),
    "bad": SCORE_SHARE < FAIR_SHARE,
}


def _conditions(find: "ListFilter | None") -> list[ColumnElement[bool]]:
    """What a flights row must meet for find to match it"""
    if find is None:
        return []
    conditions = []
    if find.route:
        # Grouped as routes() groups them: where they landed
        dep, dest = find.route
        conditions += [flights.c.dep == dep, LANDED_AT == dest]
    text = find.text.strip().upper()
    if text:
        airports = (flights.c.dep, flights.c.arr, flights.c.diverted_to)
        matches = [
            column.startswith(text, autoescape=True)
            for column in (*airports, flights.c.date)
        ]
        matches.append(func.upper(flights.c.flight_no).contains(text, autoescape=True))
        if find.icaos:
            matches += [column.in_(find.icaos) for column in airports]
        conditions.append(or_(*matches))
    if find.replay:
        conditions.append(
            exists()
            .where(landing_replays.c.flight_id == flights.c.id)
            .correlate(flights)
        )
    if find.unstable:
        conditions.append(STABLE.is_(false()))
    if find.missed:
        conditions += [CHECKED, MISSED > 0]
    if find.grade in GRADES:
        conditions.append(
            exists()
            .where(touchdowns.c.flight_id == flights.c.id, GRADES[find.grade])
            .correlate(flights)
        )
    return conditions


def _count(column: ColumnElement) -> ColumnElement[int]:
    """The column's sum as an int, 0 without any; MariaDB sums integers as
    decimals"""
    return cast(func.coalesce(func.sum(column), 0), Integer)


def _mean(column: ColumnElement) -> ColumnElement[float]:
    return func.avg(column, type_=Double())


def _totals() -> Select:
    """LogTotals' fields over the whole log"""
    f, score = flights.c, touchdowns.c.score
    block_s, air_s = _span_sql(OUT_Z, f.in_z), _span_sql(f.off_z, f.on_z)
    trip_used_kg = f.fob_off_kg - f.fob_on_kg
    visited = union(select(f.dep.label("icao")), select(LANDED_AT)).subquery()
    # One row per approach with gates, stable when all its gates are
    approaches = (
        select(func.min(approach_gates.c.stable).label("stable"))
        .group_by(approach_gates.c.flight_id, approach_gates.c.approach)
        .subquery()
    )
    approach_count = select(func.count()).select_from(approaches)
    columns = {
        "flights": func.count(f.id),
        "airports": select(func.count(visited.c.icao)).scalar_subquery(),
        "first_date": func.min(f.date),
        "block_s": func.sum(block_s),
        "air_s": func.sum(air_s),
        "flown_nm": func.sum(f.flown_nm),
        "avg_block_s": _mean(block_s),
        "avg_air_s": _mean(air_s),
        "avg_flown_nm": _mean(f.flown_nm),
        "avg_trip_used_kg": _mean(trip_used_kg),
        "planned_nm": func.sum(f.planned_nm),
        "trip_used_kg": func.sum(trip_used_kg),
        "trip_planned_kg": func.sum(
            case((trip_used_kg.is_not(None), f.trip_planned_kg))
        ),
        "go_arounds": _count(f.go_arounds),
        "landings": func.count(score),
        "mean_score": _mean(score),
        "best_score": func.max(score),
        "checked": func.count(f.checklist),
        "clean": _count(case((and_(CHECKED, MISSED == 0), 1), else_=0)),
        "missed": _count(case((CHECKED, MISSED))),
        "approaches": approach_count.scalar_subquery(),
        "stable_approaches": approach_count.where(
            approaches.c.stable.is_(true())
        ).scalar_subquery(),
    }
    return select(*(c.label(name) for name, c in columns.items())).select_from(
        flights.outerjoin(touchdowns)
    )


def _foreign_keys_on(connection: sqlite3.Connection, _record: ConnectionPoolEntry):
    """SQLite enforces foreign keys, and so the cascades, only when asked"""
    connection.setconfig(sqlite3.SQLITE_DBCONFIG_ENABLE_FKEY, True)


def _engine(path: str | Path, read_only: bool = False) -> Engine:
    if str(path) == ":memory:":
        # The database is its connection, so every thread shares the one
        engine = create_engine(
            "sqlite://",
            poolclass=StaticPool,
            connect_args={"check_same_thread": False},
        )
    elif read_only:
        engine = create_engine(
            URL.create(
                "sqlite",
                database=Path(path).resolve().as_uri(),
                query={"mode": "ro", "uri": "true"},
            )
        )
    else:
        engine = create_engine(URL.create("sqlite", database=str(path)))
    event.listen(engine, "connect", _foreign_keys_on)
    return engine


class FlightStore:
    """Each call takes its own connection from the pool, so the event loop
    and the thread pool can read at once"""

    def __init__(self, path: str | Path | None = None, read_only: bool = False):
        if path is None:
            DATA_DIR.mkdir(parents=True, exist_ok=True)
            path = DATA_DIR / DB_FILE
        self._engine = _engine(path)
        # The tables are created before any read-only use
        metadata.create_all(self._engine)
        if read_only:
            self._engine.dispose()
            self._engine = _engine(path, read_only=True)

    def save(self, flight: Flight) -> Flight:
        """Insert a new flight, or update it once it has an id"""
        values = {key: getattr(flight, key) for key in flights.c.keys() if key != "id"}
        with self._engine.begin() as db:
            if flight.id is None:
                result = db.execute(insert(flights).values(values))
                flight.id = result.inserted_primary_key.id
            else:
                db.execute(
                    update(flights).where(flights.c.id == flight.id).values(values)
                )
        return flight

    def save_touchdown(self, flight_id: int, touchdown: Touchdown | None):
        """The flight's touchdown and its score; None removes it"""
        with self._engine.begin() as db:
            db.execute(delete(touchdowns).where(touchdowns.c.flight_id == flight_id))
            if touchdown is not None:
                db.execute(
                    insert(touchdowns).values(
                        flight_id=flight_id, **vars(touchdown), score=touchdown.score
                    )
                )

    def save_gate(self, flight_id: int, gate: Gate):
        """The gate, replacing any saved for the same approach and height"""
        with self._engine.begin() as db:
            db.execute(
                delete(approach_gates).where(
                    approach_gates.c.flight_id == flight_id,
                    approach_gates.c.approach == gate.approach,
                    approach_gates.c.gate_ft == gate.gate_ft,
                )
            )
            db.execute(insert(approach_gates).values(flight_id=flight_id, **vars(gate)))

    def gates(self, flight_id: int) -> list[Gate]:
        """The flight's gates by approach, 1000 ft before 500 ft"""
        query = (
            select(*GATE_COLUMNS)
            .where(approach_gates.c.flight_id == flight_id)
            .order_by(approach_gates.c.approach, approach_gates.c.gate_ft.desc())
        )
        with self._engine.connect() as db:
            return [Gate(*row) for row in db.execute(query)]

    def save_landing(self, flight_id: int, approach: int, recording: LandingRecording):
        """An approach's replay, replacing any saved for it, in one transaction"""
        key = {"flight_id": flight_id, "approach": approach}
        with self._engine.begin() as db:
            for table in (landing_samples, landing_replays):
                db.execute(
                    delete(table).where(
                        table.c.flight_id == flight_id, table.c.approach == approach
                    )
                )
            db.execute(
                insert(landing_replays).values(
                    **key,
                    thr_idle=recording.thr_idle,
                    thr_cl=recording.thr_cl,
                    thr_mct=recording.thr_mct,
                )
            )
            # An empty list would insert a row of defaults
            if recording.samples:
                db.execute(
                    insert(landing_samples),
                    [{**key, **vars(s)} for s in recording.samples],
                )

    def has_landing(self, flight_id: int) -> bool:
        """Whether the flight has a landing replay"""
        query = select(exists().where(landing_replays.c.flight_id == flight_id))
        with self._engine.connect() as db:
            return bool(db.scalar(query))

    def landing_flights(self, icao: str, runway: str, limit: int = 20) -> list[int]:
        """Flights with a landing replay whose touchdown was on this runway,
        newest first"""
        replays = landing_replays.c.flight_id
        query = (
            select(replays)
            .distinct()
            .join(touchdowns, touchdowns.c.flight_id == replays)
            .where(touchdowns.c.icao == icao, touchdowns.c.runway == runway)
            .order_by(replays.desc())
            .limit(limit)
        )
        with self._engine.connect() as db:
            return list(db.scalars(query))

    def replay_flights(self, limit: int) -> list[int]:
        """Flights with a landing replay, newest first"""
        replays = landing_replays.c.flight_id
        query = select(replays).distinct().order_by(replays.desc()).limit(limit)
        with self._engine.connect() as db:
            return list(db.scalars(query))

    def landing(
        self, flight_id: int, approach: int | None = None
    ) -> tuple[int, LandingRecording] | None:
        """(approach, its replay) for the given approach, or the flight's last
        one recorded; None without any"""
        replays, samples = landing_replays.c, landing_samples.c
        query = (
            select(landing_replays)
            .where(replays.flight_id == flight_id)
            .order_by(replays.approach.desc())
            .limit(1)
        )
        if approach is not None:
            query = query.where(replays.approach == approach)
        with self._engine.connect() as db:
            replay = db.execute(query).first()
            if replay is None:
                return None
            rows = db.execute(
                select(*SAMPLE_COLUMNS)
                .where(
                    samples.flight_id == flight_id, samples.approach == replay.approach
                )
                .order_by(samples.id)
            )
            return replay.approach, LandingRecording(
                samples=[LandingSample(*row) for row in rows],
                thr_idle=replay.thr_idle,
                thr_cl=replay.thr_cl,
                thr_mct=replay.thr_mct,
            )

    def add_points(self, flight_id: int, points: list[TrackPoint]):
        # An empty list would insert a row of defaults
        if not points:
            return
        with self._engine.begin() as db:
            db.execute(
                insert(track_points),
                [{"flight_id": flight_id, **vars(p)} for p in points],
            )

    def track(self, flight_id: int) -> list[TrackPoint]:
        query = (
            select(*POINT_COLUMNS)
            .where(track_points.c.flight_id == flight_id)
            .order_by(track_points.c.id)
        )
        with self._engine.connect() as db:
            return [TrackPoint(*row) for row in db.execute(query)]

    def crop_track(self, flight_id: int, first: int, last: int):
        """Keep only the flight's track points first to last, inclusive
        indices into track()"""
        point_id = track_points.c.id
        own = track_points.c.flight_id == flight_id
        with self._engine.begin() as db:
            ids = list(db.scalars(select(point_id).where(own).order_by(point_id)))
            if not 0 <= first <= last < len(ids):
                raise ValueError(f"no track points {first} to {last} of {len(ids)}")
            db.execute(
                delete(track_points).where(
                    own, or_(point_id < ids[first], point_id > ids[last])
                )
            )

    def count(self, find: ListFilter | None = None) -> int:
        """Flights, or those find matches"""
        query = select(func.count(flights.c.id)).where(*_conditions(find))
        with self._engine.connect() as db:
            return db.scalar(query)

    def rows(
        self, offset: int, limit: int, find: ListFilter | None = None
    ) -> list[FlightRow]:
        """A page of the list, newest first; only the flights find matches,
        when given"""
        query = (
            select(
                *ROW_COLUMNS,
                touchdowns.c.score,
                case((CHECKED, MISSED)).label("missed"),
                STABLE.label("stable"),
            )
            .select_from(flights.outerjoin(touchdowns))
            .where(*_conditions(find))
            .order_by(*LIST_ORDER)
            .limit(limit)
            .offset(offset)
        )
        with self._engine.connect() as db:
            return [
                FlightRow(_listed(row), row.score, row.missed, row.stable)
                for row in db.execute(query)
            ]

    def neighbours(
        self, flight_id: int, find: ListFilter | None = None
    ) -> tuple[int | None, int | None]:
        """The ids of the flights listed just before and after this one, the
        newer and the older, among those find matches; None at either end"""
        listed = (
            select(
                flights.c.id,
                func.lag(flights.c.id).over(order_by=LIST_ORDER).label("newer"),
                func.lead(flights.c.id).over(order_by=LIST_ORDER).label("older"),
            )
            .where(*_conditions(find))
            .subquery()
        )
        query = select(listed.c.newer, listed.c.older).where(listed.c.id == flight_id)
        with self._engine.connect() as db:
            row = db.execute(query).first()
        return (row.newer, row.older) if row else (None, None)

    def flight(self, flight_id: int) -> Flight | None:
        """One flight with its touchdown"""
        with self._engine.connect() as db:
            row = db.execute(select(flights).where(flights.c.id == flight_id)).first()
            if row is None:
                return None
            touchdown = db.execute(
                select(*TOUCHDOWN_COLUMNS).where(touchdowns.c.flight_id == flight_id)
            ).first()
        return fix_off_block(
            Flight(
                **dict(zip(flights.c.keys(), row, strict=True)),
                touchdown=Touchdown(*touchdown) if touchdown else None,
            )
        )

    def totals(self) -> LogTotals:
        with self._engine.connect() as db:
            return LogTotals(**db.execute(_totals()).one()._mapping)

    def airports(self) -> list[str]:
        """Every airport a flight left from, was planned to or landed at"""
        query = union(
            select(flights.c.dep),
            select(flights.c.arr),
            select(flights.c.diverted_to),
        )
        with self._engine.connect() as db:
            return [icao for icao in db.scalars(query) if icao]

    def routes(self) -> list[RouteFlown]:
        """Each distinct route flown with its number of flights, without
        loading the flights"""
        dest = LANDED_AT.label("dest")
        query = (
            select(flights.c.dep, dest, func.count(flights.c.id))
            .where(flights.c.dep.is_not(None))
            .group_by(flights.c.dep, dest)
        )
        with self._engine.connect() as db:
            return [RouteFlown(*row) for row in db.execute(query)]

    def route_flights(self, dep: str, dest: str) -> list[Flight]:
        """The flights from dep that landed at dest, as routes() groups
        them, newest first, with only the columns the list shows"""
        query = (
            select(*ROW_COLUMNS)
            .where(flights.c.dep == dep, LANDED_AT == dest)
            .order_by(*LIST_ORDER)
        )
        with self._engine.connect() as db:
            return [_listed(row) for row in db.execute(query)]

    def recent_missed(self, limit: int) -> list[int]:
        """Checklist items missed on the last flights with a checklist
        record, oldest first"""
        query = select(MISSED).where(CHECKED).order_by(*LIST_ORDER).limit(limit)
        with self._engine.connect() as db:
            return list(db.scalars(query))[::-1]

    def landings(self) -> list[Landing]:
        """Scored landings, oldest first"""
        query = (
            select(
                flights.c.id,
                flights.c.date,
                flights.c.dep,
                LANDED_AT,
                touchdowns.c.score,
                touchdowns.c.vs_fpm,
                touchdowns.c.g,
                STABLE,
            )
            .select_from(flights.join(touchdowns))
            .order_by(flights.c.date, DEPARTED_Z)
        )
        with self._engine.connect() as db:
            return [Landing(*row) for row in db.execute(query)]

    def delete(self, flight_id: int):
        """The flight, its track, touchdown, gates and landing replays"""
        with self._engine.begin() as db:
            db.execute(delete(flights).where(flights.c.id == flight_id))


def _listed(row: Row) -> Flight:
    """The flight of a row selecting ROW_COLUMNS"""
    return fix_off_block(Flight(**{c.key: row._mapping[c] for c in ROW_COLUMNS}))
