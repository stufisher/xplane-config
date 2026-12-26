"""Flights recorded by the flight log, kept in SQLite beside NiceGUI's storage"""

import json
import sqlite3
import threading
import typing
from dataclasses import astuple
from dataclasses import dataclass
from dataclasses import field
from dataclasses import fields
from pathlib import Path
from typing import TYPE_CHECKING
from typing import Collection
from typing import Iterable

from ..approach.gate import Gate
from ..core.paths import DATA_DIR
from ..touchdown.replay import LandingRecording
from ..touchdown.replay import LandingSample
from ..touchdown.touchdown import FAIR_SHARE
from ..touchdown.touchdown import GOOD_SHARE
from ..touchdown.touchdown import Touchdown

if TYPE_CHECKING:
    from ..checklist.model import AuditItem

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
    # Checklist items left unticked at on-block, JSON {list, item, status}
    checklist_json: str | None = None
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
    def checklist(self) -> "list[AuditItem] | None":
        return (
            json.loads(self.checklist_json) if self.checklist_json is not None else None
        )

    @property
    def missed(self) -> int | None:
        found = self.checklist
        return (
            None if found is None else sum(1 for f in found if f["status"] == "missed")
        )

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


# Flight columns the list shows
ROW_COLUMNS = [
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
]


def _span_sql(start: str, end: str) -> str:
    """SQL for _span()"""
    return f"CASE WHEN {end} >= {start} THEN {end} - {start} ELSE {end} - {start} + {DAY_S} END"


# A taxi-out longer than this means the off-block time came after takeoff,
# as when a situation loaded in the air is read as leaving the stand; the
# off-block then counts as the takeoff. Times are seconds of the day, so a
# real taxi across midnight still has a short taxi-out.
LATE_OFF_BLOCK_S = DAY_S // 2


def _out_sql(table: str = "") -> str:
    """SQL for the off-block time as fix_off_block() gives it; table is a
    prefix such as "f." """
    out, off = f"{table}out_z", f"{table}off_z"
    return f"(CASE WHEN {_span_sql(out, off)} > {LATE_OFF_BLOCK_S} THEN {off} ELSE {out} END)"


def fix_off_block(flight: "Flight") -> "Flight":
    """The flight with its off-block time and fuel those of its takeoff when
    off-block came after takeoff"""
    taxi = _span(flight.out_z, flight.off_z)
    if taxi is not None and taxi > LATE_OFF_BLOCK_S:
        flight.out_z, flight.fob_out_kg = flight.off_z, flight.fob_off_kg
    return flight


# Missed checklist items of the flights row f
MISSED_SQL = """(SELECT COUNT(*) FROM json_each(f.checklist_json)
    WHERE json_extract(json_each.value, '$.status') = 'missed')"""

# Whether the last approach of the flights row f was stable at every gate,
# NULL without gates
STABLE_SQL = """(SELECT MIN(g.stable) FROM approach_gates g
    WHERE g.flight_id = f.id
    AND g.approach = (SELECT MAX(approach) FROM approach_gates WHERE flight_id = f.id))"""

# One row per approach with gates, stable when all its gates are
APPROACHES_SQL = """(SELECT MIN(stable) AS stable FROM approach_gates
    GROUP BY flight_id, approach)"""

# The list's order, newest first
LIST_ORDER = f"f.date DESC, COALESCE({_out_sql('f.')}, f.off_z) DESC, f.id DESC"

ROWS_SQL = f"""
SELECT {", ".join(f"f.{c}" for c in ROW_COLUMNS)}, t.score,
    CASE WHEN f.checklist_json IS NOT NULL THEN {MISSED_SQL} END AS missed,
    {STABLE_SQL} AS stable
FROM flights f LEFT JOIN touchdowns t ON t.flight_id = f.id
{{where}}
ORDER BY {LIST_ORDER}
LIMIT ? OFFSET ?
"""

# A newer and an older flight than each, in the list's order
NEIGHBOURS_SQL = f"""
SELECT newer, older FROM (
    SELECT f.id, LAG(f.id) OVER w AS newer, LEAD(f.id) OVER w AS older
    FROM flights f {{where}} WINDOW w AS (ORDER BY {LIST_ORDER})
) WHERE id = ?
"""


# A touchdown t's score in each grade, as share_grade() grades it out of
# 100: the share is divided out as it is there, so a score on a bound grades the same
GRADE_SQL = {
    "good": f"t.score / 100.0 >= {GOOD_SHARE!r}",
    "fair": f"t.score / 100.0 >= {FAIR_SHARE!r} AND t.score / 100.0 < {GOOD_SHARE!r}",
    "bad": f"t.score / 100.0 < {FAIR_SHARE!r}",
}


def _like(text: str) -> str:
    """text with LIKE's wildcards escaped by a backslash"""
    return text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _where(find: "ListFilter | None") -> tuple[str, tuple[str, ...]]:
    """The WHERE clause, on flights row f, and its parameters for find"""
    if find is None:
        return "", ()
    conditions, params = [], []
    if find.route:
        # Grouped as routes() groups them: where they landed
        conditions.append("f.dep = ? AND COALESCE(f.diverted_to, f.arr) = ?")
        params += find.route
    text = _like(find.text.strip().upper())
    if text:
        conditions.append(
            "(f.dep LIKE ? ESCAPE '\\' OR f.arr LIKE ? ESCAPE '\\' OR f.diverted_to LIKE ? ESCAPE '\\'"
            " OR f.date LIKE ? ESCAPE '\\' OR UPPER(f.flight_no) LIKE ? ESCAPE '\\')"
        )
        params += [f"{text}%"] * 4 + [f"%{text}%"]
        if find.icaos:
            marks = ", ".join("?" * len(find.icaos))
            # Joined to the text's conditions, inside their brackets
            conditions[-1] = (
                f"{conditions[-1][:-1]} OR f.dep IN ({marks}) OR f.arr IN ({marks}) OR f.diverted_to IN ({marks}))"
            )
            params += list(find.icaos) * 3
    if find.replay:
        conditions.append(
            "EXISTS (SELECT 1 FROM landing_replays r WHERE r.flight_id = f.id)"
        )
    if find.unstable:
        conditions.append(f"{STABLE_SQL} = 0")
    if find.missed:
        conditions.append(f"f.checklist_json IS NOT NULL AND {MISSED_SQL} > 0")
    if find.grade in GRADE_SQL:
        conditions.append(
            f"EXISTS (SELECT 1 FROM touchdowns t WHERE t.flight_id = f.id AND {GRADE_SQL[find.grade]})"
        )
    return ("WHERE " + " AND ".join(conditions) if conditions else ""), tuple(params)


TOTALS_SQL = f"""
SELECT
    COUNT(*) AS flights,
    (SELECT COUNT(*) FROM (
        SELECT dep AS icao FROM flights
        UNION SELECT COALESCE(diverted_to, arr) FROM flights
    ) WHERE icao IS NOT NULL) AS airports,
    MIN(date) AS first_date,
    SUM({_span_sql(_out_sql(), "in_z")}) AS block_s,
    SUM({_span_sql("off_z", "on_z")}) AS air_s,
    SUM(flown_nm) AS flown_nm,
    AVG({_span_sql(_out_sql(), "in_z")}) AS avg_block_s,
    AVG({_span_sql("off_z", "on_z")}) AS avg_air_s,
    AVG(flown_nm) AS avg_flown_nm,
    AVG(fob_off_kg - fob_on_kg) AS avg_trip_used_kg,
    SUM(planned_nm) AS planned_nm,
    SUM(fob_off_kg - fob_on_kg) AS trip_used_kg,
    SUM(CASE WHEN fob_off_kg - fob_on_kg IS NOT NULL THEN trip_planned_kg END) AS trip_planned_kg,
    COALESCE(SUM(go_arounds), 0) AS go_arounds,
    COUNT(t.score) AS landings,
    AVG(t.score) AS mean_score,
    MAX(t.score) AS best_score,
    COUNT(f.checklist_json) AS checked,
    COALESCE(SUM(f.checklist_json IS NOT NULL AND {MISSED_SQL} = 0), 0) AS clean,
    COALESCE(SUM(CASE WHEN f.checklist_json IS NOT NULL THEN {MISSED_SQL} END), 0) AS missed,
    (SELECT COUNT(*) FROM {APPROACHES_SQL}) AS approaches,
    (SELECT COUNT(*) FROM {APPROACHES_SQL} WHERE stable = 1) AS stable_approaches
FROM flights f LEFT JOIN touchdowns t ON t.flight_id = f.id
"""


def _span(start: float | None, end: float | None) -> float | None:
    """Seconds from start to end, zulu seconds of the day, across midnight"""
    if start is None or end is None:
        return None
    return (end - start) % DAY_S


def _columns(cls: type, skip: Collection[str] = ()) -> list[tuple[str, str]]:
    """(name, SQL type) for each of the dataclass's fields"""
    hints = typing.get_type_hints(cls)
    sql = {int: "INTEGER", float: "REAL", str: "TEXT", bool: "INTEGER"}
    columns = []
    for f in fields(cls):
        if f.name in skip:
            continue
        kind = next(
            t
            for t in typing.get_args(hints[f.name]) or (hints[f.name],)
            if t is not type(None)
        )
        columns.append((f.name, sql[kind]))
    return columns


def _sql(columns: Iterable[tuple[str, str]]) -> str:
    return ", ".join(f"{name} {kind}" for name, kind in columns)


FLIGHT_COLUMNS = _columns(Flight, skip=("id", "touchdown"))
COLUMNS = [name for name, _ in FLIGHT_COLUMNS]
POINT_COLUMNS = _columns(TrackPoint)
TOUCHDOWN_COLUMNS = _columns(Touchdown)
GATE_COLUMNS = _columns(Gate)
LANDING_COLUMNS = _columns(LandingSample)
# Gate fields kept as 0 or 1
GATE_BOOLS = [
    f.name for f in fields(Gate) if typing.get_type_hints(Gate)[f.name] == bool | None
]

SCHEMA = f"""
CREATE TABLE IF NOT EXISTS flights (id INTEGER PRIMARY KEY AUTOINCREMENT, {_sql(FLIGHT_COLUMNS)});
-- Ordered by rowid, as z wraps at midnight
CREATE TABLE IF NOT EXISTS track_points (
    id INTEGER PRIMARY KEY,
    flight_id INTEGER NOT NULL REFERENCES flights(id) ON DELETE CASCADE,
    {_sql(POINT_COLUMNS)}
);
CREATE INDEX IF NOT EXISTS track_points_flight ON track_points(flight_id);
-- Touchdown's measured values, and the score worked out from them
CREATE TABLE IF NOT EXISTS touchdowns (
    flight_id INTEGER PRIMARY KEY REFERENCES flights(id) ON DELETE CASCADE,
    {_sql(TOUCHDOWN_COLUMNS)},
    score INTEGER
);
-- Each approach's gates, 1000 and 500 ft, as recorded
CREATE TABLE IF NOT EXISTS approach_gates (
    flight_id INTEGER NOT NULL REFERENCES flights(id) ON DELETE CASCADE,
    {_sql(GATE_COLUMNS)},
    PRIMARY KEY (flight_id, approach, gate_ft)
);
-- Each recorded landing approach for the replay: the thrust detents, then
-- its 10 Hz samples ordered by rowid
CREATE TABLE IF NOT EXISTS landing_replays (
    flight_id INTEGER NOT NULL REFERENCES flights(id) ON DELETE CASCADE,
    approach INTEGER NOT NULL,
    thr_idle REAL,
    thr_cl REAL,
    thr_mct REAL,
    PRIMARY KEY (flight_id, approach)
);
CREATE TABLE IF NOT EXISTS landing_samples (
    id INTEGER PRIMARY KEY,
    flight_id INTEGER NOT NULL REFERENCES flights(id) ON DELETE CASCADE,
    approach INTEGER NOT NULL,
    {_sql(LANDING_COLUMNS)}
);
CREATE INDEX IF NOT EXISTS landing_samples_flight ON landing_samples(flight_id, approach);
"""


class FlightStore:
    def __init__(self, path: str | Path | None = None, read_only: bool = False):
        """read_only: a read-only connection per thread, for review pages that
        read from the event loop and the thread pool at once"""
        if path is None:
            DATA_DIR.mkdir(parents=True, exist_ok=True)
            path = DATA_DIR / DB_FILE
        self._path = path
        self._local = None
        # Written from the dataref callbacks and the UI, all on the event loop
        self._shared = sqlite3.connect(path, check_same_thread=False)
        self._shared.row_factory = sqlite3.Row
        self._shared.execute("PRAGMA foreign_keys = ON")
        # The schema is brought up to date before any read-only use
        self._shared.executescript(SCHEMA)
        if read_only:
            self._shared.close()
            self._local = threading.local()

    @property
    def _db(self) -> sqlite3.Connection:
        if self._local is None:
            return self._shared
        db = getattr(self._local, "db", None)
        if db is None:
            db = sqlite3.connect(
                f"{Path(self._path).resolve().as_uri()}?mode=ro", uri=True
            )
            db.row_factory = sqlite3.Row
            self._local.db = db
        return db

    def save(self, flight: Flight) -> Flight:
        """Insert a new flight, or update it once it has an id"""
        values = [getattr(flight, c) for c in COLUMNS]
        if flight.id is None:
            marks = ", ".join("?" for _ in COLUMNS)
            cursor = self._db.execute(
                f"INSERT INTO flights ({', '.join(COLUMNS)}) VALUES ({marks})", values
            )
            flight.id = cursor.lastrowid
        else:
            sets = ", ".join(f"{c} = ?" for c in COLUMNS)
            self._db.execute(
                f"UPDATE flights SET {sets} WHERE id = ?", [*values, flight.id]
            )
        self._db.commit()
        return flight

    def save_touchdown(self, flight_id: int, touchdown: Touchdown | None):
        """The flight's touchdown and its score; None removes it"""
        if touchdown is None:
            self._db.execute("DELETE FROM touchdowns WHERE flight_id = ?", (flight_id,))
        else:
            names = ["flight_id", *(name for name, _ in TOUCHDOWN_COLUMNS), "score"]
            values = [flight_id, *astuple(touchdown), touchdown.score]
            marks = ", ".join("?" for _ in names)
            self._db.execute(
                f"INSERT OR REPLACE INTO touchdowns ({', '.join(names)}) VALUES ({marks})",
                values,
            )
        self._db.commit()

    def save_gate(self, flight_id: int, gate: Gate):
        names = ["flight_id", *(name for name, _ in GATE_COLUMNS)]
        marks = ", ".join("?" for _ in names)
        self._db.execute(
            f"INSERT OR REPLACE INTO approach_gates ({', '.join(names)}) VALUES ({marks})",
            [flight_id, *astuple(gate)],
        )
        self._db.commit()

    def gates(self, flight_id: int) -> list[Gate]:
        """The flight's gates by approach, 1000 ft before 500 ft"""
        names = ", ".join(name for name, _ in GATE_COLUMNS)
        rows = self._db.execute(
            f"SELECT {names} FROM approach_gates WHERE flight_id = ? ORDER BY approach, gate_ft DESC",
            (flight_id,),
        ).fetchall()
        return [_gate(row) for row in rows]

    def save_landing(self, flight_id: int, approach: int, recording: LandingRecording):
        """An approach's replay, replacing any saved for it, in one transaction"""
        names = ["flight_id", "approach", *(name for name, _ in LANDING_COLUMNS)]
        marks = ", ".join("?" for _ in names)
        with self._db:
            for table in ("landing_samples", "landing_replays"):
                self._db.execute(
                    f"DELETE FROM {table} WHERE flight_id = ? AND approach = ?",
                    (flight_id, approach),
                )
            self._db.execute(
                "INSERT INTO landing_replays (flight_id, approach, thr_idle, thr_cl, thr_mct) VALUES (?, ?, ?, ?, ?)",
                (
                    flight_id,
                    approach,
                    recording.thr_idle,
                    recording.thr_cl,
                    recording.thr_mct,
                ),
            )
            self._db.executemany(
                f"INSERT INTO landing_samples ({', '.join(names)}) VALUES ({marks})",
                [(flight_id, approach, *astuple(s)) for s in recording.samples],
            )

    def has_landing(self, flight_id: int) -> bool:
        """Whether the flight has a landing replay"""
        row = self._db.execute(
            "SELECT 1 FROM landing_replays WHERE flight_id = ? LIMIT 1", (flight_id,)
        )
        return row.fetchone() is not None

    def landing_flights(self, icao: str, runway: str, limit: int = 20) -> list[int]:
        """Flights with a landing replay whose touchdown was on this runway,
        newest first"""
        rows = self._db.execute(
            "SELECT DISTINCT r.flight_id FROM landing_replays r JOIN touchdowns t ON t.flight_id = r.flight_id"
            " WHERE t.icao = ? AND t.runway = ? ORDER BY r.flight_id DESC LIMIT ?",
            (icao, runway, limit),
        )
        return [row[0] for row in rows]

    def replay_flights(self, limit: int) -> list[int]:
        """Flights with a landing replay, newest first"""
        rows = self._db.execute(
            "SELECT DISTINCT flight_id FROM landing_replays ORDER BY flight_id DESC LIMIT ?",
            (limit,),
        )
        return [row[0] for row in rows]

    def landing(
        self, flight_id: int, approach: int | None = None
    ) -> tuple[int, LandingRecording] | None:
        """(approach, its replay) for the given approach, or the flight's last
        one recorded; None without any"""
        if approach is None:
            row = self._db.execute(
                "SELECT MAX(approach) FROM landing_replays WHERE flight_id = ?",
                (flight_id,),
            ).fetchone()
            approach = row[0]
        meta = self._db.execute(
            "SELECT thr_idle, thr_cl, thr_mct FROM landing_replays WHERE flight_id = ? AND approach = ?",
            (flight_id, approach),
        ).fetchone()
        if meta is None:
            return None
        names = ", ".join(name for name, _ in LANDING_COLUMNS)
        rows = self._db.execute(
            f"SELECT {names} FROM landing_samples WHERE flight_id = ? AND approach = ? ORDER BY id",
            (flight_id, approach),
        ).fetchall()
        return approach, LandingRecording(
            samples=[LandingSample(*row) for row in rows],
            thr_idle=meta["thr_idle"],
            thr_cl=meta["thr_cl"],
            thr_mct=meta["thr_mct"],
        )

    def add_points(self, flight_id: int, points: list[TrackPoint]):
        names = ["flight_id", *(name for name, _ in POINT_COLUMNS)]
        marks = ", ".join("?" for _ in names)
        self._db.executemany(
            f"INSERT INTO track_points ({', '.join(names)}) VALUES ({marks})",
            [(flight_id, *astuple(p)) for p in points],
        )
        self._db.commit()

    def track(self, flight_id: int) -> list[TrackPoint]:
        names = ", ".join(name for name, _ in POINT_COLUMNS)
        rows = self._db.execute(
            f"SELECT {names} FROM track_points WHERE flight_id = ? ORDER BY id",
            (flight_id,),
        ).fetchall()
        return [TrackPoint(*row) for row in rows]

    def crop_track(self, flight_id: int, first: int, last: int):
        """Keep only the flight's track points first to last, inclusive
        indices into track()"""
        ids = [
            row[0]
            for row in self._db.execute(
                "SELECT id FROM track_points WHERE flight_id = ? ORDER BY id",
                (flight_id,),
            )
        ]
        if not 0 <= first <= last < len(ids):
            raise ValueError(f"no track points {first} to {last} of {len(ids)}")
        self._db.execute(
            "DELETE FROM track_points WHERE flight_id = ? AND (id < ? OR id > ?)",
            (flight_id, ids[first], ids[last]),
        )
        self._db.commit()

    def count(self, find: ListFilter | None = None) -> int:
        """Flights, or those find matches"""
        where, params = _where(find)
        return self._db.execute(
            f"SELECT COUNT(*) FROM flights f {where}", params
        ).fetchone()[0]

    def rows(
        self, offset: int, limit: int, find: ListFilter | None = None
    ) -> list[FlightRow]:
        """A page of the list, newest first; only the flights find matches,
        when given"""
        where, params = _where(find)
        rows = self._db.execute(
            ROWS_SQL.format(where=where), (*params, limit, offset)
        ).fetchall()
        return [
            FlightRow(
                fix_off_block(Flight(**{c: row[c] for c in ROW_COLUMNS})),
                row["score"],
                row["missed"],
                _bool(row["stable"]),
            )
            for row in rows
        ]

    def neighbours(
        self, flight_id: int, find: ListFilter | None = None
    ) -> tuple[int | None, int | None]:
        """The ids of the flights listed just before and after this one, the
        newer and the older, among those find matches; None at either end"""
        where, params = _where(find)
        row = self._db.execute(
            NEIGHBOURS_SQL.format(where=where), (*params, flight_id)
        ).fetchone()
        return (row["newer"], row["older"]) if row else (None, None)

    def flight(self, flight_id: int) -> Flight | None:
        """One flight with its touchdown"""
        row = self._db.execute(
            "SELECT * FROM flights WHERE id = ?", (flight_id,)
        ).fetchone()
        if row is None:
            return None
        touchdown = self._db.execute(
            "SELECT * FROM touchdowns WHERE flight_id = ?", (flight_id,)
        ).fetchone()
        return fix_off_block(
            Flight(**dict(row), touchdown=_touchdown(touchdown) if touchdown else None)
        )

    def totals(self) -> LogTotals:
        return LogTotals(**dict(self._db.execute(TOTALS_SQL).fetchone()))

    def airports(self) -> list[str]:
        """Every airport a flight left from, was planned to or landed at"""
        rows = self._db.execute("""
            SELECT dep FROM flights UNION SELECT arr FROM flights UNION SELECT diverted_to FROM flights
        """).fetchall()
        return [row[0] for row in rows if row[0]]

    def routes(self) -> list[RouteFlown]:
        """Each distinct route flown with its number of flights, without
        loading the flights"""
        rows = self._db.execute("""
            SELECT dep, COALESCE(diverted_to, arr) AS dest, COUNT(*) AS flights
            FROM flights WHERE dep IS NOT NULL GROUP BY dep, dest
        """).fetchall()
        return [RouteFlown(**dict(row)) for row in rows]

    def route_flights(self, dep: str, dest: str) -> list[Flight]:
        """The flights from dep that landed at dest, as routes() groups
        them, newest first, with only the columns the list shows"""
        rows = self._db.execute(
            f"SELECT {', '.join(ROW_COLUMNS)} FROM flights WHERE dep = ? AND COALESCE(diverted_to, arr) = ?"
            f" ORDER BY date DESC, COALESCE({_out_sql()}, off_z) DESC, id DESC",
            (dep, dest),
        ).fetchall()
        return [fix_off_block(Flight(**dict(row))) for row in rows]

    def recent_missed(self, limit: int) -> list[int]:
        """Checklist items missed on the last flights with a checklist
        record, oldest first"""
        rows = self._db.execute(
            f"SELECT {MISSED_SQL} FROM flights f WHERE f.checklist_json IS NOT NULL ORDER BY {LIST_ORDER} LIMIT ?",
            (limit,),
        ).fetchall()
        return [row[0] for row in reversed(rows)]

    def landings(self) -> list[Landing]:
        """Scored landings, oldest first"""
        rows = self._db.execute(f"""
            SELECT f.id AS flight_id, f.date, f.dep, COALESCE(f.diverted_to, f.arr) AS arr,
                t.score, t.vs_fpm, t.g, {STABLE_SQL} AS stable
            FROM flights f JOIN touchdowns t ON t.flight_id = f.id
            ORDER BY f.date, COALESCE({_out_sql("f.")}, f.off_z)
        """).fetchall()
        return [
            Landing(**{**dict(row), "stable": _bool(row["stable"])}) for row in rows
        ]

    def delete(self, flight_id: int):
        """The flight, its track, touchdown, gates and landing replays"""
        self._db.execute("DELETE FROM flights WHERE id = ?", (flight_id,))
        self._db.commit()


def _touchdown(row: sqlite3.Row) -> Touchdown:
    return Touchdown(**{name: row[name] for name, _ in TOUCHDOWN_COLUMNS})


def _bool(value: int | None) -> bool | None:
    return None if value is None else bool(value)


def _gate(row: sqlite3.Row) -> Gate:
    values = dict(row)
    for name in GATE_BOOLS:
        values[name] = _bool(values[name])
    return Gate(**values)
