"""SVG top view of the A320 with each fuel tank filled to its contents"""

from typing import Iterable

from ..takeoff.view import INK
from ..takeoff.view import MUTED
from ..takeoff.view import SURFACE
from ..takeoff.view import _text
from .model import Tank
from .model import tank_names

# Drawn to scale from the A320's published size: 37.57 m long, 35.8 m span
# with sharklets, 3.95 m fuselage, 12.45 m tailplane. The wing planform,
# engine and tank positions are approximate. Metres, x right of the
# centreline and y aft of the nose
SCALE = 10
MARGIN = 10
LENGTH_M = 37.57
HALF_SPAN_M = 17.9
BODY_HALF_M = 1.975
WIDTH = round(2 * HALF_SPAN_M * SCALE + 2 * MARGIN)
# The drawing is cropped to the wings: from just ahead of the engines to
# below the outer tanks' labels, m aft of the nose
CROP_TOP_M, CROP_BOTTOM_M = 9.0, 26.5
CROP_TOP = MARGIN + CROP_TOP_M * SCALE
HEIGHT = round((CROP_BOTTOM_M - CROP_TOP_M) * SCALE)
CX = WIDTH / 2
# Nose rounding and where the tail cone starts, m
NOSE_M = 4.5
TAIL_CONE_M = 27.0
TAIL_HALF_M = 0.35
# Wing: leading edge at the root and tip, trailing edge at the root, the
# kink where it starts sweeping back and the tip, m
ROOT_LE_M = 13.0
TIP_LE_M = 21.1
ROOT_TE_M = 19.6
KINK_X_M = 6.4
TIP_TE_M = 22.6
# Engine nacelle: centre out from the centreline, width, front and back, m
ENGINE_X_M = 5.75
ENGINE_HALF_M = 1.2
ENGINE_FRONT_M, ENGINE_BACK_M = 10.2, 15.6
# Tailplane: half span, root and tip leading and trailing edges, m
TAIL_HALF_SPAN_M = 6.2
TAIL_ROOT_LE_M, TAIL_ROOT_TE_M = 31.0, 34.6
TAIL_TIP_LE_M, TAIL_TIP_TE_M = 33.9, 35.0
# Tanks sit between the spars, as shares of the chord, and run from the
# fuselage to the inner/outer rib and on to the outer tank's end, m
FRONT_SPAR, REAR_SPAR = 0.15, 0.62
INNER_END_M = 12.6
OUTER_END_M = 15.6
FUEL = "#2196f3"
FUEL_FILL_OPACITY = 0.75


def _px(x: float, y: float) -> tuple[float, float]:
    return CX + x * SCALE, MARGIN + y * SCALE


def _points(points: Iterable[tuple[float, float]]) -> str:
    return " ".join("{:.1f},{:.1f}".format(*_px(x, y)) for x, y in points)


def _le(x: float) -> float:
    """Wing leading edge, m aft of the nose, at x m from the centreline"""
    x = abs(x)
    return ROOT_LE_M + (TIP_LE_M - ROOT_LE_M) * (x - BODY_HALF_M) / (
        HALF_SPAN_M - BODY_HALF_M
    )


def _te(x: float) -> float:
    x = abs(x)
    if x <= KINK_X_M:
        return ROOT_TE_M
    return ROOT_TE_M + (TIP_TE_M - ROOT_TE_M) * (x - KINK_X_M) / (
        HALF_SPAN_M - KINK_X_M
    )


def _spars(x: float) -> tuple[float, float]:
    """(front, rear) spar, m aft of the nose, at x"""
    le, te = _le(x), _te(x)
    return le + (te - le) * FRONT_SPAR, le + (te - le) * REAR_SPAR


def _aircraft() -> str:
    """Fuselage, wings, engines and tailplane"""
    style = f'fill="{SURFACE}" stroke="{INK}" stroke-width="1.5"'
    parts = []
    for side in (-1, 1):
        wing = [
            (side * BODY_HALF_M, ROOT_LE_M),
            (side * HALF_SPAN_M, TIP_LE_M),
            (side * HALF_SPAN_M, TIP_TE_M),
            (side * KINK_X_M, ROOT_TE_M),
            (side * BODY_HALF_M, ROOT_TE_M),
        ]
        parts.append(f'<polygon points="{_points(wing)}" {style}/>')
        tail_root = BODY_HALF_M - (BODY_HALF_M - TAIL_HALF_M) * (
            (TAIL_ROOT_LE_M - TAIL_CONE_M) / (LENGTH_M - TAIL_CONE_M)
        )
        tail = [
            (side * tail_root, TAIL_ROOT_LE_M),
            (side * TAIL_HALF_SPAN_M, TAIL_TIP_LE_M),
            (side * TAIL_HALF_SPAN_M, TAIL_TIP_TE_M),
            (side * tail_root, TAIL_ROOT_TE_M),
        ]
        parts.append(f'<polygon points="{_points(tail)}" {style}/>')
    body = [
        _px(-BODY_HALF_M, NOSE_M),
        _px(-BODY_HALF_M, 0),
        _px(0, 0),
        _px(BODY_HALF_M, 0),
        _px(BODY_HALF_M, NOSE_M),
        _px(BODY_HALF_M, TAIL_CONE_M),
        _px(TAIL_HALF_M, LENGTH_M),
        _px(-TAIL_HALF_M, LENGTH_M),
        _px(-BODY_HALF_M, TAIL_CONE_M),
    ]
    p = ["{:.1f} {:.1f}".format(*xy) for xy in body]
    parts.append(
        f'<path d="M {p[0]} Q {p[1]} {p[2]} Q {p[3]} {p[4]} L {p[5]} L {p[6]} '
        f'L {p[7]} L {p[8]} Z" {style}/>'
    )
    # Engines hang under the wing, so they are drawn over it
    for side in (-1, 1):
        x, y = _px(side * ENGINE_X_M - ENGINE_HALF_M, ENGINE_FRONT_M)
        parts.append(
            f'<rect x="{x:.1f}" y="{y:.1f}" width="{2 * ENGINE_HALF_M * SCALE:.1f}" '
            f'height="{(ENGINE_BACK_M - ENGINE_FRONT_M) * SCALE:.1f}" rx="{ENGINE_HALF_M * SCALE * 0.6:.1f}" '
            f"{style}/>"
        )
    return "".join(parts)


def _share(tank: Tank, contents: list[float]) -> tuple[float, float]:
    kg = contents[tank.index] if tank.index < len(contents) else 0
    share = min(max(kg / tank.capacity_kg, 0), 1) if tank.capacity_kg else 0
    return kg, share


def _tank(x0: float, x1: float, share: float) -> str:
    """Tank between x0 and x1 m from the centreline (negative left), filled
    from the rear spar forwards"""
    (f0, r0), (f1, r1) = _spars(x0), _spars(x1)
    outline = [(x0, f0), (x1, f1), (x1, r1), (x0, r0)]

    def level(front: float, rear: float) -> float:
        return rear - (rear - front) * share

    filled = [(x0, level(f0, r0)), (x1, level(f1, r1)), (x1, r1), (x0, r0)]
    fill = (
        f'<polygon points="{_points(filled)}" fill="{FUEL}" fill-opacity="{FUEL_FILL_OPACITY}"/>'
        if share > 0
        else ""
    )
    return (
        fill
        + f'<polygon points="{_points(outline)}" fill="none" stroke="{MUTED}" stroke-width="1"/>'
    )


def _labels(x: float, y: float, kg: float, capacity: float, share: float) -> str:
    """Fill % over kg / capacity, centred on x, y m"""
    px, py = _px(x, y)
    return _text(
        px, py - 2, f"{share * 100:.0f}%", 12, anchor="middle", weight="bold"
    ) + _text(
        # Readings are rounded, so a full tank can read just over capacity
        px,
        py + 12,
        f"{min(kg, capacity):,.0f}/{capacity:,.0f}",
        10,
        anchor="middle",
    )


def _wing_spans(count: int) -> list[tuple[float, float]]:
    """Spanwise extent, m from the centreline, of a wing's tanks from the
    fuselage out: inner and outer for two, split evenly otherwise"""
    if count == 2:
        return [(BODY_HALF_M, INNER_END_M), (INNER_END_M, OUTER_END_M)]
    step = (OUTER_END_M - BODY_HALF_M) / max(count, 1)
    return [
        (BODY_HALF_M + step * i, BODY_HALF_M + step * (i + 1)) for i in range(count)
    ]


def tanks_svg(tanks: list[Tank], contents: list[float]) -> str:
    """The A320 from above with each tank filled to its share of its
    capacity, labelled with the share and kg / capacity. Small outer tanks are labelled
    behind the wing"""
    parts = [_aircraft()]
    labels = []
    names = tank_names(tanks)
    for side_name, side in (("L", -1), ("R", 1)):
        on_side = sorted(
            (t for t in tanks if t.side == side_name), key=lambda t: abs(t.x)
        )
        for t, (x0, x1) in zip(on_side, _wing_spans(len(on_side))):
            kg, share = _share(t, contents)
            parts.append(_tank(side * x0, side * x1, share))
            mid = (x0 + x1) / 2
            if names[t.index].endswith("outer"):
                y = _te(mid) + 1.6
            else:
                y = sum(_spars(mid)) / 2
            labels.append(_labels(side * mid, y, kg, t.capacity_kg, share))
    centre = [t for t in tanks if t.side == "C"]
    for t in centre[:1]:
        kg, share = _share(t, contents)
        inset = BODY_HALF_M - 0.2
        parts.append(_tank(-inset, inset, share))
        labels.append(
            _labels(0, sum(_spars(BODY_HALF_M)) / 2, kg, t.capacity_kg, share)
        )
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 {CROP_TOP} {WIDTH} {HEIGHT}" '
        f'width="{WIDTH}" height="{HEIGHT}" role="img"><title>Fuel tanks</title>'
        f"{''.join(parts)}{''.join(labels)}</svg>"
    )
