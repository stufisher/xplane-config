"""Generate X-Plane 1100 .fms flight plans from the sim's own navdata.

Runway, SID, airway route, STAR and approach all come from the same AIRAC
cycle as the sim, so every procedure and fix a plan names exists there.
"""

import argparse
import heapq
import math
import os
import re
import threading
from collections import Counter
from collections import defaultdict
from dataclasses import dataclass
from typing import Iterable
from typing import Iterator
from typing import Sequence

from airports.airport_data import airports as AIRPORTS

from ..core.apt import HeadingLength
from ..core.apt import Runway
from ..core.apt import SimAirport
from ..core.apt import airport_positions
from ..core.apt import heading_and_length
from ..core.apt import opposite_end
from ..core.apt import parse_airport_data
from ..core.cifp import APPROACH_TYPES
from ..core.cifp import leg_from_row
from ..core.cifp import read_rows
from ..core.cifp import runway_from_row
from ..core.cifp import with_transition
from ..core.earth_nav import read_ils
from ..core.earth_nav import read_navaids
from ..core.fms import runway_matches
from ..core.geo import nm
from ..core.geo import point_at
from ..core.geo import true_bearing
from ..core.paths import CACHE_DIR
from ..core.places import Places
from ..core.places import download_missing
from ..core.types import AirportRecord
from ..core.types import GraphNode
from ..core.types import LatLon
from ..core.units import M_TO_FT
from ..core.weather import Wind
from ..core.weather import wind_components
from ..core.xplane import DEFAULT_XPLANE_DIR
from ..core.xplane import XPlanePaths

# Transition name -> the fixes of its legs, "" or "ALL" for the common part
Transitions = dict[str, list[GraphNode]]
# (name, legs, legs, transition name or None) of a SID or STAR; the procedure's
# legs then the transition's for a SID, the other way round for a STAR, so the
# legs are always in the order flown
ProcedureOption = tuple[str, list[GraphNode], list[GraphNode], str | None]
# (preference, lowest first; name; its transitions)
ApproachOption = tuple[int, str, Transitions]
# (ident, kind, airway flown to it or "DRCT", position)
EnroutePoint = tuple[str, int | str, str, LatLon]

# Runway choice without wind or history faces the prevailing wind over Europe
PREVAILING_WIND = 250
# Below this many knots the wind does not decide the runway
MIN_WIND_KT = 5
# Below this many knots of tailwind a planned runway is kept
MIN_TAILWIND_KT = 5
# Climb and descent gradient for the altitude profile, ft per nm (~3 degrees)
GRADIENT = 318
# Direct legs between waypoints bridge free route airspace where the data has
# no airways; the cost factor keeps airways preferred wherever they exist
DCT_RADIUS = 150
DCT_FACTOR = 1.5
# Cost of switching airway, nm, so routes stay on one airway like filed routes
AIRWAY_CHANGE = 20
# Cost of flying a SID or STAR transition, nm, so one is only named when it
# shortens the route or is the way onto the airways
TRANSITION_COST = 5
# Approach types in order of preference, by the first letter of its name
APP_PREFERENCE = {"I": 0, "R": 1, "H": 1, "J": 1, "L": 2, "X": 2, "G": 2}
# Block time estimate: taxi and climb allowance plus cruise at 450 kt
BLOCK_ALLOWANCE_MIN = 20
CRUISE_NM_PER_MIN = 7.5

KIND_FIX, KIND_VOR, KIND_NDB = 11, 3, 2
# Leg.fix_kind -> kind of the fix in the route graph
NODE_KINDS = {"FIX": KIND_FIX, "VOR": KIND_VOR, "NDB": KIND_NDB, "RWY": "RWY"}

# Difficulty added by each approach tier, from coupled ILS to flown by hand
APPROACH_SCORES = {1: 0, 2: 1, 3: 2, 4: 3, 5: 5}


@dataclass
class ApproachClass:
    # 1 CAT II/III ILS, 2 CAT I ILS or GLS, 3 RNAV, 4 non-precision, 5 manual
    tier: int
    # e.g. "ILS CAT III", "LOC", "Circling", "Visual"
    kind: str

    @property
    def score(self):
        return APPROACH_SCORES[self.tier]


def classify_approach(
    name: str | None, ils_categories: dict[str, str]
) -> ApproachClass:
    """Tier of an approach from its CIFP name; ils_categories maps runway
    (26, 09L) to the ILS category, "I", "II" or "III"."""
    if not name:
        return ApproachClass(5, "Visual")
    match = re.match(r"^([A-Z])(\d{2}[LCR]?)", name)
    # Names without a runway, such as LOCA or VDMA, end in a circle to land
    if not match:
        return ApproachClass(5, "Circling")
    letter, runway = match.groups()
    if letter == "I":
        category = ils_categories.get(runway, "I")
        return ApproachClass(
            1 if category in ("II", "III") else 2, f"ILS CAT {category}"
        )
    if letter == "J":
        return ApproachClass(2, "GLS")
    kind = APPROACH_TYPES.get(letter, letter)
    return ApproachClass(3 if letter in "RHP" else 4, kind)


def reciprocal_runway(runway: str) -> str:
    """Opposite end, e.g. RW24 -> RW06, RW09L -> RW27R"""
    number = (int(runway[2:4]) + 18 - 1) % 36 + 1
    side = {"L": "R", "R": "L"}.get(runway[4:], runway[4:])
    return f"RW{number:02d}{side}"


def surface_name(code: int) -> str:
    """apt.dat runway surface code as a word; X-Plane 12 adds shades of asphalt
    (20-38) and concrete (50-57) to the original codes"""
    if code == 1 or 20 <= code <= 38:
        return "asphalt"
    if code == 2 or 50 <= code <= 57:
        return "concrete"
    return {
        3: "grass",
        4: "dirt",
        5: "gravel",
        12: "lakebed",
        13: "water",
        14: "snow",
    }.get(code)


def angle_diff(a: float, b: float) -> float:
    return abs((a - b + 180) % 360 - 180)


def runway_score(length_ft: float | None) -> int:
    """Difficulty added by a short longest runway, 0 when long or unknown"""
    if not length_ft:
        return 0
    return (
        3
        if length_ft < 5000
        else 2
        if length_ft < 6000
        else 1
        if length_ft < 7000
        else 0
    )


def block_minutes(distance: float) -> float:
    return BLOCK_ALLOWANCE_MIN + distance / CRUISE_NM_PER_MIN


# Final approach point added on the extended centreline, nm from the threshold,
# when neither a STAR nor an approach gives the plan a final
FINAL_NM = 10
# Lat/lon waypoint type in an X-Plane .fms file
KIND_LATLON = 28

# Distances searched in turn for airway points to end a route without a STAR
NO_STAR_RADII_NM = (50, 75, 100)
# Block time above which the high levels are also tried
HIGH_LEVEL_BLOCK_MIN = 90


def cruise_levels(distance: float, initial_course: float) -> list[int]:
    """Semicircular levels to try, odd eastbound and even westbound, in feet.

    Short hops stay at FL200-FL250 so the flight is not all climb and descent;
    flights over an hour and a half also try FL290-FL340.
    """
    east = initial_course < 180
    if distance < 120:
        levels = [170] if east else [180]
    else:
        levels = [210, 230, 250] if east else [200, 220, 240]
        if block_minutes(distance) > HIGH_LEVEL_BLOCK_MIN:
            levels += [290, 310, 330] if east else [300, 320, 340]
    return [fl * 100 for fl in levels]


class NavDB:
    """Fixes, navaids and the airway graph from the earth_*.dat files."""

    def __init__(self, paths: XPlanePaths):
        self.cycle = "0000"
        self.fixes = defaultdict(list)
        with open(paths.earth_fix) as f:
            for line in f:
                p = line.split()
                if len(p) < 5:
                    continue
                try:
                    lat, lon = float(p[0]), float(p[1])
                except ValueError:
                    continue
                self.fixes[(p[2], p[4])].append((lat, lon, p[3]))

        # DME rows only fill in where no VOR or NDB row exists
        self.navaids = {}
        for nav in read_navaids(paths.earth_nav):
            if nav.type in ("ILS", "LOC"):
                continue
            key = (nav.ident, nav.region, KIND_NDB if nav.type == "NDB" else KIND_VOR)
            if nav.type != "DME" or key not in self.navaids:
                self.navaids[key] = (nav.lat, nav.lon)

        # node -> {neighbour: [(airway, base ft, top ft)]}; a segment can be
        # listed once as a low and once as a high airway with different bands
        self.graph = defaultdict(lambda: defaultdict(list))
        with open(paths.earth_awy) as f:
            for line in f:
                cycle = re.search(r"data cycle (\d{4})", line)
                if cycle:
                    self.cycle = cycle.group(1)
                p = line.split()
                if len(p) < 11 or not p[2].isdigit():
                    continue
                a = (p[0], p[1], int(p[2]))
                b = (p[3], p[4], int(p[5]))
                seg = (p[10], int(p[8]) * 100, int(p[9]) * 100)
                self.graph[a][b].append(seg)
                if p[6] == "N":
                    self.graph[b][a].append(seg)

        self.pos = {}
        for node in list(self.graph):
            self.position(node)

    def position(self, node: GraphNode, airport: str | None = None) -> LatLon | None:
        if node in self.pos and airport is None:
            return self.pos[node]
        ident, region, kind = node
        found = None
        if kind in (KIND_VOR, KIND_NDB):
            found = self.navaids.get(node) or self.navaids.get(
                (ident, region, KIND_VOR if kind == KIND_NDB else KIND_NDB)
            )
        if found is None:
            rows = self.fixes.get((ident, region), [])
            rows = sorted(rows, key=lambda r: (r[2] != airport, r[2] != "ENRT"))
            if rows:
                found = rows[0][:2]
        if found is None:
            found = self.navaids.get((ident, region, KIND_VOR)) or self.navaids.get(
                (ident, region, KIND_NDB)
            )
        if airport is None:
            self.pos[node] = found
        return found

    def graph_node(self, ident: str, region: str, kind: int | str) -> GraphNode:
        """Airway node for a procedure fix, whatever kind the airway lists it as."""
        for k in (kind, KIND_FIX, KIND_VOR, KIND_NDB):
            if (ident, region, k) in self.graph:
                return (ident, region, k)
        return (ident, region, kind)


class Airport:
    """Position from airports-py, runways and procedures from its CIFP file."""

    def __init__(
        self, icao: str, info: AirportRecord, nav: NavDB | None, cifp_dir: str
    ):
        self.icao = icao
        self.lat = float(info["latitude"])
        self.lon = float(info["longitude"])
        self.runways = {}
        # Threshold elevations; the airports-py elevation field is unreliable
        self.runway_elevations = {}
        # kind -> name -> transition -> [(ident, region, kind)]
        self.procs = {"SID": {}, "STAR": {}, "APPCH": {}}
        self._nav = nav
        try:
            self._read(cifp_dir)
        except FileNotFoundError:
            pass
        self.elev = max(self.runway_elevations.values(), default=0)

    def _read(self, cifp_dir: str):
        complete = set()
        for kind, row in read_rows(cifp_dir, self.icao):
            if kind == "RWY":
                runway = runway_from_row(row)
                # Some runways have no threshold position, use the airport's
                self.runways[runway.name] = runway.position or self.pos
                if runway.elevation is not None and runway.elevation >= 0:
                    self.runway_elevations[runway.name] = runway.elevation
                continue
            if kind not in self.procs:
                continue
            leg = leg_from_row(row)
            # Engine-out SIDs are not a departure route
            if kind == "SID" and leg.route == "0":
                continue
            name = row[2].strip()
            trans = "" if kind == "APPCH" and leg.route != "A" else leg.transition
            key = (name, trans)
            if key in complete:
                continue
            legs = self.procs[kind].setdefault(name, {}).setdefault(trans, [])
            if leg.fix and (not legs or legs[-1][0] != leg.fix):
                legs.append((leg.fix, leg.region, NODE_KINDS[leg.fix_kind]))
            # Legs after the missed approach point fly the miss
            if kind == "APPCH" and leg.role == "MAPt":
                complete.add(key)

    @property
    def pos(self):
        return (self.lat, self.lon)

    def fix_pos(self, leg: GraphNode) -> LatLon:
        if leg[2] == "RWY":
            return self.runways.get(leg[0]) or self.pos
        return self._nav.position(leg, self.icao) or self.pos

    def path_length(self, legs: list[GraphNode], start: LatLon | None = None) -> float:
        points = ([start] if start else []) + [self.fix_pos(leg) for leg in legs]
        return sum(nm(a, b) for a, b in zip(points, points[1:]))

    @staticmethod
    def _split(
        transitions: Transitions, runway: str
    ) -> tuple[list[GraphNode], list[GraphNode], Transitions] | None:
        """Runway, common and enroute parts of a SID or STAR; None if runway unserved."""
        rw = {t: legs for t, legs in transitions.items() if t.startswith("RW")}
        common = transitions.get("", []) or transitions.get("ALL", [])
        enroute = {
            t: legs
            for t, legs in transitions.items()
            if t not in rw and t not in ("", "ALL")
        }
        rw_legs = []
        if rw:
            match = [t for t in rw if runway_matches(t, runway)]
            if not match:
                return None
            rw_legs = rw[match[0]]
        return rw_legs, common, enroute

    def sid_options(self, runway: str) -> list[ProcedureOption]:
        """(name, procedure legs, enroute transition legs, transition name)."""
        options = []
        for name, transitions in self.procs["SID"].items():
            split = self._split(transitions, runway)
            if split is None:
                continue
            rw_legs, common, enroute = split
            base = rw_legs + [
                leg for leg in common if not rw_legs or leg != rw_legs[-1]
            ]
            if not base and not enroute:
                continue
            if base or not enroute:
                options.append((name, base, [], None))
            for trans, legs in enroute.items():
                extra = [leg for leg in legs if not base or leg != base[-1]]
                options.append((name, base, extra, trans))
        return [o for o in options if o[1] or o[2]]

    def star_options(self, runway: str) -> list[ProcedureOption]:
        """(name, enroute transition legs, procedure legs, transition name)."""
        options = []
        for name, transitions in self.procs["STAR"].items():
            split = self._split(transitions, runway)
            if split is None:
                continue
            rw_legs, common, enroute = split
            base = common + [leg for leg in rw_legs if not common or leg != common[-1]]
            if base:
                options.append((name, [], base, None))
            for trans, legs in enroute.items():
                extra = [leg for leg in legs if not base or leg != base[0]]
                options.append((name, extra, base, trans))
        return [o for o in options if o[1] or o[2]]

    def approaches(self, runway: str) -> list[ApproachOption]:
        """Approaches to runway, most preferred first."""
        found = []
        for name, transitions in self.procs["APPCH"].items():
            m = re.match(r"^([A-Z])(\d{2}[LCR]?)", name)
            if not m or m.group(2) != runway.removeprefix("RW"):
                continue
            found.append((APP_PREFERENCE.get(m.group(1), 3), name, transitions))
        found.sort(key=lambda a: (a[0], a[1]))
        return found


def plan_headers(plan_dir: str):
    """Header keys of every .fms plan in plan_dir."""
    headers = []
    if not os.path.isdir(plan_dir):
        return headers
    for file_name in os.listdir(plan_dir):
        if not file_name.endswith(".fms"):
            continue
        head = {}
        with open(os.path.join(plan_dir, file_name)) as f:
            for line in f:
                p = line.split()
                if len(p) == 2:
                    head[p[0]] = p[1]
        headers.append(head)
    return headers


@dataclass
class Destination:
    icao: str
    iata: str
    city: str
    distance: float
    minutes: float
    # Already appears in one of the existing plans
    known: bool


@dataclass
class GeneratedPlan:
    adep: str
    ades: str
    text: str
    summary: str
    # Flight level the route was found at, e.g. 340
    cruise_fl: int


@dataclass
class RunwayChange:
    """Arrival runway the wind now favours over the planned one"""

    runway: str
    approach: str | None
    approach_class: ApproachClass
    # None when no STAR to the runway joins the planned route
    star: str | None
    star_trans: str | None
    # Tailwind on the planned runway, kt
    tailwind: float


@dataclass
class DepartureChange:
    """Departure runway the wind now favours over the planned one"""

    runway: str
    # The planned SID if it serves the runway, else one to the same fix;
    # None when none does
    sid: str | None
    sid_trans: str | None
    # Tailwind on the planned runway, kt
    tailwind: float


class Generator:
    """Plans routes on the sim's navdata, which is loaded on first use."""

    def __init__(self, paths: XPlanePaths = XPlanePaths(), places: Places = None):
        self._paths = paths
        self._places = places or Places()
        self._nav = None
        self._apt_runways = {}
        # ICAO -> Airport from _procedures
        self._cifp_airports = {}
        # The UI plans from worker threads, the navdata must only load once
        self._nav_lock = threading.Lock()
        # ICAO -> (lat, lon, elevation ft, name, city) from the sim's apt.dat,
        # None until load_sim_airports
        self._sim_airports: dict[str, SimAirport] | None = None
        self._sim_airports_lock = threading.Lock()
        self._airports = {}
        for info in AIRPORTS:
            if info.get("icao"):
                self._airports.setdefault(info["icao"], info)
        # Airports with procedures in the sim, and those with scheduled service
        self._plannable = [
            icao
            for icao, info in self._airports.items()
            if info.get("type") in ("large_airport", "medium_airport")
            and info.get("iata")
            and os.path.exists(os.path.join(paths.cifp, f"{icao}.dat"))
        ]
        self._candidates = [
            icao
            for icao in self._plannable
            if self._airports[icao].get("scheduled_service") == "TRUE"
        ]
        # With small airfields on: any land airport with procedures, IATA
        # code or not
        self._small_plannable = [
            icao
            for icao, info in self._airports.items()
            if info.get("type") in ("large_airport", "medium_airport", "small_airport")
            and os.path.exists(os.path.join(paths.cifp, f"{icao}.dat"))
        ]
        self._small_candidates = [
            icao
            for icao in self._small_plannable
            if self._airports[icao].get("scheduled_service") == "TRUE"
        ]

    @property
    def nav(self):
        with self._nav_lock:
            if self._nav is None:
                self._nav = NavDB(self._paths)
        return self._nav

    def airport(self, icao: str) -> Airport:
        info = self._airports.get(icao)
        if info is None:
            raise KeyError(f"Unknown airport {icao}")
        return Airport(icao, info, self.nav, self._paths.cifp)

    def _usage(self):
        """How often each airport's runways appear in the existing plans."""
        usage = Counter()
        for head in plan_headers(self._paths.fms_plans):
            if "ADEP" in head and "DEPRWY" in head:
                usage[(head["ADEP"], head["DEPRWY"])] += 1
            if "ADES" in head and "DESRWY" in head:
                usage[(head["ADES"], head["DESRWY"])] += 1
        return usage

    def board(self, icao: str) -> tuple[str, str]:
        """IATA code and city as plan-ui shows them, each '' when unknown."""
        place = self._places.lookup(icao)
        info = self._airports.get(icao, {})
        return place.iata or info.get("iata") or "", place.city or ""

    def openflights_iata(self, icao: str) -> str:
        """IATA code from OpenFlights alone, '' when it has none"""
        return self._places.lookup(icao).iata or ""

    def _pool(
        self, scheduled_only: bool, small: bool = False, major: bool = False
    ) -> list[str]:
        if small:
            pool = self._small_candidates if scheduled_only else self._small_plannable
        else:
            pool = self._candidates if scheduled_only else self._plannable
        if major:
            return [i for i in pool if self._airports[i].get("type") == "large_airport"]
        return pool

    def plannable(self, small: bool = False) -> list[str]:
        """Every airport plans can be made for, scheduled service or not; small
        adds small airfields"""
        return self._pool(False, small)

    def airport_choices(
        self, scheduled_only: bool = True, small: bool = False, major: bool = False
    ) -> dict[str, str]:
        """ICAO -> "City IATA (ICAO) name" for every plannable airport, by label;
        small adds small airfields, major keeps only large airports"""
        choices = {}
        for icao in self._pool(scheduled_only, small, major):
            iata, city = self.board(icao)
            name = self._airports[icao].get("airport", "")
            label = " ".join(part for part in (city, iata) if part)
            choices[icao] = f"{label} ({icao}) {name}".strip()
        return dict(sorted(choices.items(), key=lambda item: item[1]))

    def nearest_airport(
        self, lat: float, lon: float, scheduled_only: bool = True, small: bool = False
    ) -> str | None:
        """Closest plannable airport, optionally only those with scheduled
        service; small adds small airfields"""
        pool = self._pool(scheduled_only, small)
        if not pool:
            return None
        return min(
            pool,
            key=lambda icao: nm(
                (lat, lon),
                (self._airports[icao]["latitude"], self._airports[icao]["longitude"]),
            ),
        )

    def destinations(
        self,
        adep: str,
        min_minutes: float = 60,
        max_minutes: float = 90,
        only: str | None = None,
        scheduled_only: bool = True,
        small: bool = False,
        major: bool = False,
    ) -> list[Destination]:
        """Airports within the block time range, shortest first; with only,
        just that airport whatever its block time; small adds small airfields,
        major keeps only large airports"""
        info = self._airports.get(adep)
        if info is None:
            raise KeyError(f"Unknown airport {adep}")
        if only is not None and only not in self._airports:
            raise KeyError(f"Unknown airport {only}")
        origin = (info["latitude"], info["longitude"])
        known = set()
        for head in plan_headers(self._paths.fms_plans):
            known.update(head.get(k) for k in ("ADEP", "ADES"))
        found = []
        for icao in [only] if only else self._pool(scheduled_only, small, major):
            if icao == adep:
                continue
            other = self._airports[icao]
            distance = nm(origin, (other["latitude"], other["longitude"]))
            minutes = block_minutes(distance)
            if only or min_minutes <= minutes <= max_minutes:
                iata, city = self.board(icao)
                found.append(
                    Destination(icao, iata, city, distance, minutes, icao in known)
                )
        return sorted(found, key=lambda d: d.minutes)

    def runways(self, icao: str) -> list[str]:
        return sorted(self.airport(icao).runways)

    def ils_categories(self, icao: str) -> dict[str, str]:
        """Runway (26, 09L) -> ILS category, leaving out an IGS or LDA"""
        found = read_ils(self._paths.earth_nav).get(icao, {})
        return {
            runway: ils.category
            for runway, ils in found.items()
            if ils.category in ("I", "II", "III")
        }

    def approach_class(self, icao: str, approach: str | None) -> ApproachClass:
        return classify_approach(approach, self.ils_categories(icao))

    def _procedures(self, icao: str) -> Airport | None:
        """Runways and procedures from the CIFP file alone, without the
        navdata, read once per airport"""
        if icao not in self._cifp_airports:
            info = self._airports.get(icao)
            self._cifp_airports[icao] = (
                Airport(icao, info, None, self._paths.cifp) if info else None
            )
        return self._cifp_airports[icao]

    def field_elevation(self, icao: str) -> int:
        """Highest runway threshold in the navdata, ft; airports-py's often
        wrong elevation only when the navdata has none"""
        apt = self._procedures(icao)
        if apt and apt.runway_elevations:
            return apt.elev
        info = self._airports.get(icao, {})
        return int(float(info.get("elevation_ft") or 0))

    def runway_approaches(
        self, icao: str
    ) -> dict[str, list[tuple[str | None, ApproachClass]]]:
        """Runway -> [(name, class)] of every approach to it, preferred first;
        a single Visual entry when it has none"""
        apt = self._procedures(icao)
        result = {}
        for runway in sorted(apt.runways) if apt else []:
            names = [name for _, name, _ in apt.approaches(runway)] or [None]
            result[runway] = [(name, self.approach_class(icao, name)) for name in names]
        return result

    def planned_approach(
        self, icao: str, wind: Wind | None = None
    ) -> tuple[str | None, str | None, ApproachClass]:
        """(runway, name, class) the generator would pick on arrival: runway
        into the wind, then the one used most, then the prevailing wind"""
        apt = self._procedures(icao)
        runway = self._pick_runway(apt, arrival=True, wind=wind) if apt else None
        if not runway:
            return None, None, classify_approach(None, {})
        apps = apt.approaches(runway)
        name = apps[0][1] if apps else None
        return runway, name, self.approach_class(icao, name)

    @property
    def airports(self):
        """ICAO -> airports-py record for every airport it knows"""
        return self._airports

    @property
    def paths(self):
        return self._paths

    def runway_ends(self, icao: str) -> dict[str, Runway]:
        return self._runway_ends(icao)

    def _runway_ends(self, icao: str) -> dict[str, Runway]:
        """apt.dat runway ends by name (27, 09L), parsed once per airport"""
        if icao not in self._apt_runways:
            try:
                self._apt_runways[icao], _ = parse_airport_data(self._paths.apt, icao)
            except OSError:
                self._apt_runways[icao] = {}
        return self._apt_runways[icao]

    def _heading_and_length(
        self, icao: str, runway: str | None
    ) -> HeadingLength | None:
        """HeadingLength of runway (RW27 or 27) in the sim's apt.dat, None when
        unknown"""
        ends = self._runway_ends(icao)
        end = ends.get(runway.removeprefix("RW")) if runway else None
        if end is None:
            return None
        other = opposite_end(ends, end)
        return heading_and_length(end, other) if other else None

    def runway_length_ft(self, icao: str, runway: str | None) -> int | None:
        """Length of runway (RW27 or 27) in the sim's apt.dat, None when unknown"""
        found = self._heading_and_length(icao, runway)
        return round(found.length * M_TO_FT) if found else None

    def runway_heading(self, icao: str, runway: str) -> int:
        """True heading of runway (RW27 or 27); its number, which is only near
        the magnetic heading, when apt.dat lacks it"""
        found = self._heading_and_length(icao, runway)
        return found.heading if found else int(re.search(r"\d+", runway)[0]) * 10

    def _headwind(self, icao: str, runway: str, wind: Wind | None) -> float:
        return wind_components(wind, self.runway_heading(icao, runway))[0]

    def runway_surface(self, icao: str, runway: str | None) -> str | None:
        """Surface of runway (RW27 or 27), e.g. "asphalt", None when unknown"""
        end = self._runway_ends(icao).get(runway.removeprefix("RW")) if runway else None
        return surface_name(end.surface) if end else None

    def longest_runway_ft(self, icao: str) -> int | None:
        """Longest runway in the sim's apt.dat, None when unknown"""
        lengths = [
            self.runway_length_ft(icao, name) for name in self._runway_ends(icao)
        ]
        return max((length for length in lengths if length), default=None)

    def load_sim_airports(self) -> dict[str, SimAirport]:
        """The sim's airports, whose positions are used before airports-py's as
        some of those are far off; read from apt.dat the first time, which is
        slow"""
        with self._sim_airports_lock:
            if self._sim_airports is None:
                self._sim_airports = airport_positions(self._paths.apt, CACHE_DIR)
        return self._sim_airports

    @property
    def sim_airports(self) -> dict[str, SimAirport] | None:
        """The sim's airports, None until loaded"""
        return self._sim_airports

    def positions(self, icaos: Iterable[str]) -> dict[str, LatLon]:
        """ICAO -> (lat, lon) from the sim's airports once loaded, else
        airports-py's, for the airports either knows"""
        sim = self._sim_airports or {}
        found = {}
        for icao in icaos:
            if icao in sim:
                found[icao] = sim[icao][:2]
            elif icao in self._airports:
                info = self._airports[icao]
                found[icao] = (info["latitude"], info["longitude"])
        return found

    def distance_nm(self, a: str, b: str) -> float | None:
        """Great circle distance between two airports, None if either is unknown"""
        if a not in self._airports or b not in self._airports:
            return None
        pa, pb = self._airports[a], self._airports[b]
        return nm((pa["latitude"], pa["longitude"]), (pb["latitude"], pb["longitude"]))

    def _better_runway(
        self, icao: str, runway: str | None, wind: Wind | None, arrival: bool
    ) -> tuple[Airport, str, float] | None:
        """(airport, the runway to use instead, tailwind on runway in kt) when
        wind gives runway a tailwind of MIN_TAILWIND_KT or more and another
        suits it better, else None"""
        if not runway or not wind or wind[0] is None:
            return None
        tail = -self._headwind(icao, runway, wind)
        if tail < MIN_TAILWIND_KT:
            return None
        apt = self._procedures(icao)
        best = self._pick_runway(apt, arrival, wind) if apt else None
        if not best or best == runway or self._headwind(icao, best, wind) <= -tail:
            return None
        return apt, best, tail

    def runway_change(
        self,
        icao: str,
        runway: str | None,
        star: str | None,
        star_trans: str | None,
        wind: Wind | None,
        route: Sequence[str] = (),
    ) -> RunwayChange | None:
        """RunwayChange when wind gives the planned arrival runway a tailwind
        of MIN_TAILWIND_KT or more and another runway suits it better, else None.

        The proposed STAR is the planned one to the new runway, else one from
        the same entry fix, else one entered at a fix on route (names of the
        plan's waypoints), the last such fix preferred."""
        better = self._better_runway(icao, runway, wind, arrival=True)
        if better is None:
            return None
        apt, best, tail = better
        apps = apt.approaches(best)
        approach = apps[0][1] if apps else None
        new_star, new_trans = self.star_for(icao, runway, best, star, star_trans, route)
        return RunwayChange(
            runway=best,
            approach=approach,
            approach_class=self.approach_class(icao, approach),
            star=new_star,
            star_trans=new_trans,
            tailwind=tail,
        )

    def sid_choices(
        self, icao: str, runway: str | None
    ) -> list[tuple[str, str | None]]:
        """(SID, transition) pairs from runway, transition None for the SID
        on its own"""
        apt = self._procedures(icao)
        if apt is None or not runway:
            return []
        return list(dict.fromkeys((o[0], o[3]) for o in apt.sid_options(runway)))

    def sid_for(
        self, icao: str, runway: str, sid: str | None, sid_trans: str | None
    ) -> tuple[str | None, str | None]:
        """(SID, transition) from runway nearest the planned one: the same SID
        and transition, else the same SID, else one ending at the same fix (a
        SID is named by that fix, then a number and letter, so BENI5A from one
        runway is BENI3B from the other), else (None, None)"""
        if not sid:
            return None, None
        choices = self.sid_choices(icao, runway)
        for wanted in ((sid, sid_trans), (sid, None)):
            if wanted in choices:
                return wanted
        fix = sid[:-2]
        for name, trans in choices:
            if name[:-2] == fix and trans == sid_trans:
                return name, trans
        return next(((n, t) for n, t in choices if n[:-2] == fix), (None, None))

    def departure_change(
        self,
        icao: str,
        runway: str | None,
        sid: str | None,
        sid_trans: str | None,
        wind: Wind | None,
    ) -> DepartureChange | None:
        """DepartureChange when wind gives the planned departure runway a
        tailwind of MIN_TAILWIND_KT or more and another runway suits it better,
        else None"""
        better = self._better_runway(icao, runway, wind, arrival=False)
        if better is None:
            return None
        _, best, tail = better
        new_sid, new_trans = self.sid_for(icao, best, sid, sid_trans)
        return DepartureChange(best, new_sid, new_trans, tail)

    def star_choices(
        self, icao: str, runway: str | None
    ) -> list[tuple[str, str | None]]:
        """(STAR, transition) pairs serving runway, transition None for the
        STAR on its own"""
        apt = self._procedures(icao)
        if apt is None or not runway:
            return []
        return list(dict.fromkeys((o[0], o[3]) for o in apt.star_options(runway)))

    def star_for(
        self,
        icao: str,
        runway: str | None,
        new_runway: str,
        star: str | None,
        star_trans: str | None,
        route: Sequence[str] = (),
    ) -> tuple[str | None, str | None]:
        """(STAR, transition) to new_runway joining the route planned with
        star.star_trans to runway: the same STAR, else one from the same entry
        fix, else one entered at a fix on route, the last such fix preferred;
        (None, None) when none joins"""
        apt = self._procedures(icao)
        if apt is None:
            return None, None

        def entry(option: ProcedureOption):
            legs = option[1] + option[2]
            return legs[0][0] if legs else None

        planned_entry = next(
            (
                entry(o)
                for o in (apt.star_options(runway) if runway else [])
                if o[0] == star and o[3] == star_trans
            ),
            None,
        )
        options = apt.star_options(new_runway)
        on_route = {name: i for i, name in enumerate(route)}
        chosen = (
            next((o for o in options if o[0] == star and o[3] == star_trans), None)
            or next(
                (o for o in options if planned_entry and entry(o) == planned_entry),
                None,
            )
            or max(
                (o for o in options if entry(o) in on_route),
                key=lambda o: on_route[entry(o)],
                default=None,
            )
        )
        return (chosen[0], chosen[3]) if chosen else (None, None)

    def approaches(self, icao: str, runway: str) -> list[str]:
        """Approach names to runway, most preferred (ILS, then RNAV) first."""
        return [name for _, name, _ in self.airport(icao).approaches(runway)]

    def default_runway(
        self, icao: str, arrival: bool, wind: Wind | None = None
    ) -> str | None:
        return self._pick_runway(self.airport(icao), arrival, wind)

    def _pick_runway(
        self, apt: Airport, arrival: bool, wind: Wind | None = None
    ) -> str | None:
        """Into a real wind first, then the runway used most, then prevailing wind.

        wind is (direction degrees, speed kt), or None when unknown.
        """
        if not apt.runways:
            return None

        def procedures_penalty(rw: str) -> int:
            if arrival:
                apps = apt.approaches(rw)
                return [0, 20, 45, 60][apps[0][0]] if apps else 90
            return 0 if apt.sid_options(rw) else 90

        if wind and wind[0] is not None and wind[1] >= MIN_WIND_KT:
            return min(
                apt.runways,
                key=lambda rw: (
                    angle_diff(self.runway_heading(apt.icao, rw), wind[0])
                    + procedures_penalty(rw)
                ),
            )
        used = [
            (n, rw)
            for (icao, rw), n in self._usage().items()
            if icao == apt.icao and rw in apt.runways
        ]
        if used:
            return max(used)[1]
        return min(
            apt.runways,
            key=lambda rw: (
                angle_diff(self.runway_heading(apt.icao, rw), PREVAILING_WIND)
                + procedures_penalty(rw)
            ),
        )

    def plan(
        self,
        adep: str,
        ades: str,
        dep_rwy: str | None = None,
        des_rwy: str | None = None,
        cruise_fl: int | None = None,
        approach: str | None = None,
    ) -> GeneratedPlan:
        """Build a plan; runways, approach and cruise level are chosen when not given.

        The STAR is picked to end where the approach starts.
        """
        nav = self.nav
        dep, des = self.airport(adep), self.airport(ades)
        dep_rwy = dep_rwy or self._pick_runway(dep, arrival=False)
        des_rwy = des_rwy or self._pick_runway(des, arrival=True)
        for apt, rw in ((dep, dep_rwy), (des, des_rwy)):
            if rw and rw not in apt.runways:
                raise ValueError(f"{apt.icao} has no runway {rw}")
        direct = nm(dep.pos, des.pos)

        def in_corridor(p: LatLon | None):
            return p and nm(dep.pos, p) + nm(p, des.pos) <= direct * 1.3 + 80

        nodes = [n for n, p in nav.pos.items() if in_corridor(p)]
        allowed = set(nodes)

        def near(point: LatLon, radius: float) -> list[GraphNode]:
            return [n for n in nodes if nm(point, nav.pos[n]) <= radius]

        # 1 degree cells so direct legs only test nearby waypoints
        grid = defaultdict(list)

        def add_to_grid(node: GraphNode):
            p = nav.pos[node]
            grid[(math.floor(p[0]), math.floor(p[1]))].append(node)

        for n in nodes:
            add_to_grid(n)

        def direct_legs(node: GraphNode) -> Iterator[tuple[GraphNode, float, str]]:
            p = nav.pos[node]
            dlat = math.ceil(DCT_RADIUS / 60)
            dlon = math.ceil(DCT_RADIUS / (60 * max(math.cos(math.radians(p[0])), 0.2)))
            cell_lat, cell_lon = math.floor(p[0]), math.floor(p[1])
            for i in range(cell_lat - dlat, cell_lat + dlat + 1):
                for j in range(cell_lon - dlon, cell_lon + dlon + 1):
                    for n in grid.get((i, j), ()):
                        d = nm(p, nav.pos[n])
                        if 0 < d <= DCT_RADIUS:
                            yield n, d * DCT_FACTOR, "DRCT"

        extra = defaultdict(list)  # node -> [(node, cost, label)]
        start = []  # (node, cost, sid option)
        sid_opts = dep.sid_options(dep_rwy) if dep_rwy else []
        threshold = dep.runways.get(dep_rwy, dep.pos)
        for opt in sid_opts:
            legs = opt[1] + opt[2]
            exit_node = nav.graph_node(*legs[-1])
            nav.pos.setdefault(exit_node, dep.fix_pos(legs[-1]))
            cost = dep.path_length(legs, threshold) + (TRANSITION_COST if opt[3] else 0)
            start.append((exit_node, cost, opt))
        if not sid_opts:
            for n in near(dep.pos, 50):
                start.append((n, nm(dep.pos, nav.pos[n]), None))

        # Arrival: STAR entry node -> cost from entry to the runway
        finish = {}
        apps = des.approaches(des_rwy) if des_rwy else []
        if approach:
            apps = [a for a in apps if a[1] == approach]
            if not apps:
                raise ValueError(f"{des.icao} has no approach {approach} to {des_rwy}")
        app = apps[0] if apps else None
        app_entries = set(app[2]) - {""} if app else set()
        des_threshold = des.runways.get(des_rwy, des.pos)
        for opt in des.star_options(des_rwy) if des_rwy else []:
            legs = opt[1] + opt[2]
            entry = nav.graph_node(*legs[0])
            nav.pos.setdefault(entry, des.fix_pos(legs[0]))
            end = legs[-1]
            # A STAR that ends where an approach transition starts joins up cleanly
            link = (
                0 if end[0] in app_entries else 10 + nm(des.fix_pos(end), des_threshold)
            )
            cost = des.path_length(legs) + link + (TRANSITION_COST if opt[3] else 0)
            if entry not in finish or cost < finish[entry][0]:
                finish[entry] = (cost, opt)
            # Entries off the airway network are reached by direct legs
            if entry not in allowed:
                allowed.add(entry)
                add_to_grid(entry)
        # Without a STAR the route ends at the airway points nearest the
        # airport, looking further out where there are none close by
        for radius in NO_STAR_RADII_NM:
            if finish:
                break
            for n in near(des.pos, radius):
                finish[n] = (nm(nav.pos[n], des.pos), None)

        # Short hops: a SID end may go straight to a STAR entry
        for node, _, _ in start:
            for entry in finish:
                d = nm(nav.pos[node], nav.pos[entry])
                if d <= 80:
                    extra[node].append((entry, d * 1.1, "DRCT"))

        def search(cruise: int):
            """Cheapest route at this cruise level: (cost, goal state, states)."""

            # Airway segments are only usable where the profile altitude, climbing
            # from departure, cruising, then descending, sits inside their band
            def profile_altitude(p: LatLon) -> float:
                return min(
                    cruise,
                    dep.elev + nm(dep.pos, p) * GRADIENT,
                    des.elev + nm(p, des.pos) * GRADIENT,
                )

            def airway_legs(node: GraphNode) -> Iterator[tuple[GraphNode, float, str]]:
                p = nav.pos[node]
                for n, segs in nav.graph.get(node, {}).items():
                    if n not in allowed and n not in finish:
                        continue
                    q = nav.pos[n]
                    alt = profile_altitude(((p[0] + q[0]) / 2, (p[1] + q[1]) / 2))
                    names = [name for name, base, top in segs if base <= alt <= top]
                    if names:
                        yield n, nm(p, q), "-".join(names)

            # Dijkstra from the SID exits to the STAR entries. A state is a
            # waypoint plus the airway flown into it, so switching airway can be
            # charged for.
            best = {}
            heap = []
            for i, (node, cost, opt) in enumerate(start):
                state = (node, None)
                if cost < best.get(state, (math.inf,))[0]:
                    best[state] = (cost, None, opt)
                    heapq.heappush(heap, (cost, i, state))
            counter = len(start)
            goal, goal_cost = None, math.inf
            while heap:
                cost, _, state = heapq.heappop(heap)
                if cost > best[state][0] or cost >= goal_cost:
                    continue
                node, airway = state
                if node in finish and cost + finish[node][0] < goal_cost:
                    goal, goal_cost = state, cost + finish[node][0]
                edges = (
                    list(airway_legs(node))
                    + extra.get(node, [])
                    + list(direct_legs(node))
                )
                for n, step, label in edges:
                    # Segments shared by several airways are named "A1-B2"
                    names = label.split("-")
                    next_airway = airway if airway in names else names[0]
                    if airway is not None and next_airway != airway:
                        step += AIRWAY_CHANGE
                    c = cost + step
                    next_state = (n, next_airway)
                    if c < best.get(next_state, (math.inf,))[0]:
                        best[next_state] = (c, state, None)
                        counter += 1
                        heapq.heappush(heap, (c, counter, next_state))
            return goal_cost, goal, best

        # Each allowed level opens different airways, keep the cheapest route
        levels = (
            [int(cruise_fl) * 100]
            if cruise_fl
            else cruise_levels(direct, true_bearing(dep.pos, des.pos))
        )
        results = []
        for level in levels:
            goal_cost, goal, best = search(level)
            if goal is not None:
                results.append((goal_cost, level, goal, best))
        if not results:
            raise RuntimeError(f"No route found {adep}-{ades}")
        _, cruise, goal, best = min(results, key=lambda r: r[0])

        # Walk back to the SID exit
        path = []
        state = goal
        while True:
            _, prev, opt = best[state]
            path.append(state)
            if prev is None:
                sid_opt = opt
                break
            state = prev
        path.reverse()
        star_opt = finish[goal[0]][1]

        # The approach transition that starts where the STAR ends
        app_trans = None
        if star_opt and app:
            star_end = (star_opt[1] + star_opt[2])[-1][0]
            app_trans = star_end if star_end in app_entries else None

        return self._build(
            dep, des, dep_rwy, des_rwy, sid_opt, path, star_opt, app, app_trans, cruise
        )

    def _build(
        self,
        dep: Airport,
        des: Airport,
        dep_rwy: str | None,
        des_rwy: str | None,
        sid_opt: ProcedureOption | None,
        path: list[tuple[GraphNode, str | None]],
        star_opt: ProcedureOption | None,
        app: ApproachOption | None,
        app_trans: str | None,
        cruise: int,
    ) -> GeneratedPlan:
        nav = self.nav
        # Enroute waypoints between the procedures; SID and STAR transitions
        # are named in the header and flown by the FMS as part of the procedure
        enroute = []
        current = None
        for i, (node, label) in enumerate(path):
            if i == 0 and len(path) > 1 and sid_opt:
                # The SID and its transition end here
                continue
            if label and label != "DRCT":
                names = label.split("-")
                current = current if current in names else names[0]
                via = current
            else:
                via = "DRCT"
            enroute.append((node[0], node[2], via, nav.pos[node]))
        # Drop repeats where procedure and airway meet
        dedup = []
        for wpt in enroute:
            if not dedup or dedup[-1][0] != wpt[0]:
                dedup.append(wpt)
        enroute = dedup
        # The filed route stops at the last airway fix; the final point is
        # only in the plan's waypoints
        filed = list(enroute)
        final = self._final_point(des, des_rwy) if not star_opt and not app else None
        if final:
            enroute.append(final)

        # Distance along the whole flight for the altitude profile
        sid_legs = sid_opt[1] + sid_opt[2] if sid_opt else []
        # The STAR's first fix is the last enroute waypoint
        star_legs = star_opt[1][1:] + star_opt[2] if star_opt and star_opt[1] else []
        if star_opt and not star_opt[1]:
            star_legs = star_opt[2][1:]
        sid_pts = [dep.fix_pos(leg) for leg in sid_legs]
        star_pts = [des.fix_pos(leg) for leg in star_legs]
        start_pt = dep.runways.get(dep_rwy, dep.pos)
        end_pt = des.runways.get(des_rwy, des.pos)
        chain = [start_pt] + sid_pts + [w[3] for w in enroute] + star_pts + [end_pt]
        along = [0.0]
        for a, b in zip(chain, chain[1:]):
            along.append(along[-1] + nm(a, b))
        total = along[-1]
        offset = 1 + len(sid_pts)

        lines = ["I", "1100 Version", f"CYCLE {nav.cycle}", f"ADEP {dep.icao}"]
        if dep_rwy:
            lines.append(f"DEPRWY {dep_rwy}")
        if sid_opt:
            lines.append(f"SID {sid_opt[0]}")
            if sid_opt[3]:
                lines.append(f"SIDTRANS {sid_opt[3]}")
        lines.append(f"ADES {des.icao}")
        if des_rwy:
            lines.append(f"DESRWY {des_rwy}")
        if star_opt:
            lines.append(f"STAR {star_opt[0]}")
            if star_opt[3]:
                lines.append(f"STARTRANS {star_opt[3]}")
        if app:
            lines.append(f"APP {app[1]}")
            if app_trans:
                lines.append(f"APPTRANS {app_trans}")
        lines.append(f"NUMENR {len(enroute) + 2}")
        lines.append(f"1 {dep.icao} ADEP {dep.elev:.6f} {dep.lat:.6f} {dep.lon:.6f}")
        for i, (ident, kind, via, p) in enumerate(enroute):
            d = along[offset + i]
            alt = min(
                cruise, dep.elev + d * GRADIENT, des.elev + (total - d) * GRADIENT
            )
            lines.append(f"{kind} {ident} {via} {alt:.6f} {p[0]:.6f} {p[1]:.6f}")
        lines.append(f"1 {des.icao} ADES {des.elev:.6f} {des.lat:.6f} {des.lon:.6f}")

        summary = (
            f"{dep.icao} {dep_rwy or '-'} "
            f"{with_transition(sid_opt[0], sid_opt[3]) if sid_opt else '-'} "
            f"{route_string(filed)}{' ' + final[0] if final else ''} "
            f"{with_transition(star_opt[0], star_opt[3]) if star_opt else '-'} "
            f"{with_transition(app[1], app_trans) if app else '-'} {des_rwy or '-'} {des.icao}, "
            f"{round(total)}nm FL{cruise // 100}"
        )
        return GeneratedPlan(
            dep.icao, des.icao, "\n".join(lines) + "\n", summary, cruise // 100
        )

    @staticmethod
    def _final_point(des: Airport, des_rwy: str | None) -> EnroutePoint | None:
        """(ident, kind, via, position) FINAL_NM out on the runway's extended
        centreline, None without both thresholds to set its direction"""
        if not des_rwy or des_rwy not in des.runways:
            return None
        other = des.runways.get(reciprocal_runway(des_rwy))
        if other is None:
            return None
        threshold = des.runways[des_rwy]
        # From the far end through the threshold is the approach, outbound
        outbound = true_bearing(other, threshold)
        lat, lon = point_at(threshold, outbound, FINAL_NM)
        position = lat, (lon + 540) % 360 - 180
        return (f"{des_rwy}+{FINAL_NM}", KIND_LATLON, "DRCT", position)

    def plan_path(self, adep: str, ades: str) -> str:
        return os.path.join(self._paths.fms_plans, f"{adep}-{ades}.fms")

    def plan_exists(self, adep: str, ades: str) -> bool:
        return os.path.exists(self.plan_path(adep, ades))

    def write(self, plan: GeneratedPlan, overwrite: bool = False) -> str:
        """Save as ADEP-ADES.fms in the sim's plan folder; an existing file
        raises FileExistsError unless overwrite."""
        path = self.plan_path(plan.adep, plan.ades)
        with open(path, "w" if overwrite else "x") as f:
            f.write(plan.text)
        return path


def route_string(enroute: list[EnroutePoint]) -> str:
    """Filed-route form: each airway followed by the fix it is flown to.

    The route starts at the SID's last fix, so a leading airway is flown from
    there and a leading direct leg needs no DCT.
    """
    tokens, prev_via = [], None
    for ident, _, via, _ in enroute:
        if tokens and via != "DRCT" and via == prev_via:
            tokens[-1] = ident
        elif via == "DRCT":
            tokens += (["DCT"] if tokens else []) + [ident]
        else:
            tokens += [via, ident]
        prev_via = via
    return " ".join(tokens)


def main():
    parser = argparse.ArgumentParser(
        description="Generate .fms flight plans from X-Plane's navdata",
        epilog="examples:\n"
        "  plan-gen EGCC-EHGG                    plan and save one route\n"
        "  plan-gen EGCC-EHGG --dep-rwy RW23R    pick the departure runway\n"
        "  plan-gen EGCC-EHGG --des-rwy RW23 --app R23\n"
        "                                        pick the arrival runway and approach\n"
        "  plan-gen --from EGCC                  destinations 1:00-1:30 away\n"
        "  plan-gen --from EGCC --min 45 --max 75\n\n"
        "Plans are saved to X-Plane's Output/FMS Plans as ADEP-ADES.fms and an\n"
        "existing plan is never overwritten. Runways not given are picked from\n"
        "the existing plans, then the prevailing wind (250).",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("route", nargs="?", help="ADEP-ADES, e.g. EGCC-EHGG")
    parser.add_argument("--from", dest="origin", help="list destinations from ICAO")
    parser.add_argument("--min", type=int, default=60, help="minimum block minutes")
    parser.add_argument("--max", type=int, default=90, help="maximum block minutes")
    parser.add_argument("--dep-rwy", help="departure runway, e.g. RW23R")
    parser.add_argument("--des-rwy", help="arrival runway, e.g. RW05")
    parser.add_argument("--app", help="approach to --des-rwy, e.g. I05 or R05")
    parser.add_argument("--cruise", type=int, help="cruise level, e.g. 240")
    parser.add_argument(
        "--xplane-dir",
        default=DEFAULT_XPLANE_DIR,
        help=f"X-Plane install directory (default: {DEFAULT_XPLANE_DIR})",
    )
    args = parser.parse_args()
    if not args.route and not args.origin:
        parser.error("give a route or --from")

    download_missing()
    generator = Generator(XPlanePaths(os.path.expanduser(args.xplane_dir)))
    if args.origin:
        for d in generator.destinations(args.origin.upper(), args.min, args.max):
            mark = "*" if d.known else " "
            print(
                f"{mark} {d.iata:3} {d.city:24} ({d.icao}) "
                f"{d.distance:4.0f}nm {int(d.minutes) // 60}h{int(d.minutes) % 60:02d}"
            )
        return

    adep, ades = args.route.upper().split("-")
    # Checked up front so an existing plan does not cost a route search
    if generator.plan_exists(adep, ades):
        parser.exit(1, f"{generator.plan_path(adep, ades)} already exists\n")
    plan = generator.plan(adep, ades, args.dep_rwy, args.des_rwy, args.cruise, args.app)
    print(plan.summary)
    print(f"Saved {generator.write(plan)}")


if __name__ == "__main__":
    main()
