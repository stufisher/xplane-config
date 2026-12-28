"""The details of an airport's METAR, for a popup on the map."""

from datetime import datetime
from html import escape

from metar.Metar import Metar

from ..charts.airport_diagram import SOFT_SURFACES
from ..core.weather import challenge
from ..core.weather import is_wet
from ..core.weather import metar_qnh
from ..core.weather import metar_temp
from ..core.weather import metar_wind
from ..planner.generate import ApproachClass
from ..planner.generate import Generator
from ..planner.generate import classify_approach
from ..planner.generate_view import approach_colour
from ..planner.generate_view import severity_colour
from ..route.divert import RunwayEnd
from ..route.divert import landing
from ..route.divert import runway_ends
from ..takeoff.airframe import a20n
from ..ui.text import wind_text


def ceiling_text(metar: Metar) -> str:
    """The lowest broken or overcast layer or vertical visibility, e.g.
    "BKN 1,200 ft"; "none" without one"""
    layers = [
        (height.value("FT"), cover)
        for cover, height, _ in metar.sky
        if cover in ("BKN", "OVC", "VV") and height is not None
    ]
    if not layers:
        return "none"
    height, cover = min(layers)
    return f"{cover} {height:,.0f} ft"


def age_text(metar: Metar, now: datetime) -> str:
    """e.g. "14:20Z, 12 min ago" """
    minutes = max(0, round((now - metar.time).total_seconds() / 60))
    return f"{metar.time:%H:%M}Z, {minutes} min ago"


def temperature_text(metar: Metar) -> str:
    """e.g. "8°C, dew point 3°C"; "" without one"""
    temp = metar_temp(metar)
    if temp is None:
        return ""
    dew = f", dew point {metar.dewpt.value('C'):.0f}°C" if metar.dewpt else ""
    return f"{temp:.0f}°C{dew}"


def airport_text(info: dict) -> str:
    """The size and service of an airports-py record, e.g. "Medium airport,
    scheduled flights"; "" for an unknown airport"""
    if not info.get("type"):
        return ""
    size = info["type"].replace("_", " ").capitalize()
    scheduled = info.get("scheduled_service") == "TRUE"
    return f"{size}, {'scheduled' if scheduled else 'no scheduled'} flights"


def lands_a320(runway: RunwayEnd, metar: Metar | None) -> bool:
    """Whether an A320 at maximum landing weight stops on the runway with LO or
    MED autobrake in the METAR's weather, or dry and calm without one"""
    _, brake = landing(
        a20n,
        a20n.mlw,
        metar_wind(metar),
        runway,
        is_wet(metar),
        oat_c=metar_temp(metar),
    )
    return bool(brake.mode)


def runway_lines(icao: str, metar: Metar | None, generator: Generator) -> str:
    """HTML of each runway once, longest first, e.g. "09L/27R 8,202 ft asphalt",
    with a green landing aircraft when it is paved and an A320 can land on either
    end"""
    ends = generator.runway_ends(icao)
    runways = {}
    for end in runway_ends(generator, icao):
        index = ends[end.name.removeprefix("RW")].rwy_idx
        runways.setdefault(index, []).append(end)
    lines = []
    for pair in sorted(runways.values(), key=lambda p: p[0].length_ft, reverse=True):
        names = [end.name.removeprefix("RW") for end in pair]
        surface = generator.runway_surface(icao, names[0])
        paved = ends[names[0]].surface not in SOFT_SURFACES
        text = f"{'/'.join(names)} {pair[0].length_ft:,} ft {surface or ''}".strip()
        ok = paved and any(lands_a320(end, metar) for end in pair)
        icon = (
            ' <i class="material-icons a320-ok" title="OK for A320 landing">'
            "flight_land</i>"
        )
        lines.append(escape(text) + (icon if ok else ""))
    return "<br>".join(lines)


def approach_lines(icao: str, generator: Generator) -> str:
    """HTML of the approach types to each runway end, preferred first and
    coloured by tier, e.g. "26 ILS CAT III, RNAV"; "Visual" for an airport
    without procedures"""

    def coloured(approach: ApproachClass) -> str:
        colour = approach_colour(approach.tier)
        return f'<span style="color: {colour}">{escape(approach.kind)}</span>'

    lines = []
    for runway, approaches in generator.runway_approaches(icao).items():
        kinds = dict.fromkeys(coloured(approach) for _, approach in approaches)
        lines.append(f"{escape(runway.removeprefix('RW'))} {', '.join(kinds)}")
    return "<br>".join(lines) or coloured(classify_approach(None, {}))


def table(fields: dict[str, str]) -> str:
    """HTML table of label -> HTML, leaving out the empty ones"""
    rows = "".join(
        f"<tr><td>{label}</td><td>{html}</td></tr>"
        for label, html in fields.items()
        if html
    )
    return f"<table>{rows}</table>"


def pick_buttons(icao: str, event: str) -> str:
    """HTML buttons that emit event with "dep" or "arr" and the ICAO"""
    return "".join(
        f"<button onclick=\"emitEvent('{event}', '{end}', '{escape(icao)}')\">"
        f"{label}</button>"
        for end, label in (("dep", "Set departure"), ("arr", "Set arrival"))
    )


def metar_popup(
    icao: str,
    metar: Metar | None,
    generator: Generator,
    now: datetime,
    charts: str,
    pick_event: str | None = None,
) -> str:
    """HTML of the airport, its size, runways and approaches, and its METAR,
    with a link to its charts at the URL charts, and pick_buttons for pick_event
    unless None; reads apt.dat and the navdata, so it runs off the UI thread"""
    sim = (generator.sim_airports or {}).get(icao)
    name, city = sim[3:5] if sim else ("", generator.board(icao)[1])
    # Many airports are named after their city
    place = [name] if city.lower() in name.lower() else [name, city]
    title = f"<b>{escape(icao)}</b> {escape(' · '.join(filter(None, place)))}"
    link = f'<a href="{escape(charts)}">Charts</a>'
    if pick_event:
        link = f'<div class="metar-links">{pick_buttons(icao, pick_event)}{link}</div>'
    airport = {
        "Airport": escape(airport_text(generator.airports.get(icao, {}))),
        "Runways": runway_lines(icao, metar, generator),
        "Approaches": approach_lines(icao, generator),
    }
    if metar is None:
        return f"<div>{title}</div><div>No current METAR</div>{table(airport)}{link}"

    headings = [
        generator.runway_heading(icao, runway) for runway in generator.runway_ends(icao)
    ]
    wx = challenge(metar, headings)
    qnh = metar_qnh(metar)
    fields = {
        "Wind": wind_text(metar),
        "Visibility": metar.visibility(),
        "Ceiling": ceiling_text(metar),
        "Weather": metar.present_weather(),
        "Temperature": temperature_text(metar),
        "QNH": f"{qnh:.0f} hPa" if qnh else "",
        "Reported": age_text(metar, now),
    }
    details = airport | {label: escape(text) for label, text in fields.items()}
    return (
        f"<div>{title}</div>"
        f'<div style="color: {severity_colour(wx.score)}">{escape(wx.summary)}</div>'
        f"{table(details)}"
        f'<div class="metar-raw">{escape(metar.code)}</div>{link}'
    )
