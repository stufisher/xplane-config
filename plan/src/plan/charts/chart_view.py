"""SVG approach chart in the usual AIP layout: briefing strip, plan view and
profile, black on white, drawn from the sim's navdata."""

import math
from html import escape
from typing import TYPE_CHECKING
from typing import Any
from typing import Callable
from typing import Sequence

from ..core.cifp import Leg
from ..core.fms import Waypoint
from ..core.geo import flat_nm
from ..core.geo import point_at
from ..core.geo import true_bearing
from ..core.terrain import relief
from ..core.types import Box
from ..core.types import LatLon
from ..core.units import KT_TO_FPM
from ..core.units import NM_TO_FT
from ..core.units import NM_TO_M
from .chart import TCH_FT
from .chart import ApproachChart
from .chart import Navaid
from .chart import along_final
from .chart import dme_text
from .chart import missed_text
from .procedure import speed_words
from .procedure_path import OPEN_LEG_NM
from .procedure_path import leg_end

if TYPE_CHECKING:
    from .airport_diagram import AirportDiagram
    from .vfr_view import VfrChart

# (x, y) on the drawing, px
Point = tuple[float, float]
# (position, leg, whether it's the leg's own fix) of a point on a route
RoutePosition = tuple[LatLon, Leg, bool]
# (text, size, weight, colour) of a label's line; a None text is the fix's altitude
LabelLine = tuple[str | None, int, str, str]
# (box, dx, dy, anchor) of a place for a label beside its fix
LabelPlace = tuple[Box, float, float, str]
# (leg, distance from the threshold, nm)
FixDistance = tuple[Leg, float]

INK = "#000000"
PAPER = "#ffffff"
MUTED = "#555555"
FONT = "Arial, Helvetica, sans-serif"

WIDTH = 760
# Key strip at the chart's foot, two rows of symbols and their meaning
KEY_HEIGHT = 40
# Groundspeed table under the profile: descent rate and FAF to MAPt time
SPEED_HEIGHT = 48
SPEEDS_KT = (70, 90, 100, 120, 140, 160)
HEIGHT = 760 + SPEED_HEIGHT + 6 + KEY_HEIGHT + 6
MARGIN = 10
# Briefing strip
STRIP_TOP = MARGIN
STRIP_ROW = 22
# Plan view
PLAN_TOP = 150
PLAN_BOTTOM = 500
# Profile view
PROFILE_TOP = 510
PROFILE_BOTTOM = HEIGHT - MARGIN - KEY_HEIGHT - 6 - SPEED_HEIGHT - 6
# Distance / altitude table along the profile's foot
PROFILE_TABLE_HEIGHT = 36
# The plan view frames the final, missed approach and the last legs of each
# transition, at least this wide, nm; transitions from further out enter at
# its edge, labelled
FOCUS_MIN_NM = 6
FOCUS_TRANSITION_LEGS = 2


def _text(
    x: float,
    y: float,
    content: str | int,
    size: float = 11,
    anchor: str = "start",
    weight: str = "normal",
    fill: str = INK,
    extra: str = "",
):
    return (
        f'<text x="{x:.1f}" y="{y:.1f}" font-family="{FONT}" font-size="{size}" '
        f'fill="{fill}" text-anchor="{anchor}" font-weight="{weight}" {extra}>'
        f"{escape(str(content))}</text>"
    )


def _line(
    x1: float,
    y1: float,
    x2: float,
    y2: float,
    width: float = 1.0,
    dash: str = "",
    colour: str = INK,
):
    dash_attr = f' stroke-dasharray="{dash}"' if dash else ""
    return (
        f'<line x1="{x1:.1f}" y1="{y1:.1f}" x2="{x2:.1f}" y2="{y2:.1f}" '
        f'stroke="{colour}" stroke-width="{width}"{dash_attr}/>'
    )


def _box(x: float, y: float, w: float, h: float):
    return f'<rect x="{x:.1f}" y="{y:.1f}" width="{w:.1f}" height="{h:.1f}" fill="none" stroke="{INK}" stroke-width="1"/>'


def _level(alt: int, transition_alt: int | None = None) -> str:
    """e.g. "3000", or "FL200" above the transition altitude when given"""
    return (
        f"FL{alt // 100:03d}" if transition_alt and alt > transition_alt else str(alt)
    )


def _altitude(
    x: float,
    y: float,
    leg: Leg,
    size: float = 10,
    anchor: str = "middle",
    transition_alt: int | None = None,
) -> str:
    """Altitude constraint with the chart marks: a line under for at or
    above, over for at or below, both for at; between stacks the two. Flight
    levels above transition_alt when given."""
    if leg.alt1 is None:
        return ""
    upper = _level(leg.alt1, transition_alt)
    width = len(upper) * size * 0.58
    left = {"middle": x - width / 2, "start": x, "end": x - width}[anchor]
    parts = []
    if leg.alt_kind == "B":
        parts.append(_text(x, y, upper, size, anchor))
        parts.append(_line(left, y - size - 1, left + width, y - size - 1))
        parts.append(
            _text(x, y + size + 2, _level(leg.alt2, transition_alt), size, anchor)
        )
        parts.append(_line(left, y + size + 5, left + width, y + size + 5))
        return "".join(parts)
    parts.append(_text(x, y, upper, size, anchor))
    if leg.alt_kind in ("+", "@"):
        parts.append(_line(left, y + 3, left + width, y + 3))
    if leg.alt_kind in ("-", "@"):
        parts.append(_line(left, y - size - 1, left + width, y - size - 1))
    return "".join(parts)


def _maltese(x: float, y: float, size: float = 6) -> str:
    """Final approach fix cross"""
    s = size
    points = [
        (0, -s),
        (s * 0.35, -s * 0.35),
        (s, 0),
        (s * 0.35, s * 0.35),
        (0, s),
        (-s * 0.35, s * 0.35),
        (-s, 0),
        (-s * 0.35, -s * 0.35),
    ]
    path = " ".join(f"{x + px:.1f},{y + py:.1f}" for px, py in points)
    return f'<polygon points="{path}" fill="{INK}"/>'


def _symbol(x: float, y: float, leg: Leg) -> str:
    """Fix symbol: Maltese cross at the FAF, VOR hexagon in its DME box, NDB
    dotted circle, else a triangle"""
    if leg.role == "FAF":
        return _maltese(x, y)
    if leg.fix_kind == "VOR":
        hexagon = " ".join(
            f"{x + 6 * math.cos(math.radians(a)):.1f},{y + 6 * math.sin(math.radians(a)):.1f}"
            for a in range(0, 360, 60)
        )
        return (
            f'<rect x="{x - 8:.1f}" y="{y - 7:.1f}" width="16" height="14" fill="none" stroke="{INK}"/>'
            f'<polygon points="{hexagon}" fill="none" stroke="{INK}"/>'
            f'<circle cx="{x:.1f}" cy="{y:.1f}" r="1.2" fill="{INK}"/>'
        )
    if leg.fix_kind == "NDB":
        return (
            f'<circle cx="{x:.1f}" cy="{y:.1f}" r="7" fill="none" stroke="{INK}" stroke-dasharray="1 2"/>'
            f'<circle cx="{x:.1f}" cy="{y:.1f}" r="2" fill="{INK}"/>'
        )
    return (
        f'<polygon points="{x:.1f},{y - 6:.1f} {x + 5.5:.1f},{y + 4:.1f} {x - 5.5:.1f},{y + 4:.1f}" '
        f'fill="{PAPER}" stroke="{INK}" stroke-width="1.2"/>'
    )


def _arrow(x1: float, y1: float, x2: float, y2: float, size: float = 6) -> str:
    angle = math.atan2(y2 - y1, x2 - x1)
    left = (x2 - size * math.cos(angle - 0.4), y2 - size * math.sin(angle - 0.4))
    right = (x2 - size * math.cos(angle + 0.4), y2 - size * math.sin(angle + 0.4))
    return (
        f'<polygon points="{x2:.1f},{y2:.1f} {left[0]:.1f},{left[1]:.1f} '
        f'{right[0]:.1f},{right[1]:.1f}" fill="{INK}"/>'
    )


def _variation(chart: ApproachChart) -> float:
    """True minus magnetic, from the last final leg's course against the
    bearing it actually flies"""
    fixes = [leg for leg in chart.final if leg.lat is not None]
    for before, leg in zip(fixes, fixes[1:]):
        if leg.course is not None and leg.fix_kind == "RWY":
            true = true_bearing((before.lat, before.lon), chart.threshold)
            return (true - leg.course + 180) % 360 - 180
    return 0.0


def _route(
    legs: list[Leg], start: LatLon | None, variation: float
) -> list[RoutePosition]:
    """Points along legs from start, (lat, lon, leg), a leg without a fix of
    its own drawn OPEN_LEG_NM along its course"""
    points = []
    position = start
    for leg in legs:
        if (
            leg.path in ("FC", "FD", "CD")
            and leg.course is not None
            and (position or leg.lat is not None)
        ):
            base = (leg.lat, leg.lon) if leg.lat is not None else position
            # A transition starting with the leg out of its fix starts at the fix
            if position is None:
                points.append((base, leg, True))
            position = leg_end(base, leg, variation)
            points.append((position, leg, False))
        elif leg.lat is not None and leg.path not in (
            "FA",
            "CA",
            "VA",
            "VM",
            "VI",
            "CI",
            "CR",
        ):
            position = (leg.lat, leg.lon)
            points.append((position, leg, True))
        elif leg.course is not None and position:
            position = point_at(position, leg.course + variation, OPEN_LEG_NM)
            points.append((position, leg, False))
    return points


class _Projection:
    """North up, equal scale, fitted to a box"""

    def __init__(
        self,
        points: Sequence[LatLon],
        left: float,
        top: float,
        right: float,
        bottom: float,
    ):
        lats = [p[0] for p in points]
        lons = [p[1] for p in points]
        self.lat0 = (min(lats) + max(lats)) / 2
        self.lon0 = (min(lons) + max(lons)) / 2
        self.k = math.cos(math.radians(self.lat0))
        xs = [(lon - self.lon0) * self.k for lon in lons]
        ys = [lat - self.lat0 for lat in lats]
        pad = 50
        self.scale = min(
            (right - left - 2 * pad) / max(max(xs) - min(xs), 0.01),
            (bottom - top - 2 * pad) / max(max(ys) - min(ys), 0.01),
        )
        self.cx = (left + right) / 2 - (max(xs) + min(xs)) / 2 * self.scale
        self.cy = (top + bottom) / 2 + (max(ys) + min(ys)) / 2 * self.scale

    def __call__(self, p: LatLon) -> Point:
        return (
            self.cx + (p[1] - self.lon0) * self.k * self.scale,
            self.cy - (p[0] - self.lat0) * self.scale,
        )

    def position(self, x: float, y: float) -> LatLon:
        """(lat, lon) under a point of the view"""
        return (
            self.lat0 - (y - self.cy) / self.scale,
            self.lon0 + (x - self.cx) / (self.k * self.scale),
        )

    @property
    def px_per_nm(self):
        return self.scale / 60


def _transition(chart: ApproachChart) -> str:
    """e.g. "5000" or "5000 / FL70", "-" when apt.dat gives neither"""
    parts = []
    if chart.transition_alt:
        parts.append(str(chart.transition_alt))
    if chart.transition_level:
        level = chart.transition_level
        parts.append(f"FL{level // 100 if level >= 1000 else level}")
    return " / ".join(parts) or "-"


def briefing(
    chart: ApproachChart,
) -> tuple[list[tuple[str, str]], list[tuple[str, str, int]], str]:
    """The briefing strip's labelled cells, each service's first frequency
    and how many more it has, and the missed approach in words"""
    faf = next((leg for leg in chart.final if leg.role == "FAF"), None)
    gs_alt = next(
        (leg.glideslope_alt for leg in chart.final if leg.glideslope_alt),
        faf.alt1 if faf else None,
    )
    course = (
        chart.localizer.course_mag
        if chart.localizer
        else next((leg.course for leg in chart.final if leg.fix_kind == "RWY"), None)
    )
    cells = [
        (
            "LOC",
            f"{chart.localizer.ident} {chart.localizer.frequency:.2f}"
            if chart.localizer
            else "-",
        ),
        ("Final apch crs", f"{course:03.0f}°" if course is not None else "-"),
        ("GP", f"{chart.angle:.1f}°"),
        ("GS/FAF alt", f"{gs_alt}" if gs_alt else "-"),
        (
            "THR elev",
            f"{chart.threshold_elevation}" if chart.threshold_elevation else "-",
        ),
        ("Apt elev", f"{chart.airport_elevation}" if chart.airport_elevation else "-"),
        ("Trans alt", _transition(chart)),
    ]
    services = {}
    for service, mhz, name in chart.frequencies:
        services.setdefault(service, []).append(f"{mhz:.3f}")
    order = ["ATIS", "APP", "TWR", "GND", "DEL", "DEP", "UNICOM"]
    comms = [(s, services[s][0], len(services[s]) - 1) for s in order if s in services]
    return cells, comms, missed_text(chart)


def _briefing_boxes(cells: Sequence[tuple[str, str]], y: float) -> str:
    """A row of equal boxes across the chart, one per (label, value)"""
    width = (WIDTH - 2 * MARGIN) / len(cells)
    parts = []
    for i, (label, value) in enumerate(cells):
        x = MARGIN + i * width
        parts.append(_box(x, y, width, 34))
        parts.append(_text(x + 4, y + 11, label, 8, fill=MUTED))
        parts.append(_text(x + 4, y + 27, value, 12, weight="bold"))
    return "".join(parts)


def _airport_header(
    airport: "AirportDiagram | VfrChart",
    title: str,
    services: Sequence[str],
    extra: Sequence[str] = (),
) -> str:
    """The airport's ICAO and name with the chart's title, over a row with the
    first frequency of each of services, the elevation and the extra texts"""
    left, right = MARGIN, WIDTH - MARGIN
    parts = [
        _text(left, MARGIN + 16, airport.icao, 16, weight="bold"),
        _text(left + 60, MARGIN + 16, airport.name, 12),
        _text(right, MARGIN + 16, title, 16, "end", "bold"),
    ]
    first = {}
    for service, mhz, _ in airport.frequencies:
        first.setdefault(service, f"{mhz:.3f}")
    cells = [f"{s} {first[s]}" for s in services if s in first]
    cells.append(
        f"Elev {airport.elevation}" if airport.elevation is not None else "Elev -"
    )
    cells += extra
    y = MARGIN + 26
    parts.append(_box(left, y, right - left, 24))
    cell = (right - left) / len(cells)
    for i, text in enumerate(cells):
        if i:
            parts.append(_line(left + i * cell, y, left + i * cell, y + 24))
        parts.append(_text(left + i * cell + cell / 2, y + 16, text, 10, "middle"))
    return "".join(parts)


def _strip(chart: ApproachChart) -> str:
    """Title, navaid, course, glide path, elevations, frequencies, missed
    approach and minima"""
    left, right = MARGIN, WIDTH - MARGIN
    y = STRIP_TOP
    parts = [
        _text(left, y + 16, chart.icao, 16, weight="bold"),
        _text(right, y + 16, chart.title, 16, anchor="end", weight="bold"),
        _text(right, y + 30, chart.name, 10, anchor="end", fill=MUTED),
    ]
    y += 36
    cells, comms, missed = briefing(chart)
    parts.append(_briefing_boxes(cells, y))
    y += 34
    # One equal cell per service, ruled apart, "+2" counting its other
    # frequencies
    parts.append(_box(left, y, right - left, STRIP_ROW))
    if comms:
        cell = (right - left) / len(comms)
        for i, (service, mhz, more) in enumerate(comms):
            text = f"{service} {mhz}" + (f" +{more}" if more else "")
            if i:
                parts.append(_line(left + i * cell, y, left + i * cell, y + STRIP_ROW))
            parts.append(_text(left + i * cell + cell / 2, y + 15, text, 10, "middle"))
    else:
        parts.append(_text(left + 4, y + 15, "No frequencies in apt.dat", 10))
    y += STRIP_ROW
    parts.append(_box(left, y, right - left, STRIP_ROW))
    parts.append(_text(left + 4, y + 15, f"MISSED APCH: {missed}", 10))
    y += STRIP_ROW
    parts.append(_box(left, y, right - left, STRIP_ROW))
    parts.append(_text(left + 4, y + 15, "MINIMA: not in navdata", 10, fill=MUTED))
    return "".join(parts)


def _relief(
    project: _Projection, left: float, top: float, right: float, bottom: float
) -> str:
    """Shaded relief under the plan view and its spot elevations, the highest
    in bold; nothing when the elevation tiles can't be had"""
    width, height = int(right - left), int(bottom - top)
    found = relief(
        lambda x, y: project.position(left + x, top + y),
        width,
        height,
        NM_TO_M / project.px_per_nm,
    )
    if found is None:
        return ""
    png, spots = found
    parts = [
        f'<image href="data:image/png;base64,{png}" x="{left}" y="{top}" '
        f'width="{width}" height="{height}" preserveAspectRatio="none"/>'
    ]
    for i, (lat, lon, feet) in enumerate(spots):
        x, y = project((lat, lon))
        parts.append(f'<circle cx="{x:.1f}" cy="{y:.1f}" r="1.8" fill="{INK}"/>')
        weight = "bold" if i == 0 else "normal"
        parts.append(_text(x + 4, y - 3, f"{round(feet, -1):.0f}", 9, weight=weight))
    return "".join(parts)


def _plan(chart: ApproachChart, terrain: bool = False, frame: bool = True) -> str:
    left, right = MARGIN, WIDTH - MARGIN
    variation = _variation(chart)
    final_points = _route(chart.final, None, variation)
    transitions = {
        name: _route(legs, None, variation) for name, legs in chart.transitions.items()
    }
    missed_points = _route(chart.missed, chart.threshold, variation)
    every = [chart.threshold] + [p for p, _, _ in final_points + missed_points]
    every += [
        p
        for points in transitions.values()
        for p, _, _ in points[-FOCUS_TRANSITION_LEGS:]
    ]
    if chart.far_end:
        every.append(chart.far_end)
    # Navaids the approach refers to, near enough to be on the chart
    for nav in chart.navaids.values():
        if (
            nav.kind.startswith(("VOR", "NDB"))
            and flat_nm(chart.threshold, (nav.lat, nav.lon)) <= REFERENCED_NAVAID_NM
        ):
            every.append((nav.lat, nav.lon))
    # A small approach still gets a readable area round the runway
    for bearing in (0, 90, 180, 270):
        every.append(point_at(chart.threshold, bearing, FOCUS_MIN_NM / 2))
    # Holds reach out from their fix, so their far corners count too
    for leg in [
        leg for legs in chart.transitions.values() for leg in legs
    ] + chart.missed:
        if (
            leg.path in ("HF", "HM", "HA")
            and leg.lat is not None
            and leg.course is not None
        ):
            every += _hold_corners(leg, variation)
    project = _Projection(every, left, PLAN_TOP, right, PLAN_BOTTOM)
    box = (left, PLAN_TOP, right, PLAN_BOTTOM)
    parts = []
    if terrain:
        parts.append(_relief(project, left, PLAN_TOP, right, PLAN_BOTTOM))
    if frame:
        parts.append(_box(left, PLAN_TOP, right - left, PLAN_BOTTOM - PLAN_TOP))
    # Everything drawn on the plan view stays inside its frame
    parts.append(
        f'<clipPath id="plan"><rect x="{left}" y="{PLAN_TOP}" width="{right - left}" '
        f'height="{PLAN_BOTTOM - PLAN_TOP}"/></clipPath><g clip-path="url(#plan)">'
    )

    # Runway
    tx, ty = project(chart.threshold)
    if chart.far_end:
        fx, fy = project(chart.far_end)
        parts.append(_line(tx, ty, fx, fy, 5))
    # Localizer feather: an arrow-shaped course outline, half filled
    if chart.localizer and final_points:
        far = final_points[0][0]
        fx, fy = project(far)
        angle = math.atan2(fy - ty, fx - tx)
        half = 7
        nx, ny = -math.sin(angle) * half, math.cos(angle) * half
        parts.append(
            f'<polygon points="{tx:.1f},{ty:.1f} {fx + nx:.1f},{fy + ny:.1f} {fx:.1f},{fy:.1f}" '
            f'fill="{INK}" fill-opacity="0.25" stroke="{INK}" stroke-width="0.8"/>'
            f'<polygon points="{tx:.1f},{ty:.1f} {fx - nx:.1f},{fy - ny:.1f} {fx:.1f},{fy:.1f}" '
            f'fill="none" stroke="{INK}" stroke-width="0.8"/>'
        )

    def draw(
        points: Sequence[RoutePosition],
        start: Point | None,
        width: float,
        dash: str = "",
    ):
        out = []
        previous = start
        last_leg = None
        for position, leg, _ in points:
            x, y = project(position)
            if previous:
                px, py = previous
                curve = _curve(px, py, x, y, leg, last_leg, project, variation)
                if curve:
                    dash_attr = f' stroke-dasharray="{dash}"' if dash else ""
                    out.append(
                        f'<path d="M {px:.1f} {py:.1f} {curve}" fill="none" stroke="{INK}" '
                        f'stroke-width="{width}"{dash_attr}/>'
                    )
                    previous, last_leg = (x, y), leg
                    continue
                out.append(_line(px, py, x, y, width, dash))
                # Course and length mid leg, along it, where the drawn segment
                # follows the course; intercepts drawn straight are left bare
                drawn = math.degrees(math.atan2(x - px, py - y)) % 360
                follows = (
                    leg.course is not None
                    and abs((drawn - leg.course - variation + 180) % 360 - 180) < 12
                )
                # Placed on the part of the leg inside the frame, when enough
                # of it is to hold the label
                visible = _clip_segment((px, py), (x, y), box, 30)
                if (
                    follows
                    and visible
                    and math.hypot(
                        visible[1][0] - visible[0][0], visible[1][1] - visible[0][1]
                    )
                    > 60
                ):
                    label = f"{leg.course:03.0f}°"
                    if (
                        leg.distance
                        and not leg.distance_is_time
                        and leg.path not in ("HF", "HM", "HA")
                    ):
                        label += f" {leg.distance:.1f}"
                    angle = math.degrees(math.atan2(y - py, x - px))
                    if angle > 90 or angle < -90:
                        angle += 180
                    mx = (visible[0][0] + visible[1][0]) / 2
                    my = (visible[0][1] + visible[1][1]) / 2
                    out.append(
                        _text(
                            mx,
                            my - 3,
                            label,
                            9,
                            "middle",
                            extra=f'transform="rotate({angle:.1f} {mx:.1f} {my:.1f})"',
                        )
                    )
            previous, last_leg = (x, y), leg
        return out

    # Approach transitions thin, final heavy, missed dashed
    for name, points in transitions.items():
        parts += draw(points, None, 1.2)
        parts += _holds(chart.transitions[name], project, variation)
    parts += draw(final_points + [(chart.threshold, chart.final[-1], True)], None, 2.5)
    parts += draw(missed_points, (tx, ty), 1.2, "6 4")
    parts += _holds(chart.missed, project, variation)
    if missed_points:
        (ax, ay), (bx, by) = (
            project(missed_points[-2][0]) if len(missed_points) > 1 else (tx, ty),
            project(missed_points[-1][0]),
        )
        parts.append(_arrow(ax, ay, bx, by))

    # Fixes on the chart, each labelled once with its role, altitude and
    # speed, beside the symbol where it overlaps nothing already drawn
    fixes = []
    for points in list(transitions.values()) + [final_points, missed_points]:
        for position, leg, has_fix in points:
            xy = project(position)
            if (
                has_fix
                and leg.fix
                and leg.fix_kind != "RWY"
                and _inside(xy, box)
                and leg.fix not in {f.fix for _, f in fixes}
            ):
                fixes.append((xy, leg))
    # Navaids the approach only refers to, such as the DME its legs are
    # measured from, drawn as if fixes
    for nav in chart.navaids.values():
        xy = project((nav.lat, nav.lon))
        if (
            nav.kind.startswith(("VOR", "NDB"))
            and nav.ident not in {f.fix for _, f in fixes}
            and _inside(xy, box)
        ):
            fixes.append((xy, _navaid_fix(nav)))
    # The north arrow's corner and every fix symbol are kept clear
    taken: list[Box] = [(right - 40, PLAN_TOP, right, PLAN_TOP + 64)]
    taken += [(x - 8, y - 8, x + 8, y + 8) for (x, y), _ in fixes]
    # Transitions from off the chart are named where they enter it, with
    # their first fix and its altitude; those starting on it name their IAF
    iaf_names: dict[str, list[str]] = {}
    for name, points in transitions.items():
        projected = [project(p) for p, _, _ in points]
        inside = [_inside(xy, box) for xy in projected]
        if not projected:
            continue
        if inside[0]:
            # A transition named after its IAF is already named by the fix
            if name != points[0][1].fix:
                iaf_names.setdefault(points[0][1].fix, []).append(name)
            continue
        if True not in inside:
            continue
        i = inside.index(True)
        ex, ey = _edge_point(projected[i - 1], projected[i], box)
        first = points[0][1]
        parts.append(
            _entry_label(ex, ey, name, first, box, taken, chart.navaids.get(first.fix))
        )

    for (x, y), leg in fixes:
        parts.append(_symbol(x, y, leg))
        positions = [dme_text(leg)] if dme_text(leg) else []
        lines = _fix_lines(leg, chart.navaids, iaf_names.get(leg.fix, []), positions)
        parts.append(_fix_label(x, y, leg, lines, taken))

    # The localizer's box beside the outer end of its feather
    loc = chart.navaids.get(chart.localizer.ident) if chart.localizer else None
    if loc and final_points:
        fx, fy = project(final_points[0][0])
        lines = [(loc.kind, 8, "normal", MUTED)] + _navaid_lines(loc)[1:]
        width = max(
            len(t.removeprefix(BOXED)) * size * 0.62 + 6 for t, size, _, _ in lines
        )
        height = sum(size + 3 for _, size, _, _ in lines)
        for dx, dy in (
            (14, 10),
            (-14 - width, 10),
            (14, -height - 10),
            (-14 - width, -height - 10),
        ):
            box = (fx + dx, fy + dy, fx + dx + width, fy + dy + height)
            if not any(_overlaps(box, other) for other in taken):
                break
        taken.append(box)
        line_y = box[1] + 10
        for text, size, weight, colour in lines:
            parts.append(
                _line_text(box[0] + 3, line_y, text, size, "start", weight, colour)
            )
            line_y += size + 3

    parts.append("</g>")
    parts.append(
        _north_and_scale(project, left, PLAN_TOP, right, PLAN_BOTTOM, variation)
    )
    return "".join(parts)


def _north_and_scale(
    project: _Projection,
    left: float,
    top: float,
    right: float,
    bottom: float,
    variation: float,
) -> str:
    """North arrow in the top right corner, scale bar and variation bottom left"""
    parts = []
    nx, ny = right - 24, top + 34
    parts.append(_line(nx, ny + 14, nx, ny - 14, 1.2))
    parts.append(_arrow(nx, ny + 14, nx, ny - 14))
    parts.append(_text(nx, ny + 26, "N", 10, "middle", "bold"))
    nm = next((n for n in (1, 2, 5, 10, 20, 50) if n * project.px_per_nm >= 40), 100)
    bar = nm * project.px_per_nm
    sx, sy = left + 12, bottom - 14
    parts.append(_line(sx, sy, sx + bar, sy, 2))
    parts.append(_line(sx, sy - 4, sx, sy + 4))
    parts.append(_line(sx + bar, sy - 4, sx + bar, sy + 4))
    parts.append(_text(sx + bar / 2, sy - 6, f"{nm} NM", 9, "middle"))
    parts.append(
        _text(
            left + 12,
            bottom - 30,
            f"VAR {abs(variation):.0f}°{'E' if variation >= 0 else 'W'}",
            8,
            fill=MUTED,
        )
    )
    return "".join(parts)


# A label further than this from its fix has a leader back to it, px
LEADER_GAP = 20
# How far out a label is tried when nowhere beside its fix is clear, px
FURTHER_OUT = (10, 25, 40, 60, 80)


def _further_places(
    x: float, y: float, width: float, height: float
) -> list[LabelPlace]:
    """Places for a label of width by height all round x, y, nearest first,
    each (box, dx, dy, anchor) as _fix_label's own"""
    places = []
    for d in FURTHER_OUT:
        for dx, dy, anchor in (
            (d, -height / 2, "start"),
            (-d, -height / 2, "end"),
            (d, d, "start"),
            (-d, d, "end"),
            (d, -d - height, "start"),
            (-d, -d - height, "end"),
            (-width / 2, d, "start"),
            (-width / 2, -d - height, "start"),
        ):
            x0 = x + dx if anchor == "start" else x + dx - width
            places.append(((x0, y + dy, x0 + width, y + dy + height), dx, dy, anchor))
    return places


def _fix_label(
    x: float,
    y: float,
    leg: Leg,
    lines: Sequence[LabelLine],
    taken: list[Box],
    segments: Sequence[tuple[Point, Point]] = (),
    frame: Box | None = None,
    transition_alt: int | None = None,
) -> str:
    """Label lines beside the fix at x, y, in the first place round it inside
    frame (left, top, right, bottom) and clear of taken, which it's added
    to, and of the drawn segments ((x1, y1), (x2, y2)). With a frame, a label
    clear nowhere there goes further out, with a leader back to the fix.
    Failing that clear of taken alone, then just inside frame. A None line is
    the leg's
    altitude."""
    width = max(len(t or str(leg.alt1)) * size * 0.62 for t, size, _, _ in lines)
    height = sum(size + 3 for _, size, _, _ in lines) + (leg.alt_kind == "B") * 12
    places = []
    for dx, dy, anchor in (
        (10, -16, "start"),
        (-10, -16, "end"),
        (10, 8, "start"),
        (-10, 8, "end"),
        (10, -height - 8, "start"),
        (-10, -height - 8, "end"),
    ):
        x0 = x + dx if anchor == "start" else x + dx - width
        places.append(((x0, y + dy, x0 + width, y + dy + height), dx, dy, anchor))

    def inside(box: Box):
        return frame is None or (
            box[0] >= frame[0]
            and box[1] >= frame[1]
            and box[2] <= frame[2]
            and box[3] <= frame[3]
        )

    def clear(box: Box):
        return not any(_overlaps(box, other) for other in taken)

    def off_lines(box: Box):
        return not any(_clip_segment(a, b, box) for a, b in segments)

    further = [] if frame is None else _further_places(x, y, width, height)
    box, dx, dy, anchor = next(
        (
            p
            for p in places + further
            if inside(p[0]) and clear(p[0]) and off_lines(p[0])
        ),
        next(
            (p for p in places if inside(p[0]) and clear(p[0])),
            next((p for p in places if inside(p[0])), places[-1]),
        ),
    )
    taken.append(box)
    parts = []
    # The nearest point of the label to the fix, and how far off it is
    near_x, near_y = min(max(x, box[0]), box[2]), min(max(y, box[1]), box[3])
    gap = math.hypot(near_x - x, near_y - y)
    if gap > LEADER_GAP:
        start = 8 / gap
        parts.append(
            _line(
                x + (near_x - x) * start,
                y + (near_y - y) * start,
                near_x,
                near_y,
                0.6,
                "2 2",
                MUTED,
            )
        )
    line_y = y + dy + 10
    for text, size, weight, colour in lines:
        if text is None:
            parts.append(_altitude(x + dx, line_y, leg, size, anchor, transition_alt))
            line_y += 13 + (leg.alt_kind == "B") * 12
        else:
            parts.append(_line_text(x + dx, line_y, text, size, anchor, weight, colour))
            line_y += size + 3
    return "".join(parts)


def _curve(
    px: float,
    py: float,
    x: float,
    y: float,
    leg: Leg,
    last_leg: Leg | None,
    project: _Projection,
    variation: float,
) -> str:
    """SVG path continuation for a leg flown as a curve: a DME arc round its
    navaid, or the turn back inbound after an outbound leg, as in a teardrop
    entry; "" for a straight leg"""
    if leg.path == "AF" and leg.navaid_lat is not None:
        cx, cy = project((leg.navaid_lat, leg.navaid_lon))
        r = math.hypot(x - cx, y - cy)
        start = math.atan2(py - cy, px - cx)
        end = math.atan2(y - cy, x - cx)
        # Screen angles grow clockwise, as y points down
        swept = (end - start) % (2 * math.pi)
        clockwise = leg.turn != "L"
        if not clockwise:
            swept = 2 * math.pi - swept
        large = 1 if swept > math.pi else 0
        return f"A {r:.1f} {r:.1f} 0 {large} {1 if clockwise else 0} {x:.1f} {y:.1f}"
    # Out on one course and back on the reverse, as a teardrop or base turn
    if (
        last_leg is not None
        and last_leg.path in ("FC", "FD", "CD", "CF", "TF")
        and leg.path in ("CF", "TF")
        and leg.course is not None
        and last_leg.course is not None
        and abs((leg.course - last_leg.course + 180) % 360 - 180) > 90
    ):
        out_true = math.radians(last_leg.course + variation)
        in_true = math.radians(leg.course + variation)
        reach = max(math.hypot(x - px, y - py) * 0.6, 20)
        c1 = (px + math.sin(out_true) * reach, py - math.cos(out_true) * reach)
        c2 = (x - math.sin(in_true) * reach, y + math.cos(in_true) * reach)
        return f"C {c1[0]:.1f} {c1[1]:.1f} {c2[0]:.1f} {c2[1]:.1f} {x:.1f} {y:.1f}"
    return ""


def _hold_corners(leg: Leg, variation: float):
    """Fix, start and end of the outbound leg, and the point abeam the fix,
    for a hold inbound on the leg's course, turning its way; 4nm legs when
    the leg is given as a time"""
    length_nm = leg.distance if leg.distance and not leg.distance_is_time else 4.0
    inbound = leg.course + variation
    fix = (leg.lat, leg.lon)
    outbound_start = point_at(fix, inbound + 180, length_nm)
    side = -90 if leg.turn == "L" else 90
    width_nm = length_nm / 3
    return (
        fix,
        outbound_start,
        point_at(outbound_start, inbound + side, width_nm),
        point_at(fix, inbound + side, width_nm),
    )


# Referenced navaids further than this from the threshold are left off, nm
REFERENCED_NAVAID_NM = 15


def _navaid_fix(nav: Navaid) -> Leg:
    """A navaid the approach only refers to, as a fix to draw and label"""
    leg = Leg.__new__(Leg)
    leg.fix, leg.fix_kind = nav.ident, "NDB" if nav.kind.startswith("NDB") else "VOR"
    leg.role, leg.alt1, leg.alt2, leg.alt_kind = "", None, None, ""
    leg.speed, leg.dme, leg.navaid = None, None, ""
    return leg


# Marks a label line drawn in a box, as a navaid's ident and frequency are
BOXED = "\x00"


def _navaid_lines(nav: Navaid) -> list[tuple[str, int, str, str]]:
    """Label lines for a navaid: its name, boxed ident and frequency, and the
    ident in Morse"""
    return [
        (nav.name, 8, "normal", MUTED),
        (f"{BOXED}{nav.ident} {nav.frequency_text}", 10, "bold", INK),
        (nav.morse, 8, "bold", INK),
    ]


def _fix_lines(
    leg: Leg, navaids: dict[str, Navaid], transitions: list[str], positions: list[str]
) -> list[LabelLine]:
    """A fix's label lines for _fix_label: its name, or a navaid's name, boxed
    ident and frequency, and Morse code; its role and the transitions named
    at it; positions; its altitude, as a None text; and speed limit"""
    nav = navaids.get(leg.fix) if leg.fix_kind in ("VOR", "NDB") else None
    lines = _navaid_lines(nav) if nav else [(leg.fix, 10, "bold", INK)]
    role = " ".join(([f"({leg.role})"] if leg.role else []) + transitions)
    if role:
        lines.append((role, 8, "normal", MUTED))
    lines += [(text, 8, "normal", MUTED) for text in positions]
    if leg.alt1 is not None:
        lines.append((None, 9, "normal", INK))
    if leg.speed:
        lines.append((speed_words(leg).upper(), 8, "normal", INK))
    return lines


def _line_text(
    x: float, y: float, text: str, size: float, anchor: str, weight: str, colour: str
) -> str:
    """A label line, boxed when it starts with BOXED"""
    if not text.startswith(BOXED):
        return _text(x, y, text, size, anchor, weight, colour)
    text = text[len(BOXED) :]
    width = len(text) * size * 0.62 + 6
    left = {"start": x - 3, "end": x - width + 3, "middle": x - width / 2}[anchor]
    return (
        f'<rect x="{left:.1f}" y="{y - size - 1:.1f}" width="{width:.1f}" height="{size + 5}" '
        f'fill="{PAPER}" stroke="{INK}" stroke-width="0.8"/>'
        + _text(x, y, text, size, anchor, weight, colour)
    )


def _profile_entries(
    chart: ApproachChart, fixes: Sequence[FixDistance], furthest: float
):
    """[(IAF leg, distance from threshold along the final, outbound courses)]
    for transitions that start at an IAF on the extended final, descend, and
    end at the final's first fix, as a base turn or teardrop does; one flown
    level would only lie over the final's own line"""
    first = fixes[0][0]
    if first.lat is None:
        return []
    k = math.cos(math.radians(chart.threshold[0]))
    ux = (first.lon - chart.threshold[1]) * k
    uy = first.lat - chart.threshold[0]
    length = math.hypot(ux, uy) or 1
    ux, uy = ux / length, uy / length
    found: dict[tuple[str, float], list[Any]] = {}
    for legs in chart.transitions.values():
        if not legs or legs[-1].fix != first.fix or legs[0].lat is None:
            continue
        iaf = legs[0]
        if iaf.alt1 is None or first.alt1 is None or iaf.alt1 <= first.alt1:
            continue
        px = (iaf.lon - chart.threshold[1]) * k
        py = iaf.lat - chart.threshold[0]
        along = (px * ux + py * uy) * 60
        across = abs(px * uy - py * ux) * 60
        # Off to the side of the final, it's not on the profile's line
        if across > 2 or not -0.5 <= along <= furthest * 1.05:
            continue
        courses = [
            leg.course
            for leg in legs[1:-1]
            if leg.course is not None and leg.path != "IF"
        ]
        entry = found.setdefault((iaf.fix, round(along, 1)), [iaf, max(along, 0.0), []])
        entry[2] += [c for c in courses if c not in entry[2]]
    return [tuple(v) for v in found.values() if v[2]]


def speed_rows(chart: ApproachChart) -> list[tuple[str, list[str]]]:
    """Groundspeed, descent rate on the glide path and FAF to MAPt time
    rows, each a label and one value per speed in SPEEDS_KT"""
    angle = chart.angle
    fixes = along_final(chart)
    faf = next((d for leg, d in fixes if leg.role == "FAF"), None)
    mapt = next((d for leg, d in fixes if leg.role == "MAPt"), 0.0)
    distance = faf - mapt if faf is not None else None
    return [
        ("Gnd speed kt", [str(kt) for kt in SPEEDS_KT]),
        (
            f"GP {angle:.1f}° fpm",
            [
                f"{round(kt * KT_TO_FPM * math.tan(math.radians(angle)), -1):.0f}"
                for kt in SPEEDS_KT
            ],
        ),
        (
            f"FAF-MAPt {distance:.1f} NM" if distance else "FAF-MAPt",
            [
                f"{int(distance / kt * 60)}:{round(distance / kt * 3600) % 60:02d}"
                if distance
                else "-"
                for kt in SPEEDS_KT
            ],
        ),
    ]


def _speed_table(chart: ApproachChart) -> str:
    """Groundspeed table under the profile: the descent rate on the glide
    path and the time from the FAF to the MAPt at each speed"""
    left, right = MARGIN, WIDTH - MARGIN
    top = PROFILE_BOTTOM + 6
    rows = 3
    row = SPEED_HEIGHT / rows
    label_w = 150
    cell = (right - left - label_w) / len(SPEEDS_KT)
    lines = speed_rows(chart)
    out = [_box(left, top, right - left, SPEED_HEIGHT)]
    for i in range(1, rows):
        out.append(_line(left, top + i * row, right, top + i * row, 0.5, colour=MUTED))
    for i in range(len(SPEEDS_KT) + 1):
        x = left + label_w + i * cell
        out.append(_line(x, top, x, top + SPEED_HEIGHT, 0.5, colour=MUTED))
    for r, (label, values) in enumerate(lines):
        y = top + r * row + row / 2 + 4
        out.append(_text(left + 6, y, label, 9, weight="bold"))
        for i, value in enumerate(values):
            out.append(
                _text(left + label_w + i * cell + cell / 2, y, value, 9, "middle")
            )
    return "".join(out)


def _key_entries(
    procedure: bool = False,
) -> list[tuple[Callable[[float, float], str], str]]:
    """The key's symbols, each drawn by a function of its centre, and their
    meanings, for an approach chart or, with procedure, a SID or STAR"""

    def kind(fix_kind: str, role: str = ""):
        leg = Leg.__new__(Leg)
        leg.role, leg.fix_kind = role, fix_kind
        return lambda x, y: _symbol(x, y, leg)

    def stroke(width: float, dash: str = "", colour: str = INK):
        return lambda x, y: _line(x - 11, y, x + 11, y, width, dash, colour)

    def altitude(kind_: str):
        leg = Leg.__new__(Leg)
        leg.alt1, leg.alt2, leg.alt_kind = 3000, 2000, kind_
        return lambda x, y: _altitude(x, y + 4, leg, 8)

    if procedure:
        lines = [
            (stroke(2.0), "Selected route"),
            (stroke(1.0, colour=MUTED), "Other route"),
            (stroke(2.0, "5 3"), "No fixed track"),
        ]
    else:
        lines = [
            (kind("FIX", "FAF"), "FAF"),
            (stroke(2.5), "Final approach"),
            (stroke(1.2), "Transition"),
            (stroke(1.2, "6 4"), "Missed approach"),
        ]
    entries = [
        (kind("FIX"), "Fix"),
        (kind("VOR"), "VOR/DME"),
        (kind("NDB"), "NDB"),
        *lines,
        (altitude("+"), "At or above"),
        (altitude("-"), "At or below"),
        (altitude("@"), "At"),
        (lambda x, y: _text(x, y + 3, "D6.4", 8, "middle", fill=MUTED), "DME reading"),
        (lambda x, y: _text(x, y + 3, "263°", 8, "middle"), "Course, NM"),
        (
            lambda x, y: (
                f'<circle cx="{x - 10:.1f}" cy="{y:.1f}" r="1.8" fill="{INK}"/>'
                + _text(x - 6, y + 3, "1430", 7, weight="bold")
            ),
            "Terrain high, ft",
        ),
    ]
    if not procedure:
        entries.append(
            (
                lambda x, y: (
                    f'<polygon points="{x - 11:.1f},{y:.1f} {x + 11:.1f},{y - 4:.1f} '
                    f'{x + 11:.1f},{y + 4:.1f}" fill="{INK}" fill-opacity="0.25" stroke="{INK}" '
                    f'stroke-width="0.6"/>'
                ),
                "Localizer",
            )
        )
    return entries


def _key(top: float, procedure: bool = False) -> str:
    """The key, a strip from top down: two rows of symbol and meaning, for an
    approach chart or, with procedure, a SID or STAR"""
    left, right = MARGIN, WIDTH - MARGIN
    columns, row = 7, KEY_HEIGHT / 2
    col = (right - left) / columns
    out = [_box(left, top, right - left, KEY_HEIGHT)]
    for i, (symbol, meaning) in enumerate(_key_entries(procedure)):
        sx = left + (i % columns) * col + 4
        sy = top + (i // columns) * row + row / 2
        out.append(symbol(sx + 12, sy))
        out.append(_text(sx + 28, sy + 3, meaning, 8))
    return "".join(out)


def _clip_segment(a: Point, b: Point, box: Box, margin: float = 0):
    """The part of segment a-b inside box shrunk by margin, as two points;
    None when none of it is"""
    x0, y0, x1, y1 = box[0] + margin, box[1] + margin, box[2] - margin, box[3] - margin
    (ax, ay), (bx, by) = a, b
    dx, dy = bx - ax, by - ay
    t0, t1 = 0.0, 1.0
    for p, q in ((-dx, ax - x0), (dx, x1 - ax), (-dy, ay - y0), (dy, y1 - ay)):
        if p == 0:
            if q < 0:
                return None
            continue
        t = q / p
        if p < 0:
            t0 = max(t0, t)
        else:
            t1 = min(t1, t)
        if t0 > t1:
            return None
    return (ax + dx * t0, ay + dy * t0), (ax + dx * t1, ay + dy * t1)


def _inside(xy: Point, box: Box, margin: float = 4) -> bool:
    x, y = xy
    return (
        box[0] + margin <= x <= box[2] - margin
        and box[1] + margin <= y <= box[3] - margin
    )


def _edge_point(outside: Point, inside: Point, box: Box):
    """Where the segment from outside to inside crosses the frame"""
    (x0, y0), (x1, y1) = outside, inside
    t = 0.0
    for edge, a, b in ((box[0], x0, x1), (box[2], x0, x1)):
        if (a - edge) * (b - edge) < 0:
            t = max(t, (edge - a) / (b - a))
    for edge, a, b in ((box[1], y0, y1), (box[3], y0, y1)):
        if (a - edge) * (b - edge) < 0:
            t = max(t, (edge - a) / (b - a))
    return x0 + (x1 - x0) * t, y0 + (y1 - y0) * t


def _entry_label(
    x: float,
    y: float,
    name: str,
    first: Leg,
    box: Box,
    taken: list[Box],
    nav: Navaid | None = None,
    word: str = "from",
    transition_alt: int | None = None,
) -> str:
    """Transition name, its first fix and altitude in a box just inside the
    frame where the transition enters, slid along the edge clear of other
    labels and fixes, with a leader back to the entry when moved; a navaid
    first fix gets its type and frequency. word "to" names the fix a
    transition leaving the frame goes to."""
    role = f" ({first.role})" if first.role else ""
    if nav and first.fix_kind in ("VOR", "NDB"):
        role = f" {nav.kind} {nav.frequency_text}{role}"
    # A transition named after its first fix needs the fix only once
    if name == first.fix:
        lines = [name] + ([role.strip()] if role else [])
    else:
        lines = [name, f"{word} {first.fix}{role}"]
    width = max(len(t) for t in lines) * 6 + 8
    height = 18 + 12 * (len(lines) - 1) + (14 if first.alt1 is not None else 0)
    on_side = min(x - box[0], box[2] - x) < min(y - box[1], box[3] - y)

    def place(shift: float):
        if on_side:
            bx = box[0] + 4 if x - box[0] < box[2] - x else box[2] - width - 4
            by = min(max(y - height / 2 + shift, box[1] + 4), box[3] - height - 4)
        else:
            bx = min(max(x - width / 2 + shift, box[0] + 4), box[2] - width - 4)
            by = box[1] + 4 if y - box[1] < box[3] - y else box[3] - height - 4
        return bx, by

    step = (height if on_side else width) + 6
    for shift in (0, step, -step, 2 * step, -2 * step, 3 * step, -3 * step):
        bx, by = place(shift)
        if not any(
            _overlaps((bx, by, bx + width, by + height), other) for other in taken
        ):
            break
    else:
        bx, by = place(0)
    taken.append((bx, by, bx + width, by + height))
    out = []
    # Leader from the box's nearest edge back to where the transition enters
    lx = min(max(x, bx), bx + width)
    ly = min(max(y, by), by + height)
    if math.hypot(lx - x, ly - y) > 4:
        out.append(_line(x, y, lx, ly, 0.6, "2 2"))
    out += [
        f'<rect x="{bx:.1f}" y="{by:.1f}" width="{width:.1f}" height="{height:.1f}" '
        f'fill="{PAPER}" fill-opacity="0.85" stroke="{INK}" stroke-width="0.8"/>',
        _text(bx + 4, by + 12, lines[0], 10, weight="bold"),
    ]
    if len(lines) > 1:
        out.append(_text(bx + 4, by + 24, lines[1], 8, fill=MUTED))
    if first.alt1 is not None:
        out.append(
            _altitude(
                bx + 4, by + 14 + 12 * len(lines), first, 9, "start", transition_alt
            )
        )
    return "".join(out)


def _overlaps(a: Box, b: Box) -> bool:
    return a[0] < b[2] and b[0] < a[2] and a[1] < b[3] and b[1] < a[3]


def _holds(legs: list[Leg], project: _Projection, variation: float) -> list[str]:
    """Racetrack at each holding fix, inbound on its course"""
    out = []
    for leg in legs:
        if leg.path not in ("HF", "HM", "HA") or leg.lat is None or leg.course is None:
            continue
        fix, outbound_start, outbound_end, abeam = _hold_corners(leg, variation)
        x1, y1 = project(fix)
        x2, y2 = project(outbound_start)
        x3, y3 = project(outbound_end)
        x4, y4 = project(abeam)
        r = math.hypot(x4 - x1, y4 - y1) / 2
        sweep = 1 if leg.turn != "L" else 0
        out.append(
            f'<path d="M {x2:.1f} {y2:.1f} L {x1:.1f} {y1:.1f} A {r:.1f} {r:.1f} 0 0 {sweep} {x4:.1f} {y4:.1f} '
            f'L {x3:.1f} {y3:.1f} A {r:.1f} {r:.1f} 0 0 {sweep} {x2:.1f} {y2:.1f}" fill="none" '
            f'stroke="{INK}" stroke-width="1.2"/>'
        )
        out.append(_arrow(x2, y2, x1, y1))
    return out


def _glide_path(chart: ApproachChart, fixes: Sequence[FixDistance]):
    """The glide path's altitude at a distance in nm, the level altitude
    flown to meet it and the distance where they meet"""
    elevation = chart.threshold_elevation or 0
    furthest = max(d for _, d in fixes) or 1
    slope = math.tan(math.radians(chart.angle)) * NM_TO_FT

    def glide(d: float):
        return elevation + TCH_FT + d * slope

    faf = next((pair for pair in fixes if pair[0].role == "FAF"), None)
    intercept = next(
        (leg.glideslope_alt for leg, _ in fixes if leg.glideslope_alt), None
    )
    if intercept is None and faf:
        intercept = faf[0].alt1
    level_alt = intercept or glide(furthest)
    level_from = (level_alt - elevation - TCH_FT) / slope
    return glide, level_alt, level_from


def glide_table(chart: ApproachChart) -> list[tuple[int, str]]:
    """Altitude on the glide path at each whole nm out to where it's met,
    furthest first"""
    fixes = along_final(chart)
    if not fixes:
        return []
    glide, _, level_from = _glide_path(chart, fixes)
    furthest = max(d for _, d in fixes) or 1
    nms = range(1, int(min(level_from, furthest)) + 1)
    return [(n, f"{round(glide(n), -1):.0f}") for n in reversed(nms)]


def _profile(chart: ApproachChart, split: bool = False) -> str:
    """Final approach against distance to the threshold, with the glide path
    and fix altitudes; split leaves off the frame and the distance/altitude
    table, which the split chart gives as HTML"""
    left, right = MARGIN, WIDTH - MARGIN
    parts = (
        []
        if split
        else [_box(left, PROFILE_TOP, right - left, PROFILE_BOTTOM - PROFILE_TOP)]
    )
    fixes = along_final(chart)
    if not fixes:
        return "".join(parts)
    elevation = chart.threshold_elevation or 0
    furthest = max(d for _, d in fixes) or 1
    entries = _profile_entries(chart, fixes, furthest)
    top_alt = max(
        [leg.alt1 or 0 for leg, _ in fixes]
        + [iaf.alt1 or 0 for iaf, _, _ in entries]
        + [elevation + 1000]
    )
    table_h = 0 if split else PROFILE_TABLE_HEIGHT
    gx0, gx1 = left + 30, right - 70
    gy0, gy1 = PROFILE_TOP + 30, PROFILE_BOTTOM - table_h - 22

    def x_at(d: float):
        return gx1 - (d / (furthest * 1.05)) * (gx1 - gx0)

    def y_at(alt: float):
        return gy1 - (alt - elevation) / max(top_alt * 1.15 - elevation, 1) * (
            gy1 - gy0
        )

    # Ground and runway
    parts.append(_line(gx0, gy1, right - 8, gy1, 1))
    parts.append(_line(x_at(0), gy1, right - 20, gy1, 5))
    angle = chart.angle
    glide, level_alt, level_from = _glide_path(chart, fixes)
    # Level segment to the glide path, then down it to the threshold
    if level_from < furthest:
        parts.append(
            _line(
                x_at(furthest), y_at(level_alt), x_at(level_from), y_at(level_alt), 2.5
            )
        )
    parts.append(
        _line(
            x_at(min(level_from, furthest)),
            y_at(glide(min(level_from, furthest))),
            x_at(0),
            y_at(elevation + TCH_FT),
            2.5,
        )
    )
    parts.append(
        _text(x_at(0) - 4, y_at(elevation + TCH_FT) - 8, f"TCH {TCH_FT}", 8, "end")
    )
    mid = min(level_from, furthest) / 2
    # Below the path, as each segment's course sits above it
    parts.append(
        _text(x_at(mid), y_at(glide(mid)) + 16, f"GP {angle:.1f}°", 9, "middle", "bold")
    )

    def path_y(d: float):
        return y_at(level_alt if d > level_from else glide(d))

    # Each segment's course and length written along it, as the leg ending
    # there flies
    for (_, d_from), (leg, d_to) in zip(fixes, fixes[1:]):
        if leg.course is None:
            continue
        d_mid = (d_from + d_to) / 2
        ax, ay = x_at(d_mid + 0.2), path_y(d_mid + 0.2)
        bx, by = x_at(d_mid - 0.2), path_y(d_mid - 0.2)
        slope_angle = math.degrees(math.atan2(by - ay, bx - ax))
        mx, my = x_at(d_mid), path_y(d_mid)
        parts.append(
            _text(
                mx,
                my - 6,
                f"{leg.course:03.0f}° {d_from - d_to:.1f} NM",
                9,
                "middle",
                "bold",
                extra=f'transform="rotate({slope_angle:.1f} {mx:.1f} {my:.1f})"',
            )
        )

    for leg, d in fixes:
        x = x_at(d)
        if leg.fix_kind == "RWY":
            parts.append(_text(x, PROFILE_TOP + 14, f"{leg.fix}", 9, "middle", "bold"))
            mapt = " · ".join(filter(None, ["MAPt", dme_text(leg)]))
            parts.append(_text(x, PROFILE_TOP + 24, mapt, 8, "middle", fill=MUTED))
            continue
        parts.append(_line(x, PROFILE_TOP + 28, x, gy1, 0.6, "2 3", MUTED))
        parts.append(_text(x, PROFILE_TOP + 14, leg.fix, 9, "middle", "bold"))
        under = " · ".join(filter(None, [leg.role, dme_text(leg)]))
        if under:
            parts.append(_text(x, PROFILE_TOP + 24, under, 8, "middle", fill=MUTED))
        alt = leg.alt1 or level_alt
        if leg.role == "FAF":
            parts.append(_maltese(x, y_at(min(alt, level_alt)), 7))
        parts.append(_altitude(x, y_at(min(alt, level_alt)) - 10, leg, 10))
        parts.append(_text(x, gy1 + 13, f"{d:.1f}", 9, "middle"))

    # Transitions flown out from an IAF on the extended final and back to the
    # IF, as a base turn: a line from the IAF's altitude down to the IF's,
    # named by its outbound courses and arrowed the way it's flown
    first, first_d = fixes[0]
    first_alt = first.alt1 or level_alt
    for iaf, d, courses in entries:
        ix, iy = x_at(d), y_at(iaf.alt1 or first_alt)
        fx, fy = x_at(first_d), y_at(first_alt)
        parts.append(_line(ix, iy, fx, fy, 1.6))
        mx, my = (ix + fx) / 2, (iy + fy) / 2
        parts.append(_arrow(ix + (fx - ix) * 0.4, iy + (fy - iy) * 0.4, mx, my, 7))
        angle = math.degrees(math.atan2(fy - iy, fx - ix))
        if angle > 90 or angle < -90:
            angle += 180
        label = " / ".join(f"{c:03.0f}°" for c in courses)
        parts.append(
            _text(
                mx,
                my - 6,
                label,
                9,
                "middle",
                "bold",
                extra=f'transform="rotate({angle:.1f} {mx:.1f} {my:.1f})"',
            )
        )
        if d > 0.3:
            parts.append(_line(ix, PROFILE_TOP + 28, ix, gy1, 0.6, "2 3", MUTED))
        parts.append(_text(ix, PROFILE_TOP + 14, iaf.fix, 9, "middle", "bold"))
        parts.append(_text(ix, PROFILE_TOP + 24, "IAF", 8, "middle", fill=MUTED))
        if iaf.alt1 is not None:
            parts.append(_altitude(ix, iy - 10, iaf, 10))

    # Missed approach climb arrow from the threshold
    mx, my = x_at(0), y_at(elevation + TCH_FT)
    parts.append(_line(mx, my, mx + 40, my - 40, 1.2, "5 3"))
    parts.append(_arrow(mx, my, mx + 40, my - 40))
    parts.append(_text(mx + 44, my - 40, "MA", 9))

    # Distance / altitude table for each whole nm on the glide path
    rows = [] if split else glide_table(chart)
    ty = PROFILE_BOTTOM - table_h
    if rows:
        cell = min(70, (right - left - 60) / len(rows))
        parts.append(_box(left + 4, ty, 52 + cell * len(rows), table_h - 4))
        parts.append(_text(left + 8, ty + 13, "NM", 9, weight="bold"))
        parts.append(_text(left + 8, ty + 27, "ALT", 9, weight="bold"))
        for i, (n, alt) in enumerate(rows):
            cx = left + 56 + cell * i + cell / 2
            parts.append(_text(cx, ty + 13, n, 9, "middle"))
            parts.append(_text(cx, ty + 27, alt, 9, "middle"))
    return "".join(parts)


# Height of the ICAO and title line at the top of the strip
HEADER_HEIGHT = 36


def chart_svg(chart: ApproachChart, header: bool = True, terrain: bool = False) -> str:
    """The whole chart; without header the ICAO and title line is left off,
    for when the page shows its own; terrain shades the plan view's relief
    and marks its highest point"""
    top = 0 if header else HEADER_HEIGHT
    height = HEIGHT - top
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 {top} {WIDTH} {height}" '
        f'width="{WIDTH}" height="{height}" role="img">'
        f"<title>{escape(chart.icao + ' ' + chart.title)}</title>"
        f'<rect y="{top}" width="{WIDTH}" height="{height}" fill="{PAPER}"/>'
        f"{_strip(chart)}{_plan(chart, terrain)}{_profile(chart)}{_speed_table(chart)}"
        f"{_key(HEIGHT - MARGIN - KEY_HEIGHT)}"
        "</svg>"
    )


def _svg(title: str, top: float, height: float, body: str) -> str:
    """body in an SVG cropped to the box from top to top + height, with no
    paper margin round it"""
    width = WIDTH - 2 * MARGIN
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="{MARGIN} {top} {width} {height}" '
        f'width="{width}" height="{height}" role="img">'
        f"<title>{escape(title)}</title>"
        f'<rect x="{MARGIN}" y="{top}" width="{width}" height="{height}" fill="{PAPER}"/>'
        f"{body}</svg>"
    )


def plan_svg(chart: ApproachChart, terrain: bool = False) -> str:
    """The plan view alone and unframed, for the split chart"""
    body = _plan(chart, terrain, frame=False)
    return _svg(f"{chart.icao} {chart.title}", PLAN_TOP, PLAN_BOTTOM - PLAN_TOP, body)


def profile_svg(chart: ApproachChart) -> str:
    """The profile alone and unframed, for the split chart"""
    body = _profile(chart, split=True)
    return _svg(
        f"{chart.icao} {chart.title}", PROFILE_TOP, PROFILE_BOTTOM - PROFILE_TOP, body
    )


class _Html(str):
    """A table value that is already HTML, so isn't escaped"""


def _table(rows: Sequence[tuple[str, Sequence[str | int]]], head: bool = False) -> str:
    """A full-width table with a label leading each row; with head the first
    row is its heading"""

    def content(value: str | int):
        return value if isinstance(value, _Html) else escape(str(value))

    def row(label: str, values: Sequence[str | int], cell: str):
        return (
            f'<tr><th scope="row">{escape(str(label))}</th>'
            + "".join(f"<{cell}>{content(v)}</{cell}>" for v in values)
            + "</tr>"
        )

    heading = f"<thead>{row(*rows[0], 'th')}</thead>" if head else ""
    body = "".join(
        row(label, values, "td") for label, values in rows[1 if head else 0 :]
    )
    return f'<div class="cs-scroll"><table>{heading}<tbody>{body}</tbody></table></div>'


def _cell(label: str, value: str, extra: str = "", wide: bool = False) -> str:
    """A boxed cell, its label small over its value"""
    more = f" <small>{escape(extra)}</small>" if extra else ""
    return (
        f'<div class="cs-cell{" cs-wide" if wide else ""}"><span>{escape(label)}</span>'
        f"<b>{escape(value)}{more}</b></div>"
    )


def briefing_html(chart: ApproachChart, header: bool = True) -> str:
    """The briefing strip as HTML, its cells wrapping to the width they're
    given; without header the ICAO and title line is left off"""
    cells, comms, missed = briefing(chart)
    out = []
    if header:
        out.append(
            f'<div class="cs-title"><b>{escape(chart.icao)} {escape(chart.title)}</b>'
            f"<span>{escape(chart.name)}</span></div>"
        )
    grid = "".join(_cell(label, value) for label, value in cells)
    grid += "".join(
        _cell(service, mhz, f"+{more}" if more else "") for service, mhz, more in comms
    )
    if not comms:
        grid += _cell("Frequencies", "none in apt.dat", wide=True)
    grid += _cell("Missed approach", missed, wide=True)
    grid += _cell("Minima", "not in navdata", wide=True)
    out.append(f'<div class="cs-grid">{grid}</div>')
    return "".join(out)


def profile_tables_html(chart: ApproachChart) -> str:
    """The glide path's distance/altitude and the groundspeed tables as HTML"""
    glide = glide_table(chart)
    out = []
    if glide:
        out.append(
            _table(
                [("NM", [n for n, _ in glide]), ("ALT", [a for _, a in glide])], True
            )
        )
    out.append(_table(speed_rows(chart), True))
    return "".join(out)


def key_html(procedure: bool = False) -> str:
    """The key as HTML, each symbol a small SVG beside its meaning, for an
    approach chart or, with procedure, a SID or STAR"""
    return (
        '<div class="cs-key">'
        + "".join(
            f'<span><svg viewBox="-14 -8 28 16" width="28" height="16">{symbol(0, 0)}</svg>'
            f"{escape(meaning)}</span>"
            for symbol, meaning in _key_entries(procedure)
        )
        + "</div>"
    )


def missed_path(chart: ApproachChart) -> list[Waypoint]:
    """The missed approach from the threshold as map waypoints: fixes by
    name, and the ends of legs flown on a heading unmarked"""
    path = [Waypoint(0, chart.runway, *chart.threshold)]
    path[0].marker = False
    for (lat, lon), leg, at_fix in _route(
        chart.missed, chart.threshold, _variation(chart)
    ):
        point = Waypoint(0, leg.fix if at_fix else "", lat, lon)
        point.marker = bool(at_fix and leg.fix)
        path.append(point)
    return path


# Points along each half circle of a hold drawn on the map
HOLD_ARC_POINTS = 12


def _half_circle(start: LatLon, end: LatLon, turn: str) -> list[tuple[float, float]]:
    """Points on the half circle from start to end, turning right unless
    turn is "L" """
    centre = ((start[0] + end[0]) / 2, (start[1] + end[1]) / 2)
    radius = flat_nm(centre, start)
    begin = true_bearing(centre, start)
    step = (180 if turn != "L" else -180) / HOLD_ARC_POINTS
    return [
        point_at(centre, begin + step * i, radius)
        for i in range(1, HOLD_ARC_POINTS + 1)
    ]


def hold_paths(chart: ApproachChart) -> list[list[Waypoint]]:
    """Each hold on the final or missed approach as a closed racetrack of
    unmarked map waypoints, inbound to its fix on the leg's course"""
    variation = _variation(chart)
    paths = []
    for leg in chart.final + chart.missed:
        if leg.path not in ("HF", "HM", "HA") or leg.lat is None or leg.course is None:
            continue
        fix, outbound_start, outbound_end, abeam = _hold_corners(leg, variation)
        points = (
            [outbound_start, fix]
            + _half_circle(fix, abeam, leg.turn)
            + [outbound_end]
            + _half_circle(outbound_end, outbound_start, leg.turn)
        )
        path = []
        for lat, lon in points:
            point = Waypoint(0, "", lat, lon)
            point.marker = False
            path.append(point)
        paths.append(path)
    return paths
