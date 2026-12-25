from datetime import datetime
import json
from typing import Callable

from nicegui import run, ui

from ..core.weather import WeatherSource
from .metar_dots import DOT_COLOURS, MetarDots
from .route_map import remove_layers
from .weather_tiles import (
    CB_COLOURS,
    MAX_ZOOM,
    RAIN_COLOURS,
    SNOW_COLOURS,
    WIND_COLOURS,
    PrecipMap,
    WeatherTiles,
    WindMap,
)

OFF, PRECIP, WIND = "off", "precip", "wind"
LAYERS = {OFF: "Off", PRECIP: "Precip + CB", WIND: "Wind"}
# Flight levels to choose from for the wind; AUTO follows the flight
AUTO = 0
WIND_LEVELS = {
    AUTO: "Auto",
    **{
        level: f"FL{level:03d}"
        for level in (50, 100, 150, 200, 240, 280, 300, 320, 340, 360, 380, 400)
    },
}
# Auto without a plan or cruise level
DEFAULT_LEVEL = 340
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


def forecast_text(forecast: PrecipMap | WindMap, now: datetime) -> str:
    """e.g. "X-Plane forecast 19:30Z (12Z run)", dated when not for today"""
    source = "NOAA" if forecast.live else "X-Plane"
    date = "" if forecast.valid.date() == now.date() else f"{forecast.valid:%d %b} "
    runs = "/".join(f"{run:%H}Z" for run in forecast.runs)
    return f"{source} forecast {date}{forecast.valid:%H:%M}Z ({runs} run)"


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
        weather: WeatherSource,
        now: Callable[[], datetime],
        auto_level: Callable[[], int | None],
        dots: MetarDots,
        reports: Callable[[], list],
    ):
        self._tiles = tiles
        self._weather = weather
        self._now = now
        # Flight level the wind follows on Auto, None without one
        self._auto_level = auto_level
        self._dots = dots
        # [((lat, lon), parsed METAR)] of every airport reporting
        self._reports = reports
        self._choice = OFF
        self._level = AUTO
        # Counts updates, so that only the last one started is shown
        self._updates = 0
        self._leaflet = None
        self._button = None
        self._key = None
        self._live = None
        self._time = None
        # Layer -> its scale bars
        self._scales = {}
        self._layers = []
        # Version of the forecast on the map, None without one
        self._version = None
        # Address of the METAR dots on the map, None without them
        self._dots_url = None

    def _build_button(self):
        self._choice = OFF
        self._level = AUTO
        self._button = ui.button(icon="layers", color=BUTTON_OFF).style(BUTTON_STYLE)
        self._button.props("dense text-color=grey-4")
        self._button.tooltip("Weather on the map")
        with self._button, ui.menu() as menu:

            async def choose(e):
                menu.close()
                self._choice = e.value
                self._button.set_background_color(BUTTON_OFF if e.value == OFF else BUTTON_ON)
                level.set_visibility(e.value == WIND)
                await self.update()

            async def choose_level(e):
                menu.close()
                self._level = e.value
                await self.update()

            ui.radio(LAYERS, value=self._choice, on_change=choose).classes("pr-3")
            level = ui.select(
                WIND_LEVELS, value=self._level, label="Wind level", on_change=choose_level
            ).props("dense").classes("mx-3 mb-2")
            level.set_visibility(False)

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
            with ui.element("div").classes("flex items-center gap-1"):
                self._live = ui.label("LIVE").classes("px-1 rounded font-bold").style(
                    "background: #c62828; color: white"
                )
                self._time = ui.label()
            self._scales = {
                layer: ui.html(bars, sanitize=False).classes("flex gap-3")
                for layer, bars in {
                    PRECIP: scale_bar("Rain, mm/h", RAIN_COLOURS)
                    + scale_bar("Snow, mm/h of water", SNOW_COLOURS)
                    + scale_bar("CB cover, %", CB_COLOURS, 100),
                    WIND: scale_bar("Wind, kt", WIND_COLOURS),
                }.items()
            }
        self._key.set_visibility(False)

    def _read_precip(self) -> tuple[PrecipMap | None, str]:
        """The forecast, None without one, and the address of the METAR dots"""
        now = self._now()
        rain, storms = self._weather.precipitation(now), self._weather.storms(now)
        forecast = None
        if rain or storms:
            forecast = PrecipMap(rain, self._weather.ground_temperature(now), storms)
        return forecast, self._dots.set(self._reports())

    def _read_wind(self) -> tuple[WindMap | None, None]:
        """The winds at the level chosen, None without any, and no METAR dots"""
        winds = self._weather.winds_aloft()
        level = self._level or self._auto_level() or DEFAULT_LEVEL
        return WindMap(winds, level) if winds else None, None

    async def update(self):
        """Show the chosen layer's forecast for now, redrawn only when it changes"""
        self._updates += 1
        update, choice, auto = self._updates, self._choice, self._level == AUTO
        forecast = dots_url = None
        if choice != OFF:
            read = self._read_wind if choice == WIND else self._read_precip
            forecast, dots_url = await run.io_bound(read)
            if update != self._updates:
                return
        self._show(forecast)
        self._show_dots(dots_url)
        self._key.set_visibility(choice != OFF)
        self._live.set_visibility(forecast is not None and forecast.live)
        self._time.set_text(self._text(forecast, choice, auto))
        for layer, scale in self._scales.items():
            scale.set_visibility(forecast is not None and layer == choice)

    def _text(self, forecast: PrecipMap | WindMap | None, choice: str, auto: bool) -> str:
        """What the layer shows and where it is from"""
        if forecast is None:
            return "No forecast from X-Plane"
        text = forecast_text(forecast, self._now())
        if choice == WIND:
            return f"Wind FL{forecast.level:03d}{' (auto)' if auto else ''} · {text}"
        # The dots follow the live weather button though the forecast doesn't
        return f"{text}, live METARs" if self._weather.live else text

    def _show(self, forecast: PrecipMap | WindMap | None):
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
