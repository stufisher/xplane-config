"""Airport METARs as dots on the map, coloured to go with its weather layer."""

import hashlib
import json
import logging
from typing import Callable
from typing import Iterable

from fastapi import Response
from metar.Metar import Metar

from ..core.types import AirportRecord
from ..core.types import LatLon
from ..core.weather import WeatherSource
from ..core.weather import metar_wind
from ..planner.generate import Generator
from .weather_tiles import CACHE_HEADERS
from .weather_tiles import CB_COLOURS
from .weather_tiles import RAIN_COLOURS
from .weather_tiles import SNOW_COLOURS
from .weather_tiles import WIND_COLOURS

logger = logging.getLogger(__name__)

DOTS_ROUTE = "/weather/metars/{version}.json"

# ICAO, position and parsed METAR, None for an airport without a current one
Report = tuple[str, LatLon, Metar | None]
# Gives the kind of dot for a METAR
KindOf = Callable[[Metar], int]

# Dot kinds, mildest first within each of rain, snow, CB and wind; PLAIN is hollow
# and NO_METAR a fainter one
NO_METAR = -1
PLAIN = 0
LIGHT_RAIN, MODERATE_RAIN, HEAVY_RAIN = 1, 2, 3
LIGHT_SNOW, MODERATE_SNOW, HEAVY_SNOW = 4, 5, 6
SOME_CB, MUCH_CB = 7, 8
# Kind of the first of SURFACE_WIND_COLOURS
FIRST_WIND = 9

# Wind or gust at the airport, kt, in the Wind layer's colours
SURFACE_WIND_COLOURS = [
    (limit, *colour) for limit, (_, *colour) in zip((15, 25, 35), WIND_COLOURS)
]


def _css(colour: tuple[float, int, int, int, int]) -> str:
    _, r, g, b, _ = colour
    return f"rgb({r}, {g}, {b})"


# Colour of each kind, the layer's own; METARs have no trace of rain to match
# the rain's first colour
DOT_COLOURS = [
    "#444",
    *map(_css, RAIN_COLOURS[1:] + SNOW_COLOURS + CB_COLOURS + SURFACE_WIND_COLOURS),
]
FROZEN = ("SN", "SG", "PL", "GR", "GS")
# Snow lifted off the ground by wind, not falling
LIFTED = ("BL", "DR")
INTENSITY = {"-": 0, "+": 2}


def plain_kind(metar: Metar) -> int:
    """The same kind of dot for every METAR"""
    return PLAIN


def wind_kind(metar: Metar) -> int:
    """The kind of dot for a METAR's wind, or its gust when stronger"""
    wind = metar_wind(metar)
    gust = metar.wind_gust.value("KT") if metar.wind_gust else 0
    speed = max(wind[1] if wind else 0, gust)
    reached = sum(speed >= limit for limit, *_ in SURFACE_WIND_COLOURS)
    return FIRST_WIND + reached - 1 if reached else PLAIN


def precip_kind(metar: Metar) -> int:
    """The kind of dot for a METAR's weather: CB before snow before rain"""
    thunder = any(descriptor == "TS" for _, descriptor, *_ in metar.weather)
    cb = [cover for cover, _, cloud in metar.sky if cloud == "CB"]
    if thunder or any(cover in ("BKN", "OVC") for cover in cb):
        return MUCH_CB
    if cb:
        return SOME_CB
    rain = snow = PLAIN
    for intensity, descriptor, precip, _, _ in metar.weather:
        if not precip or intensity == "VC" or descriptor in LIFTED:
            continue
        strength = INTENSITY.get(intensity, 1)
        if descriptor == "FZ":
            snow = HEAVY_SNOW
        elif any(p in precip for p in FROZEN):
            snow = max(snow, LIGHT_SNOW + strength)
        else:
            rain = max(rain, LIGHT_RAIN + strength)
    return snow or rain


def metar_stations(weather: WeatherSource, generator: Generator) -> dict[str, LatLon]:
    """ICAO -> (lat, lon) of every airport with a METAR, leaving out those
    the sim lacks as airports-py's position can be far off"""
    try:
        codes = weather.stations()
    except Exception:
        logger.debug("No METAR stations")
        return {}
    if generator.sim_airports:
        codes = [code for code in codes if code in generator.sim_airports]
    return generator.positions(codes)


def metar_reports(weather: WeatherSource, generator: Generator) -> list[Report]:
    """[(ICAO, (lat, lon), METAR)] of every airport with a current report; slow,
    so it runs off the UI thread"""
    reports = (
        (icao, at, weather.metar(icao))
        for icao, at in metar_stations(weather, generator).items()
    )
    return [(icao, at, metar) for icao, at, metar in reports if metar]


def planner_reports(weather: WeatherSource, generator: Generator) -> list[Report]:
    """metar_reports, and with None for a METAR the sim's other airports that
    plans can be made for"""
    reports = metar_reports(weather, generator)
    reporting = {icao for icao, _, _ in reports}
    sim = generator.sim_airports or {}
    others = [i for i in generator.plannable() if i in sim and i not in reporting]
    return reports + [(i, at, None) for i, at in generator.positions(others).items()]


class MetarDots:
    """Serves the dots on the map"""

    def __init__(self, airports: dict[str, AirportRecord]):
        # ICAO -> airports-py record, for each dot's size and service
        self._airports = airports
        # What gives the kinds -> (version, body) of its latest dots, so browsers
        # on different layers don't push out each other's
        self._latest: dict[KindOf, tuple[str, bytes]] = {}

    def set(self, reports: Iterable[Report], kind_of: KindOf) -> str:
        """The address of the dots for [(ICAO, (lat, lon), parsed METAR)], which
        changes with them"""
        dots = []
        for icao, (lat, lon), metar in reports:
            info = self._airports.get(icao, {})
            dot = [
                round(lat, 4),
                round(lon, 4),
                kind_of(metar) if metar else NO_METAR,
                metar.code.removeprefix("METAR ")
                if metar
                else f"{icao}: no current METAR",
                icao,
                info.get("type", ""),
                info.get("scheduled_service") == "TRUE",
            ]
            dots.append(dot)
        body = json.dumps(dots).encode()
        version = hashlib.blake2b(body, digest_size=8).hexdigest()
        self._latest[kind_of] = version, body
        return DOTS_ROUTE.replace("{version}", version)

    def dots(self, version: str) -> Response:
        body = dict(self._latest.values()).get(version)
        if body is None:
            return Response(status_code=404)
        return Response(body, media_type="application/json", headers=CACHE_HEADERS)
