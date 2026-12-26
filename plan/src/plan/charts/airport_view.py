"""SVG airport diagram, north up: pavement, runways with their numbers and
displaced thresholds, taxiway names, gates and the tower."""

import math
from html import escape

from ..core.types import Box
from .airport_diagram import AirportDiagram
from .airport_diagram import DiagramRunway
from .airport_diagram import Node
from .airport_diagram import TaxiEdge
from .chart_view import INK
from .chart_view import MUTED
from .chart_view import PAPER
from .chart_view import _airport_header
from .chart_view import _arrow
from .chart_view import _box
from .chart_view import _line
from .chart_view import _overlaps
from .chart_view import _Projection
from .chart_view import _text

WIDTH = 760
HEIGHT = 760
MARGIN = 10
MAP_TOP = 70
MAP_BOTTOM = HEIGHT - MARGIN
PAVEMENT = "#d4d4d4"
PAVEMENT_EDGE = "#a8a8a8"
GRASS = "#e3efd9"
RUNWAY = "#3c3c3c"
GATE = "#1f5fbf"
AIRCRAFT = "#ff7700"
# Id of the aircraft symbol, moved by the page to the aircraft's position
AIRCRAFT_ID = "aircraft"
M_PER_DEG = 111_320


def _ring_path(ring: list[Node], project: _Projection) -> str:
    """SVG path of a pavement ring: a cubic segment wherever either end has a
    control point, the one at the far end mirrored as apt.dat defines it"""
    if not ring:
        return ""
    x, y = project((ring[0].lat, ring[0].lon))
    out = [f"M {x:.1f} {y:.1f}"]
    for a, b in zip(ring, ring[1:] + ring[:1]):
        bx, by = project((b.lat, b.lon))
        if a.control is None and b.control is None:
            out.append(f"L {bx:.1f} {by:.1f}")
            continue
        ax, ay = project((a.lat, a.lon))
        c1 = project(a.control) if a.control else (ax, ay)
        if b.control:
            cx, cy = project(b.control)
            c2 = (2 * bx - cx, 2 * by - cy)
        else:
            c2 = (bx, by)
        out.append(
            f"C {c1[0]:.1f} {c1[1]:.1f} {c2[0]:.1f} {c2[1]:.1f} {bx:.1f} {by:.1f}"
        )
    out.append("Z")
    return " ".join(out)


def _runway(runway: DiagramRunway, project: _Projection, taken: list[Box]) -> list[str]:
    """Runway strip at its width, threshold bars, numbers beyond each end
    reading towards the landing direction, and displaced thresholds dashed;
    the numbers' space goes in taken"""
    (n1, la1, lo1, d1), (n2, la2, lo2, d2) = runway.ends
    x1, y1 = project((la1, lo1))
    x2, y2 = project((la2, lo2))
    length = math.hypot(x2 - x1, y2 - y1) or 1
    ux, uy = (x2 - x1) / length, (y2 - y1) / length
    px_per_m = project.scale / M_PER_DEG
    width = max(runway.width_m * px_per_m, 4)
    nx, ny = -uy * width / 2, ux * width / 2
    corners = [
        (x1 + nx, y1 + ny),
        (x2 + nx, y2 + ny),
        (x2 - nx, y2 - ny),
        (x1 - nx, y1 - ny),
    ]
    parts = [
        f'<polygon points="{" ".join(f"{x:.1f},{y:.1f}" for x, y in corners)}" fill="{RUNWAY}"/>'
    ]
    for name, (x, y), sign, displaced in (
        (n1, (x1, y1), 1, d1),
        (n2, (x2, y2), -1, d2),
    ):
        dx, dy = ux * sign, uy * sign
        offset = displaced * px_per_m
        tx, ty = x + dx * offset, y + dy * offset
        # Threshold bar across the runway
        parts.append(_line(tx + nx, ty + ny, tx - nx, ty - ny, 2, colour=PAPER))
        if offset > 3:
            parts.append(_line(x, y, tx, ty, 1, "3 2", PAPER))
        # Number beyond the runway end, its top towards the landing direction
        # as painted on the runway
        lx, ly = x - dx * 14, y - dy * 14
        rotation = math.degrees(math.atan2(dx, -dy))
        parts.append(
            _text(
                lx,
                ly + 4,
                name,
                11,
                "middle",
                "bold",
                extra=f'transform="rotate({rotation:.1f} {lx:.1f} {ly:.1f})"',
            )
        )
        taken.append((lx - 12, ly - 12, lx + 12, ly + 12))
    return parts


def _taxiway_labels(
    diagram: AirportDiagram, project: _Projection, taken: list[Box], box: Box
) -> list[str]:
    """Each taxiway named once or twice, on its longest edges, in small boxes"""
    by_name: dict[str, list[TaxiEdge]] = {}
    for edge in diagram.taxiways:
        by_name.setdefault(edge.name, []).append(edge)
    parts = []
    for name, edges in sorted(by_name.items()):
        ranked = sorted(
            edges,
            key=lambda e: -math.hypot(e.end[0] - e.start[0], (e.end[1] - e.start[1])),
        )
        w, h = len(name) * 6.5 + 6, 13

        def label(mx: float, my: float):
            rect = (mx - w / 2, my - h / 2, mx + w / 2, my + h / 2)
            taken.append(rect)
            placed.append((mx, my))
            parts.append(
                f'<rect x="{rect[0]:.1f}" y="{rect[1]:.1f}" width="{w:.1f}" height="{h}" rx="2" '
                f'fill="{INK}"/>'
            )
            parts.append(_text(mx, my + 4, name, 9, "middle", "bold", "#ffd400"))

        placed = []
        for edge in ranked[:6]:
            (ax, ay), (bx, by) = project(edge.start), project(edge.end)
            mx, my = (ax + bx) / 2, (ay + by) / 2
            # Repeats of a name only far apart from each other
            if any(math.hypot(mx - px, my - py) < 120 for px, py in placed):
                continue
            rect = (mx - w / 2, my - h / 2, mx + w / 2, my + h / 2)
            if not (
                box[0] < rect[0]
                and rect[2] < box[2]
                and box[1] < rect[1]
                and rect[3] < box[3]
            ):
                continue
            if any(_overlaps(rect, other) for other in taken):
                continue
            label(mx, my)
            if len(placed) == 2:
                break
        # Every taxiway is named at least once, on its longest edge, even
        # where that overlaps
        if not placed and ranked:
            (ax, ay), (bx, by) = project(ranked[0].start), project(ranked[0].end)
            label((ax + bx) / 2, (ay + by) / 2)
    return parts


def _gates(
    diagram: AirportDiagram, project: _Projection, taken: list[Box]
) -> list[str]:
    """A dot and nose tick at each stand, its name where there's room"""
    parts = []
    for gate in diagram.gates:
        x, y = project((gate.lat, gate.lon))
        heading = math.radians(gate.heading)
        tx, ty = x + math.sin(heading) * 6, y - math.cos(heading) * 6
        colour = GATE if gate.kind == "gate" else MUTED
        parts.append(_line(x, y, tx, ty, 1, colour=colour))
        parts.append(f'<circle cx="{x:.1f}" cy="{y:.1f}" r="1.8" fill="{colour}"/>')
    # A name shared by neighbouring stands, such as an aeroclub's parking,
    # is written once for the group
    written: dict[str, list[tuple[float, float]]] = {}
    for gate in diagram.gates:
        label = _stand_label(gate.name)
        if not label:
            continue
        x, y = project((gate.lat, gate.lon))
        if any(math.hypot(x - wx, y - wy) < 80 for wx, wy in written.get(label, [])):
            continue
        heading = math.radians(gate.heading)
        sx, sy = math.sin(heading), -math.cos(heading)
        w = len(label) * 4.6
        # Behind the stand first, opposite its nose, then either side, then
        # beyond the nose tick; with no room anywhere it goes behind anyway,
        # as an overlapping name beats a missing one
        spots = (
            (-sx * 9, -sy * 9),
            (-sy * 9, sx * 9),
            (sy * 9, -sx * 9),
            (sx * 13, sy * 13),
        )
        for dx, dy in spots + (spots[0],):
            lx, ly = x + dx, y + dy + 3
            rect = (lx - w / 2, ly - 6, lx + w / 2, ly + 2)
            if not any(_overlaps(rect, other) for other in taken):
                break
        taken.append(rect)
        written.setdefault(label, []).append((x, y))
        parts.append(
            _text(
                lx, ly, label, 7, "middle", fill=GATE if gate.kind == "gate" else MUTED
            )
        )
    return parts


# Short prefixes for numbered stands: "Stand 30" -> "S30", "Gate 5" -> "G5",
# "Charlie Apron 1" -> "Charlie A1"
STAND_PREFIXES = {"stand": "S", "gate": "G", "parking": "P", "spot": "S", "apron": "A"}


def _stand_label(name: str) -> str:
    """A stand's name as written on the chart, its last "Stand", "Gate",
    "Parking", "Spot" or "Apron" and number shortened to S30, G5, P3 or A1;
    a lettered one like "Gate B12" keeps just B12"""
    words = name.split()
    if len(words) >= 2 and words[-2].lower() in STAND_PREFIXES:
        number = words[-1]
        short = (
            f"{STAND_PREFIXES[words[-2].lower()]}{number}"
            if number[:1].isdigit()
            else number
        )
        return " ".join(words[:-2] + [short])
    return name


# What each short prefix stands for, in the key
PREFIX_NAMES = {"S": "Stand", "G": "Gate", "P": "Parking", "A": "Apron"}


def _key(diagram: AirportDiagram, right: float, bottom: float) -> tuple[str, Box]:
    """(SVG, box) of the key in the bottom right corner: the stand prefixes
    this airport uses, the stand markers, taxiway names and the tower"""
    used = []
    for gate in diagram.gates:
        words = gate.name.split()
        if (
            len(words) >= 2
            and words[-2].lower() in STAND_PREFIXES
            and words[-1][:1].isdigit()
        ):
            prefix = STAND_PREFIXES[words[-2].lower()]
            if prefix not in used:
                used.append(prefix)
    kinds = {gate.kind for gate in diagram.gates}
    rows = [f"{p}  {PREFIX_NAMES[p]}" for p in used]
    width, row = 112, 13
    height = 8 + row * (
        len(rows) + 2 + (1 if diagram.tower else 0) + (1 if kinds - {"gate"} else 0)
    )
    x0, y0 = right - width - 6, bottom - height - 6
    out = [
        f'<rect x="{x0}" y="{y0}" width="{width}" height="{height}" fill="{PAPER}" '
        f'fill-opacity="0.9" stroke="{INK}" stroke-width="0.6"/>'
    ]
    y = y0 + 4 + row
    for text in rows:
        prefix, _, meaning = text.partition("  ")
        out.append(_text(x0 + 8, y - 3, f"{prefix}12", 7, fill=GATE))
        out.append(_text(x0 + 34, y - 3, meaning, 8))
        y += row
    # Stand marker, with its nose tick
    out.append(_line(x0 + 12, y - 6, x0 + 12, y - 12, 1, colour=GATE))
    out.append(f'<circle cx="{x0 + 12}" cy="{y - 6}" r="1.8" fill="{GATE}"/>')
    out.append(_text(x0 + 34, y - 3, "Gate, nose tick", 8))
    y += row
    if kinds - {"gate"}:
        out.append(f'<circle cx="{x0 + 12}" cy="{y - 6}" r="1.8" fill="{MUTED}"/>')
        out.append(_text(x0 + 34, y - 3, "Tie-down / other", 8))
        y += row
    out.append(
        f'<rect x="{x0 + 6}" y="{y - 12}" width="14" height="11" rx="2" fill="{INK}"/>'
    )
    out.append(_text(x0 + 13, y - 3, "A", 8, "middle", "bold", "#ffd400"))
    out.append(_text(x0 + 34, y - 3, "Taxiway", 8))
    y += row
    if diagram.tower:
        out.append(
            f'<polygon points="{x0 + 12},{y - 12} {x0 + 16},{y - 3} {x0 + 8},{y - 3}" fill="{INK}"/>'
        )
        out.append(_text(x0 + 34, y - 3, "Tower", 8))
    return "".join(out), (x0, y0, x0 + width, y0 + height)


def projection(diagram: AirportDiagram):
    """The chart's lat/lon to drawing projection, None without a layout"""
    points = [(n.lat, n.lon) for p in diagram.pavements for r in p.rings for n in r]
    points += [(la, lo) for r in diagram.runways for _, la, lo, _ in r.ends]
    points += [(g.lat, g.lon) for g in diagram.gates]
    if not points:
        return None
    return _Projection(points, MARGIN, MAP_TOP, WIDTH - MARGIN, MAP_BOTTOM)


def _map(diagram: AirportDiagram) -> str:
    left, right = MARGIN, WIDTH - MARGIN
    box = (left, MAP_TOP, right, MAP_BOTTOM)
    project = projection(diagram)
    if project is None:
        return _text(
            WIDTH / 2, (MAP_TOP + MAP_BOTTOM) / 2, "No layout in apt.dat", 12, "middle"
        )
    parts = [
        _box(left, MAP_TOP, right - left, MAP_BOTTOM - MAP_TOP),
        f'<clipPath id="apt"><rect x="{left}" y="{MAP_TOP}" width="{right - left}" '
        f'height="{MAP_BOTTOM - MAP_TOP}"/></clipPath><g clip-path="url(#apt)">',
    ]
    # Grass under pavement; each area's holes cut out by the even-odd rule
    for pavement in sorted(diagram.pavements, key=lambda p: not p.soft):
        path = " ".join(_ring_path(ring, project) for ring in pavement.rings)
        fill, edge = (GRASS, "none") if pavement.soft else (PAVEMENT, PAVEMENT_EDGE)
        parts.append(
            f'<path d="{path}" fill="{fill}" fill-rule="evenodd" stroke="{edge}" stroke-width="0.6"/>'
        )
    taken: list[Box] = [
        (right - 40, MAP_TOP, right, MAP_TOP + 64),
        (left, MAP_BOTTOM - 30, left + 160, MAP_BOTTOM),
    ]
    key, key_box = _key(diagram, right, MAP_BOTTOM)
    taken.append(key_box)
    for runway in diagram.runways:
        parts += _runway(runway, project, taken)
    parts += _taxiway_labels(diagram, project, taken, box)
    parts += _gates(diagram, project, taken)
    if diagram.tower:
        x, y = project(diagram.tower)
        parts.append(
            f'<polygon points="{x:.1f},{y - 7:.1f} {x + 5:.1f},{y + 4:.1f} {x - 5:.1f},{y + 4:.1f}" '
            f'fill="{INK}"/>'
        )
        parts.append(_text(x + 7, y + 4, "TWR", 8, weight="bold"))
    # The aircraft, nose up at the origin, hidden until the page places it
    parts.append(
        f'<g id="{AIRCRAFT_ID}" visibility="hidden">'
        f'<path d="M 0 -9 L 1.6 -3 L 9 1.5 L 9 3.5 L 1.6 1.5 L 1.2 6 L 3.5 8 L 3.5 9.5 '
        f'L 0 8.5 L -3.5 9.5 L -3.5 8 L -1.2 6 L -1.6 1.5 L -9 3.5 L -9 1.5 L -1.6 -3 Z" '
        f'fill="{AIRCRAFT}" stroke="{INK}" stroke-width="0.6"/></g>'
    )
    parts.append("</g>")

    parts.append(key)
    nx, ny = right - 24, MAP_TOP + 34
    parts.append(_line(nx, ny + 14, nx, ny - 14, 1.2))
    parts.append(_arrow(nx, ny + 14, nx, ny - 14))
    parts.append(_text(nx, ny + 26, "N", 10, "middle", "bold"))
    metres = next(
        (m for m in (100, 200, 500, 1000, 2000) if m * project.scale / M_PER_DEG >= 60),
        2000,
    )
    bar = metres * project.scale / M_PER_DEG
    sx, sy = left + 12, MAP_BOTTOM - 14
    parts.append(_line(sx, sy, sx + bar, sy, 2))
    parts.append(_line(sx, sy - 4, sx, sy + 4))
    parts.append(_line(sx + bar, sy - 4, sx + bar, sy + 4))
    parts.append(_text(sx + bar / 2, sy - 6, f"{metres} m", 9, "middle"))
    return "".join(parts)


def airport_svg(diagram: AirportDiagram) -> str:
    header = _airport_header(diagram, "AIRPORT", ("ATIS", "DEL", "GND", "TWR"))
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {WIDTH} {HEIGHT}" '
        f'width="{WIDTH}" height="{HEIGHT}" role="img">'
        f"<title>{escape(diagram.icao + ' airport')}</title>"
        f'<rect width="{WIDTH}" height="{HEIGHT}" fill="{PAPER}"/>'
        f"{header}{_map(diagram)}"
        "</svg>"
    )
