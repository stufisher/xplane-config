"""SVG SID and STAR chart: briefing strip, plan view of every transition
with each fix's constraints beside it, the route in words with a table of
its constraints, and a key, black on white, drawn from the sim's navdata."""

import math
from dataclasses import replace
from html import escape
from typing import Sequence

from ..checklist.checks import sid_initial_alt
from ..core.cifp import Leg
from ..core.geo import flat_nm
from ..core.geo import point_at
from ..core.geo import true_bearing
from ..core.types import Box
from ..core.types import LatLon
from .chart_view import FOCUS_MIN_NM
from .chart_view import FOCUS_TRANSITION_LEGS
from .chart_view import FONT
from .chart_view import INK
from .chart_view import KEY_HEIGHT
from .chart_view import MARGIN
from .chart_view import MUTED
from .chart_view import PAPER
from .chart_view import REFERENCED_NAVAID_NM
from .chart_view import STRIP_ROW
from .chart_view import WIDTH
from .chart_view import Point
from .chart_view import _altitude
from .chart_view import _arrow
from .chart_view import _box
from .chart_view import _briefing_boxes
from .chart_view import _cell
from .chart_view import _clip_segment
from .chart_view import _curve
from .chart_view import _edge_point
from .chart_view import _entry_label
from .chart_view import _fix_label
from .chart_view import _fix_lines
from .chart_view import _hold_corners
from .chart_view import _holds
from .chart_view import _Html
from .chart_view import _inside
from .chart_view import _key
from .chart_view import _level
from .chart_view import _line
from .chart_view import _navaid_fix
from .chart_view import _north_and_scale
from .chart_view import _overlaps
from .chart_view import _Projection
from .chart_view import _relief
from .chart_view import _svg
from .chart_view import _symbol
from .chart_view import _table
from .chart_view import _text
from .chart_view import _transition
from .procedure import ProcedureChart
from .procedure import position_texts
from .procedure import route_texts
from .procedure import speed_words
from .procedure_path import CLIMB_PATHS
from .procedure_path import DME_PATHS
from .procedure_path import OPEN_LEG_NM
from .procedure_path import ProcedureRoute
from .procedure_path import procedure_routes

# Plan view
PLAN_TOP = 120
PLAN_BOTTOM = 640
# Stubs for legs with no end point, such as VA or CI, are drawn this long, px
STUB_PX = 90
# Text block under the plan view
ROUTE_LABEL_W = 86
LINE_H = 14
ROW_H = 18
NOT_IN_NAVDATA = "MSA, climb gradients and chart notes"


def _fit_points(
    chart: ProcedureChart, routes: Sequence[ProcedureRoute]
) -> list[LatLon]:
    """Points the plan view frames: the runways and a readable area round
    them, the runway transitions and common route, the en-route transitions'
    legs nearest the airport, holds and nearby navaids"""
    every = []
    for threshold, far_end in chart.runways.values():
        every.append(threshold)
        if far_end:
            every.append(far_end)
    for bearing in (0, 90, 180, 270):
        every.append(point_at(chart.centre, bearing, FOCUS_MIN_NM / 2))
    for group, _, segments, fixes, _ in routes:
        points = [p for a, b, _, _ in segments for p in (a, b)] + [p for p, _ in fixes]
        if group == "enroute":
            fix_points = [p for p, _ in fixes]
            near = (
                fix_points[:FOCUS_TRANSITION_LEGS]
                if chart.kind == "SID"
                else fix_points[-FOCUS_TRANSITION_LEGS:]
            )
            points = near + [a for a, _, _, kind in segments if kind != "leg"]
        every += points
    for hold in chart.holds.values():
        if hold is None or hold.course is None:
            continue
        every += _hold_corners(hold, chart.variation)
    for nav in chart.navaids.values():
        if (
            nav.kind.startswith(("VOR", "NDB"))
            and flat_nm(chart.centre, (nav.lat, nav.lon)) <= REFERENCED_NAVAID_NM
        ):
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
        parts.append(
            f"{hold.distance:g} MIN"
            if hold.distance_is_time
            else f"{hold.distance:g} NM"
        )
    if hold.speed:
        parts.append(speed_words(hold).upper().replace(" KT", ""))
    return " ".join(parts)


def _label_along(
    a: Point, b: Point, label: str, colour: str, taken: list[Box], size: float = 9
) -> str:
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
                return _text(
                    mx,
                    my + dy,
                    label,
                    size,
                    "middle",
                    fill=colour,
                    extra=f'transform="rotate({angle:.1f} {mx:.1f} {my:.1f})"',
                )
    return ""


def _plan(chart: ProcedureChart, terrain: bool = False, frame: bool = True) -> str:
    left, right = MARGIN, WIDTH - MARGIN
    top, bottom = PLAN_TOP, PLAN_BOTTOM
    box = (left, top, right, bottom)
    variation = chart.variation
    ta = chart.transition_alt
    # Fitted first with stubs at their nm length, then redrawn with stubs a
    # fixed length on screen, as stubs have no end point to fit
    project = _Projection(
        _fit_points(chart, procedure_routes(chart, OPEN_LEG_NM)),
        left,
        top,
        right,
        bottom,
    )
    routes = procedure_routes(chart, STUB_PX / project.px_per_nm)
    sid = chart.kind == "SID"
    parts = []
    if terrain:
        parts.append(_relief(project, left, top, right, bottom))
    if frame:
        parts.append(_box(left, top, right - left, bottom - top))
    parts.append(
        f'<clipPath id="procedure-plan"><rect x="{left}" y="{top}" width="{right - left}" '
        f'height="{bottom - top}"/></clipPath><g clip-path="url(#procedure-plan)">'
    )
    # The north arrow, scale bar and runways are kept clear of labels
    taken: list[Box] = [
        (right - 40, top, right, top + 64),
        (left, bottom - 44, left + 120, bottom),
    ]
    drawn = set()
    for threshold, far_end in chart.runways.values():
        if far_end and frozenset((threshold, far_end)) not in drawn:
            drawn.add(frozenset((threshold, far_end)))
            (tx, ty), (fx, fy) = project(threshold), project(far_end)
            parts.append(_line(tx, ty, fx, fy, 5))
            taken.append(
                (min(tx, fx) - 3, min(ty, fy) - 3, max(tx, fx) + 3, max(ty, fy) + 3)
            )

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
        turn = [
            (project(a), project(b), leg)
            for a, b, leg, kind in segments
            if kind == "turn"
        ]
        if turn:
            path = "".join(
                f"M {px:.1f} {py:.1f} L {x:.1f} {y:.1f} "
                if i == 0
                else f"L {x:.1f} {y:.1f} "
                for i, ((px, py), (x, y), _) in enumerate(turn)
            )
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
            curve = (
                _curve(px, py, x, y, leg, None, project, variation)
                if kind == "leg"
                else ""
            )
            if curve:
                parts.append(
                    f'<path d="M {px:.1f} {py:.1f} {curve}" fill="none" stroke="{colour}" '
                    f'stroke-width="{width}"/>'
                )
                continue
            parts.append(
                _line(
                    px,
                    py,
                    x,
                    y,
                    width,
                    "5 3" if kind in ("stub", "climb", "early") else "",
                    colour,
                )
            )
            if kind == "stub":
                parts.append(
                    _arrow(px, py, x, y).replace(f'fill="{INK}"', f'fill="{colour}"')
                )
                labels.append(((px, py), (x, y), stub_label(leg, ta), colour))
                continue
            if kind == "climb":
                parts.append(
                    f'<circle cx="{x:.1f}" cy="{y:.1f}" r="2" fill="{colour}"/>'
                )
                labels.append(
                    ((px, py), (x, y), stub_label(replace(leg, alt1=None)), colour)
                )
                if leg.alt1 is not None and _inside((x, y), box):
                    climb_ends.append(((x, y), leg))
                continue
            if kind == "dme":
                parts.append(
                    f'<circle cx="{x:.1f}" cy="{y:.1f}" r="2" fill="{colour}"/>'
                )
                if _inside((x, y), box):
                    dme_ends.append(((x, y), leg))
                continue
            visible = _clip_segment((px, py), (x, y), box, 30)
            if (
                not visible
                or math.hypot(
                    visible[1][0] - visible[0][0], visible[1][1] - visible[0][1]
                )
                < 50
            ):
                continue
            # Lengths flown from the earliest turn vary with where it's made
            length = "" if kind in ("early", "joined") else f" {flat_nm(a, b):.1f}"
            if leg.path in ("CI", "VI") and leg.course is not None:
                prefix = "HDG " if leg.path == "VI" else ""
                labels.append(
                    (
                        visible[0],
                        visible[1],
                        f"{prefix}{leg.course:03.0f}°{length}",
                        colour,
                    )
                )
                course = None
            elif leg.path == "CF" and leg.course is not None:
                course = leg.course
            elif leg.path == "TF":
                course = (true_bearing(a, b) - variation) % 360
            else:
                course = None
            if course is not None and leg.fix_kind == "VOR":
                # Into a VOR, as the radial flown inbound and its track
                radial = (course + 180) % 360
                label = (
                    f"{leg.fix} R{round(radial) % 360:03d} ({course:03.0f}°){length}"
                )
                labels.append((visible[0], visible[1], label, colour))
            elif course is not None:
                labels.append(
                    (visible[0], visible[1], f"{course:03.0f}°{length}", colour)
                )
            # Direction of flight, three quarters along the visible part
            (ax, ay), (bx, by) = visible
            mx, my = ax + (bx - ax) * 0.75, ay + (by - ay) * 0.75
            parts.append(
                _arrow(ax, ay, mx, my, 5).replace(f'fill="{INK}"', f'fill="{colour}"')
            )
    parts += _holds(
        [h for h in chart.holds.values() if h is not None], project, variation
    )
    for hold in chart.holds.values():
        if hold is not None and hold.lat is not None and hold.course is not None:
            fix, outbound_start, outbound_end, abeam = (
                project(p) for p in _hold_corners(hold, variation)
            )
            segments_drawn += [(outbound_start, fix), (abeam, outbound_end)]

    # Each fix labelled once, from the highlighted routes first and the leg
    # carrying the most constraints
    chosen: dict[str, tuple[Point, Leg, int]] = {}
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
        if (
            nav.kind.startswith(("VOR", "NDB"))
            and nav.ident not in chosen
            and _inside(xy, box)
        ):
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
            _entry_label(
                ex,
                ey,
                name if group == "enroute" else end_leg.fix,
                end_leg,
                box,
                taken,
                chart.navaids.get(end_leg.fix),
                "to" if sid else "from",
                ta,
            )
        )

    for (x, y), leg in fixes:
        parts.append(_symbol(x, y, leg))
        lines = _fix_lines(
            leg, chart.navaids, names.get(leg.fix, []), position_texts(chart, leg)
        )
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
    taken += [
        (min(ax, bx), min(ay, by), max(ax, bx), max(ay, by))
        for (ax, ay), (bx, by) in curves
    ]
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
    return f"{chart.name} {chart.kind}" + (
        f" RWY {'/'.join(runways)}" if runways else ""
    )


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
                leg.fix
                for leg in legs
                if leg.alt1 == alt and leg.path not in CLIMB_PATHS
            }
            where = where if where in reached else ""
            value = f"{alt}{'+' if kind == '+' else ''} {where}".strip()
        else:
            value = "-"
        cells.append(("Initial climb", value))
    cells.append(("Trans alt", _transition(chart)))
    cells.append(
        ("Apt elev", f"{chart.airport_elevation}" if chart.airport_elevation else "-")
    )
    services: dict[str, list[str]] = {}
    for service, mhz, _ in chart.frequencies:
        services.setdefault(service, []).append(f"{mhz:.3f}")
    for service in ("DEP", "APP") if chart.kind == "SID" else ("APP", "DEP"):
        found = services.get(service, [])
        value = (
            found[0] + (f" +{len(found) - 1}" if len(found) > 1 else "")
            if found
            else "-"
        )
        cells.append((service, value))
    return cells


def _selected(chart: ProcedureChart) -> str:
    """The highlighted runway and transition, e.g. "RWY 27 · DIN transition" """
    lit = [
        f"RWY {chart.runway.removeprefix('RW')}"
        if chart.runway_transition(chart.runway)
        else "",
        f"{chart.transition} transition" if chart.transition else "",
    ]
    return " · ".join(w for w in lit if w)


def _strip(chart: ProcedureChart) -> str:
    left, right = MARGIN, WIDTH - MARGIN
    y = MARGIN
    parts = [
        _text(left, y + 16, chart.icao, 16, weight="bold"),
        _text(right, y + 16, title_for(chart), 16, anchor="end", weight="bold"),
        _text(right, y + 30, _selected(chart), 10, anchor="end", fill=MUTED),
    ]
    y += 36
    parts.append(_briefing_boxes(briefing(chart), y))
    y += 34
    parts.append(_box(left, y, right - left, STRIP_ROW))
    parts.append(
        _text(left + 4, y + 15, f"{NOT_IN_NAVDATA}: not in navdata", 10, fill=MUTED)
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
        parts.append(
            _altitude(columns[2], y + 13, leg, 10, "start", chart.transition_alt)
        )
        parts.append(_text(columns[3], y + 13, speed.upper(), 10))
        y += ROW_H + (12 if leg.alt_kind == "B" else 0)
    parts.append(_box(left, table_top, right - left, y - table_top))
    return "".join(parts), y


def procedure_svg(chart: ProcedureChart, terrain: bool = False) -> str:
    """The whole SID or STAR chart; terrain shades the plan view's relief"""
    block, end = _text_block(chart, PLAN_BOTTOM + 8)
    key_top = end + 8
    height = math.ceil(key_top + KEY_HEIGHT + MARGIN)
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {WIDTH} {height}" '
        f'width="{WIDTH}" height="{height}" role="img">'
        f"<title>{escape(chart.icao + ' ' + title_for(chart))}</title>"
        f'<rect width="{WIDTH}" height="{height}" fill="{PAPER}"/>'
        f'<g font-family="{FONT}">{_strip(chart)}{_plan(chart, terrain)}{block}'
        f"{_key(key_top, procedure=True)}</g>"
        "</svg>"
    )


def procedure_plan_svg(chart: ProcedureChart, terrain: bool = False) -> str:
    """The plan view alone and unframed, for the split chart"""
    body = _plan(chart, terrain, frame=False)
    return _svg(
        f"{chart.icao} {title_for(chart)}", PLAN_TOP, PLAN_BOTTOM - PLAN_TOP, body
    )


def procedure_briefing_html(chart: ProcedureChart) -> str:
    """The briefing strip as HTML, its cells wrapping to the width they're
    given"""
    grid = "".join(_cell(label, value) for label, value in briefing(chart))
    selected = _selected(chart)
    if selected:
        grid += _cell("Selected route", selected, wide=True)
    grid += _cell(NOT_IN_NAVDATA, "not in navdata", wide=True)
    return f'<div class="cs-grid">{grid}</div>'


def _altitude_html(leg: Leg, transition_alt: int | None = None) -> _Html:
    """The altitude constraint with the chart marks, as _altitude draws"""
    if leg.alt1 is None:
        return _Html("")
    marks = {"+": "cs-above", "-": "cs-below", "@": "cs-above cs-below"}
    if leg.alt_kind == "B":
        values = [(leg.alt1, "cs-below"), (leg.alt2, "cs-above")]
    else:
        values = [(leg.alt1, marks.get(leg.alt_kind, ""))]
    return _Html(
        "<br>".join(
            f'<span class="cs-alt {mark}">{_level(alt, transition_alt)}</span>'
            for alt, mark in values
        )
    )


def procedure_text_html(chart: ProcedureChart) -> str:
    """The route in words per runway and transition and the constraints
    table as HTML"""
    route = "".join(_cell(label, text, wide=True) for label, text in route_texts(chart))
    out = [f'<div class="cs-grid">{route}</div>']
    rows = [
        (name, [position, _altitude_html(leg, chart.transition_alt), speed.upper()])
        for name, position, leg, speed in constraint_rows(chart)
    ]
    if rows:
        out.append(_table([("Fix", ["Position", "Altitude", "Speed"]), *rows], True))
    return "".join(out)
