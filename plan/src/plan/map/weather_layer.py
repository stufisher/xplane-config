import json
from datetime import datetime
from typing import Awaitable
from typing import Callable
from typing import Iterable
from typing import Sequence

from nicegui import events
from nicegui import run
from nicegui import ui

from ..core.grib import HIGH_CLOUD
from ..core.grib import LOW_CLOUD
from ..core.grib import MIDDLE_CLOUD
from ..core.grib import Winds
from ..core.weather import WeatherSource
from .metar_dots import DOT_COLOURS
from .metar_dots import SURFACE_WIND_COLOURS
from .metar_dots import MetarDots
from .metar_dots import Report
from .metar_dots import plain_kind
from .metar_dots import precip_kind
from .metar_dots import wind_kind
from .route_map import remove_layers
from .route_wind import RouteWind
from .route_wind import route_wind_scale
from .weather_tiles import CB_COLOURS
from .weather_tiles import EACH_CLOUD_ALPHA
from .weather_tiles import MAX_ZOOM
from .weather_tiles import ONE_CLOUD_ALPHA
from .weather_tiles import RAIN_COLOURS
from .weather_tiles import SNOW_COLOURS
from .weather_tiles import SNOW_DEPTH_COLOURS
from .weather_tiles import TURB_COLOURS
from .weather_tiles import WIND_COLOURS
from .weather_tiles import CloudMap
from .weather_tiles import Colours
from .weather_tiles import PrecipMap
from .weather_tiles import SnowMap
from .weather_tiles import TurbulenceMap
from .weather_tiles import WeatherMap
from .weather_tiles import WeatherTiles
from .weather_tiles import WindMap

OFF, PRECIP, CLOUD, WIND, TURB = "off", "precip", "cloud", "wind", "turbulence"
LAYERS = {
    OFF: "Off",
    PRECIP: "Precip + CB",
    CLOUD: "Cloud",
    WIND: "Wind",
    TURB: "Turbulence",
}
# Levels of cloud to choose from, ALL_CLOUD for the three together. The heights
# are rough, for about 45° north; the levels are higher towards the equator
ALL_CLOUD = 0
CLOUD_LEVELS = {
    ALL_CLOUD: "All levels",
    LOW_CLOUD: "Low (below ~10,000 ft)",
    MIDDLE_CLOUD: "Middle (~10,000 to 22,000 ft)",
    HIGH_CLOUD: "High (above ~22,000 ft)",
}
# Layers drawn at one flight level
AT_LEVEL = (WIND, TURB)
# Flight levels to choose from for them; AUTO follows the flight
AUTO = 0
LEVELS = {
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
    "maxZoom": MAX_ZOOM,
}
# Stacking above the background map, in the pane under the route: lying snow is
# under the weather
SNOW_Z, WEATHER_Z = 2, 3
SCALE_BLOCK_PX = 28
# Seconds between checks for a new forecast
UPDATE_S = 60
# Layer -> what colours the METAR dots on it; they are plain on the others
DOT_KINDS = {PRECIP: precip_kind, WIND: wind_kind}
# Map zoom from which airports with nothing to colour their dot have one too
HOLLOW_ZOOM = 7
# Over the map, above Leaflet's own controls
OVER_MAP = "position: absolute; z-index: 1000"
# Just below the zoom buttons, lined up with them
BUTTON_STYLE = (
    f"{OVER_MAP}; left: 10px; top: 84px; width: 34px; height: 34px; min-height: 0"
)
# Black as the zoom buttons, and dark teal while a layer is on
BUTTON_OFF, BUTTON_ON = "black", "primary"
# Arrow on the key, pointing the way it will go
KEY_OPEN, KEY_CLOSED = "chevron_left", "chevron_right"


def forecast_text(forecast: WeatherMap | Winds, now: datetime) -> str:
    """e.g. "X-Plane forecast 19:30Z (12Z run)", dated when not for today"""
    source = "NOAA" if forecast.live else "X-Plane"
    date = "" if forecast.valid.date() == now.date() else f"{forecast.valid:%d %b} "
    runs = "/".join(f"{run:%H}Z" for run in forecast.runs)
    return f"{source} forecast {date}{forecast.valid:%H:%M}Z ({runs} run)"


class SourceRow:
    """What a layer shows and where from, tagged when it is live"""

    def __init__(self):
        with ui.element("div").classes("flex items-center gap-1"):
            self._live = (
                ui.label("LIVE")
                .classes("px-1 rounded font-bold")
                .style("background: #c62828; color: white")
            )
            self._text = ui.label()

    def set(self, text: str, live: bool):
        self._live.set_visibility(live)
        self._text.set_text(text)


def scale_bar(
    title: str,
    colours: Colours,
    factor: float = 1,
    names: Sequence[str] | None = None,
    width: int = SCALE_BLOCK_PX,
) -> str:
    """Colour blocks with the limit each starts from, or its name, under its
    left edge"""
    names = names or [f"{limit * factor:g}" for limit, *_ in colours]
    blocks = "".join(
        f'<div style="width: {width}px">'
        f'<div style="height: 8px; background: rgb({r}, {g}, {b})"></div>{name}</div>'
        for name, (_, r, g, b, _) in zip(names, colours)
    )
    return f'<div>{title}<div style="display: flex">{blocks}</div></div>'


def cloud_scale(title: str, marks: Iterable[int], alpha: int) -> str:
    """Shades of white from clear to alpha, with marks evenly along them"""
    marks = "".join(f"<span>{mark}</span>" for mark in marks)
    return (
        f'<div style="width: 140px">{title}<div style="height: 8px; background: '
        f'linear-gradient(to right, transparent, rgba(255, 255, 255, {alpha / 255:.2f}))"></div>'
        f'<div style="display: flex; justify-content: space-between">{marks}</div></div>'
    )


class WeatherLayer:
    """Forecast weather on the map, chosen from the layers button's menu"""

    def __init__(
        self,
        tiles: WeatherTiles,
        weather: WeatherSource,
        now: Callable[[], datetime],
        auto_level: Callable[[], int | None] | None,
        dots: MetarDots,
        reports: Callable[[], list[Report]],
        route_wind: RouteWind | None,
        start: str = OFF,
        on_dot: Callable[[str], Awaitable[None]] | None = None,
    ):
        self._tiles = tiles
        self._weather = weather
        self._now = now
        # Flight level the layers at one follow on Auto, which can give None;
        # Auto isn't offered without it
        self._auto_level = auto_level
        self._dots = dots
        # [(ICAO, (lat, lon), parsed METAR)] of every airport reporting
        self._reports = reports
        # Shown with any layer or none; not offered when None
        self.route_wind = route_wind
        self._route_wind_on = False
        # Shown with any layer or none too
        self._snow_on = False
        # The layer each new map starts on
        self._start = start
        self._choice = start
        self._level = AUTO if auto_level else DEFAULT_LEVEL
        self._cloud = ALL_CLOUD
        # Called with the ICAO of a METAR dot clicked; dots don't click without it
        self._on_dot = on_dot
        self._dot_event = None
        # Counts updates, so that only the last one started is shown
        self._updates = 0
        self._leaflet = None
        self._button = None
        self._radio = None
        self._key = None
        # All of the key but its arrow
        self._key_body = None
        # The layer's part of the key, the route wind's and the snow depth's
        self._layer_key = None
        self._source = None
        # Layer, and level of cloud if any, -> its scale bars
        self._scales = {}
        self._route_key = None
        self._route_source = None
        self._snow_key = None
        self._snow_source = None
        self._snow_scale = None
        # Stacking -> (version, map layer) of the forecasts on the map
        self._layers = {}
        # Address of the METAR dots on the map, None without them
        self._dots_url = None
        # Airport types to show dots for, any when empty
        self._dot_sizes = []
        self._dots_scheduled = False

    def _build_button(self):
        self._choice = self._start
        self._level = AUTO if self._auto_level else DEFAULT_LEVEL
        self._cloud = ALL_CLOUD
        self._route_wind_on = self._snow_on = False
        self._button = ui.button(icon="layers", color=BUTTON_OFF).style(BUTTON_STYLE)
        self._button.props("dense text-color=grey-4")
        self._button.tooltip("Weather on the map")
        with self._button, ui.menu() as menu:

            async def choose(e: events.ValueChangeEventArguments[str]):
                menu.close()
                self._choice = e.value
                level.set_visibility(e.value in AT_LEVEL)
                cloud.set_visibility(e.value == CLOUD)
                await self.update()

            async def choose_level(e: events.ValueChangeEventArguments[int]):
                menu.close()
                self._level = e.value
                await self.update()

            async def choose_cloud(e: events.ValueChangeEventArguments[int]):
                menu.close()
                self._cloud = e.value
                await self.update()

            async def toggle_route_wind(
                e: events.ValueChangeEventArguments[bool | None],
            ):
                menu.close()
                self._route_wind_on = e.value
                await self.update()

            async def toggle_snow(e: events.ValueChangeEventArguments[bool | None]):
                menu.close()
                self._snow_on = e.value
                await self.update()

            self._radio = ui.radio(
                self._offered(), value=self._choice, on_change=choose
            )
            self._radio.classes("pr-3")
            levels = {
                k: name for k, name in LEVELS.items() if k != AUTO or self._auto_level
            }
            level = (
                ui.select(
                    levels, value=self._level, label="Level", on_change=choose_level
                )
                .props("dense")
                .classes("mx-3 mb-2")
            )
            level.set_visibility(self._choice in AT_LEVEL)
            cloud = (
                ui.select(
                    CLOUD_LEVELS,
                    value=self._cloud,
                    label="Cloud",
                    on_change=choose_cloud,
                )
                .props("dense")
                .classes("mx-3 mb-2")
            )
            cloud.set_visibility(self._choice == CLOUD)
            ui.separator()
            ui.checkbox("Snow depth", on_change=toggle_snow).classes("pr-3")
            if self.route_wind:
                ui.checkbox("Route wind", on_change=toggle_route_wind).classes("pr-3")

    def _offered(self) -> dict[str, str]:
        """The layers to choose from; turbulence has no live source"""
        return {
            k: name for k, name in LAYERS.items() if k != TURB or not self._weather.live
        }

    def _offer_layers(self):
        """Follow the live weather button, turning off a layer it takes away"""
        offered = self._offered()
        if self._radio.options != offered:
            if self._choice not in offered:
                self._choice = OFF
            self._radio.set_options(offered, value=self._choice)

    def build(self, leaflet: ui.leaflet):
        """The layers button, the forecast's time and scale above the map's
        credits, and a scale bar in nm"""
        self._leaflet = leaflet
        self._layers = {}
        self._dots_url = None
        # The dots are not among the map's saved layers, so they are drawn
        # again each time it initialises
        leaflet.on("init", self._draw_dots)
        # Nor is the scale bar
        leaflet.on(
            "init", lambda: leaflet.client.run_javascript(f"nmScale({leaflet.id})")
        )
        if self._on_dot:
            # Dot clicks come back as page-wide events
            self._dot_event = f"metar_dot_{leaflet.id}"
            ui.on(self._dot_event, lambda e: self._on_dot(e.args))
        if self.route_wind:
            self.route_wind.build(leaflet)
        self._build_button()
        self._key = (
            ui.element("div")
            .classes(
                "left-2 bottom-6 px-1 py-1 rounded text-xs flex no-wrap items-end gap-1"
            )
            .style(
                f"{OVER_MAP}; pointer-events: none; background: #1d1d1dd9; color: #eee"
            )
        )
        with self._key:
            self._build_key_button()
        with self._key, ui.element("div").classes("pr-1") as self._key_body:
            with ui.element("div") as self._route_key:
                self._route_source = SourceRow()
                ui.html(route_wind_scale(), sanitize=False)
            with ui.element("div") as self._snow_key:
                self._snow_source = SourceRow()
                self._snow_scale = ui.html(
                    scale_bar("Snow depth, cm", SNOW_DEPTH_COLOURS), sanitize=False
                )
            with ui.element("div") as self._layer_key:
                self._source = SourceRow()
                self._scales = {
                    shown: ui.html(bars, sanitize=False).classes("flex gap-3")
                    for shown, bars in {
                        (PRECIP, None): scale_bar("Rain, mm/h", RAIN_COLOURS)
                        + scale_bar("Snow, mm/h of water", SNOW_COLOURS)
                        + scale_bar("CB cover, %", CB_COLOURS, 100),
                        (WIND, None): scale_bar("Wind, kt", WIND_COLOURS)
                        + scale_bar("Airport wind or gust, kt", SURFACE_WIND_COLOURS),
                        (TURB, None): scale_bar(
                            "Turbulence",
                            TURB_COLOURS,
                            names=("moderate", "severe"),
                            width=60,
                        ),
                        (CLOUD, ALL_CLOUD): cloud_scale(
                            "Overcast levels", range(4), 3 * EACH_CLOUD_ALPHA
                        ),
                        **{
                            (CLOUD, level): cloud_scale(
                                f"{name} cloud cover, %", (0, 50, 100), ONE_CLOUD_ALPHA
                            )
                            for level, name in (
                                (LOW_CLOUD, "Low"),
                                (MIDDLE_CLOUD, "Middle"),
                                (HIGH_CLOUD, "High"),
                            )
                        },
                    }.items()
                }
        self._key.set_visibility(False)

    def _build_key_button(self):
        """The arrow that collapses the key to just itself, and opens it again"""

        def toggle():
            self._key_body.set_visibility(not self._key_body.visible)
            button.set_icon(KEY_OPEN if self._key_body.visible else KEY_CLOSED)

        button = ui.button(icon=KEY_OPEN, color=None, on_click=toggle)
        button.props('flat dense size=sm aria-label="Show or hide the key"')
        # The rest of the key lets the mouse through to the map
        button.style("pointer-events: auto")
        button.tooltip("Show or hide the key")

    def _read_dots(self, choice: str) -> str:
        """The address of the METAR dots to go with the layer"""
        return self._dots.set(self._reports(), DOT_KINDS.get(choice, plain_kind))

    def _read_precip(self) -> PrecipMap | None:
        """The precipitation and CB, None without a forecast"""
        now = self._now()
        rain, storms = self._weather.precipitation(now), self._weather.storms(now)
        if not rain and not storms:
            return None
        return PrecipMap(rain, self._weather.ground_temperature(now), storms)

    def _read_wind(self) -> WindMap | None:
        """The winds at the level chosen, None without any"""
        winds = self._weather.winds_aloft()
        return WindMap(winds, self._flight_level()) if winds else None

    def _read_turbulence(self) -> TurbulenceMap | None:
        """The turbulence at the level chosen, as _read_wind gives the winds"""
        turbulence = self._weather.turbulence(self._now())
        return TurbulenceMap(turbulence, self._flight_level()) if turbulence else None

    def _read_cloud(self) -> CloudMap | None:
        """The cloud at the levels chosen, as _read_wind gives the winds"""
        clouds = self._weather.clouds(self._now())
        return CloudMap(clouds, self._cloud or None) if clouds else None

    def _read_snow(self) -> SnowMap | None:
        """The depth of lying snow, None without a forecast"""
        depth = self._weather.snow_depth(self._now())
        return SnowMap(depth) if depth else None

    def _flight_level(self) -> int:
        auto = self._auto_level() if self._auto_level else None
        return self._level or auto or DEFAULT_LEVEL

    async def update(self):
        """Show the chosen layer's forecast, the snow depth and the route wind
        for now, redrawn only when they change"""
        self._offer_layers()
        self._updates += 1
        update, choice, auto = self._updates, self._choice, self._level == AUTO
        cloud, route_wind_on = self._cloud, self._route_wind_on
        snow_on = self._snow_on
        any_on = choice != OFF or route_wind_on or snow_on
        self._button.set_background_color(BUTTON_ON if any_on else BUTTON_OFF)
        forecast = winds = snow = None
        if route_wind_on:
            winds = await run.io_bound(self._weather.winds_aloft)
        if snow_on:
            snow = await run.io_bound(self._read_snow)
        if choice != OFF:
            read = {
                PRECIP: self._read_precip,
                CLOUD: self._read_cloud,
                WIND: self._read_wind,
                TURB: self._read_turbulence,
            }[choice]
            forecast = await run.io_bound(read)
        dots_url = await run.io_bound(self._read_dots, choice)
        if update != self._updates:
            return
        if self.route_wind:
            self.route_wind.show(winds)
        self._route_key.set_visibility(route_wind_on)
        self._route_source.set(
            forecast_text(winds, self._now()) if winds else "No winds from X-Plane",
            winds is not None and winds.live,
        )
        self._snow_key.set_visibility(snow_on)
        self._snow_source.set(
            f"Snow depth · {forecast_text(snow, self._now())}"
            if snow
            else "No snow depth from X-Plane",
            snow is not None and snow.live,
        )
        self._snow_scale.set_visibility(snow is not None)
        self._show(snow, SNOW_Z)
        self._show(forecast, WEATHER_Z)
        self._show_dots(dots_url)
        self._key.set_visibility(any_on)
        self._layer_key.set_visibility(choice != OFF)
        self._source.set(
            self._text(forecast, choice, auto), forecast is not None and forecast.live
        )
        shown = (choice, cloud if choice == CLOUD else None)
        for key, scale in self._scales.items():
            scale.set_visibility(forecast is not None and key == shown)

    def _text(self, forecast: WeatherMap | None, choice: str, auto: bool) -> str:
        """What the layer shows and where it is from"""
        if forecast is None:
            return "No forecast from X-Plane"
        text = forecast_text(forecast, self._now())
        if choice in AT_LEVEL:
            return f"{LAYERS[choice]} FL{forecast.level:03d}{' (auto)' if auto else ''} · {text}"
        if choice == CLOUD:
            return f"Cloud · {text}"
        if forecast.live:
            return f"{text} · CB estimated"
        # The dots are live even when the forecast could not be fetched
        return f"{text}, live METARs" if self._weather.live else text

    def _show(self, forecast: WeatherMap | None, z: int):
        """Put the forecast on the map at a stacking, in place of any there"""
        shown, layer = self._layers.get(z, (None, None))
        if shown == (forecast.version if forecast else None):
            return
        if layer:
            remove_layers(self._leaflet, [layer])
            del self._layers[z]
        if forecast:
            options = {**TILE_OPTIONS, "zIndex": z}
            layer = self._leaflet.generic_layer(
                name="tileLayer", args=[self._tiles.add(forecast), options]
            )
            self._layers[z] = (forecast.version, layer)

    def filter_dots(self, sizes: list[str], scheduled_only: bool):
        """Only show the METAR dots of airports of these airports-py types, any
        when empty, and of those with scheduled services if asked"""
        self._dot_sizes, self._dots_scheduled = sizes, scheduled_only
        self._draw_dots()

    def _show_dots(self, url: str | None):
        if url != self._dots_url:
            self._dots_url = url
            self._draw_dots()

    def _draw_dots(self):
        args = json.dumps(
            [
                self._leaflet.id,
                self._dots_url,
                DOT_COLOURS,
                HOLLOW_ZOOM,
                self._dot_event,
                self._dot_sizes,
                self._dots_scheduled,
            ]
        )[1:-1]
        self._leaflet.client.run_javascript(f"metarDots({args})")
