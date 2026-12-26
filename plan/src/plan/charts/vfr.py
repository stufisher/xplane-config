"""VFR chart data from the sim: airspace from airspaces/airspace.txt (OpenAir),
VFR reporting points from earth_fix.dat, and nearby airports."""

import math
import os
import threading
from dataclasses import dataclass
from typing import TYPE_CHECKING

from ..core.earth_nav import read_navaids
from ..core.types import AirportRecord
from ..core.xplane import XPlanePaths

if TYPE_CHECKING:
    from ..planner.generate import Generator

# (lat min, lat max, lon min, lon max)
Bounds = tuple[float, float, float, float]

# Airspace classes drawn, most restrictive last so it sits on top
DRAWN_CLASSES = ("A", "B", "C", "D", "CTR", "Q", "R", "P")
# ARINC 424 waypoint type letter for a VFR reporting point, the first of the
# three characters packed little-endian into earth_fix.dat's type column
VFR_TYPE = "V"
# airports-py types shown on a VFR chart
AIRPORT_TYPES = ("large_airport", "medium_airport", "small_airport")


@dataclass
class Airspace:
    cls: str
    name: str
    # e.g. "GND", "2500 MSL"
    lower: str
    upper: str
    # [(lat, lon)]
    polygon: list[tuple[float, float]]
    bounds: tuple[float, float, float, float]  # lat min, lat max, lon min, lon max


@dataclass
class Circuit:
    # Runway landed on, e.g. 35L
    runway: str
    # "left" or "right" hand
    side: str
    # From apt.dat's traffic pattern; else assumed left-hand
    published: bool


@dataclass
class ReportingPoint:
    ident: str
    name: str
    lat: float
    lon: float


@dataclass
class NearbyAirport:
    icao: str
    name: str
    kind: str
    lat: float
    lon: float


_lock = threading.Lock()
_airspaces: dict[str, list[Airspace]] = {}
_points: dict[str, list[ReportingPoint]] = {}
# The nearest VOR further than this gives no variation, nm
VARIATION_RANGE_NM = 150


def _dms(text: str, hemisphere: str) -> float:
    d, m, s = (float(part) for part in text.split(":"))
    value = d + m / 60 + s / 3600
    return -value if hemisphere in ("S", "W") else value


def _parse_airspaces(path: str) -> list[Airspace]:
    found = []
    cls = name = lower = upper = None
    polygon: list[tuple[float, float]] = []

    def finish():
        if cls in DRAWN_CLASSES and len(polygon) > 2:
            lats = [p[0] for p in polygon]
            lons = [p[1] for p in polygon]
            found.append(
                Airspace(
                    cls,
                    name or "",
                    lower or "",
                    upper or "",
                    list(polygon),
                    (min(lats), max(lats), min(lons), max(lons)),
                )
            )

    with open(path, encoding="utf-8", errors="replace") as f:
        for line in f:
            key, _, rest = line.strip().partition(" ")
            if key == "AC":
                finish()
                cls, name, lower, upper, polygon = rest.strip(), None, None, None, []
            elif key == "AN":
                name = rest.strip()
            elif key == "AL":
                lower = rest.strip()
            elif key == "AH":
                upper = rest.strip()
            elif key == "DP":
                parts = rest.split()
                if len(parts) == 4:
                    polygon.append((_dms(parts[0], parts[1]), _dms(parts[2], parts[3])))
    finish()
    return found


def airspaces(paths: XPlanePaths, bounds: Bounds) -> list[Airspace]:
    """Airspaces overlapping bounds (lat min, lat max, lon min, lon max); the
    file is read once"""
    path = os.path.join(
        paths.root, "Resources", "default data", "airspaces", "airspace.txt"
    )
    with _lock:
        if path not in _airspaces:
            try:
                _airspaces[path] = _parse_airspaces(path)
            except OSError:
                _airspaces[path] = []
    return [a for a in _airspaces[path] if _overlap(a.bounds, bounds)]


def reporting_points(paths: XPlanePaths, bounds: Bounds) -> list[ReportingPoint]:
    """VFR reporting points inside bounds; earth_fix.dat is read once"""
    path = paths.earth_fix
    with _lock:
        if path not in _points:
            points = []
            try:
                with open(path, encoding="utf-8", errors="replace") as f:
                    for line in f:
                        p = line.split()
                        if len(p) < 7 or not p[5].isdigit():
                            continue
                        if chr(int(p[5]) & 0xFF) != VFR_TYPE:
                            continue
                        points.append(
                            ReportingPoint(
                                p[2], " ".join(p[6:]), float(p[0]), float(p[1])
                            )
                        )
            except OSError:
                pass
            _points[path] = points
    la0, la1, lo0, lo1 = bounds
    return [p for p in _points[path] if la0 <= p.lat <= la1 and lo0 <= p.lon <= lo1]


def magnetic_variation(paths: XPlanePaths, lat: float, lon: float) -> float | None:
    """Magnetic variation, degrees east positive, of the nearest VOR in
    earth_nav.dat, whose rows carry it; None with none in range"""
    try:
        vors = [nav for nav in read_navaids(paths.earth_nav) if nav.type == "VOR"]
    except OSError:
        return None
    k = math.cos(math.radians(lat))
    best = min(
        vors,
        key=lambda v: (v.lat - lat) ** 2 + ((v.lon - lon) * k) ** 2,
        default=None,
    )
    if best is None:
        return None
    distance = math.hypot(best.lat - lat, (best.lon - lon) * k) * 60
    return best.variation if distance <= VARIATION_RANGE_NM else None


def nearby_airports(
    airports: dict[str, AirportRecord], bounds: Bounds
) -> list[NearbyAirport]:
    """Land airports inside bounds from airports-py records (ICAO -> record)"""
    la0, la1, lo0, lo1 = bounds
    found = []
    for icao, info in airports.items():
        if info.get("type") not in AIRPORT_TYPES:
            continue
        lat, lon = info.get("latitude"), info.get("longitude")
        if lat is None or lon is None or not (la0 <= lat <= la1 and lo0 <= lon <= lo1):
            continue
        found.append(
            NearbyAirport(icao, info.get("airport", ""), info["type"], lat, lon)
        )
    return found


def bounds_around(lat: float, lon: float, radius_nm: float) -> Bounds:
    """(lat min, lat max, lon min, lon max) of a square radius_nm round a point"""
    dlat = radius_nm / 60
    dlon = radius_nm / (60 * max(math.cos(math.radians(lat)), 0.1))
    return lat - dlat, lat + dlat, lon - dlon, lon + dlon


def _overlap(a: Bounds, b: Bounds) -> bool:
    return a[0] <= b[1] and b[0] <= a[1] and a[2] <= b[3] and b[2] <= a[3]


def read_vfr(
    paths: XPlanePaths,
    generator: "Generator",
    icao: str,
    runway: str | None = None,
    radius_nm: float = 20,
):
    """VfrChart round icao with the circuit to runway (35L), None when
    airports-py doesn't know the airport. The circuit side is apt.dat's
    traffic pattern for the runway, else left-hand, marked assumed."""
    from ..planner.generate import reciprocal_runway
    from .chart import airport_details
    from .chart import traffic_patterns
    from .vfr_view import VfrChart

    info = generator.airports.get(icao)
    if info is None:
        return None
    lat, lon = info["latitude"], info["longitude"]
    bounds = bounds_around(lat, lon, radius_nm * 1.2)
    ends = {
        f"RW{name}": (end.lat, end.lon)
        for name, end in generator.runway_ends(icao).items()
    }
    runways = [
        (name, end, ends.get(reciprocal_runway(name))) for name, end in ends.items()
    ]
    frequencies, transition_alt, _ = airport_details(paths.apt, icao)
    patterns = traffic_patterns(paths.apt, icao)
    circuit = None
    if runway and f"RW{runway}" in ends:
        side = patterns.get(runway)
        circuit = Circuit(runway, side or "left", side is not None)
    return VfrChart(
        icao=icao,
        name=info.get("airport", ""),
        lat=lat,
        lon=lon,
        elevation=generator.field_elevation(icao),
        frequencies=frequencies,
        transition_alt=transition_alt,
        runways=runways,
        airspaces=airspaces(paths, bounds),
        points=reporting_points(paths, bounds),
        airports=nearby_airports(generator.airports, bounds),
        radius_nm=radius_nm,
        circuit=circuit,
        variation=magnetic_variation(paths, lat, lon),
    )
