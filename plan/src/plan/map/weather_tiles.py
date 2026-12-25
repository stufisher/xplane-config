"""Transparent map tiles of the forecast weather."""

from dataclasses import dataclass
from datetime import datetime
import io

from fastapi import Response
import numpy as np
from PIL import Image, ImageDraw, ImageFont

from ..core.forecast import CB_FROM, Forecast, Storms

TILE_ROUTE = "/weather/precip/{version}/{z}/{x}/{y}.png"
# Size on the map, and image pixels per map pixel so that text is sharp on
# high resolution screens
TILE_SIZE = 256
SCALE = 2
MAX_ZOOM = 18
# Forecasts kept, so tiles asked for just before a change are still drawn
KEPT_VERSIONS = 3
# A version's tiles never change
CACHE_HEADERS = {"Cache-Control": "public, max-age=3600, immutable"}

# (from, red, green, blue, alpha), for the dark map
# Rain, mm/h
RAIN_COLOURS = [
    (0.1, 45, 125, 65, 150),
    (0.5, 70, 205, 90, 170),
    (2.5, 250, 215, 40, 190),
    (7.6, 240, 55, 50, 205),
]
# Snow, mm/h of water
SNOW_COLOURS = [
    (0.1, 75, 120, 215, 165),
    (0.5, 140, 195, 255, 190),
    (2.5, 240, 248, 255, 205),
]
# Precipitation is snow at or below this near the ground, K (1°C)
SNOW_K = 274.15
# Fraction covered
CB_COLOURS = [
    (CB_FROM, 140, 70, 205, 125),
    (0.6, 220, 75, 245, 130),
]
CB_OUTLINE = (225, 170, 255, 230)
LABEL_COLOUR = (243, 217, 255, 255)
LABEL_FONT = ImageFont.load_default(12 * SCALE)
# Furthest a label reaches from its position, map pixels
LABEL_REACH = (40, 12)


@dataclass
class PrecipMap:
    """What the Precip + CB layer draws; any part can be missing, and without
    the temperature all precipitation is drawn as rain"""

    rain: Forecast | None
    temperature: Forecast | None
    storms: Storms | None

    @property
    def _main(self) -> Forecast | Storms:
        return self.rain or self.storms

    @property
    def valid(self) -> datetime:
        return self._main.valid

    @property
    def runs(self) -> list[datetime]:
        return self._main.runs

    @property
    def version(self) -> str:
        parts = (self.rain, self.temperature, self.storms)
        return "_".join(part.version if part else "none" for part in parts)


def tile_positions(z: int, x: int, y: int, margin: int = 0):
    """(lats of the image rows, lons of the columns) of a Web Mercator tile,
    with margin more on every side"""
    size = TILE_SIZE * SCALE
    pixels = (np.arange(-margin, size + margin) + 0.5) / size
    lons = (x + pixels) / 2**z * 360 - 180
    lats = np.degrees(np.arctan(np.sinh(np.pi * (1 - 2 * (y + pixels) / 2**z))))
    return lats, lons


def coloured(values, colours) -> Image.Image:
    """Image of the values in the colour of the highest limit each reaches"""
    table = np.array([(0, 0, 0, 0)] + [colour for _, *colour in colours], dtype=np.uint8)
    return Image.fromarray(table[np.digitize(values, [limit for limit, *_ in colours])])


def draw_precipitation(precip: PrecipMap, z: int, x: int, y: int) -> Image.Image:
    """Image of the rain, and the snow where it is cold enough"""
    positions = tile_positions(z, x, y)
    rate = precip.rain.sample(*positions)
    image = coloured(rate, RAIN_COLOURS)
    if precip.temperature and rate.max() >= SNOW_COLOURS[0][0]:
        cold = precip.temperature.sample(*positions) <= SNOW_K
        image.paste(coloured(rate, SNOW_COLOURS), mask=Image.fromarray(cold))
    return image


def draw_storms(image: Image.Image, storms: Storms, z: int, x: int, y: int):
    """CB areas with an outline, see-through so the rain or snow under them shows"""
    # The outline's width more all round, so it carries on across tiles
    m = SCALE
    cover = storms.sample(*tile_positions(z, x, y, margin=m))
    inside = cover >= CB_FROM
    if not inside.any():
        return
    areas = np.array(coloured(cover[m:-m, m:-m], CB_COLOURS))
    enclosed = (
        inside[: -2 * m, m:-m] & inside[2 * m :, m:-m] & inside[m:-m, : -2 * m] & inside[m:-m, 2 * m :]
    )
    here = inside[m:-m, m:-m]
    areas[here & ~enclosed] = CB_OUTLINE
    image.alpha_composite(Image.fromarray(areas))


def draw_tops(image: Image.Image, storms: Storms, z: int, x: int, y: int):
    """Labels of the CB tops that reach into the tile"""
    draw = ImageDraw.Draw(image)
    world = TILE_SIZE * 2**z
    reach_x, reach_y = LABEL_REACH
    for lat, lon, level in storms.labels(z):
        down = (1 - np.arcsinh(np.tan(np.radians(lat))) / np.pi) / 2 * world - y * TILE_SIZE
        if not -reach_y < down < TILE_SIZE + reach_y:
            continue
        # From the tile's left edge, whichever way round the world is nearer
        right = ((lon + 180) / 360 * world - x * TILE_SIZE + reach_x) % world - reach_x
        if right < TILE_SIZE + reach_x:
            draw.text(
                (round(right * SCALE), round(down * SCALE)),
                f"CB FL{level:03d}",
                font=LABEL_FONT,
                fill=LABEL_COLOUR,
                stroke_width=SCALE,
                stroke_fill="black",
                anchor="mm",
            )


def precip_tile(precip: PrecipMap, z: int, x: int, y: int) -> bytes:
    """PNG of one tile of the rain and snow with the CB over them"""
    if precip.rain:
        image = draw_precipitation(precip, z, x, y)
    else:
        image = Image.new("RGBA", (TILE_SIZE * SCALE, TILE_SIZE * SCALE))
    if precip.storms:
        draw_storms(image, precip.storms, z, x, y)
        draw_tops(image, precip.storms, z, x, y)
    png = io.BytesIO()
    image.save(png, "PNG", compress_level=3)
    return png.getvalue()


class WeatherTiles:
    """Serves the tiles of the forecasts on the map"""

    def __init__(self):
        self._maps: dict[str, PrecipMap] = {}

    def add(self, precip: PrecipMap) -> str:
        """The map's tile address, as Leaflet wants it"""
        maps = {k: v for k, v in self._maps.items() if k != precip.version}
        maps[precip.version] = precip
        self._maps = dict(list(maps.items())[-KEPT_VERSIONS:])
        return TILE_ROUTE.replace("{version}", precip.version)

    def tile(self, version: str, z: int, x: int, y: int) -> Response:
        precip = self._maps.get(version)
        if precip is None or not 0 <= z <= MAX_ZOOM or not (0 <= x < 2**z and 0 <= y < 2**z):
            return Response(status_code=404)
        return Response(precip_tile(precip, z, x, y), media_type="image/png", headers=CACHE_HEADERS)
