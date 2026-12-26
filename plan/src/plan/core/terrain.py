"""Shaded relief and spot heights for a chart's plan view, from the AWS open
elevation tiles (Terrarium PNGs: height = R*256 + G + B/256 - 32768 m),
cached on disk so a chart drawn once works offline."""

import base64
import io
import logging
import math
import os
import threading
from concurrent.futures import ThreadPoolExecutor
from typing import Callable
from typing import Iterable
from typing import Sequence

import httpx
import numpy as np
from PIL import Image

from . import paths
from .types import LatLon
from .units import M_TO_FT

logger = logging.getLogger(__name__)

TILE_URL = "https://s3.amazonaws.com/elevation-tiles-prod/terrarium/{z}/{x}/{y}.png"
CACHE_DIR = os.path.join(paths.CACHE_DIR, "terrain")
TILE_SIZE = 256
MIN_ZOOM, MAX_ZOOM = 6, 12
# More tiles than this for one view and the zoom is dropped a level
MAX_TILES = 36
# Tiles fetched at once
DOWNLOADS = 8
# Relief is kept light so the chart's ink stays readable: 1.0 is paper
LIGHTEST, DARKEST = 1.0, 0.72
# Spot heights are looked for this far inside the view, px
EDGE_PX = 50
# Most spot heights marked in one view, the highest included
MAX_SPOTS = 6
# Spot heights are at least this far apart, px, so their labels don't clash
SPOT_SPACING_PX = 120
# Summits are found on blocks of this many px square
SPOT_BLOCK_PX = 8
# Spot heights other than the highest are left off below this, ft
MIN_SPOT_FT = 300
# Sea tint, pale blue as on charts; land stays paper, shaded
SEA = (214, 232, 245)
# Lakes are flat in the tiles to within this, m, where land never is
LAKE_FLAT_M = 0.2
# Flat patches narrower than this, tile px, are left as land
LAKE_MIN_PX = 7
# Lakes are found at this zoom or finer: coarser tiles blend the shore into
# the land and flat land passes for water
LAKE_ZOOM = 10
# A view needing more lake tiles than this goes without lakes
MAX_LAKE_TILES = 64
# Land below sea level, such as polders, is never deeper than this, m
POLDER_DEEPEST_M = 10
# Mean curvature, m, above which ground below sea level is land: buildings
# and trees make land rough where the sea bed is smooth
POLDER_ROUGH_M = 0.06
# Window the curvature is averaged over, tile px
POLDER_WINDOW_PX = 9
# (x0, y0, x1, y1), the first and last tile each way, both included
TileRange = tuple[int, int, int, int]
# Sun from the north-west, 45° up, as on most shaded relief
SUN_AZIMUTH, SUN_ALTITUDE = 315, 45


def _tile_xy(lat: float, lon: float, zoom: int) -> tuple[float, float]:
    """Fractional Web Mercator tile coordinates"""
    n = 2**zoom
    x = (lon + 180) / 360 * n
    y = (1 - math.asinh(math.tan(math.radians(lat))) / math.pi) / 2 * n
    return x, y


def _tile(z: int, x: int, y: int) -> np.ndarray | None:
    """Heights of one tile, m, from the cache or downloaded into it"""
    path = os.path.join(CACHE_DIR, str(z), str(x), f"{y}.png")
    if not os.path.exists(path):
        try:
            response = httpx.get(TILE_URL.format(z=z, x=x, y=y), timeout=20)
            response.raise_for_status()
        except httpx.HTTPError as e:
            logger.warning(f"No terrain tile {z}/{x}/{y}: {e}")
            return None
        os.makedirs(os.path.dirname(path), exist_ok=True)
        # Written aside then renamed, so a draw running alongside never reads
        # a part-written tile
        partial = f"{path}.{os.getpid()}.{threading.get_ident()}"
        with open(partial, "wb") as f:
            f.write(response.content)
        os.replace(partial, path)
    try:
        rgb = np.asarray(Image.open(path).convert("RGB"), dtype=np.float64)
    except OSError:
        return None
    return rgb[..., 0] * 256 + rgb[..., 1] + rgb[..., 2] / 256 - 32768


def _window(a: np.ndarray, size: int, reduce: np.ufunc) -> np.ndarray:
    """reduce (np.minimum or np.maximum) over a size x size window round
    each cell, done along rows then columns"""
    pad = size // 2
    rows, cols = a.shape
    padded = np.pad(a, ((pad, pad), (0, 0)), mode="edge")
    out = padded[:rows].copy()
    for i in range(1, size):
        reduce(out, padded[i : i + rows], out=out)
    padded = np.pad(out, ((0, 0), (pad, pad)), mode="edge")
    out = padded[:, :cols].copy()
    for i in range(1, size):
        reduce(out, padded[:, i : i + cols], out=out)
    return out


def _lakes(heights: np.ndarray) -> np.ndarray:
    """Where heights holds a lake: patches flat to LAKE_FLAT_M at least
    LAKE_MIN_PX across, as the tiles give a lake's surface one height"""
    flat = (
        _window(heights, 3, np.maximum) - _window(heights, 3, np.minimum) <= LAKE_FLAT_M
    )
    # Opening drops flat patches too small to be a lake
    core = _window(flat, LAKE_MIN_PX, np.minimum)
    lakes = _window(core, LAKE_MIN_PX, np.maximum) & flat
    # The flat test misses the shore's own pixels
    return _window(lakes, 3, np.maximum)


def _mean(a: np.ndarray, size: int) -> np.ndarray:
    """Mean over a size x size window round each cell"""
    pad = size // 2
    total = np.pad(a, pad + 1, mode="edge").cumsum(0).cumsum(1)
    rows, cols = a.shape
    s = size
    return (
        total[s : s + rows, s : s + cols]
        - total[:rows, s : s + cols]
        - total[s : s + rows, :cols]
        + total[:rows, :cols]
    ) / (size * size)


def _polders(heights: np.ndarray) -> np.ndarray:
    """Where heights holds land below sea level: shallow ground that isn't
    smooth sea bed at least LAKE_MIN_PX across, as buildings and trees make
    land rough"""
    p = np.pad(heights, 1, mode="edge")
    curvature = np.abs(
        p[:-2, 1:-1] + p[2:, 1:-1] + p[1:-1, :-2] + p[1:-1, 2:] - 4 * heights
    )
    smooth = _mean(curvature, POLDER_WINDOW_PX) <= POLDER_ROUGH_M
    shallow = (heights <= 0) & (heights > -POLDER_DEEPEST_M)
    # Opening drops smooth patches too small to be sea
    sea = _window(
        _window(shallow & smooth, LAKE_MIN_PX, np.minimum), LAKE_MIN_PX, np.maximum
    )
    return shallow & ~sea


def _tile_range(
    lats: Sequence[float] | np.ndarray, lons: Sequence[float] | np.ndarray, zoom: int
) -> TileRange:
    """(x0, y0, x1, y1) of the tiles covering lats and lons"""
    x0, y0 = _tile_xy(max(lats), min(lons), zoom)
    x1, y1 = _tile_xy(min(lats), max(lons), zoom)
    return int(x0), int(y0), int(x1), int(y1)


def _count(tiles: TileRange) -> int:
    x0, y0, x1, y1 = tiles
    return (x1 - x0 + 1) * (y1 - y0 + 1)


def _mosaic(zoom: int, tiles: TileRange) -> np.ndarray | None:
    """Heights of the tiles joined into one array, missing tiles at 0; None
    when none could be had"""
    x0, y0, x1, y1 = tiles
    mosaic = np.zeros(((y1 - y0 + 1) * TILE_SIZE, (x1 - x0 + 1) * TILE_SIZE))
    places = [(tx, ty) for tx in range(x0, x1 + 1) for ty in range(y0, y1 + 1)]
    with ThreadPoolExecutor(DOWNLOADS) as pool:
        found = pool.map(lambda place: _tile(zoom, *place), places)
    have_any = False
    for (tx, ty), tile in zip(places, found):
        if tile is None:
            continue
        have_any = True
        r, c = (ty - y0) * TILE_SIZE, (tx - x0) * TILE_SIZE
        mosaic[r : r + TILE_SIZE, c : c + TILE_SIZE] = tile
    return mosaic if have_any else None


def _sample(
    mosaic: np.ndarray, zoom: int, tiles: TileRange, lat: np.ndarray, lon: np.ndarray
) -> np.ndarray:
    """mosaic's values at each lat, lon"""
    n = 2**zoom
    mx = ((lon + 180) / 360 * n - tiles[0]) * TILE_SIZE
    my = (
        (1 - np.arcsinh(np.tan(np.radians(lat))) / np.pi) / 2 * n - tiles[1]
    ) * TILE_SIZE
    mx = np.clip(mx.astype(int), 0, mosaic.shape[1] - 1)
    my = np.clip(my.astype(int), 0, mosaic.shape[0] - 1)
    return mosaic[my, mx]


def relief(
    lat_lon: Callable[[float, float], LatLon],
    width: int,
    height: int,
    metres_per_px: float,
) -> tuple[str, list[tuple[float, float, float]]] | None:
    """(base64 PNG, [(lat, lon, ft) of spot heights, highest first]) of light
    shaded relief for a width x height view, lat_lon(px, py) giving each
    pixel's position; None when no tiles could be had"""
    corners = [lat_lon(x, y) for x in (0, width) for y in (0, height)]
    lats = [c[0] for c in corners]
    lons = [c[1] for c in corners]
    mid = math.radians((min(lats) + max(lats)) / 2)
    zoom = int(math.log2(156543.03 * math.cos(mid) / max(metres_per_px, 1)))
    zoom = max(MIN_ZOOM, min(MAX_ZOOM, zoom))
    while True:
        tiles = _tile_range(lats, lons, zoom)
        if _count(tiles) <= MAX_TILES or zoom == MIN_ZOOM:
            break
        zoom -= 1
    mosaic = _mosaic(zoom, tiles)
    if mosaic is None:
        return None

    # Height under every view pixel, sampled from the mosaic
    xs, ys = np.meshgrid(np.arange(width) + 0.5, np.arange(height) + 0.5)
    positions = [lat_lon(x, y) for x, y in ((0, 0), (width, 0), (0, height))]
    # The view's projection is linear in lat and lon, so three corners fix it
    (la0, lo0), (la1, lo1), (la2, lo2) = positions
    lat = la0 + (la1 - la0) * xs / width + (la2 - la0) * ys / height
    lon = lo0 + (lo1 - lo0) * xs / width + (lo2 - lo0) * ys / height
    raw = _sample(mosaic, zoom, tiles, lat, lon)
    # The tiles give the sea's depth below zero; the finer tiles below, when
    # they can be had, also find lakes and land below sea level
    sea = raw <= 0
    lake_zoom = max(zoom, LAKE_ZOOM)
    lake_tiles = _tile_range(lats, lons, lake_zoom)
    if _count(lake_tiles) <= MAX_LAKE_TILES:
        lake_heights = _mosaic(lake_zoom, lake_tiles)
        if lake_heights is not None:
            water = (lake_heights <= 0) & ~_polders(lake_heights) | _lakes(lake_heights)
            sea = _sample(water, lake_zoom, lake_tiles, lat, lon)
    heights = np.maximum(raw, 0)

    # Hill shading from the slope, the sea and flat ground left as paper
    dy, dx = np.gradient(heights, metres_per_px)
    slope = np.arctan(np.hypot(dx, dy))
    aspect = np.arctan2(-dx, dy)
    sun_az, sun_alt = math.radians(SUN_AZIMUTH), math.radians(SUN_ALTITUDE)
    lit = np.sin(sun_alt) * np.cos(slope) + np.cos(sun_alt) * np.sin(slope) * np.cos(
        sun_az - aspect
    )
    flat = np.sin(sun_alt)
    shade = np.clip((lit - flat) / (1 - flat), -1, 1)
    # Shadowed slopes darken; higher ground a touch darker too
    tone = 1 - np.clip(-shade, 0, 1) * 0.6 - np.clip(heights / 3000, 0, 1) * 0.25
    grey = LIGHTEST - (1 - np.clip(tone, 0, 1)) * (LIGHTEST - DARKEST)
    rgb = np.repeat((grey * 255)[..., None], 3, axis=2)
    rgb[sea] = SEA
    image = Image.fromarray(rgb.astype(np.uint8), mode="RGB")
    buffer = io.BytesIO()
    image.save(buffer, format="PNG", optimize=True)

    spots = [
        (float(lat[r, c]), float(lon[r, c]), float(heights[r, c]) * M_TO_FT)
        for r, c in _summits(heights)
    ]
    return base64.b64encode(buffer.getvalue()).decode(), spots


def _summits(heights: np.ndarray) -> list[tuple[int, int]]:
    """(row, col) of the highest summits away from the edges, where the scale
    bar and north arrow sit, spaced apart and highest first"""
    inner = np.full(heights.shape, -1.0)
    inner[EDGE_PX:-EDGE_PX, EDGE_PX:-EDGE_PX] = heights[
        EDGE_PX:-EDGE_PX, EDGE_PX:-EDGE_PX
    ]
    # Each block's highest pixel
    rows, cols = (n // SPOT_BLOCK_PX for n in inner.shape)
    blocks = inner[: rows * SPOT_BLOCK_PX, : cols * SPOT_BLOCK_PX]
    blocks = blocks.reshape(rows, SPOT_BLOCK_PX, cols, SPOT_BLOCK_PX).transpose(
        0, 2, 1, 3
    )
    blocks = blocks.reshape(rows, cols, -1)
    best = blocks.argmax(axis=2)
    tops = np.take_along_axis(blocks, best[..., None], axis=2)[..., 0]
    # A summit is a block higher than every block around it
    reach = max(1, SPOT_SPACING_PX // SPOT_BLOCK_PX // 2)
    padded = np.pad(tops, reach, constant_values=-1.0)
    window = np.lib.stride_tricks.sliding_window_view(padded, (2 * reach + 1,) * 2)
    summit = (tops >= window.max(axis=(2, 3))) & (tops > 0)
    found = []
    for br, bc in sorted(zip(*np.nonzero(summit)), key=lambda b: -tops[b]):
        r = br * SPOT_BLOCK_PX + best[br, bc] // SPOT_BLOCK_PX
        c = bc * SPOT_BLOCK_PX + best[br, bc] % SPOT_BLOCK_PX
        if found and heights[r, c] * M_TO_FT < MIN_SPOT_FT:
            break
        if all(math.hypot(r - fr, c - fc) >= SPOT_SPACING_PX for fr, fc in found):
            found.append((r, c))
            if len(found) == MAX_SPOTS:
                break
    return found


# A heights request needing more tiles than this drops a zoom level
MAX_HEIGHT_TILES = 64


def heights(lats: np.ndarray, lons: np.ndarray) -> tuple[np.ndarray, np.ndarray] | None:
    """(terrain height, m, whether it's water) at each lat, lon, from the
    finest zoom whose tiles stay within MAX_HEIGHT_TILES; None when no tile
    could be had. Water is the sea, at or below sea level and not a polder,
    and lakes where the tiles are fine enough to find them"""
    zoom = MAX_ZOOM
    tiles = _tile_range(lats.ravel(), lons.ravel(), zoom)
    while zoom > MIN_ZOOM and _count(tiles) > MAX_HEIGHT_TILES:
        zoom -= 1
        tiles = _tile_range(lats.ravel(), lons.ravel(), zoom)
    mosaic = _mosaic(zoom, tiles)
    if mosaic is None:
        return None
    water = (mosaic <= 0) & ~_polders(mosaic)
    if zoom >= LAKE_ZOOM:
        water |= _lakes(mosaic)
    return _sample(mosaic, zoom, tiles, lats, lons), _sample(
        water, zoom, tiles, lats, lons
    )


# Spacing of the samples along and across a corridor, nm
CORRIDOR_STEP_NM = 0.2


class Ground:
    """Terrain heights over an area, loaded once and sampled along corridors"""

    def __init__(
        self,
        mosaic: np.ndarray,
        zoom: int,
        tiles: TileRange,
        bounds: tuple[float, float, float, float],
    ):
        self._mosaic = mosaic
        self._zoom = zoom
        self._tiles = tiles
        # (south, west, north, east) the area covers
        self.bounds = bounds

    @classmethod
    def load(cls, points: Sequence[LatLon], margin_nm: float) -> "Ground | None":
        """Heights round points ((lat, lon) pairs) out to margin_nm, from the
        finest zoom whose tiles stay within MAX_HEIGHT_TILES; None when no
        tile could be had"""
        lats = [p[0] for p in points]
        lons = [p[1] for p in points]
        scale = max(math.cos(math.radians(max(abs(min(lats)), abs(max(lats))))), 0.1)
        south, north = min(lats) - margin_nm / 60, max(lats) + margin_nm / 60
        west = min(lons) - margin_nm / (60 * scale)
        east = max(lons) + margin_nm / (60 * scale)
        zoom = MAX_ZOOM
        tiles = _tile_range([south, north], [west, east], zoom)
        while zoom > MIN_ZOOM and _count(tiles) > MAX_HEIGHT_TILES:
            zoom -= 1
            tiles = _tile_range([south, north], [west, east], zoom)
        mosaic = _mosaic(zoom, tiles)
        if mosaic is None:
            return None
        # The sea and polders count as sea level
        return cls(
            np.maximum(mosaic, 0) * M_TO_FT, zoom, tiles, (south, west, north, east)
        )

    def covers(self, points: Iterable[LatLon]) -> bool:
        south, west, north, east = self.bounds
        return all(south <= lat <= north and west <= lon <= east for lat, lon in points)

    def corridor(
        self,
        path: Sequence[LatLon],
        half_width_nm: float,
        step_nm: float = CORRIDOR_STEP_NM,
    ) -> tuple[np.ndarray, np.ndarray]:
        """(distance along path, nm; highest ground across the corridor, ft) at
        points every step_nm along path, a list of (lat, lon), checking
        half_width_nm either side"""
        across = np.arange(-half_width_nm, half_width_nm + step_nm / 2, step_nm)
        distances, lats, lons = [], [], []
        start = 0.0
        segments = list(zip(path, path[1:]))
        for n, (a, b) in enumerate(segments):
            scale = math.cos(math.radians(a[0]))
            dx, dy = (b[1] - a[1]) * 60 * scale, (b[0] - a[0]) * 60
            length = math.hypot(dx, dy)
            if length < 1e-6:
                continue
            ux, uy = dx / length, dy / length
            along = np.arange(0, length, step_nm)
            if n == len(segments) - 1:
                along = np.append(along, length)
            # Each point along, then across from left to right
            x = along[:, None] * ux + across[None, :] * uy
            y = along[:, None] * uy - across[None, :] * ux
            lats.append(a[0] + y / 60)
            lons.append(a[1] + x / (60 * scale))
            distances.append(start + along)
            start += length
        if not distances:
            return np.zeros(1), np.zeros(1)
        lat, lon = np.concatenate(lats), np.concatenate(lons)
        heights = _sample(self._mosaic, self._zoom, self._tiles, lat, lon)
        return np.concatenate(distances), heights.max(axis=1)
