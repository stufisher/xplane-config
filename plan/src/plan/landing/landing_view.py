"""SVG plot of the arrival runway, landing distances and wind"""

from html import escape

from ..core.weather import wind_components
from ..log.store import Touchdown
from ..planner.generate_view import BRAKE_COLOURS
from ..planner.generate_view import PlannedLanding
from ..takeoff.view import INK
from ..takeoff.view import MUTED
from ..takeoff.view import RWY_CENTER
from ..takeoff.view import RWY_LEFT
from ..takeoff.view import RWY_TOP
from ..takeoff.view import RWY_WIDTH
from ..takeoff.view import SOCK_REACH
from ..takeoff.view import WIDTH
from ..takeoff.view import WIND_X
from ..takeoff.view import WIND_Y
from ..takeoff.view import _text
from ..takeoff.view import _windsock
from ..takeoff.view import runway_drawing
from ..touchdown import scoring
from ..touchdown.scoring import TDZ_FT

CRITICAL = BRAKE_COLOURS[""]
# Landing grade colours: smooth, firm and hard
LANDING_COLOURS = {"smooth": "#4caf50", "firm": "#ffc107", "hard": "#f44336"}
# Runway width the drawing stands for, so the centreline offset is to scale, ft
RUNWAY_WIDTH_FT = 150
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
    parts = [runway_drawing(name, length, RWY_BOTTOM)]
    last_label_y = None
    # MED first: it stops sooner, so its label sits lower on the runway
    for mode in ("MED", "LO"):
        needed = planned.distances_ft[mode]
        fits = needed <= length
        y = RWY_BOTTOM - length_px * min(needed / length if length else 1, 1)
        colour = BRAKE_COLOURS[mode] if fits else CRITICAL
        chosen = mode == planned.brake.mode
        # The chosen mode solid and thicker, the other dashed
        style = (
            'stroke-width="4"' if chosen else 'stroke-width="2" stroke-dasharray="6 4"'
        )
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
            _text(
                LABEL_X,
                label_y,
                text,
                12,
                colour,
                weight="bold" if chosen else "normal",
            )
        )
    return "".join(parts)


def on_runway(touchdown: Touchdown, planned: PlannedLanding) -> bool:
    """True when the touchdown was on the drawn runway"""
    return (
        touchdown.icao == planned.icao
        and touchdown.runway is not None
        and f"RW{touchdown.runway}" == planned.runway.name
    )


def _touchdown(touchdown: Touchdown, planned: PlannedLanding) -> str:
    """Touchdown zone shaded beside the runway and the touchdown point,
    coloured by the landing grade"""
    length = planned.runway.length_ft
    length_px = RWY_BOTTOM - RWY_TOP
    tdz_y = RWY_BOTTOM - length_px * min(TDZ_FT / length, 1)
    colour = LANDING_COLOURS[scoring.grade(touchdown)]
    y = RWY_BOTTOM - length_px * min(max(touchdown.past_threshold_ft / length, 0), 1)
    offset = max(min(touchdown.off_centre_ft / RUNWAY_WIDTH_FT, 0.5), -0.5)
    x = RWY_CENTER + offset * RWY_WIDTH
    return (
        f'<rect x="{RWY_LEFT - 4}" y="{tdz_y:.1f}" width="3" height="{RWY_BOTTOM - tdz_y:.1f}" '
        f'fill="{MUTED}"/>'
        f'<circle cx="{x:.1f}" cy="{y:.1f}" r="6" fill="none" stroke="{colour}" stroke-width="3"/>'
        f'<circle cx="{x:.1f}" cy="{y:.1f}" r="2" fill="{colour}"/>'
    )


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
        (
            f"{'Headwind' if s.headwind >= 0 else 'Tailwind'} {abs(s.headwind):.0f} kt",
            INK,
        )
    ]
    if planned.wind and planned.wind[0] is not None:
        _, cross = wind_components(planned.wind, planned.runway.heading_true)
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
    margin = planned.runway.length_ft - planned.brake.needed_ft
    short = f"Too short for LO/MED ({-margin:,.0f}ft)"
    lines.append((f"AUTO BRK [{mode}]" if mode else short, BRAKE_COLOURS[mode]))
    if mode:
        lines.append((f"Margin {margin:,.0f} ft", MUTED))
    y = SUMMARY_Y
    out = []
    for content, fill in lines:
        out.append(_text(WIND_X, y, content, 13, fill, anchor="middle"))
        y += SUMMARY_STEP
    return "".join(out)


def landing_svg(
    planned: PlannedLanding, ldg_flap_3: bool, touchdown: Touchdown | None = None
) -> str:
    """Runway with each autobrake's landing distance, plus a runway relative
    windsock and the landing figures; the last touchdown, when it was on this
    runway, is marked on it"""
    if touchdown and not on_runway(touchdown, planned):
        touchdown = None
    title = f"{planned.icao} runway {planned.runway.name} landing and wind"
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {WIDTH} {HEIGHT}" '
        f'width="{WIDTH}" height="{HEIGHT}" role="img">'
        f"<title>{escape(title)}</title>"
        f"{_runway(planned)}{_touchdown(touchdown, planned) if touchdown else ''}"
        f"{_wind(planned)}{_summary(planned, ldg_flap_3)}"
        "</svg>"
    )
