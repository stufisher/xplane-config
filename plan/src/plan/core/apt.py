import json
import logging
import math
import mmap
import os
import re
from dataclasses import dataclass
from functools import cache
from pathlib import Path
from typing import Sequence

from nicegui import run

from .geo import point_at
from .geo import true_bearing
from .units import NM_TO_M
from .xplane import XPlanePaths

logger = logging.getLogger(__name__)

TEST_DATA = """
1    21 1 0 KBFI Boeing Field King Co Intl
100  29.87   1   0 0.15 0 2 1 13L  47.53801700 -122.30746100   73.15    0.00 2  0 0 1 31R  47.52919200 -122.30000000  110.95    0.00 2  0 0 1
100  29.87   1   0 0.15 0 2 1 25L  46.53801700 -122.30746100   73.15    0.00 2  0 0 1 52R  46.52919200 -122.30000000  110.95    0.00 2  0 0 1
100  29.87   1   0 0.15 0 2 1 06  49.53801700 -102.30746100   73.15    0.00 2  0 0 1
101 49 1 08 35.04420900 -106.59855700 26 35.04420911 -106.59855711
102  H1   47.53918248 -122.30722302   2.00   10.06   10.06   1 0   0 0.25 0
21   47.53666659 -122.30585255  2 150.28   3.30 13L PAPI-2L
110  1 0.25 150.29 A2 Exit
111  47.53770968 -122.30849802
111  47.53742819 -122.30825844   3
"""


@dataclass
class Runway:
    name: str
    rwy_idx: int
    rwy_dir: int
    lat: float
    lon: float
    elevation: int
    # apt.dat surface type code, 0 when unknown
    surface: int = 0
    # Threshold displaced along the runway from this end, m
    displaced_m: float = 0.0
    width_m: float = 45.0


@dataclass
class HeadingLength:
    heading: int
    length: int
    elevation: int


@dataclass
class Gate:
    lat: float
    lon: float
    heading: int
    ramp_idx: int
    name: str
    location_type: str
    aircraft_type: str
    elevation: int


def deg2rad(deg: float):
    return deg * math.pi / 180


# Rows that end an airport: land airport, seaplane base, heliport, end of file
_AIRPORT_END = re.compile(rb"^(?:1|16|17|99)\b", re.M)


def find_airport_rows(apd: mmap.mmap, icao: bytes):
    """Return the elevation and rows of the land airport icao, or None"""
    pos = apd.find(icao)
    while pos != -1:
        line_start = apd.rfind(b"\n", 0, pos) + 1
        line_end = apd.find(b"\n", pos)
        if line_end == -1:
            line_end = len(apd)
        # 1 <elevation> <deprecated> <deprecated> <icao> <name>
        fields = apd[line_start:line_end].split()
        if len(fields) > 4 and fields[0] == b"1" and fields[4] == icao:
            end = _AIRPORT_END.search(apd, line_end)
            rows = apd[line_end : end.start() if end else len(apd)]
            return int(fields[1]), rows.decode("utf-8", "replace")
        pos = apd.find(icao, pos + 1)
    return None


@cache
def parse_airport_data(apt_path: str, icao_code: str):
    """The airport's runway ends and gates by name, read once; shared by
    every caller, so not to be changed"""
    runways = {}
    gates = {}
    with (
        open(apt_path, "rb") as apd_file,
        mmap.mmap(apd_file.fileno(), 0, access=mmap.ACCESS_READ) as apd,
    ):
        airport = find_airport_rows(apd, icao_code.encode())
    if airport is None:
        return runways, gates

    elevation, rows = airport
    rw_idx = 0
    ramp_idx = 0
    for line in rows.splitlines():
        if line.startswith("100 "):
            fields = line.split()
            rws = fields[8:]
            rw_count = int(len(rws) / 9)
            for rw_dir in range(rw_count):
                rw_fields = rws[rw_dir * 9 : rw_dir * 9 + 9]
                # Some US runways have one digit; the navdata always has two
                name = re.sub(r"^(\d)(?!\d)", r"0\1", rw_fields[0])
                runways[name] = Runway(
                    name=name,
                    rwy_idx=rw_idx,
                    rwy_dir=rw_dir,
                    lat=float(rw_fields[1]),
                    lon=float(rw_fields[2]),
                    elevation=elevation,
                    surface=int(fields[2]) if fields[2].isdigit() else 0,
                    displaced_m=float(rw_fields[3]),
                    width_m=float(fields[1]),
                )

            rw_idx += 1

        elif line.startswith("1300 "):
            gate_fields = line.split()
            # Some ramps have no name or aircraft types; they still count
            # towards the ramp index
            if len(gate_fields) >= 5:
                name = gate_fields[6] if len(gate_fields) > 6 else f"ramp {ramp_idx}"
                gates[name] = Gate(
                    lat=gate_fields[1],
                    lon=gate_fields[2],
                    ramp_idx=ramp_idx,
                    heading=gate_fields[3],
                    location_type=gate_fields[4],
                    aircraft_type=gate_fields[5] if len(gate_fields) > 5 else "",
                    name=name,
                    elevation=elevation,
                )
            ramp_idx += 1
    return runways, gates


class APT:
    def __init__(self, paths: XPlanePaths = XPlanePaths()):
        self._apt_path = paths.apt
        self._airport_runways: dict[str, dict[str, Runway]] = {}
        self._airport_ramps: dict[str, dict[str, Gate]] = {}

    async def _parse(self, icao_code: str):
        runways, gates = await run.cpu_bound(
            parse_airport_data, self._apt_path, icao_code
        )
        self._airport_runways[icao_code] = runways
        self._airport_ramps[icao_code] = gates

    async def get_runway_idx_dir(self, icao_code: str, name: str):
        if icao_code not in self._airport_runways:
            await self._parse(icao_code)
        runways = self._airport_runways[icao_code]
        if "RW" in name:
            name = name.replace("RW", "")
        return runways[name]

    async def get_ramps(
        self,
        icao_code: str,
        aircraft_type: str = "jets",
        location_types: Sequence[str] = ["gate", "tie_down"],
    ) -> dict[str, Gate]:
        if icao_code not in self._airport_ramps:
            await self._parse(icao_code)

        ramps = self._airport_ramps[icao_code]
        return {
            gate_name: gate
            for (gate_name, gate) in ramps.items()
            if aircraft_type in gate.aircraft_type
            and gate.location_type in location_types
        }

    async def get_runway_heading_and_length(self, icao_code: str, name: str):
        runway = await self.get_runway_idx_dir(icao_code, name)
        runways = self._airport_runways[icao_code]
        opposite_runway = opposite_end(runways, runway)
        if not opposite_runway:
            logger.info(f"Couldnt find opposite runway for {icao_code} {name}")
            return

        return heading_and_length(runway, opposite_runway)


def opposite_end(ends: dict[str, Runway], end: Runway) -> Runway | None:
    """The other end of end's runway among an airport's ends (name -> Runway)"""
    return next(
        (
            o
            for o in ends.values()
            if o.rwy_idx == end.rwy_idx and o.rwy_dir != end.rwy_dir
        ),
        None,
    )


def threshold(ends: dict[str, Runway], end: Runway) -> tuple[float, float]:
    """(lat, lon) of end's landing threshold, displaced along its runway"""
    position = end.lat, end.lon
    other = opposite_end(ends, end)
    if not end.displaced_m or not other:
        return position
    bearing = true_bearing(position, (other.lat, other.lon))
    return point_at(position, bearing, end.displaced_m / NM_TO_M)


def heading_and_length(runway: Runway, opposite_runway: Runway) -> HeadingLength:
    """Heading from runway's threshold to the opposite one, and the length between"""
    phi1 = deg2rad(runway.lat)
    phi2 = deg2rad(opposite_runway.lat)
    lam1 = deg2rad(runway.lon)
    lam2 = deg2rad(opposite_runway.lon)

    heading = (
        math.atan2(
            math.sin(lam2 - lam1) * math.cos(phi2),
            math.cos(phi1) * math.sin(phi2)
            - math.sin(phi1) * math.cos(phi2) * math.cos(lam2 - lam1),
        )
        * 180
        / math.pi
    )
    heading = int(math.fmod(heading + 360, 360))

    R = 6371e3
    delphi = phi2 - phi1
    dellam = lam2 - lam1

    a = math.sin(delphi / 2) * math.sin(delphi / 2) + math.cos(phi1) * math.cos(
        phi2
    ) * math.sin(dellam / 2) * math.sin(dellam / 2)

    c = 2 * math.atan2(math.sqrt(a), math.sqrt(1 - a))
    length = round(R * c)
    return HeadingLength(heading=heading, length=length, elevation=runway.elevation)


if __name__ == "__main__":
    apt = APT()
    # print(apt.get_runway_idx_dir("LSGG", "22"))
    # print(apt.get_runway_heading_and_length("LSGG", "22"))
    # print(apt.get_gates("LSGG"))

    ramps = apt.get_gates("LFLL")
    print(len(ramps), ramps)


# Airport header (1 land, 16 seaplane base, 17 heliport), its ICAO code, city
# and datum rows, and runway rows of apt.dat
_INDEX_ROWS = re.compile(
    rb"^(1|16|17) +(-?\d+) +\S+ +\S+ +(\S+) *([^\r\n]*)"
    rb"|^1302 icao_code +(\S+)"
    rb"|^1302 city +([^\r\n]+)"
    rb"|^1302 datum_lat +(\S+)"
    rb"|^1302 datum_lon +(\S+)"
    rb"|^100 +(?:\S+ +){8}(\S+) +(\S+)",
    re.M,
)
# (lat, lon, elevation ft, name, city)
SimAirport = tuple[float, float, int, str, str]
# Bumped when the cached index's fields change
_INDEX_VERSION = 4


def _scan_positions(apt_path: str) -> dict[str, SimAirport]:
    """ICAO -> (lat, lon, elevation ft, name, city) of every land airport: its
    datum, else its first runway end; city "" when not given"""
    found = {}
    airport = None

    def store():
        if not airport:
            return
        lat, lon = airport["lat"], airport["lon"]
        if (lat is None or lon is None) and airport["runway"]:
            lat, lon = airport["runway"]
        if lat is not None and lon is not None:
            found.setdefault(
                airport["icao"] or airport["ident"],
                (lat, lon, airport["elev"], airport["name"], airport["city"]),
            )

    with (
        open(apt_path, "rb") as f,
        mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ) as m,
    ):
        for match in _INDEX_ROWS.finditer(m):
            kind, elev, ident, name, code, city, dlat, dlon, rlat, rlon = match.groups()
            if ident is not None:
                store()
                # Seaplane bases and heliports only end the airport before
                if kind != b"1":
                    airport = None
                    continue
                airport = {
                    "ident": ident.decode(),
                    "icao": None,
                    "elev": int(elev),
                    "name": name.decode("utf-8", "replace").strip(),
                    "city": "",
                    "lat": None,
                    "lon": None,
                    "runway": None,
                }
            elif airport is None:
                continue
            elif code is not None:
                airport["icao"] = code.decode()
            elif city is not None:
                airport["city"] = city.decode("utf-8", "replace").strip()
            elif dlat is not None:
                airport["lat"] = float(dlat)
            elif dlon is not None:
                airport["lon"] = float(dlon)
            elif airport["runway"] is None:
                airport["runway"] = (float(rlat), float(rlon))
    store()
    return found


def airport_positions(apt_path: str, cache_dir: str | Path) -> dict[str, SimAirport]:
    """ICAO -> (lat, lon, elevation ft, name, city) from the sim's apt.dat,
    cached on disk until apt.dat changes; empty when apt.dat can't be read"""
    try:
        stat = os.stat(apt_path)
    except OSError:
        return {}
    stamp = f"{_INDEX_VERSION}-{stat.st_size}-{int(stat.st_mtime)}"
    index = os.path.join(cache_dir, "apt_positions.json")
    try:
        with open(index) as f:
            data = json.load(f)
        if data.get("stamp") == stamp:
            return {icao: tuple(p) for icao, p in data["airports"].items()}
    except (OSError, ValueError, KeyError):
        pass
    found = _scan_positions(apt_path)
    os.makedirs(cache_dir, exist_ok=True)
    partial = f"{index}.{os.getpid()}"
    with open(partial, "w") as f:
        json.dump({"stamp": stamp, "airports": found}, f)
    os.replace(partial, index)
    return found
