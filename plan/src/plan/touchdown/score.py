from html import escape

from ..approach.view import approach_detail_html
from ..approach.view import approach_part
from ..log.store import Gate
from ..log.store import Touchdown
from ..ui.style import BETTER_COLOUR
from ..ui.style import WORSE_COLOUR
from ..ui.style import coloured
from . import scoring
from .grades import share_grade
from .scoring import compare


def _change_arrow(change: tuple[int, int] | None) -> str:
    """▲/▼ for which way a value moved, green when better, red when worse"""
    if not change or not change[0]:
        return ""
    direction, quality = change
    colour = (
        BETTER_COLOUR if quality > 0 else WORSE_COLOUR if quality < 0 else "inherit"
    )
    return f' <span style="color: {colour}">{"▲" if direction > 0 else "▼"}</span>'


def landing_detail_html(
    touchdown: Touchdown,
    previous: Touchdown | None,
    gates: list[Gate] | None = None,
    headline: bool = True,
) -> str:
    """Score breakdown for the landing popup: each part's value and points,
    with arrows for which way the value moved since the previous landing,
    green when better and red when worse; then groundspeed against Vapp,
    and the approach gates, which aren't scored. headline: the score is
    above them"""
    changes = compare(previous, touchdown) if previous else {}
    before = (
        {name: points for name, points, _ in scoring.parts(previous)}
        if previous
        else {}
    )
    measured = {
        "Float": lambda t: round(t.float_s, 1),
        "Flare": lambda t: round(abs(t.flare_q), 1),
        "Nose lowering": lambda t: round(abs(t.nose_rate), 1),
    }
    keys = {
        "Touchdown rate": "vs",
        "Peak G": "g",
        "Touchdown point": "point",
        "Centreline": "centre",
        "Crab": "crab",
    }
    values = {
        "Touchdown rate": f"{touchdown.vs_fpm:.0f} fpm",
        "Peak G": f"{touchdown.g:.2f} g",
        "Float": f"{touchdown.float_s:.1f} s",
        "Flare": f"{scoring.flare(touchdown)[0]} ({touchdown.flare_q:+.1f}°/s)",
        "Nose lowering": f"{abs(touchdown.nose_rate):.1f}°/s",
    }
    if touchdown.runway:
        values["Touchdown point"] = (
            f"RW{touchdown.runway} {scoring.point_text(touchdown)}"
        )
        values["Centreline"] = scoring.centre_text(touchdown)
    if touchdown.crab is not None:
        values["Crab"] = scoring.crab_text(touchdown)
    cell = 'style="padding: 2px 8px"'
    rows = []
    for name, points, out_of in scoring.parts(touchdown):
        if name in keys:
            change = changes.get(keys[name])
        elif previous:
            # Which way the value moved; better or worse by its points
            old, new = measured[name](previous), measured[name](touchdown)
            gained = round(points) - round(before[name])
            change = ((new > old) - (new < old), (gained > 0) - (gained < 0))
        else:
            change = None
        rows.append(
            f"<tr><td {cell}>{name}</td>"
            f"<td {cell}>{escape(values[name])}{_change_arrow(change)}</td>"
            f'<td {cell} align="right">'
            f"{coloured(f'{points:.0f}/{out_of}', share_grade(points, out_of))}</td></tr>"
        )
    if touchdown.groundspeed_kt is not None:
        # Not scored: the wind moves groundspeed away from Vapp
        gs = f"{touchdown.groundspeed_kt:.0f} kt"
        if touchdown.vapp:
            gs += f" (Vapp {touchdown.vapp:.0f}, {touchdown.groundspeed_kt - touchdown.vapp:+.0f}"
            if touchdown.headwind:
                wind = "headwind" if touchdown.headwind > 0 else "tailwind"
                gs += f", {abs(touchdown.headwind):.0f} kt {wind}"
            gs += ")"
        rows.append(
            f"<tr><td {cell}>Groundspeed</td><td {cell}>{gs}</td><td {cell}></td></tr>"
        )
    score_change = changes.get("score")
    head = (
        f'<div style="font-size: 1.6em; font-weight: bold">'
        f"{coloured(f'{touchdown.score}/100 {scoring.rating(touchdown)}', scoring.score_grade(touchdown))}"
        f"{_change_arrow(score_change)}</div>"
    )
    extras = []
    if touchdown.pitch is not None:
        extras.append(f"Pitch {touchdown.pitch:.1f}°")
    if touchdown.bank is not None:
        extras.append(f"Bank {touchdown.bank:+.1f}°")
    if touchdown.bounces:
        extras.append(scoring.bounces_text(touchdown))
    if scoring.wind_text(touchdown):
        extras.append(f"Wind {scoring.wind_text(touchdown)}")
    return (
        f"{head if headline else ''}<table>{''.join(rows)}</table>"
        f"<div>At touchdown: {' · '.join(extras)}</div>"
        f"{approach_detail_html(gates or [])}"
    )


def landing_html(
    touchdown: Touchdown, previous: Touchdown | None, gates: list[Gate] | None = None
) -> str:
    """The landing line, each part coloured by its own grade, green good to
    red bad, with an arrow for which way it moved since the previous landing,
    green when better and red when worse; then whether the last approach's
    gates were stable"""

    changes = compare(previous, touchdown) if previous else {}

    def arrow(key: str):
        return _change_arrow(changes.get(key))

    parts = [
        coloured(f"<b>{touchdown.score}/100</b>", scoring.score_grade(touchdown))
        + arrow("score"),
        coloured(
            f"{touchdown.vs_fpm:.0f} fpm {scoring.grade(touchdown)}",
            scoring.vs_grade(touchdown),
        )
        + arrow("vs"),
        coloured(f"{touchdown.g:.2f} g", scoring.g_grade(touchdown)) + arrow("g"),
    ]
    if touchdown.bounces:
        parts.append(scoring.bounces_text(touchdown))
    if touchdown.runway:
        point = coloured(scoring.point_text(touchdown), scoring.point_grade(touchdown))
        centre = coloured(
            scoring.centre_text(touchdown), scoring.centre_grade(touchdown)
        )
        parts.append(
            f"{escape(touchdown.icao)} RW{escape(touchdown.runway)} {point}{arrow('point')}, "
            f"{centre}{arrow('centre')}"
        )
    approach = approach_part(gates or [])
    if approach:
        parts.append(approach)
    return "Landing: " + " · ".join(parts)
