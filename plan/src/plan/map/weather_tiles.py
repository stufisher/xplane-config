"""Transparent map tiles of the forecast weather."""

import io
import math
from dataclasses import dataclass
from datetime import datetime
from typing import Iterable
from typing import Sequence

import numpy as np
from fastapi import Response
from PIL import Image
from PIL import ImageDraw
from PIL import ImageFont

from ..core.forecast import CB_FROM
from ..core.forecast import MODERATE_TURB
from ..core.forecast import SEVERE_TURB
from ..core.forecast import Forecast
from ..core.forecast import Storms
from ..core.forecast import Turbulence
from ..core.grib import Winds
from ..core.units import MS_TO_KT

TILE_ROUTE = "/weather/tiles/{version}/{z}/{x}/{y}.png"
# Size on the map, and image pixels per map pixel so that text is sharp on
# high resolution screens
TILE_SIZE = 256
SCALE = 2
MAX_ZOOM = 18
# Forecast times kept, each with every layer and level shown of it, so tiles
# asked for just before a change are still drawn and browsers on different
# layers don't push out each other's
KEPT_TIMES = 3
# A version's tiles never change
CACHE_HEADERS = {"Cache-Control": "public, max-age=3600, immutable"}

# (from, red, green, blue, alpha), for the dark map
Colours = Sequence[tuple[float, int, int, int, int]]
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
# Lying snow, cm; the first limit leaves out the model's traces
SNOW_DEPTH_COLOURS = [
    (1, 110, 130, 155, 110),
    (5, 145, 170, 200, 145),
    (20, 190, 210, 232, 180),
    (50, 240, 246, 255, 210),
]
# Precipitation is snow at or below this near the ground, K (1°C)
SNOW_K = 274.15
# Fraction covered
CB_COLOURS = [
    (CB_FROM, 140, 70, 205, 125),
    (0.6, 220, 75, 245, 130),
]
# kt
WIND_COLOURS = [
    (80, 190, 115, 35, 125),
    (100, 245, 120, 30, 160),
    (130, 225, 70, 245, 180),
]
# Eddy dissipation rate
TURB_COLOURS = [
    (MODERATE_TURB, 255, 179, 0, 130),
    (SEVERE_TURB, 240, 55, 50, 190),
]
# White over the map: how opaque an overcast is with one level of cloud shown,
# and what each level adds with all three
ONE_CLOUD_ALPHA, EACH_CLOUD_ALPHA = 150, 55
# Shades of cloud drawn, as fewer make smaller tiles
CLOUD_SHADES = 20
# Barbs in each row and column of a tile, each inside its own square of the
# tile, so none reaches into the next tile
BARBS = 4
# Shaft length, map pixels
BARB_PX = 25
# Drawn this much larger, then shrunk for smooth edges
SMOOTHING = 2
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

    @property
    def live(self) -> bool:
        return self._main.live

    def draw(self, z: int, x: int, y: int) -> Image.Image:
        return precip_tile(self, z, x, y)


class WindMap:
    """What the Wind layer draws: the winds at one flight level"""

    def __init__(self, winds: Winds, level: int):
        self.level = level
        self.valid = winds.valid
        self.runs = winds.runs
        self.live = winds.live
        self.version = f"wind_{winds.version}_FL{level:03d}"
        self._u, self._v = winds.level(level * 100)

    def sample(
        self, lats: np.ndarray, lons: np.ndarray
    ) -> tuple[np.ndarray, np.ndarray]:
        """(u, v) in kt at every lat, as rows, and lon, as columns"""
        return self._u.sample(lats, lons) * MS_TO_KT, self._v.sample(
            lats, lons
        ) * MS_TO_KT

    def draw(self, z: int, x: int, y: int) -> Image.Image:
        image = coloured(np.hypot(*self.sample(*tile_positions(z, x, y))), WIND_COLOURS)
        draw_barbs(image, self, z, x, y)
        return image


class TurbulenceMap:
    """What the Turbulence layer draws: the forecast nearest one flight level"""

    # Always the sim's
    live = False

    def __init__(self, turbulence: Turbulence, level: int):
        # The level there is a forecast for, which stop at about FL100 and FL450
        self.level = round(turbulence.altitude(level * 100) / 1000) * 10
        self.valid = turbulence.valid
        self.runs = turbulence.runs
        self.version = f"turb_{turbulence.version}_FL{self.level:03d}"
        self._field = turbulence.level(level * 100)

    def draw(self, z: int, x: int, y: int) -> Image.Image:
        return coloured(self._field.sample(*tile_positions(z, x, y)), TURB_COLOURS)


class CloudMap:
    """What the Cloud layer draws: one level of cloud, or all of them so that
    it is brighter where more levels are overcast"""

    def __init__(self, clouds: dict[int, Forecast], level: int | None):
        self._shown = list(clouds.values()) if level is None else [clouds[level]]
        self._alpha = EACH_CLOUD_ALPHA if level is None else ONE_CLOUD_ALPHA
        self.valid = self._shown[0].valid
        self.runs = self._shown[0].runs
        self.live = self._shown[0].live
        self.version = f"cloud_{self._shown[0].version}_{level or 'all'}"

    def draw(self, z: int, x: int, y: int) -> Image.Image:
        positions = tile_positions(z, x, y)
        cover = sum(cloud.sample(*positions) for cloud in self._shown)
        most = len(self._shown)
        shade = np.rint(cover / most * CLOUD_SHADES) / CLOUD_SHADES
        image = Image.new("RGBA", shade.shape[::-1], "white")
        image.putalpha(Image.fromarray((shade * most * self._alpha).astype(np.uint8)))
        return image


class SnowMap:
    """What the Snow depth layer draws"""

    def __init__(self, depth: Forecast):
        self._depth = depth
        self.valid = depth.valid
        self.runs = depth.runs
        self.live = depth.live
        self.version = f"snow_{depth.version}"

    def draw(self, z: int, x: int, y: int) -> Image.Image:
        return coloured(
            self._depth.sample(*tile_positions(z, x, y)), SNOW_DEPTH_COLOURS
        )


WeatherMap = PrecipMap | WindMap | TurbulenceMap | CloudMap | SnowMap


def tile_positions(
    z: int, x: int, y: int, margin: int = 0, size: int = TILE_SIZE * SCALE
):
    """(lats of size rows, lons of size columns) evenly across a Web Mercator
    tile, by default its image pixels, with margin more on every side"""
    pixels = (np.arange(-margin, size + margin) + 0.5) / size
    lons = (x + pixels) / 2**z * 360 - 180
    lats = np.degrees(np.arctan(np.sinh(np.pi * (1 - 2 * (y + pixels) / 2**z))))
    return lats, lons


def coloured(values: np.ndarray, colours: Colours) -> Image.Image:
    """Image of the values in the colour of the highest limit each reaches"""
    table = np.array(
        [(0, 0, 0, 0)] + [colour for _, *colour in colours], dtype=np.uint8
    )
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
        inside[: -2 * m, m:-m]
        & inside[2 * m :, m:-m]
        & inside[m:-m, : -2 * m]
        & inside[m:-m, 2 * m :]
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
        down = (
            1 - np.arcsinh(np.tan(np.radians(lat))) / np.pi
        ) / 2 * world - y * TILE_SIZE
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


def barb_lines(speed_kt: float):
    """(lines, pennants) of a barb pointing up, as points in map pixels from
    its position: each pennant is 50 kt, long line 10 and short line 5"""
    left = round(speed_kt / 5) * 5
    along = -BARB_PX
    lines, pennants = [((0, 0), (0, along))], []
    while left >= 50:
        pennants.append(((0, along), (9, along + 1), (0, along + 6)))
        along += 7
        left -= 50
    # A lone short line sits in from the end, to not look like a long one
    if left == 5 and along == -BARB_PX:
        along += 4
    while left >= 10:
        lines.append(((0, along), (9, along - 4)))
        along += 4
        left -= 10
    if left:
        lines.append(((0, along), (5, along - 2)))
    return lines, pennants


def draw_barbs(image: Image.Image, wind: WindMap, z: int, x: int, y: int):
    """Wind barbs evenly spaced over the image, the shaft towards where the
    wind comes from"""
    pixel = SCALE * SMOOTHING
    mask = Image.new("L", (TILE_SIZE * pixel, TILE_SIZE * pixel))
    draw = ImageDraw.Draw(mask)
    lats, lons = tile_positions(z, x, y, size=BARBS)
    u, v = wind.sample(lats, lons)
    step = TILE_SIZE / BARBS
    for row, lat in enumerate(lats):
        # Barbs are on the other side south of the equator
        side = 1 if lat >= 0 else -1
        for column in range(BARBS):
            right, down = (column + 0.5) * step, (row + 0.5) * step
            east, north = u[row, column], v[row, column]
            speed = math.hypot(east, north)
            if speed < 2.5:
                circle = [
                    (right - 3) * pixel,
                    (down - 3) * pixel,
                    (right + 3) * pixel,
                    (down + 3) * pixel,
                ]
                draw.ellipse(circle, outline=255, width=pixel)
                continue
            angle = math.atan2(-east, -north)
            cos, sin = math.cos(angle), math.sin(angle)

            def place(
                points: Iterable[tuple[float, float]],
            ) -> list[tuple[float, float]]:
                return [
                    (
                        (right + a * side * cos - b * sin) * pixel,
                        (down + a * side * sin + b * cos) * pixel,
                    )
                    for a, b in points
                ]

            lines, pennants = barb_lines(speed)
            for line in lines:
                draw.line(place(line), fill=255, width=round(1.5 * pixel))
            for pennant in pennants:
                draw.polygon(place(pennant), fill=255)
    barbs = Image.new("RGBA", image.size, "white")
    barbs.putalpha(mask.resize(image.size, Image.Resampling.BOX))
    image.alpha_composite(barbs)


def precip_tile(precip: PrecipMap, z: int, x: int, y: int) -> Image.Image:
    """One tile of the rain and snow with the CB over them"""
    if precip.rain:
        image = draw_precipitation(precip, z, x, y)
    else:
        image = Image.new("RGBA", (TILE_SIZE * SCALE, TILE_SIZE * SCALE))
    if precip.storms:
        draw_storms(image, precip.storms, z, x, y)
        draw_tops(image, precip.storms, z, x, y)
    return image


class WeatherTiles:
    """Serves the tiles of the forecasts on the map"""

    def __init__(self):
        self._maps: dict[str, WeatherMap] = {}

    def add(self, weather: WeatherMap) -> str:
        """The map's tile address, as Leaflet wants it"""
        maps = {k: v for k, v in self._maps.items() if k != weather.version}
        maps[weather.version] = weather
        times = list(dict.fromkeys(m.valid for m in reversed(maps.values())))
        kept = times[:KEPT_TIMES]
        self._maps = {k: v for k, v in maps.items() if v.valid in kept}
        return TILE_ROUTE.replace("{version}", weather.version)

    def tile(self, version: str, z: int, x: int, y: int) -> Response:
        weather = self._maps.get(version)
        if (
            weather is None
            or not 0 <= z <= MAX_ZOOM
            or not (0 <= x < 2**z and 0 <= y < 2**z)
        ):
            return Response(status_code=404)
        png = io.BytesIO()
        weather.draw(z, x, y).save(png, "PNG", compress_level=3)
        return Response(png.getvalue(), media_type="image/png", headers=CACHE_HEADERS)
