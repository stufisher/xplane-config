import math

from metar.Datatypes import direction as Direction
from metar.Metar import Metar

from ..core.cifp import with_transition
from ..core.fms import FMSPlan
from ..core.weather import Wind


def weather_text(metar: Metar) -> str:
    """Format a METAR for display; temp and press are absent from some reports."""
    parts = [
        metar.temp.string("C") if metar.temp else None,
        wind_text(metar),
        metar.visibility(),
        metar.press.string("mb") if metar.press else None,
        metar.present_weather(),
    ]
    return ", ".join(part for part in parts if part)


def _degrees(direction: Direction) -> str:
    return f"{direction.value():03.0f}°"


def wind_text(metar: Metar, units: str = "KT") -> str:
    """Wind as python-metar words it, with directions in degrees, e.g.
    "010° at 6 knots, varying 360°-070°" """
    if metar.wind_speed is None:
        return "missing"
    if metar.wind_speed.value() == 0.0:
        return "calm"
    speed = metar.wind_speed.string(units)
    text = (
        f"{_degrees(metar.wind_dir)} at {speed}"
        if metar.wind_dir
        else f"variable at {speed}"
    )
    if metar.wind_gust:
        text += f", gusting to {metar.wind_gust.string(units)}"
    if metar.wind_dir_from and metar.wind_dir_to:
        text += (
            f", varying {_degrees(metar.wind_dir_from)}-{_degrees(metar.wind_dir_to)}"
        )
    return text


def plan_detail(
    plan: FMSPlan,
) -> tuple[tuple[str, str, str], tuple[str, str, str, str]]:
    """Departure line as label, runway and SID, and arrival line as STAR,
    approach, runway and end, so each can carry a link or tooltip; each in the
    order it is flown, a transition as NAME.TRANS"""

    dep = ("DEP", plan.DEPRWY or "-", with_transition(plan.SID, plan.SIDTRANS) or "-")
    arr = (
        with_transition(plan.STAR, plan.STARTRANS) or "-",
        with_transition(plan.APP, plan.APPTRANS) or "-",
        plan.DESRWY or "-",
        "",
    )
    return dep, arr


def wind_heading(
    track_mag: float, wind: Wind | None, variation: float, airspeed_kt: float | None
):
    """Heading to hold a magnetic track in a (direction true, speed kt) wind,
    None without a wind or speed"""
    if not wind or wind[0] is None or not airspeed_kt or airspeed_kt < 50:
        return None
    wind_mag = wind[0] + variation
    ratio = wind[1] * math.sin(math.radians(wind_mag - track_mag)) / airspeed_kt
    return (track_mag + math.degrees(math.asin(max(-1.0, min(1.0, ratio))))) % 360


def track_text(
    track_mag: float, wind: Wind | None, variation: float, airspeed_kt: float | None
):
    """e.g. "TRK 136° (H 129°)": the track to fly in TRK mode, and the
    heading for it in HDG mode"""
    heading = wind_heading(track_mag, wind, variation, airspeed_kt)
    hdg = f" (H{heading:03.0f}°)" if heading is not None else ""
    return f"{track_mag:03.0f}°{hdg}"


def arrival_fields(plan: FMSPlan):
    return (plan.DESRWY, plan.APP, plan.APPTRANS, plan.STAR, plan.STARTRANS)


def route_fields(plan: FMSPlan):
    """The departure and arrival choices a plan copy can change"""
    return (plan.DEPRWY, plan.SID, plan.SIDTRANS) + arrival_fields(plan)
