"""Approach chart data from the sim's CIFP and apt.dat: every leg of an
approach with its constraints, the localizer and the airport's frequencies."""

from dataclasses import dataclass, field
import math
import mmap
import os

from ..core.apt import find_airport_rows
from ..core.fms import dms2deg, get_waypoint
from ..core.xplane import XPlanePaths

# Approach ident letter -> the type a chart title names
APPROACH_TYPES = {
    "I": "ILS",
    "L": "LOC",
    "B": "LOC BC",
    "X": "LDA",
    "J": "GLS",
    "R": "RNAV (GNSS)",
    "H": "RNAV (RNP)",
    "P": "GPS",
    "D": "VOR/DME",
    "V": "VOR",
    "S": "VOR",
    "N": "NDB",
    "Q": "NDB/DME",
}
# Waypoint description code, 4th character: the fix's role in the approach
FIX_ROLES = {
    "A": "IAF",
    "B": "IF",
    "C": "IAF",
    "D": "IAF",
    "I": "IF",
    "F": "FAF",
    "M": "MAPt",
}
# apt.dat frequency rows, in kHz
FREQUENCY_ROWS = {
    "1050": "ATIS",
    "1051": "UNICOM",
    "1052": "DEL",
    "1053": "GND",
    "1054": "TWR",
    "1055": "APP",
    "1056": "DEP",
}
# Threshold crossing height, ft
TCH_FT = 50


@dataclass
class ChartLeg:
    # "A" for an approach transition, else the final approach's route type
    route: str
    transition: str
    # Fix the leg ends at, "" for legs such as VM that fly a heading
    fix: str
    # ICAO region of the fix, which tells apart fixes sharing a name
    region: str
    # "VOR", "NDB", "RWY" or "FIX"
    fix_kind: str
    # "IAF", "IF", "FAF", "MAPt" or ""
    role: str
    # Leg type, e.g. IF, TF, CF, FA, HF, VM
    path: str
    # "L", "R" or ""
    turn: str
    navaid: str
    navaid_region: str
    # DME distance of the fix from the recommended navaid, nm, None when not given
    dme: float | None
    # Magnetic course, degrees
    course: float | None
    # nm, or minutes for a hold given as a time
    distance: float | None
    distance_is_time: bool
    # "+" at or above, "-" at or below, "@" at, "B" between alt2 and alt1
    alt_kind: str
    alt1: int | None
    alt2: int | None
    # Glide slope intercept altitude, ft
    glideslope_alt: int | None
    speed: int | None
    # Glide path angle, degrees, positive
    angle: float | None
    missed: bool
    lat: float | None = None
    lon: float | None = None
    # The recommended navaid's position, read for DME arcs, which centre on it
    navaid_lat: float | None = None
    navaid_lon: float | None = None


def dme_text(leg: "ChartLeg") -> str:
    """e.g. "D6.4 IDD", the fix's DME reading as charts give it; "" without one"""
    return f"D{leg.dme:.1f} {leg.navaid}" if leg.dme else ""


@dataclass
class Localizer:
    ident: str
    frequency: float
    course_mag: float
    glideslope: float | None


@dataclass
class ApproachChart:
    icao: str
    name: str
    title: str
    runway: str
    # The runway's threshold and far end, (lat, lon)
    threshold: tuple[float, float]
    far_end: tuple[float, float] | None
    threshold_elevation: int | None
    airport_elevation: int | None
    # Transition name -> legs flown before the final approach
    transitions: dict[str, list[ChartLeg]]
    final: list[ChartLeg]
    missed: list[ChartLeg]
    localizer: Localizer | None
    # (service, MHz, name) from apt.dat
    frequencies: list[tuple[str, float, str]] = field(default_factory=list)
    # Ident -> Navaid for every navaid the approach uses
    navaids: dict[str, "Navaid"] = field(default_factory=dict)
    # Transition altitude and level, ft, from apt.dat; None when not given
    transition_alt: int | None = None
    transition_level: int | None = None

    @property
    def angle(self) -> float:
        """Glide path angle, 3° when the data has none"""
        for leg in self.final:
            if leg.angle:
                return leg.angle
        if self.localizer and self.localizer.glideslope:
            return self.localizer.glideslope
        return 3.0


def _int(text: str) -> int | None:
    text = text.strip()
    if not text:
        return None
    try:
        return int(text)
    except ValueError:
        # Flight levels, e.g. FL100
        return int(text[2:]) * 100 if text.startswith("FL") else None


def _altitude(desc: str, alt1: int | None, alt2: int | None):
    """(kind, alt1, alt2, glide slope intercept) from an ARINC 424 altitude
    descriptor; G-J carry a glide slope intercept altitude in alt2"""
    desc = desc.strip()
    if alt1 is None:
        return "", None, None, None
    if desc == "+":
        return "+", alt1, None, None
    if desc == "-":
        return "-", alt1, None, None
    if desc == "B":
        return "B", alt1, alt2, None
    if desc in ("G", "I"):
        return "@", alt1, None, alt2
    if desc in ("H", "J"):
        return "+", alt1, None, alt2
    return "@", alt1, None, None


def _fix_kind(section: str, subsection: str) -> str:
    if section == "D":
        return "NDB" if subsection == "B" else "VOR"
    if section == "P" and subsection == "N":
        return "NDB"
    if section == "P" and subsection == "G":
        return "RWY"
    return "FIX"


def _leg(p: list[str]) -> ChartLeg:
    """ChartLeg from the fields of an APPCH row"""
    description = p[8].ljust(4)
    course = p[20].strip()
    distance = p[21].strip()
    is_time = distance.startswith("T")
    angle = p[28].strip()
    kind, alt1, alt2, gs = _altitude(p[22], _int(p[23]), _int(p[24]))
    return ChartLeg(
        route=p[1].strip(),
        transition=p[3].strip(),
        fix=p[4].strip(),
        region=p[5].strip(),
        fix_kind=_fix_kind(p[6].strip(), p[7].strip()),
        role=FIX_ROLES.get(description[3], ""),
        path=p[11].strip(),
        turn=p[9].strip(),
        navaid=p[13].strip(),
        navaid_region=p[14].strip(),
        dme=int(p[19]) / 10 if p[19].strip().isdigit() and int(p[19]) and p[13].strip() else None,
        course=int(course[:4]) / 10 if course[:4].isdigit() else None,
        distance=int(distance.lstrip("T")) / 10 if distance.lstrip("T").isdigit() else None,
        distance_is_time=is_time,
        alt_kind=kind,
        alt1=alt1,
        alt2=alt2,
        glideslope_alt=gs,
        speed=_int(p[27]),
        angle=abs(int(angle)) / 100 if angle.lstrip("-").isdigit() else None,
        missed=description[2] == "M",
    )


def title_for(approach: str, runway: str) -> str:
    """Chart title, e.g. I26 -> "ILS RWY 26", R27-Y -> "RNAV (GNSS) Y RWY 27" """
    kind = APPROACH_TYPES.get(approach[:1], approach[:1])
    variant = approach.split("-", 1)[1] if "-" in approach else ""
    name = runway.removeprefix("RW")
    # Circling approaches, e.g. VDM-A, name no runway
    if not name[:2].isdigit():
        return f"{kind}-{variant}" if variant else kind
    return f"{kind}{' ' + variant if variant else ''} RWY {name}"


def airport_details(apt_path: str, icao: str):
    """(frequencies as (service, MHz, name), transition altitude, transition
    level) from icao's apt.dat rows; the transition ones None when not given"""
    try:
        with open(apt_path, "rb") as f, mmap.mmap(
            f.fileno(), 0, access=mmap.ACCESS_READ
        ) as apd:
            found = find_airport_rows(apd, icao.encode())
    except OSError:
        return [], None, None
    if found is None:
        return [], None, None
    _, rows = found
    frequencies, metadata = [], {}
    for line in rows.splitlines():
        parts = line.split(None, 2)
        if len(parts) == 3 and parts[0] in FREQUENCY_ROWS and parts[1].isdigit():
            frequencies.append(
                (FREQUENCY_ROWS[parts[0]], int(parts[1]) / 1000, parts[2].strip())
            )
        elif len(parts) == 3 and parts[0] == "1302":
            metadata[parts[1]] = parts[2].strip()
    return (
        frequencies,
        _int(metadata.get("transition_alt", "")),
        _int(metadata.get("transition_level", "")),
    )


def traffic_patterns(apt_path: str, icao: str) -> dict[str, str]:
    """Runway (35L) -> "left" or "right" from the VFR traffic pattern rows of
    icao's ATC flows in apt.dat, the first given for each runway"""
    try:
        with open(apt_path, "rb") as f, mmap.mmap(
            f.fileno(), 0, access=mmap.ACCESS_READ
        ) as apd:
            found = find_airport_rows(apd, icao.encode())
    except OSError:
        return {}
    if found is None:
        return {}
    patterns = {}
    for line in found[1].splitlines():
        parts = line.split()
        if len(parts) >= 3 and parts[0] == "1101" and parts[2] in ("left", "right"):
            patterns.setdefault(parts[1], parts[2])
    return patterns


def read_approach(
    paths: XPlanePaths,
    icao: str,
    approach: str,
    localizers: dict | None = None,
    far_ends: dict | None = None,
    airport_elevation: int | None = None,
) -> ApproachChart | None:
    """The approach's legs with their fix positions, None when the CIFP lacks
    it. localizers maps runway (26, 09L) -> Ils, far_ends runway name (RW26)
    -> (lat, lon) of the opposite end."""
    path = os.path.join(paths.cifp, f"{icao}.dat")
    legs: list[ChartLeg] = []
    runways: dict[str, tuple[tuple[float, float], int | None]] = {}
    try:
        with open(path) as f:
            for line in f:
                kind, _, rest = line.partition(":")
                p = rest.split(",")
                if kind == "RWY":
                    coords = rest.split(";")[1].split(",") if ";" in rest else []
                    if len(coords) >= 2 and coords[0].strip():
                        runways[p[0].strip()] = (
                            (dms2deg(coords[0]), dms2deg(coords[1])),
                            _int(p[3]),
                        )
                elif kind == "APPCH" and len(p) > 28 and p[2].strip() == approach:
                    legs.append(_leg(p))
    except OSError:
        return None
    if not legs:
        return None

    positions = {}
    for leg in legs:
        if not leg.fix or leg.fix in positions:
            continue
        if leg.fix in runways:
            positions[leg.fix] = runways[leg.fix][0]
            continue
        found = get_waypoint(
            [leg.fix, "1", "1" if leg.fix_kind in ("VOR", "NDB") else "0", leg.region],
            icao,
            paths.earth_fix,
            paths.earth_nav,
        )
        if found:
            positions[leg.fix] = (found.latitude, found.longitude)
    for leg in legs:
        if leg.fix in positions:
            leg.lat, leg.lon = positions[leg.fix]
    for leg in legs:
        # DME arcs centre on their navaid, and FD and CD legs end at a
        # distance from it, so those need its position
        if leg.path not in ("AF", "FD", "CD") or not leg.navaid:
            continue
        found = get_waypoint(
            [leg.navaid, "1", "1", leg.navaid_region], icao, paths.earth_fix, paths.earth_nav
        )
        if found:
            leg.navaid_lat, leg.navaid_lon = found.latitude, found.longitude

    transitions: dict[str, list[ChartLeg]] = {}
    final, missed = [], []
    for leg in legs:
        if leg.route == "A":
            transitions.setdefault(leg.transition, []).append(leg)
        elif leg.missed or missed:
            missed.append(leg)
        else:
            final.append(leg)

    runway = next((leg.fix for leg in final if leg.fix_kind == "RWY"), None)
    runway = runway or next((r for r in runways if approach[1:3] in r), None)
    if runway not in runways:
        return None
    threshold, elevation = runways[runway]
    ils = (localizers or {}).get(runway.removeprefix("RW"))
    localizer = (
        Localizer(ils.ident, ils.frequency, ils.course_mag, ils.glideslope)
        if ils and approach[:1] in "ILBXJ"
        else None
    )
    frequencies, transition_alt, transition_level = airport_details(paths.apt, icao)
    used = {leg.fix for leg in legs if leg.fix_kind in ("VOR", "NDB")}
    used |= {leg.navaid for leg in legs if leg.navaid}
    navaids = {}
    for ident in sorted(used):
        found = navaid(paths, ident, threshold)
        if found:
            navaids[ident] = found
    return ApproachChart(
        icao=icao,
        name=approach,
        title=title_for(approach, runway),
        runway=runway,
        threshold=threshold,
        far_end=(far_ends or {}).get(runway),
        threshold_elevation=elevation,
        airport_elevation=airport_elevation,
        transitions=transitions,
        final=final,
        missed=missed,
        localizer=localizer,
        frequencies=frequencies,
        transition_alt=transition_alt,
        transition_level=transition_level,
        navaids=navaids,
    )


@dataclass
class Navaid:
    ident: str
    # "VOR/DME", "VOR", "NDB", "NDB/DME", "ILS/DME", "ILS", "LOC", "DME"
    kind: str
    # MHz, or kHz for an NDB
    frequency: float
    name: str
    lat: float
    lon: float

    @property
    def frequency_text(self) -> str:
        return f"{self.frequency:.0f}" if self.kind.startswith("NDB") else f"{self.frequency:.2f}"

    @property
    def morse(self) -> str:
        return " ".join(MORSE.get(c, "") for c in self.ident.upper())


MORSE = {
    "A": ".-", "B": "-...", "C": "-.-.", "D": "-..", "E": ".", "F": "..-.", "G": "--.",
    "H": "....", "I": "..", "J": ".---", "K": "-.-", "L": ".-..", "M": "--", "N": "-.",
    "O": "---", "P": ".--.", "Q": "--.-", "R": ".-.", "S": "...", "T": "-", "U": "..-",
    "V": "...-", "W": ".--", "X": "-..-", "Y": "-.--", "Z": "--..", "0": "-----",
    "1": ".----", "2": "..---", "3": "...--", "4": "....-", "5": ".....", "6": "-....",
    "7": "--...", "8": "---..", "9": "----.",
}
# earth_nav.dat row types: NDB, VOR, localizer with and without glide slope,
# and DMEs, paired or alone
NAV_TYPES = {"2": "NDB", "3": "VOR", "4": "ILS", "5": "LOC", "12": "DME", "13": "DME"}
# A navaid further than this from the airport is another one with the same ident, nm
NAVAID_RANGE_NM = 80
# The last word of a navaid's name in earth_nav.dat, its type rather than its name
NAME_SUFFIXES = ("VOR/DME", "VORTAC", "VOR", "NDB", "DME", "DME-ILS", "TACAN", "NDB/DME")
_nav_index: dict[str, dict[str, list[list[str]]]] = {}


def navaid(paths: XPlanePaths, ident: str, near: tuple[float, float]) -> Navaid | None:
    """The navaid with ident nearest near, with a DME at it noted in its kind;
    earth_nav.dat is indexed by ident once"""
    if paths.earth_nav not in _nav_index:
        index: dict[str, list[list[str]]] = {}
        try:
            with open(paths.earth_nav, encoding="utf-8", errors="replace") as f:
                for line in f:
                    p = line.split()
                    if len(p) > 9 and p[0] in NAV_TYPES:
                        index.setdefault(p[7], []).append(p)
        except OSError:
            pass
        _nav_index[paths.earth_nav] = index
    rows = [
        r for r in _nav_index[paths.earth_nav].get(ident, [])
        if _nm(near, (float(r[1]), float(r[2]))) <= NAVAID_RANGE_NM
    ]
    main = [r for r in rows if r[0] in ("2", "3", "4", "5")]
    if not main and not rows:
        return None
    row = min(main or rows, key=lambda r: _nm(near, (float(r[1]), float(r[2]))))
    kind = NAV_TYPES[row[0]]
    if kind != "DME" and any(r[0] in ("12", "13") for r in rows):
        kind = f"{kind}/DME"
    value = int(row[4])
    frequency = value if kind.startswith("NDB") else value / 100
    if kind.startswith(("ILS", "LOC")):
        name = f"{row[8]} {row[10]}"
    else:
        words = row[10:]
        while words and words[-1] in NAME_SUFFIXES:
            words = words[:-1]
        name = " ".join(words).title()
    return Navaid(ident, kind, frequency, name, float(row[1]), float(row[2]))


def approach_names(paths: XPlanePaths, icao: str) -> list[str]:
    """Every approach at icao in the CIFP, in file order"""
    names = {}
    try:
        with open(os.path.join(paths.cifp, f"{icao}.dat")) as f:
            for line in f:
                if line.startswith("APPCH:"):
                    names[line.split(",")[2].strip()] = None
    except OSError:
        return []
    return list(names)


def approach_label(approach: str) -> str:
    """e.g. "I27L – ILS RWY 27L" for a list of approaches"""
    runway = "RW" + approach[1:].split("-")[0]
    return f"{approach} – {title_for(approach, runway)}"


def chart_airports(paths: XPlanePaths, airports: dict) -> dict[str, str]:
    """ICAO -> "ICAO name" for every airport with procedures in the CIFP, by
    ICAO; airports maps ICAO -> airports-py record"""
    try:
        icaos = sorted(name.removesuffix(".dat") for name in os.listdir(paths.cifp))
    except OSError:
        return {}
    return {
        icao: f"{icao} {airports.get(icao, {}).get('airport', '')}".strip() for icao in icaos
    }


def missed_text(chart: ApproachChart) -> str:
    """The missed approach in words, from its legs"""
    parts = []
    for leg in chart.missed:
        turn = {"L": "turn left ", "R": "turn right "}.get(leg.turn, "")
        alt = _alt_words(leg)
        course = f"{leg.course:03.0f}°" if leg.course is not None else ""
        if leg.path in ("CA", "FA", "VA"):
            what = "climb on course" if leg.path != "VA" else "climb on heading"
            parts.append(f"{turn}{what} {course}{' to ' + alt if alt else ''}".strip())
        elif leg.path in ("CF", "TF", "DF", "IF"):
            via = f"on course {course} " if leg.path == "CF" and course else ""
            parts.append(f"{turn}{via}to {leg.fix}{' at ' + alt if alt else ''}".strip())
        elif leg.path in ("HM", "HA", "HF"):
            parts.append(f"hold at {leg.fix}{' at ' + alt if alt else ''}")
        elif leg.path in ("VM", "VI", "CI"):
            if leg.course is not None:
                parts.append(f"{turn}heading {course}".strip())
            parts.append("then as directed (vectors)")
        elif leg.path in ("CD", "VD", "FD"):
            parts.append(f"{turn}on course {course} to {leg.distance or ''} DME {leg.navaid}")
    text = ", ".join(dict.fromkeys(p for p in parts if p))
    return text[:1].upper() + text[1:] if text else "Not in navdata"


def _alt_words(leg: ChartLeg) -> str:
    if leg.alt1 is None:
        return ""
    if leg.alt_kind == "+":
        return f"{leg.alt1} or above"
    if leg.alt_kind == "-":
        return f"{leg.alt1} or below"
    if leg.alt_kind == "B":
        return f"{leg.alt2}-{leg.alt1}"
    return str(leg.alt1)


def along_final(chart: ApproachChart) -> list[tuple[ChartLeg, float]]:
    """Final approach fixes with their distance to the threshold, nm, from the
    furthest in; distances follow the fixes' positions"""
    fixes = [leg for leg in chart.final if leg.lat is not None]
    if not fixes:
        return []
    result = []
    distance = 0.0
    previous = chart.threshold
    for leg in reversed(fixes):
        distance += _nm(previous, (leg.lat, leg.lon))
        previous = (leg.lat, leg.lon)
        result.append((leg, distance))
    return list(reversed(result))


def _nm(a, b) -> float:
    la1, lo1, la2, lo2 = map(math.radians, (a[0], a[1], b[0], b[1]))
    h = (
        math.sin((la2 - la1) / 2) ** 2
        + math.cos(la1) * math.cos(la2) * math.sin((lo2 - lo1) / 2) ** 2
    )
    return 3440.065 * 2 * math.asin(math.sqrt(h))
