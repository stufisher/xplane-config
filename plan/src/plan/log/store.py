"""Flights recorded by the flight log, kept in SQLite beside NiceGUI's storage"""

import json
import sqlite3
import typing
from dataclasses import astuple, dataclass, field, fields
from pathlib import Path

from ..core.paths import DATA_DIR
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
    def checklist(self) -> list[dict] | None:
        return json.loads(self.checklist_json) if self.checklist_json is not None else None

    @property
    def missed(self) -> int | None:
        found = self.checklist
        return None if found is None else sum(1 for f in found if f["status"] == "missed")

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


def _span(start, end) -> float | None:
    """Seconds from start to end, zulu seconds of the day, across midnight"""
    if start is None or end is None:
        return None
    return (end - start) % DAY_S


def _columns(cls, skip=()) -> list[tuple[str, str]]:
    """(name, SQL type) for each of the dataclass's fields"""
    hints = typing.get_type_hints(cls)
    sql = {int: "INTEGER", float: "REAL", str: "TEXT", bool: "INTEGER"}
    columns = []
    for f in fields(cls):
        if f.name in skip:
            continue
        kind = next(t for t in typing.get_args(hints[f.name]) or (hints[f.name],) if t is not type(None))
        columns.append((f.name, sql[kind]))
    return columns


def _sql(columns) -> str:
    return ", ".join(f"{name} {kind}" for name, kind in columns)


FLIGHT_COLUMNS = _columns(Flight, skip=("id", "touchdown"))
COLUMNS = [name for name, _ in FLIGHT_COLUMNS]
POINT_COLUMNS = _columns(TrackPoint)
TOUCHDOWN_COLUMNS = _columns(Touchdown)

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
"""


class FlightStore:
    def __init__(self, path: str | Path | None = None):
        if path is None:
            DATA_DIR.mkdir(parents=True, exist_ok=True)
            path = DATA_DIR / DB_FILE
        # Written from the dataref callbacks and the UI, all on the event loop
        self._db = sqlite3.connect(path, check_same_thread=False)
        self._db.row_factory = sqlite3.Row
        self._db.execute("PRAGMA foreign_keys = ON")
        self._db.executescript(SCHEMA)
        self._rescore()

    def _rescore(self):
        """Keeps stored scores in step with the current scoring"""
        for row in self._db.execute("SELECT * FROM touchdowns").fetchall():
            score = _touchdown(row).score
            if score != row["score"]:
                self._db.execute(
                    "UPDATE touchdowns SET score = ? WHERE flight_id = ?", (score, row["flight_id"])
                )
        self._db.commit()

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
            self._db.execute(f"UPDATE flights SET {sets} WHERE id = ?", [*values, flight.id])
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
                f"INSERT OR REPLACE INTO touchdowns ({', '.join(names)}) VALUES ({marks})", values
            )
        self._db.commit()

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
            f"SELECT {names} FROM track_points WHERE flight_id = ? ORDER BY id", (flight_id,)
        ).fetchall()
        return [TrackPoint(*row) for row in rows]

    def flights(self) -> list[Flight]:
        """Newest first, each with its touchdown"""
        touchdowns = {
            row["flight_id"]: _touchdown(row)
            for row in self._db.execute("SELECT * FROM touchdowns").fetchall()
        }
        rows = self._db.execute("SELECT * FROM flights ORDER BY id DESC").fetchall()
        return [Flight(**dict(row), touchdown=touchdowns.get(row["id"])) for row in rows]

    def delete(self, flight_id: int):
        """The flight, its track and touchdown"""
        self._db.execute("DELETE FROM flights WHERE id = ?", (flight_id,))
        self._db.commit()


def _touchdown(row) -> Touchdown:
    return Touchdown(**{name: row[name] for name, _ in TOUCHDOWN_COLUMNS})
