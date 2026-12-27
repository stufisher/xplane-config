"""Airport METARs as dots for the map's precipitation layer."""

import hashlib
import json
import logging
from typing import Iterable

from fastapi import Response
from metar.Metar import Metar

from ..core.types import LatLon
from ..core.weather import WeatherSource
from ..planner.generate import Generator
from .weather_tiles import CACHE_HEADERS
from .weather_tiles import CB_COLOURS
from .weather_tiles import RAIN_COLOURS
from .weather_tiles import SNOW_COLOURS

logger = logging.getLogger(__name__)

DOTS_ROUTE = "/weather/metars/{version}.json"

# ICAO, position and parsed METAR, None for an airport without a current one
Report = tuple[str, LatLon, Metar | None]

# Dot kinds, mildest first within each of rain, snow and CB; DRY is hollow and
# NO_METAR a fainter one
NO_METAR = -1
DRY = 0
LIGHT_RAIN, MODERATE_RAIN, HEAVY_RAIN = 1, 2, 3
LIGHT_SNOW, MODERATE_SNOW, HEAVY_SNOW = 4, 5, 6
SOME_CB, MUCH_CB = 7, 8


def _css(colour: tuple[float, int, int, int, int]) -> str:
    _, r, g, b, _ = colour
    return f"rgb({r}, {g}, {b})"


# Colour of each kind, the layer's own; METARs have no trace of rain to match
# the rain's first colour
DOT_COLOURS = ["#444", *map(_css, RAIN_COLOURS[1:] + SNOW_COLOURS + CB_COLOURS)]
FROZEN = ("SN", "SG", "PL", "GR", "GS")
# Snow lifted off the ground by wind, not falling
LIFTED = ("BL", "DR")
INTENSITY = {"-": 0, "+": 2}


def dot_kind(metar: Metar) -> int:
    """The kind of dot for a parsed METAR: CB before snow before rain"""
    thunder = any(descriptor == "TS" for _, descriptor, *_ in metar.weather)
    cb = [cover for cover, _, cloud in metar.sky if cloud == "CB"]
    if thunder or any(cover in ("BKN", "OVC") for cover in cb):
        return MUCH_CB
    if cb:
        return SOME_CB
    rain = snow = DRY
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

    def __init__(self):
        self._version = None
        self._body = b""

    def set(self, reports: Iterable[Report]) -> str:
        """The address of the dots for [(ICAO, (lat, lon), parsed METAR)], which
        changes with them"""
        dots = [
            [
                round(lat, 4),
                round(lon, 4),
                dot_kind(metar) if metar else NO_METAR,
                metar.code.removeprefix("METAR ")
                if metar
                else f"{icao}: no current METAR",
                icao,
            ]
            for icao, (lat, lon), metar in reports
        ]
        self._body = json.dumps(dots).encode()
        self._version = hashlib.blake2b(self._body, digest_size=8).hexdigest()
        return DOTS_ROUTE.replace("{version}", self._version)

    def dots(self, version: str) -> Response:
        if version != self._version:
            return Response(status_code=404)
        return Response(
            self._body, media_type="application/json", headers=CACHE_HEADERS
        )
