"""Where a SID's or STAR's legs run: the climbs, turns, intercepts and
courses between its fixes, as segments to draw."""

import math
from dataclasses import replace

from ..core.cifp import Leg
from ..core.geo import flat_nm
from ..core.geo import point_at
from ..core.geo import true_bearing
from ..core.types import LatLon
from .procedure import HOLD_PATHS
from .procedure import ProcedureChart

# (from, to, leg, kind), the kinds as leg_segments lists them
RouteSegment = tuple[LatLon, LatLon, Leg, str]
# (group, name, segments, fixes, highlighted)
ProcedureRoute = tuple[str, str, list[RouteSegment], list[tuple[LatLon, Leg]], bool]

# Legs without a fix, such as CA or VM, are drawn this long along their course, nm
OPEN_LEG_NM = 2.5
# Legs flown on a heading or course with no fix to end at
STUB_PATHS = ("CA", "VA", "FA", "CI", "VI", "VM", "FM", "CR", "VR")
# Legs ending at a DME distance
DME_PATHS = ("CD", "FD", "VD")
# Legs ending at an altitude
CLIMB_PATHS = ("CA", "FA", "VA")
# Sharpest turn after a climb placed from the coded leg lengths, degrees; the
# width of a sharper one, which the navdata leaves out, would put it far off
CLIMB_TURN_MAX = 90
# A sharper turn is drawn as early as it can be flown, with this radius, nm, at
# this speed, kt: 25 degrees of bank
TURN_RADIUS_NM = 2.0
TURN_SPEED_KT = 250
# A turn straight onto a course has the radius that ends it on the course, when
# within these multiples of the one flown
FITTED_RADIUS = (0.5, 1.5)
TURN_STEP_DEG = 10


def leg_end(base: LatLon, leg: Leg, variation: float):
    """Where a leg flown on its course from base ends: an FD, CD or VD leg where
    it reaches its DME distance from the navaid, an FC leg after its
    distance; without the navaid the distance counts from base"""
    bearing = leg.course + variation
    distance = leg.distance or OPEN_LEG_NM
    if leg.path in ("FD", "CD", "VD") and leg.navaid_lat is not None and leg.distance:
        # Flat earth round base: solve |base + t * course - navaid| = distance
        k = math.cos(math.radians(base[0]))
        nx = (leg.navaid_lon - base[1]) * k * 60
        ny = (leg.navaid_lat - base[0]) * 60
        ux, uy = math.sin(math.radians(bearing)), math.cos(math.radians(bearing))
        along = nx * ux + ny * uy
        off = nx * nx + ny * ny - distance * distance
        disc = along * along - off
        if disc >= 0:
            roots = [
                t for t in (along + math.sqrt(disc), along - math.sqrt(disc)) if t >= 0
            ]
            if roots:
                # The nearest crossing ahead of base
                return point_at(base, bearing, min(roots))
    return point_at(base, bearing, distance)


def leg_segments(
    legs: list[Leg], start: LatLon | None, variation: float, stub_nm: float
):
    """([(from, to, leg, kind)], [(position, leg)] of fixes, end) for legs
    flown from start; kind is "leg" between fixes or to an intercept, "dme"
    for a leg ending at a DME distance, "climb" for one to an altitude ending
    at the turn _climb_turn finds, "stub" for one with no end point and
    "inbound" for the course into a fix after a stub. After a climb with a
    sharp turn or one direct to a fix or onto a course, "turn" is each piece
    of the earliest turn, "early" the intercept leg or direct line from it and
    "joined" the course into the fix from there. An intercept leg
    followed by a CF ends where it meets that course; other stubs leave a
    gap, the next leg starting at its own fix."""
    segments, fixes = [], []
    position = start
    after_stub = False
    # Flying from the earliest turn, until the next fix
    early = False
    for i, leg in enumerate(legs):
        here = (leg.lat, leg.lon) if leg.lat is not None else None
        following = legs[i + 1] if i + 1 < len(legs) else None
        meet = (
            _intercept(position, leg.course + variation, following, variation)
            if leg.path in ("CI", "VI")
            and position is not None
            and leg.course is not None
            else None
        )
        if leg.path in DME_PATHS and leg.course is not None and leg.distance:
            base = here if leg.path == "FD" and here else position
            if base is None:
                position, after_stub = None, True
                continue
            if here:
                fixes.append((here, leg))
            end = leg_end(base, leg, variation)
            segments.append((base, end, leg, "dme"))
            position, after_stub = end, False
        elif meet is not None:
            segments.append((position, meet, leg, "early" if early else "leg"))
            position, after_stub = meet, False
        elif leg.path in STUB_PATHS:
            base = here if leg.path in ("FA", "FM") and here else position
            if here and leg.path in ("FA", "FM"):
                # The altitude is where the climb ends, not at its fix
                at_fix = (
                    replace(leg, alt_kind="", alt1=None, alt2=None)
                    if leg.path == "FA"
                    else leg
                )
                fixes.append((here, at_fix))
            turn = _climb_turn(base, legs[i : i + 3], variation)
            if turn is not None:
                segments.append((base, turn, leg, "climb"))
                position, after_stub = turn, False
                continue
            if base is not None and leg.course is not None:
                end = point_at(base, leg.course + variation, stub_nm)
                segments.append((base, end, leg, "stub"))
            points = _early_turn(base, legs[i : i + 3], variation)
            if points:
                segments += [(a, b, leg, "turn") for a, b in zip(points, points[1:])]
                position, after_stub, early = points[-1], False, True
                continue
            position, after_stub = None, True
        elif here:
            if leg.path in HOLD_PATHS:
                pass
            elif position is not None and not after_stub and leg.path != "IF":
                kind = "leg" if not early else "early" if leg.path == "DF" else "joined"
                segments.append((position, here, leg, kind))
            elif leg.path == "CF" and leg.course is not None:
                back = leg.distance or OPEN_LEG_NM
                begin = point_at(here, leg.course + variation + 180, back)
                segments.append((begin, here, leg, "inbound"))
            fixes.append((here, leg))
            position, after_stub, early = here, False, False
        else:
            position, after_stub = None, True
    return segments, fixes, position


# Furthest an intercept is drawn from where its leg starts, nm
INTERCEPT_MAX_NM = 60
# An intercept this little past the fix, nm, is at the fix: courses are coded
# too coarsely to tell
AT_FIX_NM = 0.5


def _intercept(start: LatLon, bearing: float, following: Leg | None, variation: float):
    """Where a leg flown from start on a true bearing meets the following CF
    leg's course into its fix, ahead of start and no later than the fix; None
    when it doesn't"""
    if (
        following is None
        or following.path != "CF"
        or following.course is None
        or following.lat is None
    ):
        return None
    # Flat earth, nm east and north of start
    k = math.cos(math.radians(start[0]))
    qx = (following.lon - start[1]) * k * 60
    qy = (following.lat - start[0]) * 60
    ux, uy = math.sin(math.radians(bearing)), math.cos(math.radians(bearing))
    inbound = math.radians(following.course + variation)
    vx, vy = math.sin(inbound), math.cos(inbound)
    det = vx * uy - ux * vy
    if abs(det) < 1e-6:
        return None
    # start + t * u = fix + s * v
    t = (vx * qy - vy * qx) / det
    s = (ux * qy - uy * qx) / det
    if not 0 < t <= INTERCEPT_MAX_NM or s >= AT_FIX_NM:
        return None
    if s >= 0:
        return following.lat, following.lon
    return point_at(start, bearing, t)


def _signed_turn(course: float, onto: float, direction: str) -> float:
    """Degrees turned from course to onto, right positive, the coded way (R
    or L), else the shorter"""
    right = (onto - course) % 360
    return (
        right
        if direction == "R" or (direction != "L" and right <= 180)
        else right - 360
    )


def _turn_degrees(legs: list[Leg]) -> float | None:
    """Degrees turned, right positive, from a climb to an altitude onto the
    intercept leg after it; None unless legs are those two and the CF whose
    course is intercepted"""
    if len(legs) < 3:
        return None
    climb, intercept, final = legs
    if (
        climb.path not in CLIMB_PATHS
        or climb.course is None
        or intercept.path not in ("CI", "VI")
        or intercept.course is None
        or final.path != "CF"
        or final.course is None
        or final.lat is None
    ):
        return None
    return _signed_turn(climb.course, intercept.course, intercept.turn)


def _climb_turn(start: LatLon | None, legs: list[Leg], variation: float):
    """Where a climb to an altitude from start turns onto the intercept leg
    after it, so that leg joins the following CF at its coded length from the
    fix. The altitude itself gives no position. None when the legs aren't
    such a sequence, turn too sharply or don't meet."""
    degrees = _turn_degrees(legs)
    if start is None or degrees is None or abs(degrees) > CLIMB_TURN_MAX:
        return None
    climb, intercept, final = legs
    if not final.distance or final.distance_is_time:
        return None
    join = point_at(
        (final.lat, final.lon), final.course + variation + 180, final.distance
    )
    onto = replace(intercept, path="CF", lat=join[0], lon=join[1])
    turn = _intercept(start, climb.course + variation, onto, variation)
    # The intercept leg must also reach the CF from there
    if (
        turn is None
        or _intercept(turn, intercept.course + variation, final, variation) is None
    ):
        return None
    return turn


def _turn_radius(legs: list[Leg]) -> float:
    """Radius of the turn from the first leg onto the second, nm, tighter
    under a speed limit coded on either"""
    limits = [leg.speed for leg in legs[:2] if leg.speed and leg.speed_kind != "+"]
    return TURN_RADIUS_NM * (min([TURN_SPEED_KT, *limits]) / TURN_SPEED_KT) ** 2


def _direct_degrees(start: LatLon, legs: list[Leg], variation: float) -> float | None:
    """Degrees turned, right positive, from a climb to an altitude at start
    until the fix of the DF after it is straight ahead, the shorter way when
    no direction is coded; None unless legs start with those two or when the
    fix is inside the turn"""
    if len(legs) < 2:
        return None
    climb, direct = legs[:2]
    if (
        climb.path not in CLIMB_PATHS
        or climb.course is None
        or direct.path != "DF"
        or direct.lat is None
    ):
        return None
    course = climb.course + variation
    radius = _turn_radius(legs)
    turns = []
    for side in {"R": (1,), "L": (-1,)}.get(direct.turn, (1, -1)):
        middle = point_at(start, course + 90 * side, radius)
        distance = flat_nm(middle, (direct.lat, direct.lon))
        if distance <= radius:
            continue
        # The fix is ahead where the turn's circle has a tangent through it
        tangent = math.degrees(math.acos(radius / distance))
        ahead = true_bearing(middle, (direct.lat, direct.lon)) + side * (90 - tangent)
        turns.append(side * ((side * (ahead - course)) % 360))
    return min(turns, key=abs, default=None)


def _onto_course(
    start: LatLon, legs: list[Leg], variation: float
) -> tuple[float, float] | None:
    """(degrees turned, right positive, radius) of the turn from a climb to an
    altitude at start that ends on the course of the CF after it, before its
    fix; None unless legs start with those two and the radius is one that can
    be flown"""
    if len(legs) < 2:
        return None
    climb, final = legs[:2]
    if (
        climb.path not in CLIMB_PATHS
        or climb.course is None
        or final.path != "CF"
        or final.course is None
        or final.lat is None
    ):
        return None
    degrees = _signed_turn(climb.course, final.course, final.turn)
    # How far start is off the course, on the side the turn comes from
    fix = (final.lat, final.lon)
    angle = math.radians(true_bearing(fix, start) - final.course - variation)
    distance = flat_nm(fix, start)
    side = 1 if degrees > 0 else -1
    off = side * distance * math.sin(angle)
    width = 1 - math.cos(math.radians(degrees))
    if width < 1e-6:
        return None
    radius = off / width
    low, high = (_turn_radius(legs) * k for k in FITTED_RADIUS)
    # The turn's end, along the course from the fix
    along = distance * math.cos(angle) + radius * math.sin(math.radians(abs(degrees)))
    if not low <= radius <= high or along >= 0:
        return None
    return degrees, radius


def _early_turn(
    start: LatLon | None, legs: list[Leg], variation: float
) -> list[LatLon]:
    """Points along the turn after a climb to an altitude, flown at start, the
    earliest it can be: direct to a fix, onto a CF's course, or sharply onto a
    leg intercepting the following CF. Empty when the legs are none of these
    or that leg doesn't reach the CF from it"""
    if start is None or not legs:
        return []
    radius = _turn_radius(legs)
    intercepts = False
    degrees = _direct_degrees(start, legs, variation)
    if degrees is None:
        onto = _onto_course(start, legs, variation)
        if onto:
            degrees, radius = onto
        else:
            degrees = _turn_degrees(legs)
            intercepts = True
    if degrees is None or (intercepts and abs(degrees) <= CLIMB_TURN_MAX):
        return []
    side = 90 if degrees > 0 else -90
    course = legs[0].course + variation
    middle = point_at(start, course + side, radius)
    steps = max(math.ceil(abs(degrees) / TURN_STEP_DEG), 1)
    points = [start] + [
        point_at(middle, course - side + degrees * n / steps, radius)
        for n in range(1, steps + 1)
    ]
    if (
        intercepts
        and _intercept(points[-1], legs[1].course + variation, legs[2], variation)
        is None
    ):
        return []
    return points


def _runway_start(chart: ProcedureChart, transition: str | None):
    """Where a SID's legs from a runway start: its departure end, the far end
    of the runway transition's runway, else the chart's runway's"""
    for name, (threshold, far_end) in chart.runways.items():
        if transition and (name == transition or name[:4] == transition[:4]):
            return far_end or threshold
    if chart.runway in chart.runways:
        threshold, far_end = chart.runways[chart.runway]
        return far_end or threshold
    return None


def procedure_routes(chart: ProcedureChart, stub_nm: float) -> list[ProcedureRoute]:
    """[(group, name, segments, fixes, highlighted)] for every runway
    transition, the common route and every en-route transition, each
    starting where the one before it ends"""
    variation = chart.variation
    highlighted_rw = chart.runway_transition(chart.runway)
    routes = []

    def add(group: str, name: str, legs: list[Leg], start: LatLon | None, lit: bool):
        segments, fixes, end = leg_segments(legs, start, variation, stub_nm)
        routes.append((group, name, segments, fixes, lit))
        return end

    if chart.kind == "SID":
        rw_end = None
        for name, legs in chart.runway_transitions.items():
            end = add(
                "runway", name, legs, _runway_start(chart, name), name == highlighted_rw
            )
            if name == highlighted_rw or rw_end is None:
                rw_end = end
        start = rw_end if chart.runway_transitions else _runway_start(chart, None)
        common_end = (
            add("common", "", chart.common, start, True) if chart.common else start
        )
        for name, legs in chart.enroute.items():
            add("enroute", name, legs, common_end, name == chart.transition)
    else:
        trans_end = None
        for name, legs in chart.enroute.items():
            end = add("enroute", name, legs, None, name == chart.transition)
            if name == chart.transition:
                trans_end = end
        common_end = (
            add("common", "", chart.common, trans_end, True)
            if chart.common
            else trans_end
        )
        for name, legs in chart.runway_transitions.items():
            add("runway", name, legs, common_end, name == highlighted_rw)
    return routes
