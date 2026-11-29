"""SVG plot of the arrival runway, landing distances and wind"""

from html import escape

from .generate_view import BRAKE_COLOURS, PlannedLanding
from .to.view import (
    INK,
    MUTED,
    RWY_CENTER,
    RWY_LEFT,
    RWY_TOP,
    RWY_WIDTH,
    SOCK_REACH,
    SURFACE,
    WIDTH,
    WIND_X,
    WIND_Y,
    _text,
    _threshold,
    _windsock,
    opposite_runway,
    wind_components,
)

CRITICAL = BRAKE_COLOURS[""]
# Shorter than the takeoff plot so the popup fits with its controls
HEIGHT = 400
RWY_BOTTOM = HEIGHT - 20
# Wind label, then the landing figures, below the windsock
WIND_LABEL_Y = WIND_Y + SOCK_REACH + 20
SUMMARY_Y = WIND_LABEL_Y + 26
SUMMARY_STEP = 21
# Distance labels sit right of the runway, clear of its edge
LABEL_X = RWY_LEFT + RWY_WIDTH + 14


def _runway(planned: PlannedLanding) -> str:
    """Runway drawn with the landing threshold at the bottom, each autobrake's
    stopping point measured from it"""
    name = planned.runway.name.removeprefix("RW")
    length = planned.runway.length_ft
    length_px = RWY_BOTTOM - RWY_TOP
    parts = [
        f'<rect x="{RWY_LEFT}" y="{RWY_TOP}" width="{RWY_WIDTH}" height="{length_px}" '
        f'fill="{SURFACE}" stroke="{INK}" stroke-width="1.5"/>',
        _threshold(RWY_BOTTOM - 36),
        _threshold(RWY_TOP + 8),
        f'<line x1="{RWY_CENTER}" y1="{RWY_TOP + 90}" x2="{RWY_CENTER}" '
        f'y2="{RWY_BOTTOM - 90}" stroke="{INK}" stroke-width="2" stroke-dasharray="14 10"/>',
        _text(RWY_CENTER, RWY_BOTTOM - 50, name, 22, anchor="middle", weight="bold"),
        _text(
            RWY_CENTER,
            RWY_TOP + 50,
            opposite_runway(name),
            22,
            anchor="middle",
            weight="bold",
            extra=f'transform="rotate(180 {RWY_CENTER} {RWY_TOP + 43})"',
        ),
        _text(
            RWY_LEFT - 12,
            (RWY_TOP + RWY_BOTTOM) / 2,
            f"{length:,} ft",
            12,
            MUTED,
            anchor="middle",
            extra=f'transform="rotate(-90 {RWY_LEFT - 12} {(RWY_TOP + RWY_BOTTOM) / 2})"',
        ),
    ]
    last_label_y = None
    # MED first: it stops sooner, so its label sits lower on the runway
    for mode in ("MED", "LO"):
        needed = planned.distances_ft[mode]
        fits = needed <= length
        y = RWY_BOTTOM - length_px * min(needed / length if length else 1, 1)
        colour = BRAKE_COLOURS[mode] if fits else CRITICAL
        chosen = mode == planned.brake.mode
        # The chosen mode solid and thicker, the other dashed
        style = 'stroke-width="4"' if chosen else 'stroke-width="2" stroke-dasharray="6 4"'
        parts.append(
            f'<line x1="{RWY_LEFT - 6}" y1="{y:.1f}" x2="{RWY_LEFT + RWY_WIDTH + 6}" '
            f'y2="{y:.1f}" stroke="{colour}" {style} stroke-linecap="round"/>'
        )
        label_y = y + 16
        # Keep the two labels apart when the distances are close
        if last_label_y is not None and last_label_y - label_y < 18:
            label_y = last_label_y - 18
        last_label_y = label_y
        text = f"{mode} {needed:,.0f} ft" + ("" if fits else " beyond the end")
        parts.append(
            _text(LABEL_X, label_y, text, 12, colour, weight="bold" if chosen else "normal")
        )
    return "".join(parts)


def _wind(planned: PlannedLanding) -> str:
    parts = []
    wind = planned.wind
    if wind is None:
        label = "Calm"
    elif wind[0] is None:
        label = f"VRB {wind[1]:.0f} kt"
    else:
        parts.append(_windsock(wind[0] - planned.runway.heading_true))
        label = f"{wind[0]:03.0f}° {wind[1]:.0f} kt"
    parts.append(_text(WIND_X, WIND_LABEL_Y, label, 13, anchor="middle"))
    return "".join(parts)


def _summary(planned: PlannedLanding, ldg_flap_3: bool) -> str:
    s = planned.speeds
    lines = [
        (f"{'Headwind' if s.headwind >= 0 else 'Tailwind'} {abs(s.headwind):.0f} kt", INK)
    ]
    if planned.wind and planned.wind[0] is not None:
        _, cross = wind_components(planned.wind[0], planned.wind[1], planned.runway.heading_true)
        side = f" from {'right' if cross > 0 else 'left'}" if round(cross) else ""
        lines.append((f"Crosswind {abs(cross):.0f} kt{side}", INK))
    lines += [
        (f"VAPP {s.vapp:.0f}  VLS {s.vls:.0f}", INK),
        (f"CONF {s.conf} · {s.weight_kg / 1000:.1f} t", INK),
        (f"LDG FLAP 3 {'ON' if ldg_flap_3 else 'OFF'}", INK if ldg_flap_3 else MUTED),
        ("Wet runway" if planned.wet else "Dry runway", INK),
    ]
    if planned.oat_c is not None:
        lines.append((f"OAT {planned.oat_c:.0f}°C", INK))
    mode = planned.brake.mode
    lines.append(
        (f"AUTO BRK [{mode}]" if mode else "Too long for LO or MED", BRAKE_COLOURS[mode])
    )
    margin = planned.runway.length_ft - planned.brake.needed_ft
    if mode:
        lines.append((f"Margin {margin:,.0f} ft", MUTED))
    y = SUMMARY_Y
    out = []
    for content, fill in lines:
        out.append(_text(WIND_X, y, content, 13, fill, anchor="middle"))
        y += SUMMARY_STEP
    return "".join(out)


def landing_svg(planned: PlannedLanding, ldg_flap_3: bool) -> str:
    """Runway with each autobrake's landing distance, plus a runway relative
    windsock and the landing figures"""
    title = f"{planned.icao} runway {planned.runway.name} landing and wind"
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {WIDTH} {HEIGHT}" '
        f'width="{WIDTH}" height="{HEIGHT}" role="img">'
        f"<title>{escape(title)}</title>"
        f"{_runway(planned)}{_wind(planned)}{_summary(planned, ldg_flap_3)}"
        "</svg>"
    )
