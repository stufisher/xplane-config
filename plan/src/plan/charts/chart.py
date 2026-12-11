"""Approach chart data from the sim's CIFP and apt.dat: every leg of an
approach with its constraints, the localizer and the airport's frequencies."""

from dataclasses import dataclass, field
import math
import mmap
import os

from ..core.apt import find_airport_rows
from ..core.cifp import Leg, parse_int, procedure_legs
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


def dme_text(leg: "Leg") -> str:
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
    transitions: dict[str, list[Leg]]
    final: list[Leg]
    missed: list[Leg]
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
        parse_int(metadata.get("transition_alt", "")),
        parse_int(metadata.get("transition_level", "")),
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


def runway_rows(
    paths: XPlanePaths, icao: str
) -> dict[str, tuple[tuple[float, float], int | None]] | None:
    """Runway (RW27) -> (threshold (lat, lon), elevation ft) from icao's CIFP
    RWY rows; None when the CIFP has no file for icao"""
    path = os.path.join(paths.cifp, f"{icao}.dat")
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
                            parse_int(p[3]),
                        )
    except OSError:
        return None
    return runways


def locate_legs(paths: XPlanePaths, icao: str, legs: list[Leg], runways: dict):
    """Set each leg's fix position, and its navaid's for legs measured from
    it; runways as runway_rows gives them"""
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
        # DME arcs centre on their navaid, and FD, CD and VD legs end at a
        # distance from it, so those need its position
        if leg.path not in ("AF", "FD", "CD", "VD") or not leg.navaid:
            continue
        found = get_waypoint(
            [leg.navaid, "1", "1", leg.navaid_region], icao, paths.earth_fix, paths.earth_nav
        )
        if found:
            leg.navaid_lat, leg.navaid_lon = found.latitude, found.longitude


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
    runways = runway_rows(paths, icao)
    if runways is None:
        return None
    legs = procedure_legs(paths.cifp, icao, "APPCH", approach)
    if not legs:
        return None
    locate_legs(paths, icao, legs, runways)

    transitions: dict[str, list[Leg]] = {}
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


def _nav_rows(paths: XPlanePaths) -> dict[str, list[list[str]]]:
    """earth_nav.dat's navaid rows by ident, read once"""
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
    return _nav_index[paths.earth_nav]


def vor_dmes_near(
    paths: XPlanePaths, near: tuple[float, float], radius_nm: float
) -> list[tuple[Navaid, float]]:
    """(VOR/DME, its station variation in degrees, east positive) for each
    within radius_nm of near, nearest first"""
    found = []
    for ident, rows in _nav_rows(paths).items():
        for row in rows:
            if row[0] != "3":
                continue
            position = (float(row[1]), float(row[2]))
            if _nm(near, position) > radius_nm:
                continue
            nav = navaid(paths, ident, position)
            if nav and nav.kind == "VOR/DME":
                try:
                    found.append((nav, float(row[6])))
                except ValueError:
                    found.append((nav, 0.0))
    found.sort(key=lambda f: _nm(near, (f[0].lat, f[0].lon)))
    return found


def navaid(paths: XPlanePaths, ident: str, near: tuple[float, float]) -> Navaid | None:
    """The navaid with ident nearest near, with a DME at it noted in its kind;
    earth_nav.dat is indexed by ident once"""
    rows = [
        r for r in _nav_rows(paths).get(ident, [])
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


def _alt_words(leg: Leg) -> str:
    if leg.alt1 is None:
        return ""
    if leg.alt_kind == "+":
        return f"{leg.alt1} or above"
    if leg.alt_kind == "-":
        return f"{leg.alt1} or below"
    if leg.alt_kind == "B":
        return f"{leg.alt2}-{leg.alt1}"
    return str(leg.alt1)


def along_final(chart: ApproachChart) -> list[tuple[Leg, float]]:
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
