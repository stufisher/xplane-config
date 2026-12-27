"""What the flight log is asked for, and the queries that answer it"""

from dataclasses import dataclass

from sqlalchemy import ColumnElement
from sqlalchemy import Double
from sqlalchemy import Integer
from sqlalchemy import Select
from sqlalchemy import and_
from sqlalchemy import case
from sqlalchemy import cast
from sqlalchemy import false
from sqlalchemy import func
from sqlalchemy import or_
from sqlalchemy import select
from sqlalchemy import true
from sqlalchemy import union

from ...touchdown.grades import FAIR_SHARE
from ...touchdown.grades import GOOD_SHARE
from .tables.flight import Flight
from .tables.gate import Gate
from .tables.touchdown import Touchdown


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


def filter_conditions(find: ListFilter | None) -> list[ColumnElement[bool]]:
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


def totals_query() -> Select:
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
