"""SVG airport diagram, north up: pavement, runways with their numbers and
displaced thresholds, taxiway names, gates and the tower."""

from html import escape
import math

from .airport_diagram import AirportDiagram, Node
from .chart_view import INK, MUTED, PAPER, _arrow, _box, _line, _overlaps, _Projection, _text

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
M_PER_DEG = 111_320


def _header(diagram: AirportDiagram) -> str:
    left, right = MARGIN, WIDTH - MARGIN
    parts = [
        _text(left, MARGIN + 16, diagram.icao, 16, weight="bold"),
        _text(left + 60, MARGIN + 16, diagram.name, 12),
        _text(right, MARGIN + 16, "AIRPORT", 16, "end", "bold"),
    ]
    services = {}
    for service, mhz, _ in diagram.frequencies:
        services.setdefault(service, f"{mhz:.3f}")
    cells = [f"{s} {services[s]}" for s in ("ATIS", "DEL", "GND", "TWR") if s in services]
    cells.append(f"Elev {diagram.elevation}" if diagram.elevation is not None else "Elev -")
    y = MARGIN + 26
    parts.append(_box(left, y, right - left, 24))
    cell = (right - left) / len(cells)
    for i, text in enumerate(cells):
        if i:
            parts.append(_line(left + i * cell, y, left + i * cell, y + 24))
        parts.append(_text(left + i * cell + cell / 2, y + 16, text, 10, "middle"))
    return "".join(parts)


def _ring_path(ring: list[Node], project) -> str:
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
        out.append(f"C {c1[0]:.1f} {c1[1]:.1f} {c2[0]:.1f} {c2[1]:.1f} {bx:.1f} {by:.1f}")
    out.append("Z")
    return " ".join(out)


def _runway(runway, project, taken) -> list[str]:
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
    corners = [(x1 + nx, y1 + ny), (x2 + nx, y2 + ny), (x2 - nx, y2 - ny), (x1 - nx, y1 - ny)]
    parts = [
        f'<polygon points="{" ".join(f"{x:.1f},{y:.1f}" for x, y in corners)}" fill="{RUNWAY}"/>'
    ]
    for name, (x, y), sign, displaced in ((n1, (x1, y1), 1, d1), (n2, (x2, y2), -1, d2)):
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
            _text(lx, ly + 4, name, 11, "middle", "bold",
                  extra=f'transform="rotate({rotation:.1f} {lx:.1f} {ly:.1f})"')
        )
        taken.append((lx - 12, ly - 12, lx + 12, ly + 12))
    return parts


def _taxiway_labels(diagram: AirportDiagram, project, taken, box) -> list[str]:
    """Each taxiway named once or twice, on its longest edges, in small boxes"""
    by_name: dict[str, list] = {}
    for edge in diagram.taxiways:
        by_name.setdefault(edge.name, []).append(edge)
    parts = []
    for name, edges in sorted(by_name.items()):
        ranked = sorted(
            edges,
            key=lambda e: -math.hypot(e.end[0] - e.start[0], (e.end[1] - e.start[1])),
        )
        placed = []
        for edge in ranked[:6]:
            (ax, ay), (bx, by) = project(edge.start), project(edge.end)
            mx, my = (ax + bx) / 2, (ay + by) / 2
            # Repeats of a name only far apart from each other
            if any(math.hypot(mx - px, my - py) < 120 for px, py in placed):
                continue
            w, h = len(name) * 6.5 + 6, 13
            rect = (mx - w / 2, my - h / 2, mx + w / 2, my + h / 2)
            if not (box[0] < rect[0] and rect[2] < box[2] and box[1] < rect[1] and rect[3] < box[3]):
                continue
            if any(_overlaps(rect, other) for other in taken):
                continue
            taken.append(rect)
            placed.append((mx, my))
            parts.append(
                f'<rect x="{rect[0]:.1f}" y="{rect[1]:.1f}" width="{w:.1f}" height="{h}" rx="2" '
                f'fill="{INK}"/>'
            )
            parts.append(_text(mx, my + 4, name, 9, "middle", "bold", "#ffd400"))
            if len(placed) == 2:
                break
    return parts


def _gates(diagram: AirportDiagram, project, taken) -> list[str]:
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
        if not gate.name:
            continue
        x, y = project((gate.lat, gate.lon))
        if any(math.hypot(x - wx, y - wy) < 80 for wx, wy in written.get(gate.name, [])):
            continue
        heading = math.radians(gate.heading)
        # Name behind the stand, opposite its nose
        lx, ly = x - math.sin(heading) * 9, y + math.cos(heading) * 9
        w = len(gate.name) * 4.6
        rect = (lx - w / 2, ly - 6, lx + w / 2, ly + 2)
        if any(_overlaps(rect, other) for other in taken):
            continue
        taken.append(rect)
        written.setdefault(gate.name, []).append((x, y))
        parts.append(_text(lx, ly, gate.name, 7, "middle", fill=GATE if gate.kind == "gate" else MUTED))
    return parts


def _map(diagram: AirportDiagram) -> str:
    left, right = MARGIN, WIDTH - MARGIN
    box = (left, MAP_TOP, right, MAP_BOTTOM)
    points = [(n.lat, n.lon) for p in diagram.pavements for r in p.rings for n in r]
    points += [(la, lo) for r in diagram.runways for _, la, lo, _ in r.ends]
    points += [(g.lat, g.lon) for g in diagram.gates]
    if not points:
        return _text(WIDTH / 2, (MAP_TOP + MAP_BOTTOM) / 2, "No layout in apt.dat", 12, "middle")
    project = _Projection(points, left, MAP_TOP, right, MAP_BOTTOM)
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
    taken = [(right - 40, MAP_TOP, right, MAP_TOP + 64), (left, MAP_BOTTOM - 30, left + 160, MAP_BOTTOM)]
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
    parts.append("</g>")

    nx, ny = right - 24, MAP_TOP + 34
    parts.append(_line(nx, ny + 14, nx, ny - 14, 1.2))
    parts.append(_arrow(nx, ny + 14, nx, ny - 14))
    parts.append(_text(nx, ny + 26, "N", 10, "middle", "bold"))
    metres = next(
        (m for m in (100, 200, 500, 1000, 2000) if m * project.scale / M_PER_DEG >= 60), 2000
    )
    bar = metres * project.scale / M_PER_DEG
    sx, sy = left + 12, MAP_BOTTOM - 14
    parts.append(_line(sx, sy, sx + bar, sy, 2))
    parts.append(_line(sx, sy - 4, sx, sy + 4))
    parts.append(_line(sx + bar, sy - 4, sx + bar, sy + 4))
    parts.append(_text(sx + bar / 2, sy - 6, f"{metres} m", 9, "middle"))
    return "".join(parts)


def airport_svg(diagram: AirportDiagram) -> str:
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {WIDTH} {HEIGHT}" '
        f'width="{WIDTH}" height="{HEIGHT}" role="img">'
        f"<title>{escape(diagram.icao + ' airport')}</title>"
        f'<rect width="{WIDTH}" height="{HEIGHT}" fill="{PAPER}"/>'
        f"{_header(diagram)}{_map(diagram)}"
        "</svg>"
    )
