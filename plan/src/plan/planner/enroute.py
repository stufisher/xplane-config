"""Weather along a plan's route: winds aloft and hazards reported nearby."""

import math
from dataclasses import dataclass
from types import SimpleNamespace
from typing import Sequence

import numpy as np

from ..core.fms import FMSPlan
from ..core.fms import Waypoint
from ..core.forecast import CB_FROM
from ..core.forecast import MODERATE_TURB
from ..core.forecast import SEVERE_TURB
from ..core.forecast import Storms
from ..core.forecast import Turbulence
from ..core.geo import nm
from ..core.geo import true_bearing
from ..core.grib import Winds
from ..core.types import LatLon
from ..core.types import MetarLookup
from ..core.weather import ICON_GAP
from ..core.weather import Challenge
from ..core.weather import challenge
from .generate import GRADIENT

# Spacing of the points the route is sampled at, nm
STEP_NM = 20
# Longest piece of the route the map colours by its wind, nm
WIND_PIECE_NM = 10
# METARs this close to the route count as enroute weather, nm
NEAR_ROUTE_NM = 25
# The strongest wind is reported from here up, where it affects the cruise
STRONGEST_FROM_FT = 10000
# Hazards that matter in cruise, not just on the runway
ENROUTE_HAZARDS = ("⛈", "❄", "💨")
# The aircraft counts as on the route within this distance of it, nm
ON_ROUTE_NM = 50
# Forecast CB along the route closer together than this is one area, nm
JOIN_STORMS_NM = 20
TURB_ICON = "≈"
# As JOIN_STORMS_NM, for turbulence
JOIN_TURB_NM = 20
# Turbulence is looked up at the cruise altitude, and in steps of this below it
# as each level is slow to read, ft
TURB_STEP_FT = 2000
# Lowest altitude to look it up at, about the forecast's lowest level, ft
TURB_FROM_FT = 9000
# Cover from which a forecast CB scores as a reported thunderstorm, not a CB
MUCH_CB = 0.6


def path_waypoints(plan: FMSPlan) -> list[SimpleNamespace]:
    """The path drawn on the map: SID, enroute, STAR and approach.

    Procedure fixes carry no altitude, so they get the climb and descent
    profile between the planned cruise and the airports. Each has the segment
    of the line drawn to it, None where a line starts.
    """
    path, segments = [], []
    for segment, waypoints in plan.segments:
        for n, w in enumerate(waypoints):
            if not path or path[-1].name != w.name:
                path.append(w)
                segments.append(segment if n else None)
    if len(path) < 2:
        path = list(plan.waypoints)
        segments = [None] * len(path)
    planned = {w.name: w.altitude for w in plan.waypoints if w.altitude is not None}
    cruise = max(planned.values(), default=0)
    dep_elev = plan.waypoints[0].altitude or 0 if plan.waypoints else 0
    des_elev = plan.waypoints[-1].altitude or 0 if plan.waypoints else 0
    along = [0.0]
    for a, b in zip(path, path[1:]):
        along.append(
            along[-1] + nm((a.latitude, a.longitude), (b.latitude, b.longitude))
        )
    total = along[-1]
    return [
        SimpleNamespace(
            name=w.name,
            latitude=w.latitude,
            longitude=w.longitude,
            segment=segment,
            altitude=planned.get(w.name)
            if w.name in planned
            else min(
                cruise, dep_elev + d * GRADIENT, des_elev + (total - d) * GRADIENT
            ),
        )
        for w, segment, d in zip(path, segments, along)
    ]


def route_length(waypoints: Sequence[Waypoint | SimpleNamespace]) -> float:
    return sum(
        nm((a.latitude, a.longitude), (b.latitude, b.longitude))
        for a, b in zip(waypoints, waypoints[1:])
    )


def position_along(
    points: "Sequence[RoutePoint]", lat: float | None, lon: float | None
) -> float | None:
    """Distance from departure of the route point nearest the aircraft, None
    when the aircraft is not near the route"""
    if not points or lat is None or lon is None:
        return None
    nearest = min(points, key=lambda p: nm((p.lat, p.lon), (lat, lon)))
    if nm((nearest.lat, nearest.lon), (lat, lon)) > ON_ROUTE_NM:
        return None
    return nearest.along


@dataclass
class RoutePoint:
    lat: float
    lon: float
    altitude: float
    track: float
    # Distance from departure, nm
    along: float


def route_points(
    waypoints: Sequence[Waypoint | SimpleNamespace], step: float = STEP_NM
) -> list[RoutePoint]:
    """Points every step nm along the waypoints, altitude interpolated."""
    points = []
    along = 0.0
    for a, b in zip(waypoints, waypoints[1:]):
        pa, pb = (a.latitude, a.longitude), (b.latitude, b.longitude)
        leg = nm(pa, pb)
        if leg == 0:
            continue
        track = true_bearing(pa, pb)
        alt_a = a.altitude or 0
        alt_b = b.altitude or 0
        count = max(1, math.ceil(leg / step))
        for k in range(count):
            f = k / count
            points.append(
                RoutePoint(
                    lat=pa[0] + (pb[0] - pa[0]) * f,
                    lon=pa[1] + (pb[1] - pa[1]) * f,
                    altitude=alt_a + (alt_b - alt_a) * f,
                    track=track,
                    along=along + leg * f,
                )
            )
        along += leg
    return points


def tailwind(direction: float, speed: float, track: float) -> float:
    """Along track part of a wind from direction, negative for a headwind"""
    # The wind blows towards direction + 180
    return speed * math.cos(math.radians(direction + 180 - track))


@dataclass
class RouteWindPiece:
    # (lat, lon)
    start: tuple[float, float]
    end: tuple[float, float]
    # Along track wind, kt; negative is a headwind
    tailwind: float
    # Planned there, ft
    altitude: float


def route_wind(plan: FMSPlan, winds: Winds) -> list[RouteWindPiece]:
    """The wind along the plan's SID, enroute, STAR and approach lines, in
    pieces of up to WIND_PIECE_NM at the planned altitudes"""
    pieces = []
    path = path_waypoints(plan)
    for a, b in zip(path, path[1:]):
        if b.segment is None:
            continue
        points = route_points([a, b], step=WIND_PIECE_NM)
        ends = [(p.lat, p.lon) for p in points[1:]] + [(b.latitude, b.longitude)]
        for p, end in zip(points, ends):
            wind = winds.wind(p.lat, p.lon, p.altitude)
            pieces.append(
                RouteWindPiece(
                    (p.lat, p.lon), end, tailwind(*wind, p.track), p.altitude
                )
            )
    return pieces


@dataclass
class EnrouteWind:
    # Average along track component, kt; positive is a tailwind
    component: float
    # Strongest wind above STRONGEST_FROM_FT, or anywhere on a low route:
    # direction, speed kt and distance from departure nm
    max_direction: float
    max_speed: float
    max_along: float


def enroute_wind(points: list[RoutePoint], winds: Winds) -> EnrouteWind | None:
    if not points:
        return None
    components = []
    strongest = (0.0, 0.0, 0.0)
    strongest_low = (0.0, 0.0, 0.0)
    for p in points:
        direction, speed = winds.wind(p.lat, p.lon, p.altitude)
        components.append(tailwind(direction, speed, p.track))
        if p.altitude >= STRONGEST_FROM_FT:
            if speed > strongest[1]:
                strongest = (direction, speed, p.along)
        elif speed > strongest_low[1]:
            strongest_low = (direction, speed, p.along)
    cruised = any(p.altitude >= STRONGEST_FROM_FT for p in points)
    return EnrouteWind(
        sum(components) / len(components), *(strongest if cruised else strongest_low)
    )


@dataclass
class EnrouteHazard:
    station: str
    challenge: Challenge
    # Distance from departure of the nearest route point, nm
    along: float


def enroute_hazard(
    points: Sequence[RoutePoint], stations: dict[str, LatLon], metar: MetarLookup
) -> EnrouteHazard | None:
    """Worst cruise hazard in METARs from stations near the route.

    stations maps ICAO to (lat, lon); metar(icao) gives the parsed METAR.
    """
    hazards = enroute_hazards(points, stations, metar)
    return max(hazards, key=lambda h: h.challenge.score, default=None)


def enroute_hazards(
    points: Sequence[RoutePoint], stations: dict[str, LatLon], metar: MetarLookup
) -> list[EnrouteHazard]:
    """Every cruise hazard in METARs from stations near the route, in route order"""
    if not points:
        return []
    lats = [p.lat for p in points]
    lons = [p.lon for p in points]
    margin = NEAR_ROUTE_NM / 60
    found = []
    for icao, (lat, lon) in stations.items():
        # Cheap box test before measuring distances
        if not (min(lats) - margin <= lat <= max(lats) + margin):
            continue
        lon_margin = margin / max(math.cos(math.radians(lat)), 0.2)
        if not (min(lons) - lon_margin <= lon <= max(lons) + lon_margin):
            continue
        nearest = min(points, key=lambda p: nm((p.lat, p.lon), (lat, lon)))
        if nm((nearest.lat, nearest.lon), (lat, lon)) > NEAR_ROUTE_NM:
            continue
        wx = challenge(metar(icao), [])
        if wx.icon not in ENROUTE_HAZARDS:
            continue
        found.append(EnrouteHazard(icao, wx, nearest.along))
    return sorted(found, key=lambda h: h.along)


@dataclass
class EnrouteStorm:
    """An area of forecast CB the route crosses"""

    # Highest top as a flight level, and whether tops reach the planned height
    level: int
    reached: bool
    # Severity as challenge() scores a reported CB, 0 when the route is above
    score: int
    # Distance from departure where the area, or the part reached, starts, nm
    along: float
    # Length of the route in the area, nm
    length: float

    @property
    def text(self) -> str:
        return f"CB FL{self.level:03d}{'' if self.reached else ' below'}"


def enroute_storms(
    points: list[RoutePoint], storms: Storms | None
) -> list[EnrouteStorm]:
    """Areas of forecast CB on the route, in route order"""
    if not points or not storms:
        return []
    covers, levels = storms.at(
        np.array([p.lat for p in points]), np.array([p.lon for p in points])
    )
    areas = []
    for point, cover, level in zip(points, covers, levels):
        if cover < CB_FROM:
            continue
        if not areas or point.along - areas[-1][-1][0].along > JOIN_STORMS_NM:
            areas.append([])
        areas[-1].append((point, float(cover), int(level)))
    found = []
    for area in areas:
        reached = [a for a in area if a[2] * 100 >= a[0].altitude]
        part = reached or area
        much = max(cover for _, cover, _ in part) >= MUCH_CB
        found.append(
            EnrouteStorm(
                level=max(level for *_, level in part),
                reached=bool(reached),
                score=(3 if much else 2) if reached else 0,
                along=part[0][0].along,
                length=part[-1][0].along - part[0][0].along,
            )
        )
    return found


@dataclass
class EnrouteTurbulence:
    """A stretch of the route with forecast turbulence at the planned height"""

    severe: bool
    # Severity on challenge()'s scale
    score: int
    # Where it starts: planned flight level, and distance from departure, nm
    level: int
    along: float
    # Length of the route in it, nm
    length: float

    @property
    def text(self) -> str:
        return (
            f"{'severe' if self.severe else 'moderate'} turbulence FL{self.level:03d}"
        )


def turbulence_altitudes(points: list[RoutePoint]) -> list[float | None]:
    """The altitude to look turbulence up at for each point, None when low"""
    cruise = max((p.altitude for p in points), default=0)
    altitudes = []
    for p in points:
        if p.altitude < TURB_FROM_FT:
            altitudes.append(None)
        elif cruise - p.altitude < TURB_STEP_FT / 2:
            altitudes.append(cruise)
        else:
            altitudes.append(round(p.altitude / TURB_STEP_FT) * TURB_STEP_FT)
    return altitudes


def enroute_turbulence(
    points: list[RoutePoint], turbulence: Turbulence | None
) -> list[EnrouteTurbulence]:
    """Stretches of the route with turbulence from moderate, in route order;
    points at levels not loaded are left out"""
    if not points or not turbulence:
        return []
    altitudes = turbulence_altitudes(points)
    values = np.zeros(len(points))
    for altitude in {a for a in altitudes if a is not None}:
        here = [n for n, a in enumerate(altitudes) if a == altitude]
        found = turbulence.at(
            np.array([points[n].lat for n in here]),
            np.array([points[n].lon for n in here]),
            altitude,
        )
        if found is not None:
            values[here] = found
    stretches = []
    for point, value in zip(points, values):
        if value < MODERATE_TURB:
            continue
        if not stretches or point.along - stretches[-1][-1][0].along > JOIN_TURB_NM:
            stretches.append([])
        stretches[-1].append((point, value))
    result = []
    for stretch in stretches:
        severe = max(value for _, value in stretch) >= SEVERE_TURB
        first, last = stretch[0][0], stretch[-1][0]
        result.append(
            EnrouteTurbulence(
                severe=severe,
                score=4 if severe else 1,
                level=round(first.altitude / 100),
                along=first.along,
                length=last.along - first.along,
            )
        )
    return result


def enroute_text(
    wind: EnrouteWind | None,
    hazard: EnrouteHazard | None,
    storm: EnrouteStorm | None = None,
    turbulence: EnrouteTurbulence | None = None,
) -> str:
    """e.g. "head 35kt, max 260/99 at 140nm · ⛈ TS LFPG at 210nm ·
    ⛈ CB FL230 at 140nm (forecast) ·
    ≈ moderate turbulence FL340 at 210nm (forecast)" """
    parts = []
    if wind:
        kind = "tail" if wind.component >= 0 else "head"
        parts.append(
            f"{kind} {abs(wind.component):.0f}kt, max "
            f"{wind.max_direction:03.0f}/{wind.max_speed:.0f} at {wind.max_along:.0f}nm"
        )
    if hazard:
        parts.append(
            f"{hazard.challenge.summary} {hazard.station} at {hazard.along:.0f}nm"
        )
    if storm:
        icon = f"⛈{ICON_GAP}" if storm.reached else ""
        parts.append(f"{icon}{storm.text} at {storm.along:.0f}nm (forecast)")
    if turbulence:
        parts.append(
            f"{TURB_ICON}{ICON_GAP}{turbulence.text} at {turbulence.along:.0f}nm (forecast)"
        )
    return " · ".join(parts)
