"""The aircraft's position and attitude, from the sim or, with --offline, a
mock placed by PLAN_OFFLINE_AT: gate (default) at the departure, or descent
on the route before the arrival"""

from dataclasses import dataclass
import math
import os

from ..touchdown.drefs import BANK_DREF, ONGROUND_DREF, PITCH_DREF

M_TO_FT = 3.28084
MS_TO_KT = 1.943844

LAT_DREF = "sim/flightmodel/position/latitude,5"
LON_DREF = "sim/flightmodel/position/longitude,5"
ELEVATION_DREF = "sim/flightmodel/position/elevation,1"
# True heading
HEADING_DREF = "sim/flightmodel/position/psi,1"
GROUNDSPEED_DREF = "sim/flightmodel/position/groundspeed,1"
MAG_HEADING_DREF = "sim/flightmodel/position/mag_psi,1"
# Captain's altimeter, ft
ALTITUDE_DREF = "sim/cockpit2/gauges/indicators/altitude_ft_pilot,0"
# Everything a Location is read from
SUBSCRIPTIONS = [
    LAT_DREF,
    LON_DREF,
    ELEVATION_DREF,
    PITCH_DREF,
    BANK_DREF,
    HEADING_DREF,
    GROUNDSPEED_DREF,
    MAG_HEADING_DREF,
    ALTITUDE_DREF,
    ONGROUND_DREF,
]

EARTH_RADIUS_NM = 3440.065
# Where the offline mock sits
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


@dataclass
class Location:
    latitude: float
    longitude: float
    elevation: float
    theta: float
    phi: float
    psi: float
    # m/s
    groundspeed: float | None = None
    mag_psi: float | None = None
    # Captain's altimeter, ft, with its baro setting
    indicated_ft: float | None = None
    # Any wheel on the ground
    on_ground: bool = False

    @classmethod
    def from_sim(cls, value) -> "Location":
        """From the subscribed datarefs, read with value(key)"""
        return cls(
            latitude=value(LAT_DREF),
            longitude=value(LON_DREF),
            elevation=value(ELEVATION_DREF),
            theta=value(PITCH_DREF) or 0,
            phi=value(BANK_DREF) or 0,
            psi=value(HEADING_DREF) or 0,
            groundspeed=value(GROUNDSPEED_DREF),
            mag_psi=value(MAG_HEADING_DREF),
            indicated_ft=value(ALTITUDE_DREF),
            on_ground=bool(value(ONGROUND_DREF)),
        )

    @classmethod
    def current(cls, value, waypoints, offline: bool) -> "Location":
        """From the sim's datarefs, read with value(key), or offline the mock
        on waypoints, the current plan's"""
        if not offline:
            return cls.from_sim(value)
        points = [(w.latitude, w.longitude) for w in waypoints]
        elevations = [w.altitude or 0 for w in waypoints[:1] + waypoints[-1:]]
        return cls.from_offline(position(points, *elevations))

    @classmethod
    def from_offline(cls, pos: Position) -> "Location":
        """The offline mock aircraft, level and with no magnetic variation"""
        return cls(
            latitude=pos.latitude,
            longitude=pos.longitude,
            elevation=pos.altitude_ft / M_TO_FT,
            theta=0,
            phi=0,
            psi=pos.track,
            groundspeed=pos.groundspeed_kt / MS_TO_KT,
            mag_psi=pos.track,
            indicated_ft=pos.altitude_ft,
            on_ground=pos.on_ground,
        )

    @property
    def altitude_ft(self):
        """The altitude the pilot flies: the altimeter, or above sea level
        until the sim sends it"""
        if self.indicated_ft is not None:
            return self.indicated_ft
        return (self.elevation or 0) * M_TO_FT

    @property
    def variation(self):
        """Magnetic minus true heading, degrees; 0 until both are known"""
        if self.mag_psi is None or self.psi is None:
            return 0.0
        return (self.mag_psi - self.psi + 180) % 360 - 180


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


def on_ground(value, offline: bool) -> bool:
    """Any wheel on the ground; offline, as PLAN_OFFLINE_AT places it"""
    if offline:
        return mode() == GATE
    return bool(value(ONGROUND_DREF))
