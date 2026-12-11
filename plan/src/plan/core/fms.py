from dataclasses import dataclass, field, fields, replace
import io
import logging
import mmap
import os
import re
from typing import Optional

from airports.airport_data import get_airport_by_icao
from nicegui import run

from .apt import APT
from .cifp import Leg, leg_from_row
from .places import Places
from .xplane import XPlanePaths

logger = logging.getLogger(__name__)


@dataclass
class Waypoint:
    type_id: int
    name: str
    latitude: float
    longitude: float
    type: Optional[str] = None
    altitude: Optional[float] = None


@dataclass
class Procedure:
    name: str
    type: str
    runway: str
    airport: str
    waypoints: list[Waypoint]
    # Every leg flown, with its constraints, including legs that end at no fix
    legs: list[Leg] = field(default_factory=list)


async def runway_length_ft(apt: APT, icao_code: str, runway: str):
    """Runway length in feet, or None when apt.dat lacks either runway end"""
    try:
        hdg_len = await apt.get_runway_heading_and_length(icao_code, runway)
    except KeyError:
        hdg_len = None
    if not hdg_len:
        logger.warning(f"No runway length for {icao_code} {runway}")
        return None
    return int(hdg_len.length * 3.28084)


# File path of a local flight, followed by its departure ICAO
LOCAL_PREFIX = "local:"


@dataclass
class FMSPlan:
    file_path: str
    CYCLE: str
    NUMENR: int

    departure: str
    ADEP: str
    # None for a local flight, which has no destination
    ADES: str | None
    destination: str | None

    waypoints: list[Waypoint]

    DEPRWY: Optional[str] = None
    DEPRWY_LENGTH: Optional[int] = None
    SID: Optional[str] = None
    # Named enroute or approach transition of each procedure
    SIDTRANS: Optional[str] = None

    STAR: Optional[str] = None
    STARTRANS: Optional[str] = None
    APP: Optional[str] = None
    APPTRANS: Optional[str] = None
    DESRWY: Optional[str] = None
    DESRWY_LENGTH: Optional[int] = None

    # City and IATA code as a departure board shows them, e.g. "Lyon LYS"
    departure_board: Optional[str] = None
    destination_board: Optional[str] = None

    sid_proc: Optional[Procedure] = None
    star_proc: Optional[Procedure] = None
    app_proc: Optional[Procedure] = None
    # Procedures named in the plan that could not be read from the CIFP
    failed_procedures: list[str] = field(default_factory=list)
    # Threshold flown to visually when the approach ends short of the runway,
    # as at a missed approach point
    visual_threshold: Optional[Waypoint] = None

    @property
    def local(self) -> bool:
        """Built in memory from where the aircraft is, with no plan file"""
        return self.file_path.startswith(LOCAL_PREFIX)

    async def load_procedures(self, cifp, apt: APT):
        logger.info(f"Loading procedures for {self.ADEP} to {self.ADES}")
        self.failed_procedures = []

        async def load(name, *args, **kwargs):
            """The procedure, or None and noted as failed when it cannot be read"""
            try:
                return await cifp.get_procedure(name, *args, **kwargs)
            except Exception as e:
                logger.warning(f"Could not load {name}: {e}")
                self.failed_procedures.append(name)
                return None

        if self.SID and self.sid_proc is None:
            self.sid_proc = await load(
                self.SID, self.ADEP, self.DEPRWY, transition=self.SIDTRANS
            )
        if self.STAR and self.star_proc is None:
            # With an approach loaded it is the approach that reaches the runway
            self.star_proc = await load(
                self.STAR,
                self.ADES,
                self.DESRWY,
                add_threshold=not self.APP,
                transition=self.STARTRANS,
            )
        if self.APP and self.app_proc is None:
            star_end = (
                self.star_proc.waypoints[-1].name
                if self.star_proc and self.star_proc.waypoints
                else None
            )
            self.app_proc = await load(
                self.APP, self.ADES, entry_fix=star_end, transition=self.APPTRANS
            )
        app = self.app_proc.waypoints if self.app_proc else []
        if app and self.DESRWY and app[-1].name != self.DESRWY:
            self.visual_threshold = cifp.runway(self.ADES, self.DESRWY)
        elif not app and not self.star_proc and self.DESRWY:
            # Nothing reaches the runway, so the last fix joins it by hand
            await cifp.load_runways(self.ADES)
            self.visual_threshold = cifp.runway(self.ADES, self.DESRWY)

        if self.DEPRWY and self.DEPRWY_LENGTH is None:
            self.DEPRWY_LENGTH = await runway_length_ft(apt, self.ADEP, self.DEPRWY)
        if self.DESRWY and self.DESRWY_LENGTH is None:
            self.DESRWY_LENGTH = await runway_length_ft(apt, self.ADES, self.DESRWY)
        logger.info("Done loading")

    @property
    def segments(self) -> list[tuple[str, list[Waypoint]]]:
        """Waypoints grouped by leg, ordered from departure to arrival."""
        sid = self.sid_proc.waypoints if self.sid_proc else []
        star = self.star_proc.waypoints if self.star_proc else []
        app = self.app_proc.waypoints if self.app_proc else []

        # The plan lists the airports themselves at either end. Where a procedure
        # is flown the enroute leg instead runs from the SID's last fix to the
        # STAR's first, or the approach's first without a STAR, so the legs join up.
        enroute = list(self.waypoints)
        if sid:
            if enroute and enroute[0].name == self.ADEP:
                enroute.pop(0)
            if not enroute or enroute[0].name != sid[-1].name:
                enroute.insert(0, sid[-1])
        arrival = star or app
        if arrival:
            if enroute and enroute[-1].name == self.ADES:
                enroute.pop()
            if not enroute or enroute[-1].name != arrival[0].name:
                enroute.append(arrival[0])

        # Last approach fix to the threshold, flown by hand
        visual = []
        if self.visual_threshold and app:
            visual = [app[-1], self.visual_threshold]
        elif self.visual_threshold and not star:
            # The plan's own last fix, such as a final approach point, to the
            # threshold rather than the airport
            if enroute and enroute[-1].name == self.ADES:
                enroute.pop()
            if enroute:
                visual = [enroute[-1], self.visual_threshold]
        legs = [
            ("SID", sid),
            ("ENRT", enroute),
            ("STAR", star),
            ("APP", app),
            ("VIS", visual),
        ]
        return [(name, waypoints) for name, waypoints in legs if waypoints]


# Header keys a plan file may set
PLAN_KEYS = {field.name for field in fields(FMSPlan)}


def find_rows(
    path: str, ident: bytes, ident_column: int, min_columns: int, columns: tuple
):
    """Return the chosen columns of every row holding ident in ident_column.

    These files list every fix on earth, so they are scanned as bytes rather
    than decoded line by line.
    """
    rows = []
    with open(path, "rb") as dat_file, mmap.mmap(
        dat_file.fileno(), 0, access=mmap.ACCESS_READ
    ) as dat:
        pos = dat.find(ident)
        while pos != -1:
            line_start = dat.rfind(b"\n", 0, pos) + 1
            line_end = dat.find(b"\n", pos)
            if line_end == -1:
                line_end = len(dat)
            cols = dat[line_start:line_end].split()
            if len(cols) >= min_columns and cols[ident_column] == ident:
                rows.append([cols[column].decode() for column in columns])
            pos = dat.find(ident, pos + 1)
    return rows


def get_waypoint(
    waypoint_and_type: list[str],
    icao_code: str = None,
    fix_path: str = XPlanePaths().earth_fix,
    nav_path: str = XPlanePaths().earth_nav,
):
    waypoint = waypoint_and_type[0]
    type_id = int(waypoint_and_type[1])
    is_dme = int(waypoint_and_type[2])
    region = waypoint_and_type[3] if len(waypoint_and_type) > 3 else ""

    def in_region(rows):
        # Names repeat around the world, the ICAO region says which one is meant
        return [row for row in rows if not region or row[3] == region]

    # Rows are [lat, lon, terminal area (ENRT or airport), ICAO region]
    fix_rows = []
    if not is_dme:
        fix_rows = find_rows(fix_path, waypoint.encode(), 2, 5, (0, 1, 3, 4))
    found_waypoints = in_region(fix_rows)

    # Waypoint might be a VOR/DME
    nav_rows = []
    if not found_waypoints:
        nav_rows = find_rows(nav_path, waypoint.encode(), 7, 10, (1, 2, 8, 9))
        found_waypoints = in_region(nav_rows)

    # Region missing from the nav data, so take whatever matched the name;
    # never for a runway, as every airport has one by that name
    if not found_waypoints and not RUNWAY_IDENT.match(waypoint):
        found_waypoints = fix_rows or nav_rows
        if found_waypoints and region:
            logger.warning(f"No {waypoint} in region {region}, using first match")

    if not found_waypoints:
        return

    matched_waypoint = found_waypoints[0]
    for found_waypoint in found_waypoints:
        if found_waypoint[2] == icao_code:
            matched_waypoint = found_waypoint
            break

    return Waypoint(
        type_id=type_id,
        name=waypoint,
        latitude=float(matched_waypoint[0]),
        longitude=float(matched_waypoint[1]),
    )


def normalise_runway(name: str):
    return name.strip().removeprefix("RW") if name else ""


def runway_matches(name: str, wanted: str):
    """Whether a CIFP runway or transition identifier covers the runway wanted.

    A trailing B stands for every parallel runway with that number, so RW04B is
    flown from 04L, 04C and 04R alike.
    """
    name = normalise_runway(name)
    wanted = normalise_runway(wanted)
    if name.endswith("B"):
        return name[:-1] == wanted[:2]
    return name == wanted


def parse_procedure(
    procedure_name: str, icao_code: str, cifp_dir: str = XPlanePaths().cifp
):
    """Return the procedure's legs grouped by transition, its runways, its type
    and the runways placed at the airport for want of their own position.

    A procedure name covers several alternative routes: one set of legs per
    departure/arrival runway, plus one per enroute transition. They are keyed by
    the transition identifier, which holds either a runway (RW04) or the fix the
    transition ends at, so the caller can pick the route actually being flown.
    """
    file_path = os.path.join(cifp_dir, f"{icao_code}.dat")
    transitions = {}
    complete = set()
    runways = {}
    at_airport = []
    found_procedure_type = None
    with open(file_path) as cifp_file:
        for line in cifp_file:
            procedure_type, procedure_details_orig = line.split(":")
            procedure_details = procedure_details_orig.split(",")

            if procedure_type == "RWY":
                runway_name = procedure_details[0].strip()
                runway_details = procedure_details_orig.split(";")
                runway_coords = runway_details[1].split(",")
                # Some rows carry no threshold position, e.g. EGLC RW09; the
                # airport's own position stands in for it
                if len(runway_coords) < 2 or not runway_coords[0].strip():
                    position = airport_position(icao_code)
                    if position is None:
                        logger.debug(f"No position for {icao_code} {runway_name}")
                        continue
                    latitude, longitude = position
                    at_airport.append(runway_name)
                else:
                    latitude = dms2deg(runway_coords[0])
                    longitude = dms2deg(runway_coords[1])
                runways[runway_name] = Waypoint(
                    type_id=1, name=runway_name, latitude=latitude, longitude=longitude
                )
                continue

            if procedure_details[2] != procedure_name:
                continue

            found_procedure_type = procedure_type
            transition = procedure_details[3].strip()
            if transition in complete:
                continue

            leg = leg_from_row(procedure_details)
            transitions.setdefault(transition, []).append(leg)

            # An approach ends at the missed approach point, flagged in the
            # waypoint description code; the legs after it fly the miss
            if procedure_type == "APPCH" and leg.role == "MAPt":
                complete.add(transition)

    return transitions, runways, found_procedure_type, at_airport


def select_transition(transitions: dict, plan_runway: str = None):
    """Pick the legs flown from plan_runway, dropping the other runways' routes."""
    if plan_runway:
        for transition, legs in transitions.items():
            if runway_matches(transition, plan_runway):
                return transition, legs
    # Approaches hold their legs under a blank transition identifier
    if "" in transitions:
        return "", transitions[""]
    if len(transitions) == 1:
        return next(iter(transitions.items()))
    return None, []


def route_fixes(legs: list[Leg]) -> list[str]:
    """The fixes the legs end at, as "fix,1,is navaid,region" lookups. Legs
    such as VI fly a heading rather than to a fix, so plot nothing, and a fix
    shared by successive legs would stack markers on it"""
    fixes = []
    for leg in legs:
        if leg.fix and (not fixes or fixes[-1].split(",")[0] != leg.fix):
            fixes.append(f"{leg.fix},1,{int(leg.fix_is_navaid)},{leg.region}")
    return fixes


def first_fix(legs: list[Leg]) -> str | None:
    return next((leg.fix for leg in legs if leg.fix), None)


class CIFP:
    def __init__(self, paths: XPlanePaths = XPlanePaths()):
        self._paths = paths
        self._waypoint_cache = {}
        self._procedure_cache = {}
        self._runways_cache = {}

    async def load_runways(self, icao_code: str):
        """Read an airport's runway thresholds when none of its procedures has"""
        if icao_code in self._runways_cache:
            return
        try:
            _, runways, _, _ = await run.cpu_bound(
                parse_procedure, "", icao_code, self._paths.cifp
            )
        except OSError:
            logger.debug(f"No procedure data for {icao_code}")
            runways = {}
        self._runways_cache[icao_code] = runways

    def runway(self, icao_code: str, runway_name: str):
        """Threshold of a runway at an airport whose procedures have been read"""
        return self._runways_cache.get(icao_code, {}).get(runway_name)

    async def get_waypoint(self, waypoint_and_type: str, icao_code: str = None):
        waypoint_and_type = waypoint_and_type.split(",")
        waypoint = waypoint_and_type[0]
        region = waypoint_and_type[3] if len(waypoint_and_type) > 3 else ""
        waypoint_key = f"{waypoint}-{region}-{icao_code}"
        if waypoint_key in self._waypoint_cache:
            return self._waypoint_cache[waypoint_key]

        wpt = await run.cpu_bound(
            get_waypoint,
            waypoint_and_type,
            icao_code,
            self._paths.earth_fix,
            self._paths.earth_nav,
        )
        self._waypoint_cache[waypoint_key] = wpt
        return wpt

    async def get_procedure(
        self,
        procedure_name: str,
        icao_code: str,
        plan_runway: str = None,
        add_threshold: bool = True,
        entry_fix: str = None,
        transition: str = None,
    ):
        """Legs of the procedure flown from plan_runway.

        transition names an enroute transition, flown after a SID's common route
        or before a STAR's, or an approach transition flown before the approach.
        """
        procedure_key = (
            f"{procedure_name}-{icao_code}-{plan_runway}-{add_threshold}-{entry_fix}"
            f"-{transition}"
        )
        if procedure_key in self._procedure_cache:
            return self._procedure_cache[procedure_key]

        transitions, runways, found_procedure_type, at_airport = await run.cpu_bound(
            parse_procedure, procedure_name, icao_code, self._paths.cifp
        )
        # Logged here as the parse runs in a worker process without logging
        for runway_name in at_airport:
            logger.info(
                f"No position for {icao_code} {runway_name}, "
                "falling back to the airport's"
            )
        self._runways_cache[icao_code] = runways

        runway, legs_flown = select_transition(transitions, plan_runway)
        if runway is None:
            logger.warning(
                f"No {procedure_name} legs for {icao_code} {plan_runway}, "
                f"have {sorted(transitions)}"
            )

        trans_legs = transitions.get(transition) if transition else None
        if transition and trans_legs is None:
            logger.warning(
                f"No {procedure_name} transition {transition} for {icao_code}, "
                f"have {sorted(transitions)}"
            )
        if trans_legs:
            # Runway legs join the transition through the common route
            common = []
            if runway not in ("", "ALL"):
                common = transitions.get("") or transitions.get("ALL") or []
            if found_procedure_type == "SID":
                legs_flown = [*legs_flown, *common, *trans_legs]
            else:
                legs_flown = [*trans_legs, *common, *legs_flown]

        # Without a named transition an approach is joined from the arrival by
        # the feeder transition that starts where the arrival ends
        elif entry_fix:
            for feeder_name, legs in transitions.items():
                if feeder_name != runway and first_fix(legs) == entry_fix:
                    legs_flown = [*legs, *legs_flown]
                    break

        waypoints = []
        for waypoint in route_fixes(legs_flown):
            # A runway fix is this airport's own threshold; looked up by name it
            # can match a same-named runway at another airport
            wpt = runways.get(waypoint.split(",")[0])
            if not wpt:
                wpt = await self.get_waypoint(waypoint, icao_code)
            if not wpt:
                logger.warning(f"Could not lookup waypoint {waypoint} {icao_code}")
                continue
            waypoints.append(wpt)

        # A SID starts at the runway threshold, an arrival procedure ends there
        for runway_name, threshold in runways.items():
            if (
                add_threshold
                and plan_runway
                and runway_matches(runway_name, plan_runway)
            ):
                if found_procedure_type == "SID":
                    waypoints.insert(0, threshold)
                else:
                    waypoints.append(threshold)
                break

        proc = Procedure(
            name=procedure_name,
            runway=runway,
            type=found_procedure_type,
            airport=icao_code,
            waypoints=waypoints,
            legs=list(legs_flown),
        )
        self._procedure_cache[procedure_key] = proc
        return proc


RUNWAY_IDENT = re.compile(r"RW\d{2}[LRC]?$")


def airport_position(icao_code: str):
    """(lat, lon) of the airport from airports-py, None when it is unknown"""
    found = get_airport_by_icao(icao_code)
    if not found:
        return None
    return found[0]["latitude"], found[0]["longitude"]


def dms2deg(dms: str):
    # N46134023
    if dms.startswith("N") or dms.startswith("S"):
        deg = int(dms[1:3])
        min = int(dms[3:5])
        sec = float(f"{dms[5:7]}.{dms[7:9]}")
        deg = (deg + min / 60 + sec / 3600) * (-1 if dms[0] == "S" else 1)

    # E006053824
    else:
        deg = int(dms[1:4])
        min = int(dms[4:6])
        sec = float(f"{dms[6:8]}.{dms[8:10]}")
        deg = (deg + min / 60 + sec / 3600) * (-1 if dms[0] == "W" else 1)

    return float(deg)


def decdeg2dms(dd):
    negative = dd < 0
    dd = abs(dd)
    minutes, seconds = divmod(dd * 3600, 60)
    degrees, minutes = divmod(minutes, 60)
    if negative:
        if degrees > 0:
            degrees = -degrees
        elif minutes > 0:
            minutes = -minutes
        else:
            seconds = -seconds
    return (int(degrees), int(minutes), round(seconds))


def latlon_to_fms(lat: float, lon: float):
    lat_dms = decdeg2dms(lat)
    lon_dms = decdeg2dms(lon)

    return f"{lat_dms[0]:02d}{lat_dms[1]:02d}.{lat_dms[2]:02d}N/{lon_dms[0]:03d}{lon_dms[1]:02d}.{lon_dms[2]:02d}E"


class FMS:
    def __init__(
        self, apt: APT, paths: XPlanePaths = XPlanePaths(), places: Places = None
    ):
        self._apt = apt
        self._places = places or Places()
        self._cifp = CIFP(paths)
        self._path = paths.fms_plans
        self._plans: list[FMSPlan] = []
        self._update_plans()

    def _parse_plan(self, file_path: str):
        with open(file_path) as file:
            return self._parse_lines(file, file_path)

    def _parse_lines(self, file, file_path: str):
        """Plan from the lines of a .fms file"""
        fms = {"waypoints": [], "file_path": file_path}
        in_waypoints = False
        for _ in range(2):
            next(file)
        for line in file:
            line = line.strip()
            if in_waypoints:
                wpt = line.split(" ")
                fms["waypoints"].append(
                    Waypoint(
                        type_id=int(wpt[0]),
                        name=wpt[1],
                        type=wpt[2],
                        altitude=float(wpt[3]),
                        latitude=float(wpt[4]),
                        longitude=float(wpt[5]),
                    )
                )
            else:
                key, value = line.split(" ")
                if key in PLAN_KEYS:
                    fms[key] = value
                else:
                    logger.warning(f"Ignoring {key} in {file_path}")
                if key == "NUMENR":
                    in_waypoints = True

        departure = get_airport_by_icao(fms["ADEP"])[0]
        destination = get_airport_by_icao(fms["ADES"])[0]
        fms["departure"] = departure["airport"]
        fms["destination"] = destination["airport"]
        fms["departure_board"] = self._board(fms["ADEP"], departure)
        fms["destination_board"] = self._board(fms["ADES"], destination)
        return FMSPlan(**fms)

    def _board(self, icao_code: str, airport: dict):
        """OpenFlights city and IATA code, else the airports-py airport name"""
        place = self._places.lookup(icao_code)
        if not place.city:
            return airport["airport"]
        iata = place.iata or airport.get("iata")
        return f"{place.city} {iata}" if iata else place.city

    def _update_plans(self):
        self._plans = []
        for file_name in os.listdir(self._path):
            if file_name.endswith(".fms"):
                file_path = os.path.join(self._path, file_name)
                plan = self._parse_plan(file_path)
                self._plans.append(plan)

    @property
    def plans(self):
        self._update_plans()
        return self._plans

    async def plan_from_text(self, text: str):
        """An unsaved plan, from .fms text, with its procedures"""
        plan = self._parse_lines(io.StringIO(text), "")
        await plan.load_procedures(self._cifp, self._apt)
        return plan

    async def local_plan(self, icao: str, runway: str | None) -> FMSPlan:
        """A flight from runway (RW27) at icao with no SID, route or
        destination, kept in memory only"""
        found = get_airport_by_icao(icao)
        airport = found[0] if found else {"airport": icao}
        plan = FMSPlan(
            file_path=LOCAL_PREFIX + icao,
            CYCLE="",
            NUMENR=0,
            departure=airport["airport"],
            ADEP=icao,
            ADES=None,
            destination=None,
            waypoints=[],
            DEPRWY=runway,
            departure_board=self._board(icao, airport),
        )
        await plan.load_procedures(self._cifp, self._apt)
        return plan

    async def with_fields(self, plan: FMSPlan, **fields):
        """A copy of plan with other departure or arrival fields (DEPRWY, SID,
        DESRWY, STAR, APP...) and their procedures loaded afresh; the plan
        file is untouched"""
        reset = {"failed_procedures": []}
        if fields.keys() & {"DEPRWY", "SID", "SIDTRANS"}:
            reset.update(sid_proc=None, DEPRWY_LENGTH=None)
        if fields.keys() & {"DESRWY", "STAR", "STARTRANS", "APP", "APPTRANS"}:
            reset.update(star_proc=None, app_proc=None, visual_threshold=None, DESRWY_LENGTH=None)
        variant = replace(plan, **fields, **reset)
        await variant.load_procedures(self._cifp, self._apt)
        return variant

    async def get_plan(self, file_path: str):
        for plan in self.plans:
            if plan.file_path == file_path:
                await plan.load_procedures(self._cifp, self._apt)
                return plan


if __name__ == "__main__":
    # fms = FMS()

    # coords = (45.435120, 6.687012)
    # lat = decdeg2dms(coords[0])
    # lon = decdeg2dms(coords[1])
    # print(lat, lon)
    # sp = latlon_to_fms(*coords)
    # print(sp)

    cifp = CIFP()
    proc = cifp.get_procedure("BENO1R", "LSGG")
    print(proc)
    proc = cifp.get_procedure("I04", "LSGG")
    print(proc)

    # lat = dms2deg("N46134023")
    # lon = dms2deg("E006053824")
    # print(lat, lon)
