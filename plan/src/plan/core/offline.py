"""Where the aircraft sits for --offline, set by PLAN_OFFLINE_AT:
gate (default) at the departure, or descent on the route before the arrival"""

from dataclasses import dataclass
import math
import os

EARTH_RADIUS_NM = 3440.065
GATE, DESCENT = "gate", "descent"
# Track miles before the arrival, and the 3° profile's height there
DESCENT_NM = 40
DESCENT_FT = DESCENT_NM * 318
DESCENT_KT = 250
# Used before a plan is loaded
FALLBACK = (46.2381, 6.10895)


@dataclass
class Position:
    latitude: float
    longitude: float
    track: float
    altitude_ft: float
    groundspeed_kt: float
    on_ground: bool


def mode():
    value = os.environ.get("PLAN_OFFLINE_AT", GATE).lower()
    return value if value in (GATE, DESCENT) else GATE


def _distance_nm(a, b):
    lat1, lon1, lat2, lon2 = map(math.radians, (*a, *b))
    h = (
        math.sin((lat2 - lat1) / 2) ** 2
        + math.cos(lat1) * math.cos(lat2) * math.sin((lon2 - lon1) / 2) ** 2
    )
    return 2 * EARTH_RADIUS_NM * math.asin(math.sqrt(h))


def _bearing(a, b):
    lat1, lon1, lat2, lon2 = map(math.radians, (*a, *b))
    y = math.sin(lon2 - lon1) * math.cos(lat2)
    x = math.cos(lat1) * math.sin(lat2) - math.sin(lat1) * math.cos(lat2) * math.cos(
        lon2 - lon1
    )
    return math.degrees(math.atan2(y, x)) % 360


def _toward(a, b, fraction):
    """Point that fraction of the way from a to b; linear is close enough
    over one leg"""
    return (a[0] + (b[0] - a[0]) * fraction, a[1] + (b[1] - a[1]) * fraction)


def position(
    points: list[tuple[float, float]], departure_ft: float = 0, arrival_ft: float = 0
) -> Position:
    """The mock aircraft on a route of (lat, lon) points, at the departure's
    elevation on the ground or on a 3° profile above the arrival's"""
    if not points:
        return Position(*FALLBACK, 0, 0, 0, True)
    if mode() == GATE or len(points) < 2:
        track = _bearing(points[0], points[1]) if len(points) > 1 else 0
        return Position(*points[0], track, departure_ft, 0, True)

    # Walk back from the arrival until DESCENT_NM of track is covered
    remaining = DESCENT_NM
    for i in range(len(points) - 1, 0, -1):
        start, end = points[i - 1], points[i]
        leg = _distance_nm(start, end)
        if leg >= remaining:
            spot = _toward(end, start, remaining / leg)
            return Position(
                *spot, _bearing(start, end), arrival_ft + DESCENT_FT, DESCENT_KT, False
            )
        remaining -= leg
    # Route shorter than DESCENT_NM: start of the route, scaled height
    flown = DESCENT_NM - remaining
    return Position(
        *points[0],
        _bearing(points[0], points[1]),
        arrival_ft + flown * 318,
        DESCENT_KT,
        False,
    )
