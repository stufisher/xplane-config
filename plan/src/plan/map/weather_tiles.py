"""Transparent map tiles of the forecast weather."""

import io

from fastapi import Response
import numpy as np
from PIL import Image

from ..core.forecast import Forecast

TILE_ROUTE = "/weather/precip/{version}/{z}/{x}/{y}.png"
TILE_SIZE = 256
MAX_ZOOM = 18
# Forecasts kept, so tiles asked for just before a change are still drawn
KEPT_VERSIONS = 3
# A version's tiles never change
CACHE_HEADERS = {"Cache-Control": "public, max-age=3600, immutable"}

# (from mm/h, red, green, blue, alpha), for the dark map
RAIN_COLOURS = [
    (0.1, 45, 125, 65, 150),
    (0.5, 70, 205, 90, 170),
    (2.5, 250, 215, 40, 190),
    (7.6, 240, 55, 50, 205),
]
RAIN_LIMITS = [limit for limit, *_ in RAIN_COLOURS]
# Palette index 0 is no rain
PALETTE = bytes([0, 0, 0] + [c for _, *rgb, _ in RAIN_COLOURS for c in rgb])
ALPHAS = bytes([0] + [alpha for *_, alpha in RAIN_COLOURS])


def tile_positions(z: int, x: int, y: int):
    """(lats of the pixel rows, lons of the columns) of a Web Mercator tile"""
    pixels = (np.arange(TILE_SIZE) + 0.5) / TILE_SIZE
    lons = (x + pixels) / 2**z * 360 - 180
    lats = np.degrees(np.arctan(np.sinh(np.pi * (1 - 2 * (y + pixels) / 2**z))))
    return lats, lons


def rain_tile(forecast: Forecast, z: int, x: int, y: int) -> bytes:
    """PNG of one tile of the rain"""
    rain = forecast.sample(*tile_positions(z, x, y))
    image = Image.fromarray(np.digitize(rain, RAIN_LIMITS).astype(np.uint8))
    image.putpalette(PALETTE)
    png = io.BytesIO()
    image.save(png, "PNG", transparency=ALPHAS)
    return png.getvalue()


class WeatherTiles:
    """Serves the tiles of the forecasts on the map"""

    def __init__(self):
        self._forecasts: dict[str, Forecast] = {}

    def add(self, forecast: Forecast) -> str:
        """The forecast's tile address, as Leaflet wants it"""
        forecasts = {k: v for k, v in self._forecasts.items() if k != forecast.version}
        forecasts[forecast.version] = forecast
        self._forecasts = dict(list(forecasts.items())[-KEPT_VERSIONS:])
        return TILE_ROUTE.replace("{version}", forecast.version)

    def tile(self, version: str, z: int, x: int, y: int) -> Response:
        forecast = self._forecasts.get(version)
        if forecast is None or not 0 <= z <= MAX_ZOOM or not (0 <= x < 2**z and 0 <= y < 2**z):
            return Response(status_code=404)
        return Response(rain_tile(forecast, z, x, y), media_type="image/png", headers=CACHE_HEADERS)
