from datetime import datetime
import json
from typing import Callable

from nicegui import run, ui

from ..core.forecast import Forecast, Storms
from .metar_dots import DOT_COLOURS, MetarDots
from .route_map import remove_layers
from .weather_tiles import CB_COLOURS, MAX_ZOOM, RAIN_COLOURS, SNOW_COLOURS, PrecipMap, WeatherTiles

OFF, PRECIP = "off", "precip"
LAYERS = {OFF: "Off", PRECIP: "Precip + CB"}
TILE_OPTIONS = {
    # Left out of the style that inverts the background map
    "className": "weather-tiles",
    # Above the background map, in the pane under the route
    "zIndex": 2,
    "maxZoom": MAX_ZOOM,
}
SCALE_BLOCK_PX = 28
# Map zoom from which airports reporting no precipitation or CB have a dot too
HOLLOW_ZOOM = 7
# Over the map, above Leaflet's own controls
OVER_MAP = "position: absolute; z-index: 1000"
# Just below the zoom buttons, lined up with them
BUTTON_STYLE = f"{OVER_MAP}; left: 10px; top: 84px; width: 34px; height: 34px; min-height: 0"
# Black as the zoom buttons, and dark teal while a layer is on
BUTTON_OFF, BUTTON_ON = "black", "primary"


def forecast_text(forecast: PrecipMap, now: datetime) -> str:
    """e.g. "Forecast 19:30Z (12Z run)", dated when not for today"""
    date = "" if forecast.valid.date() == now.date() else f"{forecast.valid:%d %b} "
    runs = "/".join(f"{run:%H}Z" for run in forecast.runs)
    return f"Forecast {date}{forecast.valid:%H:%M}Z ({runs} run)"


def scale_bar(title: str, colours, factor=1) -> str:
    """Colour blocks with the limit each starts from under its left edge"""
    blocks = "".join(
        f'<div style="width: {SCALE_BLOCK_PX}px">'
        f'<div style="height: 8px; background: rgb({r}, {g}, {b})"></div>{limit * factor:g}</div>'
        for limit, r, g, b, _ in colours
    )
    return f'<div>{title}<div style="display: flex">{blocks}</div></div>'


class WeatherLayer:
    """Forecast weather on the map, chosen from the layers button's menu"""

    def __init__(
        self,
        tiles: WeatherTiles,
        precipitation: Callable[[], Forecast | None],
        temperature: Callable[[], Forecast | None],
        storms: Callable[[], Storms | None],
        now: Callable[[], datetime],
        dots: MetarDots,
        reports: Callable[[], list],
    ):
        self._tiles = tiles
        self._precipitation = precipitation
        self._temperature = temperature
        self._storms = storms
        self._now = now
        self._dots = dots
        # [((lat, lon), parsed METAR)] of every airport reporting
        self._reports = reports
        self._choice = OFF
        self._leaflet = None
        self._button = None
        self._key = None
        self._time = None
        self._scale = None
        self._layers = []
        # Version of the forecast on the map, None without one
        self._version = None
        # Address of the METAR dots on the map, None without them
        self._dots_url = None

    def _build_button(self):
        self._choice = OFF
        self._button = ui.button(icon="layers", color=BUTTON_OFF).style(BUTTON_STYLE)
        self._button.props("dense text-color=grey-4")
        self._button.tooltip("Weather on the map")
        with self._button, ui.menu() as menu:

            async def choose(e):
                menu.close()
                self._choice = e.value
                self._button.set_background_color(BUTTON_OFF if e.value == OFF else BUTTON_ON)
                await self.update()

            ui.radio(LAYERS, value=self._choice, on_change=choose).classes("pr-3")

    def build(self, leaflet: ui.leaflet):
        """The layers button, and the forecast's time and scale above the
        map's credits"""
        self._leaflet = leaflet
        self._layers = []
        self._version = None
        self._dots_url = None
        # The dots are not among the map's saved layers, so they are drawn
        # again each time it initialises
        leaflet.on("init", self._draw_dots)
        self._build_button()
        with ui.element("div").classes("left-2 bottom-6 px-2 py-1 rounded text-xs").style(
            f"{OVER_MAP}; pointer-events: none; background: #1d1d1dd9; color: #eee"
        ) as self._key:
            self._time = ui.label()
            self._scale = ui.html(
                scale_bar("Rain, mm/h", RAIN_COLOURS)
                + scale_bar("Snow, mm/h of water", SNOW_COLOURS)
                + scale_bar("CB cover, %", CB_COLOURS, 100),
                sanitize=False,
            ).classes("flex gap-3")
        self._key.set_visibility(False)

    def _read(self) -> tuple[PrecipMap | None, str]:
        """The forecast, None without one, and the address of the METAR dots"""
        rain, storms = self._precipitation(), self._storms()
        forecast = PrecipMap(rain, self._temperature(), storms) if rain or storms else None
        return forecast, self._dots.set(self._reports())

    async def update(self):
        """Show the chosen layer's forecast for now, redrawn only when it changes"""
        forecast = dots_url = None
        if self._choice == PRECIP:
            forecast, dots_url = await run.io_bound(self._read)
        # Turned off while the forecast was read
        if self._choice == OFF:
            self._show(None)
            self._show_dots(None)
            self._key.set_visibility(False)
            return
        self._show(forecast)
        self._show_dots(dots_url)
        self._time.set_text(
            forecast_text(forecast, self._now()) if forecast else "No forecast from X-Plane"
        )
        self._scale.set_visibility(forecast is not None)
        self._key.set_visibility(True)

    def _show(self, forecast: PrecipMap | None):
        version = forecast.version if forecast else None
        if version == self._version:
            return
        remove_layers(self._leaflet, self._layers)
        self._layers = []
        if forecast:
            self._layers.append(
                self._leaflet.generic_layer(
                    name="tileLayer", args=[self._tiles.add(forecast), TILE_OPTIONS]
                )
            )
        self._version = version

    def _show_dots(self, url: str | None):
        if url != self._dots_url:
            self._dots_url = url
            self._draw_dots()

    def _draw_dots(self):
        args = json.dumps([self._leaflet.id, self._dots_url, DOT_COLOURS, HOLLOW_ZOOM])[1:-1]
        self._leaflet.client.run_javascript(f"metarDots({args})")
