"""Flights recorded by the flight log, kept in SQLite beside NiceGUI's storage"""

import dataclasses
import json
import os
import sqlite3
from dataclasses import dataclass, fields
from pathlib import Path

from ..touchdown.touchdown import Touchdown

# NiceGUI keeps the app's settings here
STORAGE_DIR = Path(os.environ.get("NICEGUI_STORAGE_PATH", ".nicegui"))
DB_FILE = "flights.sqlite"
DAY_S = 86400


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
    # Touchdown's measured values; the score is worked out from them when read
    touchdown_json: str | None = None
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
    # [zulu s, lat, lon, altitude ft, groundspeed kt, fuel on board kg, IAS
    # kt] samples, JSON; flights before fuel and IAS have only the first five
    track_json: str | None = None
    # Checklist items left unticked at on-block, JSON {list, item, status}
    checklist_json: str | None = None

    @property
    def touchdown(self) -> Touchdown | None:
        if not self.touchdown_json:
            return None
        known = {f.name for f in fields(Touchdown)}
        values = json.loads(self.touchdown_json)
        return Touchdown(**{k: v for k, v in values.items() if k in known})

    @touchdown.setter
    def touchdown(self, touchdown: Touchdown | None):
        self.touchdown_json = json.dumps(dataclasses.asdict(touchdown)) if touchdown else None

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
    def track(self) -> list[list[float]]:
        return json.loads(self.track_json) if self.track_json else []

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


COLUMNS = [f.name for f in fields(Flight) if f.name != "id"]


class FlightStore:
    def __init__(self, path: str | Path | None = None):
        if path is None:
            STORAGE_DIR.mkdir(exist_ok=True)
            path = STORAGE_DIR / DB_FILE
        # Written from the dataref callbacks and the UI, all on the event loop
        self._db = sqlite3.connect(path, check_same_thread=False)
        self._db.row_factory = sqlite3.Row
        columns = ", ".join(f"{c}" for c in COLUMNS)
        self._db.execute(
            f"CREATE TABLE IF NOT EXISTS flights (id INTEGER PRIMARY KEY AUTOINCREMENT, {columns})"
        )
        # Fields added since the file was made
        have = {row["name"] for row in self._db.execute("PRAGMA table_info(flights)")}
        for column in COLUMNS:
            if column not in have:
                self._db.execute(f"ALTER TABLE flights ADD COLUMN {column}")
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

    def flights(self) -> list[Flight]:
        """Newest first"""
        rows = self._db.execute("SELECT * FROM flights ORDER BY id DESC").fetchall()
        return [Flight(**dict(row)) for row in rows]

    def delete(self, flight_id: int):
        self._db.execute("DELETE FROM flights WHERE id = ?", (flight_id,))
        self._db.commit()
