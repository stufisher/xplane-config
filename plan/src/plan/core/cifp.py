"""Rows of the sim's CIFP procedures (SID, STAR, APPCH) as legs, with their
fixes, paths, courses, distances and altitude and speed constraints."""

from dataclasses import dataclass
import os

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
    kind, alt1, alt2, gs = altitude_constraint(p[22], parse_int(p[23]), parse_int(p[24]))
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
        dme=int(p[19]) / 10 if p[19].strip().isdigit() and int(p[19]) and p[13].strip() else None,
        course=int(course[:4]) / 10 if course[:4].isdigit() else None,
        distance=int(distance.lstrip("T")) / 10 if distance.lstrip("T").isdigit() else None,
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


def procedure_legs(cifp_dir: str, icao: str, kind: str, name: str) -> list[Leg]:
    """Legs of a CIFP procedure, kind SID, STAR or APPCH, in file order and
    without fix positions; empty when the CIFP lacks it"""
    path = os.path.join(cifp_dir, f"{icao}.dat")
    legs = []
    try:
        with open(path) as f:
            for line in f:
                row_kind, _, rest = line.partition(":")
                if row_kind != kind:
                    continue
                p = rest.split(",")
                if len(p) > 28 and p[2].strip() == name:
                    legs.append(leg_from_row(p))
    except OSError:
        return []
    return legs


def hold_legs(cifp_dir: str, icao: str) -> list[tuple[str, str, Leg]]:
    """(kind, procedure name, leg) of every hold leg (HF, HA, HM) coded in
    icao's CIFP, in file order"""
    path = os.path.join(cifp_dir, f"{icao}.dat")
    found = []
    # Approaches whose missed approach has begun; only its first leg is
    # flagged, so later legs are marked missed here
    missed = set()
    try:
        with open(path) as f:
            for line in f:
                row_kind, _, rest = line.partition(":")
                if row_kind not in ("SID", "STAR", "APPCH"):
                    continue
                p = rest.split(",")
                if len(p) <= 28:
                    continue
                key = (row_kind, p[2].strip(), p[1].strip(), p[3].strip())
                if row_kind == "APPCH" and p[8].ljust(4)[2] == "M":
                    missed.add(key)
                if p[11].strip() in ("HF", "HA", "HM"):
                    leg = leg_from_row(p)
                    leg.missed = key in missed
                    found.append((row_kind, p[2].strip(), leg))
    except OSError:
        return []
    return found


def procedure_names(cifp_dir: str, icao: str, kind: str) -> dict[str, set[str]]:
    """Name -> transition idents of every kind (SID or STAR) procedure at
    icao, in file order"""
    path = os.path.join(cifp_dir, f"{icao}.dat")
    names: dict[str, set[str]] = {}
    try:
        with open(path) as f:
            for line in f:
                row_kind, _, rest = line.partition(":")
                if row_kind != kind:
                    continue
                p = rest.split(",")
                if len(p) > 3:
                    names.setdefault(p[2].strip(), set()).add(p[3].strip())
    except OSError:
        return {}
    return names
