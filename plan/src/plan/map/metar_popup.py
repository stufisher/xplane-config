"""The details of an airport's METAR, for a popup on the map."""

from datetime import datetime
from html import escape

from metar.Metar import Metar

from ..core.weather import challenge
from ..core.weather import metar_qnh
from ..core.weather import metar_temp
from ..planner.generate import Generator
from ..planner.generate_view import severity_colour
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
    """HTML of the airport and its METAR, with a link to its charts at the URL
    charts, and pick_buttons for pick_event unless None; reads its runways from apt.dat, so it runs off the UI thread"""
    sim = (generator.sim_airports or {}).get(icao)
    name, city = sim[3:5] if sim else ("", generator.board(icao)[1])
    # Many airports are named after their city
    place = [name] if city.lower() in name.lower() else [name, city]
    title = f"<b>{escape(icao)}</b> {escape(' · '.join(filter(None, place)))}"
    link = f'<a href="{escape(charts)}">Charts</a>'
    if pick_event:
        link = f'<div class="metar-links">{pick_buttons(icao, pick_event)}{link}</div>'
    if metar is None:
        return f"<div>{title}</div><div>No current METAR</div>{link}"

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
    rows = "".join(
        f"<tr><td>{label}</td><td>{escape(text)}</td></tr>"
        for label, text in fields.items()
        if text
    )
    return (
        f"<div>{title}</div>"
        f'<div style="color: {severity_colour(wx.score)}">{escape(wx.summary)}</div>'
        f"<table>{rows}</table>"
        f'<div class="metar-raw">{escape(metar.code)}</div>{link}'
    )
