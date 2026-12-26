"""The sim's navaid file, earth_nav.dat: every navaid, and every runway's ILS"""

from dataclasses import dataclass
from functools import cache
from typing import Iterator

# Row type -> navaid: a localizer is an ILS with a glideslope and a LOC
# without, and a DME is paired (12) or alone (13)
NAV_TYPES = {"2": "NDB", "3": "VOR", "4": "ILS", "5": "LOC", "12": "DME", "13": "DME"}
# Words ending a navaid's name that give its type
NAME_SUFFIXES = (
    "VOR/DME",
    "VORTAC",
    "VOR",
    "NDB",
    "DME",
    "DME-ILS",
    "TACAN",
    "NDB/DME",
)


@dataclass(frozen=True, slots=True)
class NavaidRow:
    # "NDB", "VOR", "ILS", "LOC" or "DME"
    type: str
    ident: str
    # ICAO region, which tells apart navaids sharing an ident
    region: str
    lat: float
    lon: float
    # MHz, or kHz for an NDB
    frequency: float
    # The station's variation, degrees east positive; None but for a VOR
    variation: float | None
    # Without its type; an ILS or LOC's airport and runway
    name: str


@dataclass
class Ils:
    ident: str
    frequency: float
    course_mag: float
    course_true: float
    # Glide path angle, None for a localizer alone
    glideslope: float | None
    category: str
    # (lat, lon) of the glideslope antenna, None without one
    antenna: tuple[float, float] | None = None


def _rows(path: str, types: tuple[str, ...]) -> Iterator[list[str]]:
    """Each row whose type is one of types, split into its fields: type, lat,
    lon, elevation, frequency, range, bearing or variation, ident, airport or
    ENRT, region, then the runway or name"""
    with open(path, encoding="utf-8", errors="replace") as f:
        for line in f:
            p = line.split()
            if len(p) > 10 and p[0] in types:
                yield p


@cache
def read_navaids(path: str) -> list[NavaidRow]:
    """Every NDB, VOR, localizer and DME in file order, read once; raises
    OSError when the file can't be read"""
    found = []
    for p in _rows(path, tuple(NAV_TYPES)):
        kind = NAV_TYPES[p[0]]
        if kind in ("ILS", "LOC"):
            name = f"{p[8]} {p[10]}"
        else:
            words = p[10:]
            while words and words[-1] in NAME_SUFFIXES:
                words.pop()
            name = " ".join(words)
        found.append(
            NavaidRow(
                type=kind,
                ident=p[7],
                region=p[9],
                lat=float(p[1]),
                lon=float(p[2]),
                frequency=int(p[4]) if kind == "NDB" else int(p[4]) / 100,
                variation=float(p[6]) if kind == "VOR" else None,
                name=name,
            )
        )
    return found


@cache
def read_ils(path: str) -> dict[str, dict[str, Ils]]:
    """ICAO -> runway (26, 09L) -> Ils, from the localizer and glideslope
    rows, read once; empty when the file can't be read.

    A localizer's bearing field holds magnetic course x 360 plus the true
    course, a glideslope's holds the angle x 100000 plus the true course.
    """
    localizers, glideslopes = {}, {}
    try:
        for p in _rows(path, ("4", "6")):
            key = (p[8], p[10])
            value = float(p[6])
            if p[0] == "4":
                magnetic = int(value // 360)
                category = p[11].removeprefix("ILS-cat-") if len(p) > 11 else ""
                localizers[key] = Ils(
                    ident=p[7],
                    frequency=int(p[4]) / 100,
                    course_mag=float(magnetic),
                    course_true=value - magnetic * 360,
                    glideslope=None,
                    category=category,
                )
            else:
                glideslopes[key] = (
                    int(value // 1000) / 100,
                    (float(p[1]), float(p[2])),
                )
    except OSError:
        return {}
    ils = {}
    for (icao, runway), loc in localizers.items():
        loc.glideslope, loc.antenna = glideslopes.get((icao, runway), (None, None))
        ils.setdefault(icao, {})[runway] = loc
    return ils
