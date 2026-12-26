"""SVG VFR chart round an airport: relief, airspace by class with its limits,
VFR reporting points, nearby airports and the airport's runways."""

import math
from dataclasses import dataclass
from html import escape
from typing import Sequence

from ..core.types import Box
from ..core.types import LatLon
from .chart_view import INK
from .chart_view import MUTED
from .chart_view import PAPER
from .chart_view import Point
from .chart_view import _airport_header
from .chart_view import _arrow
from .chart_view import _box
from .chart_view import _line
from .chart_view import _overlaps
from .chart_view import _Projection
from .chart_view import _relief
from .chart_view import _text
from .vfr import Airspace
from .vfr import Circuit
from .vfr import NearbyAirport
from .vfr import ReportingPoint

WIDTH = 760
HEIGHT = 700
MARGIN = 10
HEADER_BOTTOM = 64
MAP_TOP = HEADER_BOTTOM + 6
MAP_BOTTOM = HEIGHT - MARGIN
# Stroke, dash, fill and fill opacity by airspace class, after ICAO VFR charts:
# controlled airspace blue, CTRs magenta, restricted areas red
AIRSPACE_STYLES = {
    "A": ("#1f3a93", "", "none", 0),
    "B": ("#1f3a93", "", "none", 0),
    "C": ("#1f5fbf", "", "none", 0),
    "D": ("#1f5fbf", "8 4", "#1f5fbf", 0.05),
    "CTR": ("#b0006a", "8 4", "#b0006a", 0.07),
    "Q": ("#c62828", "3 3", "#c62828", 0.06),
    "R": ("#c62828", "", "#c62828", 0.08),
    "P": ("#c62828", "", "#c62828", 0.14),
}
VFR_POINT = "#b0006a"
CIRCUIT = "#b0006a"
# Circuit shape, nm: downwind offset from the runway, upwind past its end,
# and final from the turn onto it to the threshold
CIRCUIT_SPACING_NM = 1.0
CIRCUIT_UPWIND_NM = 0.7
CIRCUIT_FINAL_NM = 1.5
# Inset with the circuit, in the map's bottom right corner
INSET_WIDTH = 300
INSET_HEIGHT = 250
# Leg names sit this far outside their leg, px
LEG_LABEL_OFFSET = 14


@dataclass
class VfrChart:
    icao: str
    name: str
    lat: float
    lon: float
    elevation: int | None
    # (service, MHz, name), from apt.dat
    frequencies: list[tuple[str, float, str]]
    transition_alt: int | None
    # Runway ends as (name, (lat, lon), (lat, lon) of the far end)
    runways: list[tuple[str, LatLon, LatLon | None]]
    airspaces: list[Airspace]
    points: list[ReportingPoint]
    airports: list[NearbyAirport]
    radius_nm: float
    circuit: Circuit | None = None
    # Magnetic variation, degrees east positive, None when unknown
    variation: float | None = None


def _limit(text: str) -> str:
    """ "2500 MSL" -> "2500", "GND" stays, flight levels kept"""
    return text.replace(" MSL", "").replace("MSL", "").strip() or "?"


def _header(chart: VfrChart) -> str:
    transition = (
        f"Trans alt {chart.transition_alt}" if chart.transition_alt else "Trans alt -"
    )
    return _airport_header(
        chart, "VFR", ("ATIS", "APP", "TWR", "GND", "DEL"), [transition]
    )


def _polygon_label_point(points_xy: Sequence[Point], box: Box):
    """A point to label an airspace at: its visible vertices' mean, inside
    the map"""
    inside = [
        (x, y)
        for x, y in points_xy
        if box[0] + 30 < x < box[2] - 30 and box[1] + 20 < y < box[3] - 20
    ]
    if not inside:
        return None
    return sum(x for x, _ in inside) / len(inside), sum(y for _, y in inside) / len(
        inside
    )


def _map(chart: VfrChart, terrain: bool) -> str:
    left, right = MARGIN, WIDTH - MARGIN
    box = (left, MAP_TOP, right, MAP_BOTTOM)
    from .vfr import bounds_around

    la0, la1, lo0, lo1 = bounds_around(chart.lat, chart.lon, chart.radius_nm)
    project = _Projection([(la0, lo0), (la1, lo1)], left, MAP_TOP, right, MAP_BOTTOM)
    parts = []
    if terrain:
        parts.append(_relief(project, left, MAP_TOP, right, MAP_BOTTOM))
    parts.append(_box(left, MAP_TOP, right - left, MAP_BOTTOM - MAP_TOP))
    parts.append(
        f'<clipPath id="vfr"><rect x="{left}" y="{MAP_TOP}" width="{right - left}" '
        f'height="{MAP_BOTTOM - MAP_TOP}"/></clipPath><g clip-path="url(#vfr)">'
    )
    taken: list[Box] = [
        (right - 40, MAP_TOP, right, MAP_TOP + 64),
        (left, MAP_BOTTOM - 30, left + 140, MAP_BOTTOM),
    ]
    if chart.circuit:
        taken.append(
            (
                right - INSET_WIDTH - 10,
                MAP_BOTTOM - INSET_HEIGHT - 26,
                right,
                MAP_BOTTOM,
            )
        )
    labels = []

    # Airspace, larger first so smaller areas draw over it
    ordered = sorted(
        chart.airspaces,
        key=lambda a: -((a.bounds[1] - a.bounds[0]) * (a.bounds[3] - a.bounds[2])),
    )
    view_area = (la1 - la0) * (lo1 - lo0)
    for space in ordered:
        stroke, dash, fill, opacity = AIRSPACE_STYLES[space.cls]
        xy = [project(p) for p in space.polygon]
        path = " ".join(f"{x:.1f},{y:.1f}" for x, y in xy)
        dash_attr = f' stroke-dasharray="{dash}"' if dash else ""
        parts.append(
            f'<polygon points="{path}" fill="{fill}" fill-opacity="{opacity}" '
            f'stroke="{stroke}" stroke-width="1.4"{dash_attr}/>'
        )
        # Areas much larger than the view are only outlines here; labelling
        # them would put their name in the middle of the chart
        area = (space.bounds[1] - space.bounds[0]) * (space.bounds[3] - space.bounds[2])
        if area > view_area * 3:
            continue
        at = _polygon_label_point(xy, box)
        if at:
            labels.append((at, space, stroke))

    # Reporting points, with their name
    for point in chart.points:
        x, y = project((point.lat, point.lon))
        parts.append(
            f'<polygon points="{x:.1f},{y - 6:.1f} {x + 5.5:.1f},{y + 4:.1f} {x - 5.5:.1f},{y + 4:.1f}" '
            f'fill="{VFR_POINT}" stroke="{PAPER}" stroke-width="0.8"/>'
        )
        taken.append((x - 6, y - 7, x + 6, y + 5))
        name = point.name if len(point.name) <= 3 else point.name.title()
        width = len(name) * 6.2
        parts.append(_text(x + 8, y + 4, name, 10, weight="bold", fill=VFR_POINT))
        taken.append((x + 8, y - 6, x + 8 + width, y + 6))

    # Other airports as circles with their ICAO; the chart's own with runways
    for airport in chart.airports:
        if airport.icao == chart.icao:
            continue
        x, y = project((airport.lat, airport.lon))
        r = 5 if airport.kind != "small_airport" else 3.5
        parts.append(
            f'<circle cx="{x:.1f}" cy="{y:.1f}" r="{r}" fill="{PAPER}" stroke="{INK}" stroke-width="1.2"/>'
        )
        parts.append(_text(x + r + 3, y + 4, airport.icao, 9, fill=INK))
        taken.append((x - r, y - r, x + r + 3 + len(airport.icao) * 6, y + r))
    for _, threshold, far in chart.runways:
        if far is None:
            continue
        x1, y1 = project(threshold)
        x2, y2 = project(far)
        parts.append(_line(x1, y1, x2, y2, 4))
        taken.append(
            (min(x1, x2) - 4, min(y1, y2) - 4, max(x1, x2) + 4, max(y1, y2) + 4)
        )
    cx, cy = project((chart.lat, chart.lon))
    parts.append(
        f'<circle cx="{cx:.1f}" cy="{cy:.1f}" r="14" fill="none" stroke="{INK}" stroke-width="1.5"/>'
    )

    # Airspace labels: class, name, upper over lower limit
    for (x, y), space, colour in labels:
        lines = [f"{space.cls} {space.name}", _limit(space.upper), _limit(space.lower)]
        width = max(len(t) for t in lines) * 5.6 + 6
        height = 38
        for dx, dy in (
            (0, 0),
            (0, 40),
            (0, -40),
            (60, 0),
            (-60, 0),
            (60, 40),
            (-60, -40),
        ):
            bx, by = x - width / 2 + dx, y - height / 2 + dy
            if not any(_overlaps((bx, by, bx + width, by + height), o) for o in taken):
                break
        else:
            continue
        taken.append((bx, by, bx + width, by + height))
        mid = bx + width / 2
        parts.append(_text(mid, by + 10, lines[0], 8, "middle", "bold", colour))
        parts.append(_text(mid, by + 23, lines[1], 9, "middle", fill=colour))
        parts.append(_line(mid - 14, by + 26, mid + 14, by + 26, 0.8, colour=colour))
        parts.append(_text(mid, by + 36, lines[2], 9, "middle", fill=colour))
    legs = _circuit_legs(chart)
    if legs:
        for _, start, end in legs:
            (ax, ay), (bx, by) = project(start), project(end)
            parts.append(_line(ax, ay, bx, by, 1.2, colour=CIRCUIT))
    parts.append("</g>")
    if legs:
        parts.append(_circuit_inset(chart, legs))

    # North arrow, scale bar and legend
    nx, ny = right - 24, MAP_TOP + 34
    parts.append(_line(nx, ny + 14, nx, ny - 14, 1.2))
    parts.append(_arrow(nx, ny + 14, nx, ny - 14))
    parts.append(_text(nx, ny + 26, "N", 10, "middle", "bold"))
    nm = next((n for n in (1, 2, 5, 10, 20) if n * project.px_per_nm >= 50), 20)
    bar = nm * project.px_per_nm
    sx, sy = left + 12, MAP_BOTTOM - 14
    parts.append(_line(sx, sy, sx + bar, sy, 2))
    parts.append(_line(sx, sy - 4, sx, sy + 4))
    parts.append(_line(sx + bar, sy - 4, sx + bar, sy + 4))
    parts.append(_text(sx + bar / 2, sy - 6, f"{nm} NM", 9, "middle"))
    parts.append(
        _text(
            right - 6,
            MAP_BOTTOM - 6,
            "Limits in ft AMSL, upper over lower",
            8,
            "end",
            fill=MUTED,
        )
    )
    return "".join(parts)


def _circuit_legs(chart: VfrChart):
    """[(leg name, (lat, lon) start, end)] of the circuit to its runway, None
    without one; flat earth is fine over a circuit"""
    circuit = chart.circuit
    if circuit is None:
        return None
    ends = {name: (threshold, far) for name, threshold, far in chart.runways}
    threshold, far = ends.get(f"RW{circuit.runway}", (None, None))
    if threshold is None or far is None:
        return None
    k = math.cos(math.radians(threshold[0]))

    def to_nm(p: LatLon):
        return ((p[1] - threshold[1]) * 60 * k, (p[0] - threshold[0]) * 60)

    def to_lat_lon(x: float, y: float):
        return threshold[0] + y / 60, threshold[1] + x / (60 * k)

    fx, fy = to_nm(far)
    length = math.hypot(fx, fy) or 1
    ux, uy = fx / length, fy / length
    # Left of the landing direction, or right for a right-hand circuit
    sx, sy = (-uy, ux) if circuit.side == "left" else (uy, -ux)
    a = (fx + ux * CIRCUIT_UPWIND_NM, fy + uy * CIRCUIT_UPWIND_NM)
    b = (a[0] + sx * CIRCUIT_SPACING_NM, a[1] + sy * CIRCUIT_SPACING_NM)
    d = (-ux * CIRCUIT_FINAL_NM, -uy * CIRCUIT_FINAL_NM)
    c = (d[0] + sx * CIRCUIT_SPACING_NM, d[1] + sy * CIRCUIT_SPACING_NM)
    corners = [(fx, fy), a, b, c, d, (0.0, 0.0)]
    names = ["UPWIND", "CROSSWIND", "DOWNWIND", "BASE", "FINAL"]
    points = [to_lat_lon(*p) for p in corners]
    return [(name, points[i], points[i + 1]) for i, name in enumerate(names)]


def _circuit_inset(chart: VfrChart, legs: Sequence[tuple[str, LatLon, LatLon]]) -> str:
    """Zoomed runway and circuit with each leg named and its direction
    arrowed, in the map's bottom right corner"""
    right = WIDTH - MARGIN
    x0, y0 = right - INSET_WIDTH - 6, MAP_BOTTOM - INSET_HEIGHT - 22
    x1, y1 = x0 + INSET_WIDTH, y0 + INSET_HEIGHT
    circuit = chart.circuit
    points = [p for _, start, end in legs for p in (start, end)]
    project = _Projection(points, x0, y0 + 22, x1, y1)
    parts = [
        f'<rect x="{x0}" y="{y0}" width="{INSET_WIDTH}" height="{INSET_HEIGHT}" '
        f'fill="{PAPER}" stroke="{INK}" stroke-width="1"/>',
        _text(
            x0 + 6,
            y0 + 14,
            f"CIRCUIT RWY {circuit.runway} {circuit.side.upper()}-HAND",
            10,
            weight="bold",
        ),
    ]
    if not circuit.published:
        parts.append(_text(x1 - 6, y0 + 14, "assumed", 8, "end", fill=MUTED))
    if chart.variation is not None:
        side = "E" if chart.variation >= 0 else "W"
        parts.append(
            _text(
                x1 - 6,
                y1 - 6,
                f"Headings magnetic, VAR {abs(chart.variation):.0f}°{side}",
                7,
                "end",
                fill=MUTED,
            )
        )
    # Runway, numbered at each end
    ends = {name: (threshold, far) for name, threshold, far in chart.runways}
    threshold, far = ends[f"RW{circuit.runway}"]
    tx, ty = project(threshold)
    fx, fy = project(far)
    parts.append(_line(tx, ty, fx, fy, 6))
    length = math.hypot(fx - tx, fy - ty) or 1
    ux, uy = (fx - tx) / length, (fy - ty) / length
    corners = [project(start) for _, start, _ in legs] + [project(legs[-1][2])]
    cx = sum(x for x, _ in corners) / len(corners)
    cy = sum(y for _, y in corners) / len(corners)
    # Runway number just inside the threshold, on the circuit's inner side,
    # clear of the final's name outside it
    inward = (cx - tx, cy - ty)
    side = 1 if (-uy) * inward[0] + ux * inward[1] > 0 else -1
    nx_, ny_ = -uy * side, ux * side
    parts.append(
        _text(
            tx + ux * 14 + nx_ * 12,
            ty + uy * 14 + ny_ * 12 + 4,
            circuit.runway,
            9,
            "middle",
            "bold",
        )
    )
    for name, start, end in legs:
        ax, ay = project(start)
        bx, by = project(end)
        # Magnetic heading of the leg, from its true track and the variation
        if chart.variation is not None:
            true = math.degrees(
                math.atan2(
                    (end[1] - start[1]) * math.cos(math.radians(start[0])),
                    end[0] - start[0],
                )
            )
            heading = round(true - chart.variation) % 360 or 360
            name = f"{name} {heading:03d}°"
        parts.append(_line(ax, ay, bx, by, 1.6, colour=CIRCUIT))
        mx, my = (ax + bx) / 2, (ay + by) / 2
        # Direction arrow just past the middle of the leg
        parts.append(
            _arrow(mx, my, mx + (bx - ax) * 0.08, my + (by - ay) * 0.08, 7).replace(
                f'fill="{INK}"', f'fill="{CIRCUIT}"'
            )
        )
        # Name along the leg, off it on the side away from the circuit's middle
        length = math.hypot(bx - ax, by - ay) or 1
        nx, ny = -(by - ay) / length, (bx - ax) / length
        if nx * (mx - cx) + ny * (my - cy) < 0:
            nx, ny = -nx, -ny
        # Upwind and final are short legs at the runway's ends; their names
        # slide along the runway rather than running into the corners
        text_half = len(name) * 2.6
        dx, dy = (bx - ax) / length, (by - ay) / length
        if length < 2 * text_half + 8:
            shift = text_half - length / 2 + 4
            # Upwind's name ends at its corner, final's starts at its corner
            if name.startswith("UPWIND"):
                mx, my = mx - dx * shift, my - dy * shift
            elif name.startswith("FINAL"):
                mx, my = mx + dx * shift, my + dy * shift
        lx, ly = mx + nx * LEG_LABEL_OFFSET, my + ny * LEG_LABEL_OFFSET + 3
        angle = math.degrees(math.atan2(by - ay, bx - ax))
        if angle > 90 or angle < -90:
            angle += 180
        parts.append(
            _text(
                lx,
                ly,
                name,
                8,
                "middle",
                "bold",
                CIRCUIT,
                extra=f'transform="rotate({angle:.1f} {lx:.1f} {ly - 3:.1f})"',
            )
        )
    return "".join(parts)


def vfr_svg(chart: VfrChart, terrain: bool = True) -> str:
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {WIDTH} {HEIGHT}" '
        f'width="{WIDTH}" height="{HEIGHT}" role="img">'
        f"<title>{escape(chart.icao + ' VFR')}</title>"
        f'<rect width="{WIDTH}" height="{HEIGHT}" fill="{PAPER}"/>'
        f"{_header(chart)}{_map(chart, terrain)}"
        "</svg>"
    )
