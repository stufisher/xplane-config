"""The sim's CIFP files, one per airport: runways, and procedures (SID, STAR,
APPCH) as legs with their fixes, paths, courses, distances and altitude and
speed constraints."""

import os
from dataclasses import dataclass
from typing import Iterator

PROCEDURE_KINDS = ("SID", "STAR", "APPCH")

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

# Approach types by the first letter of the approach's name
APPROACH_TYPES = {
    "I": "ILS",
    "J": "GLS",
    "R": "RNAV",
    "H": "RNP AR",
    "P": "GPS",
    "L": "LOC",
    "B": "LOC BC",
    "G": "IGS",
    "X": "LDA",
    "U": "SDF",
    "D": "VOR/DME",
    "S": "VOR",
    "V": "VOR",
    "N": "NDB",
    "Q": "NDB/DME",
    "T": "TACAN",
}
# Those a chart title names in full
CHART_APPROACH_TYPES = APPROACH_TYPES | {"R": "RNAV (GNSS)", "H": "RNAV (RNP)"}


def with_transition(name: str | None, transition: str | None) -> str:
    """A procedure and its transition as NAME.TRANS, "" without a name"""
    return f"{name}.{transition}" if name and transition else name or ""


@dataclass
class Leg:
    # Route type: "A" for an approach transition, else the procedure's own
    route: str
    transition: str
    # Fix the leg ends at, "" for legs such as VM that fly a heading
    fix: str
    # ICAO region of the fix, which tells apart fixes sharing a name
    region: str
    # "VOR", "NDB", "RWY" or "FIX"
    fix_kind: str
    # In the navaid section, so looked up in earth_nav rather than earth_fix
    fix_is_navaid: bool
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
    # "-" at most, "+" at least, "" or "@" at
    speed_kind: str
    # Glide path angle, degrees, positive
    angle: float | None
    missed: bool
    # Airport transition altitude, ft, on a SID's or STAR's rows that carry it
    transition_alt: int | None = None
    # Hold at this fix (description code H), whether or not a hold leg is coded
    holding_fix: bool = False
    # Magnetic radial of the fix from the recommended navaid, degrees
    radial: float | None = None
    lat: float | None = None
    lon: float | None = None
    # The recommended navaid's position, read for DME arcs, which centre on it
    navaid_lat: float | None = None
    navaid_lon: float | None = None


@dataclass
class Runway:
    # RW04
    name: str
    # Threshold (lat, lon), None when the row carries none
    position: tuple[float, float] | None
    # Threshold elevation, ft
    elevation: int | None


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


def parse_int(text: str) -> int | None:
    text = text.strip()
    if not text:
        return None
    try:
        return int(text)
    except ValueError:
        # Flight levels, e.g. FL100
        return int(text[2:]) * 100 if text.startswith("FL") else None


def altitude_constraint(desc: str, alt1: int | None, alt2: int | None):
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


def fix_kind(section: str, subsection: str) -> str:
    if section == "D":
        return "NDB" if subsection == "B" else "VOR"
    if section == "P" and subsection == "N":
        return "NDB"
    if section == "P" and subsection == "G":
        return "RWY"
    return "FIX"


def leg_from_row(p: list[str]) -> Leg:
    """Leg from the fields of a procedure row (SID, STAR or APPCH)"""
    description = p[8].ljust(4)
    course = p[20].strip()
    distance = p[21].strip()
    is_time = distance.startswith("T")
    angle = p[28].strip()
    theta = p[18].strip()
    kind, alt1, alt2, gs = altitude_constraint(
        p[22], parse_int(p[23]), parse_int(p[24])
    )
    return Leg(
        route=p[1].strip(),
        transition=p[3].strip(),
        fix=p[4].strip(),
        region=p[5].strip(),
        fix_kind=fix_kind(p[6].strip(), p[7].strip()),
        fix_is_navaid=p[6].strip() == "D",
        role=FIX_ROLES.get(description[3], ""),
        path=p[11].strip(),
        turn=p[9].strip(),
        navaid=p[13].strip(),
        navaid_region=p[14].strip(),
        dme=int(p[19]) / 10
        if p[19].strip().isdigit() and int(p[19]) and p[13].strip()
        else None,
        course=int(course[:4]) / 10 if course[:4].isdigit() else None,
        distance=int(distance.lstrip("T")) / 10
        if distance.lstrip("T").isdigit()
        else None,
        distance_is_time=is_time,
        alt_kind=kind,
        alt1=alt1,
        alt2=alt2,
        glideslope_alt=gs,
        speed=parse_int(p[27]),
        speed_kind=p[26].strip(),
        angle=abs(int(angle)) / 100 if angle.lstrip("-").isdigit() else None,
        missed=description[2] == "M",
        transition_alt=parse_int(p[25]),
        holding_fix=description[3] == "H",
        radial=int(theta) / 10 if theta.isdigit() and p[13].strip() else None,
    )


def read_rows(cifp_dir: str, icao: str) -> Iterator[tuple[str, list[str]]]:
    """(kind, fields) of every row in icao's CIFP, in file order; kind is RWY,
    SID, STAR, APPCH or PRDAT. OSError when there is no file for icao."""
    with open(os.path.join(cifp_dir, f"{icao}.dat")) as f:
        for line in f:
            kind, _, rest = line.partition(":")
            yield kind, rest.split(",")


def runway_from_row(p: list[str]) -> Runway:
    """Runway from the fields of a RWY row, whose position follows a ";" """
    coords = ",".join(p).partition(";")[2].split(",")
    position = None
    if len(coords) >= 2 and coords[0].strip():
        position = dms2deg(coords[0]), dms2deg(coords[1])
    return Runway(p[0].strip(), position, parse_int(p[3]))


def procedure_rows(
    cifp_dir: str, icao: str, kinds: tuple[str, ...] = PROCEDURE_KINDS
) -> Iterator[tuple[str, str, list[str]]]:
    """(kind, procedure name, fields) of every leg of the procedures of kinds
    at icao, in file order; none when there is no file for icao"""
    try:
        for kind, p in read_rows(cifp_dir, icao):
            if kind in kinds:
                yield kind, p[2].strip(), p
    except OSError:
        return


def procedure_legs(cifp_dir: str, icao: str, kind: str, name: str) -> list[Leg]:
    """Legs of a CIFP procedure, kind SID, STAR or APPCH, in file order and
    without fix positions; empty when the CIFP lacks it"""
    return [
        leg_from_row(p)
        for _, row_name, p in procedure_rows(cifp_dir, icao, (kind,))
        if row_name == name
    ]


def hold_legs(cifp_dir: str, icao: str) -> list[tuple[str, str, Leg]]:
    """(kind, procedure name, leg) of every hold leg (HF, HA, HM) coded in
    icao's CIFP, in file order"""
    found = []
    # Approaches whose missed approach has begun; only its first leg is
    # flagged, so later legs are marked missed here
    missed = set()
    for kind, name, p in procedure_rows(cifp_dir, icao):
        leg = leg_from_row(p)
        key = (kind, name, leg.route, leg.transition)
        if kind == "APPCH" and leg.missed:
            missed.add(key)
        if leg.path in ("HF", "HA", "HM"):
            leg.missed = key in missed
            found.append((kind, name, leg))
    return found


def procedure_names(cifp_dir: str, icao: str, kind: str) -> dict[str, set[str]]:
    """Name -> transition idents of every procedure of kind (SID, STAR or
    APPCH) at icao, in file order"""
    names: dict[str, set[str]] = {}
    for _, name, p in procedure_rows(cifp_dir, icao, (kind,)):
        names.setdefault(name, set()).add(p[3].strip())
    return names
