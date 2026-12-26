from typing import TYPE_CHECKING
from typing import Callable

from metar.Metar import Metar
from nicegui import ui

from ..core.plan import Plan
from ..core.types import MetarLookup
from ..core.weather import HAZARD_ICONS
from ..core.weather import challenge
from ..core.weather import is_wet
from ..planner.generate import Generator
from ..planner.generate_view import severity_colour
from ..route.divert import DivertTarget
from ..ui.text import weather_text
from ..ui.widgets import Col
from ..ui.widgets import Row

if TYPE_CHECKING:
    from .in_use import RouteInUse


def metar_summary(
    metar: Metar | None, heading_true: float | None
) -> tuple[str, str, str]:
    """(hazard icons, text led by the hazard notes, colour by how hard it
    is) for a METAR on a runway's true heading, None for no runway"""
    wx = challenge(metar, [] if heading_true is None else [heading_true])
    icon = wx.icon
    # Wet runway, unless the rain icon already shows it
    if is_wet(metar) and wx.icon != HAZARD_ICONS["rain"]:
        icon = f"💧{icon}"
    text = " · ".join(filter(None, [wx.notes, weather_text(metar)]))
    return icon, text, severity_colour(wx.score)


class WeatherBoxes:
    """Departure and arrival METARs, the arrival the diversion's while
    diverting"""

    def __init__(
        self,
        plan: Plan,
        generator: Generator,
        in_use: "RouteInUse",
        metar: MetarLookup,
        divert_target: Callable[[], DivertTarget | None],
    ):
        self._plan = plan
        self._generator = generator
        self._in_use = in_use
        self._metar = metar
        self._divert_target = divert_target
        self._dep_time = self._dep_icons = self._dep_weather = None
        self._des_time = self._des_icons = self._des_weather = None

    def build(self):
        # Top aligned so a wrapping METAR doesn't push the other side down
        with Row().classes("items-start"):
            with Col(gap=0).classes("justify-start"):
                with Row().classes("items-center").style("flex: none"):
                    ui.icon("flight_takeoff").classes("text-2xl")
                    self._dep_time = ui.label("--:--")
                    self._dep_icons = ui.label("").classes("ml-auto")
                self._dep_weather = ui.markdown("-4c mist 1016mb")

            with Col(gap=0).classes("justify-start"):
                with Row().classes("items-center").style("flex: none"):
                    ui.icon("flight_land").classes("text-2xl")
                    self._des_time = ui.label("--:--")
                    self._des_icons = ui.label("").classes("ml-auto")
                self._des_weather = ui.markdown("6c hail 999mb")

    def update(self):
        # While diverting the arrival side shows the diversion airport
        if self._divert_target():
            icao, _, runway = self._divert_target()
            self._show_arrival_weather(icao, self._metar(icao), runway.name)
        if not self._plan.current:
            return
        if self._plan.weather_dep:
            self._dep_time.set_text(
                f"{self._plan.current.ADEP} {self._plan.weather_dep.time:%H:%M}"
            )
            self._show_weather(
                self._dep_weather,
                self._dep_icons,
                self._plan.weather_dep,
                self._plan.current.ADEP,
                self._plan.current.DEPRWY,
            )
        else:
            self._dep_time.set_text(f"{self._plan.current.ADEP} --:--")
            self._dep_weather.content = "N/A"
            self._dep_icons.set_text("")
        if not self._divert_target() and not self._plan.current.ADES:
            self._des_time.set_text("No destination")
            self._des_weather.content = ""
            self._des_icons.set_text("")
        elif not self._divert_target():
            self._show_arrival_weather(
                self._plan.current.ADES,
                self._plan.weather_des,
                self._in_use.arrival().DESRWY,
            )

    def _show_arrival_weather(self, icao: str, metar: Metar | None, runway: str | None):
        if metar:
            self._des_time.set_text(f"{icao} {metar.time:%H:%M}")
            self._show_weather(self._des_weather, self._des_icons, metar, icao, runway)
        else:
            self._des_time.set_text(f"{icao} --:--")
            self._des_weather.content = "N/A"
            self._des_icons.set_text("")
            self._des_weather.style("color: inherit")

    def _show_weather(
        self,
        element: ui.markdown,
        icons: ui.label,
        metar: Metar,
        icao: str,
        runway: str | None,
    ):
        """METAR text led by the hazard notes, coloured by how hard it is; the
        hazard icons sit on the airport/time line"""
        heading = self._generator.runway_heading(icao, runway) if runway else None
        icon, text, colour = metar_summary(metar, heading)
        icons.set_text(icon)
        icons.style(f"color: {colour}")
        element.content = text
        element.style(f"color: {colour}")
