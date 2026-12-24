"""SVG SID and STAR chart: briefing strip, plan view of every transition
with each fix's constraints beside it, and the route in words with a table
of its constraints, black on white, drawn from the sim's navdata."""

from dataclasses import replace
from html import escape
import math

from ..checklist.checks import sid_initial_alt
from ..core.cifp import Leg
from .chart_view import (
    FOCUS_MIN_NM,
    FOCUS_TRANSITION_LEGS,
    FONT,
    INK,
    MARGIN,
    MUTED,
    OPEN_LEG_NM,
    PAPER,
    REFERENCED_NAVAID_NM,
    STRIP_ROW,
    WIDTH,
    _Projection,
    _altitude,
    _arrow,
    _bearing,
    _box,
    _clip_segment,
    _curve,
    _destination,
    _edge_point,
    _entry_label,
    _fix_label,
    _hold_corners,
    _holds,
    _inside,
    _leg_end,
    _level,
    _line,
    _navaid_fix,
    _navaid_lines,
    _nm,
    _north_and_scale,
    _overlaps,
    _relief,
    _symbol,
    _text,
    _transition,
)
from .procedure import (
    HOLD_PATHS,
    ProcedureChart,
    position_texts,
    route_texts,
    speed_words,
)

# Plan view
PLAN_TOP = 120
PLAN_BOTTOM = 640
# Stubs for legs with no end point, such as VA or CI, are drawn this long, px
STUB_PX = 90
# Legs flown on a heading or course with no fix to end at
STUB_PATHS = ("CA", "VA", "FA", "CI", "VI", "VM", "FM", "CR", "VR")
# A SID's plan view frames what lies within this of the airport, nm; routes
# going further leave the frame, labelled where they cross it. A STAR is
# framed whole.
FOCUS_RADIUS_NM = 25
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
# Text block under the plan view
ROUTE_LABEL_W = 86
LINE_H = 14
ROW_H = 18


def _segments(legs: list[Leg], start, variation, stub_nm):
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
            if leg.path in ("CI", "VI") and position is not None and leg.course is not None
            else None
        )
        if leg.path in DME_PATHS and leg.course is not None and leg.distance:
            base = here if leg.path == "FD" and here else position
            if base is None:
                position, after_stub = None, True
                continue
            if here:
                fixes.append((here, leg))
            end = _leg_end(base, leg, variation)
            segments.append((base, end, leg, "dme"))
            position, after_stub = end, False
        elif meet is not None:
            segments.append((position, meet, leg, "early" if early else "leg"))
            position, after_stub = meet, False
        elif leg.path in STUB_PATHS:
            base = here if leg.path in ("FA", "FM") and here else position
            if here and leg.path in ("FA", "FM"):
                # The altitude is where the climb ends, not at its fix
                at_fix = replace(leg, alt_kind="", alt1=None, alt2=None) if leg.path == "FA" else leg
                fixes.append((here, at_fix))
            turn = _climb_turn(base, legs[i : i + 3], variation)
            if turn is not None:
                segments.append((base, turn, leg, "climb"))
                position, after_stub = turn, False
                continue
            if base is not None and leg.course is not None:
                end = _destination(base, leg.course + variation, stub_nm)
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
                begin = _destination(here, leg.course + variation + 180, back)
                segments.append((begin, here, leg, "inbound"))
            fixes.append((here, leg))
            position, after_stub, early = here, False, False
        else:
            position, after_stub = None, True
    return segments, fixes, position


# Furthest an intercept is drawn from where its leg starts, nm
INTERCEPT_MAX_NM = 60


def _intercept(start, bearing, following: Leg | None, variation):
    """Where a leg flown from start on a true bearing meets the following CF
    leg's course into its fix, ahead of start and before the fix; None when
    it doesn't"""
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
    if not 0 < t <= INTERCEPT_MAX_NM or s >= 0:
        return None
    return _destination(start, bearing, t)


def _signed_turn(course, onto, direction) -> float:
    """Degrees turned from course to onto, right positive, the coded way (R
    or L), else the shorter"""
    right = (onto - course) % 360
    return right if direction == "R" or (direction != "L" and right <= 180) else right - 360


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


def _climb_turn(start, legs: list[Leg], variation):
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
    join = _destination((final.lat, final.lon), final.course + variation + 180, final.distance)
    onto = replace(intercept, path="CF", lat=join[0], lon=join[1])
    turn = _intercept(start, climb.course + variation, onto, variation)
    # The intercept leg must also reach the CF from there
    if turn is None or _intercept(turn, intercept.course + variation, final, variation) is None:
        return None
    return turn


def _turn_radius(legs: list[Leg]) -> float:
    """Radius of the turn from the first leg onto the second, nm, tighter
    under a speed limit coded on either"""
    limits = [leg.speed for leg in legs[:2] if leg.speed and leg.speed_kind != "+"]
    return TURN_RADIUS_NM * (min([TURN_SPEED_KT, *limits]) / TURN_SPEED_KT) ** 2


def _direct_degrees(start, legs: list[Leg], variation) -> float | None:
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
        middle = _destination(start, course + 90 * side, radius)
        distance = _nm(middle, (direct.lat, direct.lon))
        if distance <= radius:
            continue
        # The fix is ahead where the turn's circle has a tangent through it
        tangent = math.degrees(math.acos(radius / distance))
        ahead = _bearing(middle, (direct.lat, direct.lon)) + side * (90 - tangent)
        turns.append(side * ((side * (ahead - course)) % 360))
    return min(turns, key=abs, default=None)


def _onto_course(start, legs: list[Leg], variation) -> tuple[float, float] | None:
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
    angle = math.radians(_bearing(fix, start) - final.course - variation)
    distance = _nm(fix, start)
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


def _early_turn(start, legs: list[Leg], variation) -> list:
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
    middle = _destination(start, course + side, radius)
    steps = max(math.ceil(abs(degrees) / TURN_STEP_DEG), 1)
    points = [start] + [
        _destination(middle, course - side + degrees * n / steps, radius)
        for n in range(1, steps + 1)
    ]
    if intercepts and _intercept(points[-1], legs[1].course + variation, legs[2], variation) is None:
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


def _routes(chart: ProcedureChart, stub_nm: float):
    """[(group, name, segments, fixes, highlighted)] for every runway
    transition, the common route and every en-route transition, each
    starting where the one before it ends"""
    variation = chart.variation
    highlighted_rw = chart.runway_transition(chart.runway)
    routes = []

    def add(group, name, legs, start, lit):
        segments, fixes, end = _segments(legs, start, variation, stub_nm)
        routes.append((group, name, segments, fixes, lit))
        return end

    if chart.kind == "SID":
        rw_end = None
        for name, legs in chart.runway_transitions.items():
            end = add("runway", name, legs, _runway_start(chart, name), name == highlighted_rw)
            if name == highlighted_rw or rw_end is None:
                rw_end = end
        start = rw_end if chart.runway_transitions else _runway_start(chart, None)
        common_end = add("common", "", chart.common, start, True) if chart.common else start
        for name, legs in chart.enroute.items():
            add("enroute", name, legs, common_end, name == chart.transition)
    else:
        trans_end = None
        for name, legs in chart.enroute.items():
            end = add("enroute", name, legs, None, name == chart.transition)
            if name == chart.transition:
                trans_end = end
        common_end = add("common", "", chart.common, trans_end, True) if chart.common else trans_end
        for name, legs in chart.runway_transitions.items():
            add("runway", name, legs, common_end, name == highlighted_rw)
    return routes


def _fit_points(chart: ProcedureChart, routes) -> list:
    """Points the plan view frames: the runways and a readable area round
    them, the runway transitions and common route, the en-route transitions'
    legs nearest the airport, holds and nearby navaids; for a SID each
    within FOCUS_RADIUS_NM of the airport"""
    sid = chart.kind == "SID"
    every = []
    for threshold, far_end in chart.runways.values():
        every.append(threshold)
        if far_end:
            every.append(far_end)
    for bearing in (0, 90, 180, 270):
        every.append(_destination(chart.centre, bearing, FOCUS_MIN_NM / 2))
    for group, _, segments, fixes, _ in routes:
        points = [p for a, b, _, _ in segments for p in (a, b)] + [p for p, _ in fixes]
        if group == "enroute":
            fix_points = [p for p, _ in fixes]
            near = fix_points[:FOCUS_TRANSITION_LEGS] if chart.kind == "SID" else fix_points[-FOCUS_TRANSITION_LEGS:]
            points = near + [a for a, _, _, kind in segments if kind != "leg"]
        every += [p for p in points if not sid or _nm(chart.centre, p) <= FOCUS_RADIUS_NM]
    for hold in chart.holds.values():
        if hold is None or hold.course is None:
            continue
        if not sid or _nm(chart.centre, (hold.lat, hold.lon)) <= FOCUS_RADIUS_NM:
            every += _hold_corners(hold, chart.variation)
    for nav in chart.navaids.values():
        if nav.kind.startswith(("VOR", "NDB")) and _nm(chart.centre, (nav.lat, nav.lon)) <= REFERENCED_NAVAID_NM:
            every.append((nav.lat, nav.lon))
    return every


def _short_alt(leg: Leg, transition_alt: int | None = None) -> str:
    """e.g. "↑1840" at or above, "↓5000" at or below, "3000" at"""
    if leg.alt1 is None:
        return ""
    alt = _level(leg.alt1, transition_alt)
    if leg.alt_kind == "+":
        return f"↑{alt}"
    if leg.alt_kind == "-":
        return f"↓{alt}"
    if leg.alt_kind == "B" and leg.alt2 is not None:
        return f"{_level(leg.alt2, transition_alt)}-{alt}"
    return alt


def stub_label(leg: Leg, transition_alt: int | None = None) -> str:
    """e.g. "268° ↑1000", "HDG 133° intercept", "HDG 268° vectors" or
    "268° D3.0 GUR ↑1840" for a leg drawn without an end fix"""
    course = f"{leg.course:03.0f}°" if leg.course is not None else ""
    if leg.path.startswith("V"):
        course = f"HDG {course}"
    words = [course]
    if leg.path in DME_PATHS and leg.distance:
        words.append(f"D{leg.distance:.1f} {leg.navaid}".strip())
    if leg.path in ("CI", "VI", "CR", "VR"):
        words.append("intercept")
    elif leg.path in ("VM", "FM"):
        words.append("vectors")
    words.append(_short_alt(leg, transition_alt))
    return " ".join(w for w in words if w)


def _hold_text(hold: Leg) -> str:
    """e.g. "HOLD 088° L 1 MIN MAX 210" """
    parts = ["HOLD"]
    if hold.course is not None:
        parts.append(f"{hold.course:03.0f}°")
    parts.append("L" if hold.turn == "L" else "R")
    if hold.distance:
        parts.append(f"{hold.distance:g} MIN" if hold.distance_is_time else f"{hold.distance:g} NM")
    if hold.speed:
        parts.append(speed_words(hold).upper().replace(" KT", ""))
    return " ".join(parts)


def _label_along(a, b, label, colour, taken, size=9) -> str:
    """label along the segment a-b, at its middle or slid along it or to its
    other side clear of taken, which it's added to; "" when no place is
    clear"""
    (ax, ay), (bx, by) = a, b
    angle = math.degrees(math.atan2(by - ay, bx - ax))
    if angle > 90 or angle < -90:
        angle += 180
    rad = math.radians(angle)
    # Up the upright text, perpendicular to the line
    ux, uy = math.sin(rad), -math.cos(rad)
    w, h = len(label) * size * 0.58, size + 2
    half_w = (abs(w * math.cos(rad)) + abs(h * math.sin(rad))) / 2
    half_h = (abs(w * math.sin(rad)) + abs(h * math.cos(rad))) / 2
    for t in (0.5, 0.35, 0.65, 0.2, 0.8):
        mx, my = ax + (bx - ax) * t, ay + (by - ay) * t
        for dy, lift in ((-3, 7), (size + 1, -7)):
            cx, cy = mx + ux * lift, my + uy * lift
            area = (cx - half_w, cy - half_h, cx + half_w, cy + half_h)
            if not any(_overlaps(area, other) for other in taken):
                taken.append(area)
                return _text(mx, my + dy, label, size, "middle", fill=colour,
                             extra=f'transform="rotate({angle:.1f} {mx:.1f} {my:.1f})"')
    return ""


def _plan(chart: ProcedureChart, terrain: bool = False) -> str:
    left, right = MARGIN, WIDTH - MARGIN
    top, bottom = PLAN_TOP, PLAN_BOTTOM
    box = (left, top, right, bottom)
    variation = chart.variation
    ta = chart.transition_alt
    # Fitted first with stubs at their nm length, then redrawn with stubs a
    # fixed length on screen, as stubs have no end point to fit
    project = _Projection(_fit_points(chart, _routes(chart, OPEN_LEG_NM)), left, top, right, bottom)
    routes = _routes(chart, STUB_PX / project.px_per_nm)
    sid = chart.kind == "SID"
    parts = []
    if terrain:
        parts.append(_relief(project, left, top, right, bottom))
    parts.append(_box(left, top, right - left, bottom - top))
    parts.append(
        f'<clipPath id="procedure-plan"><rect x="{left}" y="{top}" width="{right - left}" '
        f'height="{bottom - top}"/></clipPath><g clip-path="url(#procedure-plan)">'
    )
    # The north arrow, scale bar and runways are kept clear of labels
    taken = [(right - 40, top, right, top + 64), (left, bottom - 44, left + 120, bottom)]
    drawn = set()
    for threshold, far_end in chart.runways.values():
        if far_end and frozenset((threshold, far_end)) not in drawn:
            drawn.add(frozenset((threshold, far_end)))
            (tx, ty), (fx, fy) = project(threshold), project(far_end)
            parts.append(_line(tx, ty, fx, fy, 5))
            taken.append((min(tx, fx) - 3, min(ty, fy) - 3, max(tx, fx) + 3, max(ty, fy) + 3))

    # Lines first, highlighted over the others; their labels are placed
    # once the fixes are, clear of them
    labels = []
    dme_ends = []
    climb_ends = []
    turns = []
    curves = []
    # Every line drawn, on screen, which fix labels keep off
    segments_drawn = []
    for group, name, segments, fixes, lit in sorted(routes, key=lambda r: r[4]):
        colour = INK if lit else MUTED
        width = 2.0 if lit else 1.0
        turn = [(project(a), project(b), leg) for a, b, leg, kind in segments if kind == "turn"]
        if turn:
            path = "".join(f"M {px:.1f} {py:.1f} L {x:.1f} {y:.1f} " if i == 0 else f"L {x:.1f} {y:.1f} "
                           for i, ((px, py), (x, y), _) in enumerate(turn))
            parts.append(
                f'<path d="{path.strip()}" fill="none" stroke="{colour}" '
                f'stroke-width="{width}" stroke-dasharray="5 3"/>'
            )
            _, middle, leg = turn[len(turn) // 2]
            # A single piece is close to straight ahead, no turn to label
            if len(turn) > 1 and leg.alt1 is not None and _inside(middle, box):
                turns.append((middle, leg, colour))
            curves += [(a, b) for a, b, _ in turn]
        for a, b, leg, kind in segments:
            (px, py), (x, y) = project(a), project(b)
            segments_drawn.append(((px, py), (x, y)))
            if kind == "turn":
                continue
            curve = _curve(px, py, x, y, leg, None, project, variation) if kind == "leg" else ""
            if curve:
                parts.append(
                    f'<path d="M {px:.1f} {py:.1f} {curve}" fill="none" stroke="{colour}" '
                    f'stroke-width="{width}"/>'
                )
                continue
            parts.append(_line(px, py, x, y, width, "5 3" if kind in ("stub", "climb", "early") else "", colour))
            if kind == "stub":
                parts.append(_arrow(px, py, x, y).replace(f'fill="{INK}"', f'fill="{colour}"'))
                labels.append(((px, py), (x, y), stub_label(leg, ta), colour))
                continue
            if kind == "climb":
                parts.append(f'<circle cx="{x:.1f}" cy="{y:.1f}" r="2" fill="{colour}"/>')
                labels.append(((px, py), (x, y), stub_label(replace(leg, alt1=None)), colour))
                if leg.alt1 is not None and _inside((x, y), box):
                    climb_ends.append(((x, y), leg))
                continue
            if kind == "dme":
                parts.append(f'<circle cx="{x:.1f}" cy="{y:.1f}" r="2" fill="{colour}"/>')
                if _inside((x, y), box):
                    dme_ends.append(((x, y), leg))
                continue
            visible = _clip_segment((px, py), (x, y), box, 30)
            if not visible or math.hypot(visible[1][0] - visible[0][0], visible[1][1] - visible[0][1]) < 50:
                continue
            # Lengths flown from the earliest turn vary with where it's made
            length = "" if kind in ("early", "joined") else f" {_nm(a, b):.1f}"
            if leg.path in ("CI", "VI") and leg.course is not None:
                prefix = "HDG " if leg.path == "VI" else ""
                labels.append((visible[0], visible[1], f"{prefix}{leg.course:03.0f}°{length}", colour))
                course = None
            elif leg.path == "CF" and leg.course is not None:
                course = leg.course
            elif leg.path == "TF":
                course = (_bearing(a, b) - variation) % 360
            else:
                course = None
            if course is not None and leg.fix_kind == "VOR":
                # Into a VOR, as the radial flown inbound and its track
                radial = (course + 180) % 360
                label = f"{leg.fix} R{round(radial) % 360:03d} ({course:03.0f}°){length}"
                labels.append((visible[0], visible[1], label, colour))
            elif course is not None:
                labels.append((visible[0], visible[1], f"{course:03.0f}°{length}", colour))
            # Direction of flight, three quarters along the visible part
            (ax, ay), (bx, by) = visible
            mx, my = ax + (bx - ax) * 0.75, ay + (by - ay) * 0.75
            parts.append(_arrow(ax, ay, mx, my, 5).replace(f'fill="{INK}"', f'fill="{colour}"'))
    parts += _holds([h for h in chart.holds.values() if h is not None], project, variation)
    for hold in chart.holds.values():
        if hold is not None and hold.lat is not None and hold.course is not None:
            fix, outbound_start, outbound_end, abeam = (
                project(p) for p in _hold_corners(hold, variation)
            )
            segments_drawn += [(outbound_start, fix), (abeam, outbound_end)]

    # Each fix labelled once, from the highlighted routes first and the leg
    # carrying the most constraints
    chosen: dict[str, tuple] = {}
    for group, name, segments, fixes, lit in sorted(routes, key=lambda r: not r[4]):
        for position, leg in fixes:
            if not leg.fix or leg.fix_kind == "RWY":
                continue
            score = (leg.alt1 is not None) + bool(leg.speed)
            if leg.fix not in chosen or score > chosen[leg.fix][2]:
                chosen[leg.fix] = (project(position), leg, score)
    fixes = [(xy, leg) for xy, leg, _ in chosen.values() if _inside(xy, box)]
    for nav in chart.navaids.values():
        xy = project((nav.lat, nav.lon))
        if nav.kind.startswith(("VOR", "NDB")) and nav.ident not in chosen and _inside(xy, box):
            fixes.append((xy, _navaid_fix(nav)))
    taken += [(x - 8, y - 8, x + 8, y + 8) for (x, y), _ in fixes]

    # A route leaving the frame is named where it crosses it, with the fix it
    # goes to (SID) or comes from (STAR); an en-route transition on the
    # chart is named at that fix
    names: dict[str, list[str]] = {}
    for group, name, segments, route_fixes, lit in routes:
        if not route_fixes:
            continue
        projected = [project(p) for p, _ in route_fixes]
        inside = [_inside(xy, box) for xy in projected]
        end_leg = route_fixes[-1][1] if sid else route_fixes[0][1]
        if inside[-1 if sid else 0]:
            if group == "enroute" and name != end_leg.fix:
                names.setdefault(end_leg.fix, []).append(name)
            continue
        if True not in inside:
            continue
        if sid:
            i = len(inside) - 1 - inside[::-1].index(True)
            ex, ey = _edge_point(projected[i + 1], projected[i], box)
        else:
            i = inside.index(True)
            ex, ey = _edge_point(projected[i - 1], projected[i], box)
        parts.append(
            _entry_label(ex, ey, name if group == "enroute" else end_leg.fix, end_leg, box, taken,
                         chart.navaids.get(end_leg.fix), "to" if sid else "from", ta)
        )

    for (x, y), leg in fixes:
        parts.append(_symbol(x, y, leg))
        nav = chart.navaids.get(leg.fix) if leg.fix_kind in ("VOR", "NDB") else None
        lines = _navaid_lines(nav) if nav else [(leg.fix, 10, "bold", INK)]
        role = " ".join(([f"({leg.role})"] if leg.role else []) + names.get(leg.fix, []))
        if role:
            lines.append((role, 8, "normal", MUTED))
        for text in position_texts(chart, leg):
            lines.append((text, 8, "normal", MUTED))
        if leg.alt1 is not None:
            lines.append((None, 9, "normal", INK))
        if leg.speed:
            lines.append((speed_words(leg).upper(), 8, "normal", INK))
        if leg.fix in chart.holds:
            hold = chart.holds[leg.fix]
            lines.append((_hold_text(hold) if hold else "HOLD", 8, "bold", INK))
            if leg.fix in chart.hold_sources:
                lines.append((f"as {chart.hold_sources[leg.fix]}", 8, "normal", MUTED))
        parts.append(_fix_label(x, y, leg, lines, taken, segments_drawn, box, ta))
    # Where a leg ends at a DME distance, labelled as a fix would be
    for (x, y), leg in dme_ends:
        lines = [(f"D{leg.distance:.1f} {leg.navaid}".strip(), 9, "bold", INK)]
        if leg.course is not None:
            lines.append((f"{leg.course:03.0f}°", 8, "normal", MUTED))
        if leg.alt1 is not None:
            lines.append((None, 9, "normal", INK))
        if leg.speed:
            lines.append((speed_words(leg).upper(), 8, "normal", INK))
        parts.append(_fix_label(x, y, leg, lines, taken, segments_drawn, box, ta))
    # Where a climb turns, labelled with the altitude that sets it
    for (x, y), leg in climb_ends:
        lines = [(f"at {_level(leg.alt1, ta)}", 9, "bold", INK)]
        parts.append(_fix_label(x, y, leg, lines, taken, segments_drawn, box, ta))
    for (x, y), leg, colour in turns:
        lines = [(f"at {_level(leg.alt1, ta)} or later", 9, "bold", colour)]
        parts.append(_fix_label(x, y, leg, lines, taken, segments_drawn, box, ta))
    # Labels along the lines keep off the turns
    taken += [(min(ax, bx), min(ay, by), max(ax, bx), max(ay, by)) for (ax, ay), (bx, by) in curves]
    for a, b, label, colour in labels:
        parts.append(_label_along(a, b, label, colour, taken))

    parts.append("</g>")
    parts.append(_north_and_scale(project, left, top, right, bottom, variation))
    return "".join(parts)


def _wrap(text: str, size: int, width: float) -> list[str]:
    """text broken into lines no wider than width at font size"""
    most = max(int(width / (size * 0.55)), 10)
    lines, line = [], ""
    for word in text.split():
        if line and len(line) + 1 + len(word) > most:
            lines.append(line)
            line = word
        else:
            line = f"{line} {word}" if line else word
    if line:
        lines.append(line)
    return lines


def title_for(chart: ProcedureChart) -> str:
    """e.g. "DIN2W SID RWY 27", "BEVA1G STAR" """
    runways = [name.removeprefix("RW") for name in chart.runway_transitions]
    return f"{chart.name} {chart.kind}" + (f" RWY {'/'.join(runways)}" if runways else "")


def briefing(chart: ProcedureChart) -> list[tuple[str, str]]:
    """The briefing strip's labelled cells: initial climb for a SID,
    transition altitude, airport elevation and the DEP and APP frequencies"""
    cells = []
    if chart.kind == "SID":
        legs = chart.flown() or chart.legs
        initial = sid_initial_alt(legs)
        if initial:
            kind, where, alt = initial
            # Named only when reached at a fix: a climb leg's own fix is where
            # it starts
            reached = {
                leg.fix for leg in legs if leg.alt1 == alt and leg.path not in CLIMB_PATHS
            }
            where = where if where in reached else ""
            value = f"{alt}{'+' if kind == '+' else ''} {where}".strip()
        else:
            value = "-"
        cells.append(("Initial climb", value))
    cells.append(("Trans alt", _transition(chart)))
    cells.append(("Apt elev", f"{chart.airport_elevation}" if chart.airport_elevation else "-"))
    services: dict[str, list[str]] = {}
    for service, mhz, _ in chart.frequencies:
        services.setdefault(service, []).append(f"{mhz:.3f}")
    for service in ("DEP", "APP") if chart.kind == "SID" else ("APP", "DEP"):
        found = services.get(service, [])
        value = found[0] + (f" +{len(found) - 1}" if len(found) > 1 else "") if found else "-"
        cells.append((service, value))
    return cells


def _strip(chart: ProcedureChart) -> str:
    left, right = MARGIN, WIDTH - MARGIN
    y = MARGIN
    lit = [
        f"RWY {chart.runway.removeprefix('RW')}" if chart.runway_transition(chart.runway) else "",
        f"{chart.transition} transition" if chart.transition else "",
    ]
    parts = [
        _text(left, y + 16, chart.icao, 16, weight="bold"),
        _text(right, y + 16, title_for(chart), 16, anchor="end", weight="bold"),
        _text(right, y + 30, " · ".join(w for w in lit if w), 10, anchor="end", fill=MUTED),
    ]
    y += 36
    cells = briefing(chart)
    width = (right - left) / len(cells)
    for i, (label, value) in enumerate(cells):
        x = left + i * width
        parts.append(_box(x, y, width, 34))
        parts.append(_text(x + 4, y + 11, label, 8, fill=MUTED))
        parts.append(_text(x + 4, y + 27, value, 12, weight="bold"))
    y += 34
    parts.append(_box(left, y, right - left, STRIP_ROW))
    parts.append(
        _text(left + 4, y + 15, "MSA, climb gradients and chart notes: not in navdata", 10, fill=MUTED)
    )
    return "".join(parts)


def constraint_rows(chart: ProcedureChart) -> list[tuple[str, str, Leg, str]]:
    """(fix, its radial and DME, the leg for its altitude, speed) for each
    fix or fixless leg with a constraint, the highlighted route first, each
    once; a climb from a fix is named e.g. "044° from D044J" """
    rows, seen = [], set()
    for leg in chart.flown() + chart.legs:
        if leg.alt1 is None and not leg.speed:
            continue
        climb = leg.path in CLIMB_PATHS
        name = leg.fix if leg.fix and not climb else stub_label(replace(leg, alt1=None))
        if climb and leg.fix:
            name = f"{name} from {leg.fix}"
        if name in seen:
            continue
        seen.add(name)
        position = "" if climb else ", ".join(position_texts(chart, leg))
        rows.append((name, position, leg, speed_words(leg)))
    return rows


def _text_block(chart: ProcedureChart, top: float) -> tuple[str, float]:
    """The route in words per runway and transition, then the constraints
    table; the SVG and the y it ends at"""
    left, right = MARGIN, WIDTH - MARGIN
    parts = []
    y = top
    parts.append(_text(left + 4, y + 12, "ROUTE", 9, weight="bold", fill=MUTED))
    y += 18
    route_top = y - 18
    for label, text in route_texts(chart):
        parts.append(_text(left + 4, y + 10, label, 10, weight="bold"))
        for line in _wrap(text, 10, right - left - ROUTE_LABEL_W - 8):
            parts.append(_text(left + ROUTE_LABEL_W, y + 10, line, 10))
            y += LINE_H
        y += 4
    parts.insert(0, _box(left, route_top, right - left, y - route_top + 2))
    y += 8

    rows = constraint_rows(chart)
    if not rows:
        return "".join(parts), y
    columns = (left + 4, left + 150, left + 330, left + 470)
    heads = ("FIX", "POSITION", "ALTITUDE", "SPEED")
    table_top = y
    for x, head in zip(columns, heads):
        parts.append(_text(x, y + 13, head, 9, weight="bold", fill=MUTED))
    y += ROW_H
    for name, position, leg, speed in rows:
        parts.append(_line(left, y, right, y, 0.5, colour=MUTED))
        parts.append(_text(columns[0], y + 13, name, 10, weight="bold"))
        parts.append(_text(columns[1], y + 13, position, 10))
        parts.append(_altitude(columns[2], y + 13, leg, 10, "start", chart.transition_alt))
        parts.append(_text(columns[3], y + 13, speed.upper(), 10))
        y += ROW_H + (12 if leg.alt_kind == "B" else 0)
    parts.append(_box(left, table_top, right - left, y - table_top))
    return "".join(parts), y


def procedure_svg(chart: ProcedureChart, terrain: bool = False) -> str:
    """The whole SID or STAR chart; terrain shades the plan view's relief"""
    block, end = _text_block(chart, PLAN_BOTTOM + 8)
    height = math.ceil(end + MARGIN)
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {WIDTH} {height}" '
        f'width="{WIDTH}" height="{height}" role="img">'
        f"<title>{escape(chart.icao + ' ' + title_for(chart))}</title>"
        f'<rect width="{WIDTH}" height="{height}" fill="{PAPER}"/>'
        f'<g font-family="{FONT}">{_strip(chart)}{_plan(chart, terrain)}{block}</g>'
        "</svg>"
    )
