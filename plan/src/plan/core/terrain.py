"""Shaded relief and spot heights for a chart's plan view, from the AWS open
elevation tiles (Terrarium PNGs: height = R*256 + G + B/256 - 32768 m),
cached on disk so a chart drawn once works offline."""

import base64
import io
import logging
import math
import os

import httpx
import numpy as np
from PIL import Image

logger = logging.getLogger(__name__)

TILE_URL = "https://s3.amazonaws.com/elevation-tiles-prod/terrarium/{z}/{x}/{y}.png"
CACHE_DIR = os.path.expanduser("~/.cache/plan/terrain")
TILE_SIZE = 256
MIN_ZOOM, MAX_ZOOM = 6, 12
# More tiles than this for one view and the zoom is dropped a level
MAX_TILES = 36
M_TO_FT = 3.28084
# Relief is kept light so the chart's ink stays readable: 1.0 is paper
LIGHTEST, DARKEST = 1.0, 0.72
# The spot height is looked for this far inside the view, px
EDGE_PX = 50
# Sea tint, pale blue as on charts; land stays paper, shaded
SEA = (214, 232, 245)
# Sun from the north-west, 45° up, as on most shaded relief
SUN_AZIMUTH, SUN_ALTITUDE = 315, 45


def _tile_xy(lat, lon, zoom):
    """Fractional Web Mercator tile coordinates"""
    n = 2**zoom
    x = (lon + 180) / 360 * n
    y = (1 - math.asinh(math.tan(math.radians(lat))) / math.pi) / 2 * n
    return x, y


def _tile(z, x, y) -> np.ndarray | None:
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
        with open(path, "wb") as f:
            f.write(response.content)
    try:
        rgb = np.asarray(Image.open(path).convert("RGB"), dtype=np.float64)
    except OSError:
        return None
    return rgb[..., 0] * 256 + rgb[..., 1] + rgb[..., 2] / 256 - 32768


def relief(lat_lon, width, height, metres_per_px):
    """(base64 PNG, (lat, lon, ft) of the highest point) of light shaded relief
    for a width x height view, lat_lon(px, py) giving each pixel's position;
    None when no tiles could be had"""
    corners = [lat_lon(x, y) for x in (0, width) for y in (0, height)]
    lats = [c[0] for c in corners]
    lons = [c[1] for c in corners]
    mid = math.radians((min(lats) + max(lats)) / 2)
    zoom = int(math.log2(156543.03 * math.cos(mid) / max(metres_per_px, 1)))
    zoom = max(MIN_ZOOM, min(MAX_ZOOM, zoom))
    while True:
        x0, y0 = _tile_xy(max(lats), min(lons), zoom)
        x1, y1 = _tile_xy(min(lats), max(lons), zoom)
        tx0, ty0, tx1, ty1 = int(x0), int(y0), int(x1), int(y1)
        if (tx1 - tx0 + 1) * (ty1 - ty0 + 1) <= MAX_TILES or zoom == MIN_ZOOM:
            break
        zoom -= 1

    mosaic = np.zeros(((ty1 - ty0 + 1) * TILE_SIZE, (tx1 - tx0 + 1) * TILE_SIZE))
    have_any = False
    for tx in range(tx0, tx1 + 1):
        for ty in range(ty0, ty1 + 1):
            tile = _tile(zoom, tx, ty)
            if tile is None:
                continue
            have_any = True
            r, c = (ty - ty0) * TILE_SIZE, (tx - tx0) * TILE_SIZE
            mosaic[r : r + TILE_SIZE, c : c + TILE_SIZE] = tile
    if not have_any:
        return None

    # Height under every view pixel, sampled from the mosaic
    xs, ys = np.meshgrid(np.arange(width) + 0.5, np.arange(height) + 0.5)
    positions = [lat_lon(x, y) for x, y in ((0, 0), (width, 0), (0, height))]
    # The view's projection is linear in lat and lon, so three corners fix it
    (la0, lo0), (la1, lo1), (la2, lo2) = positions
    lat = la0 + (la1 - la0) * xs / width + (la2 - la0) * ys / height
    lon = lo0 + (lo1 - lo0) * xs / width + (lo2 - lo0) * ys / height
    n = 2**zoom
    mx = ((lon + 180) / 360 * n - tx0) * TILE_SIZE
    my = ((1 - np.arcsinh(np.tan(np.radians(lat))) / np.pi) / 2 * n - ty0) * TILE_SIZE
    mx = np.clip(mx.astype(int), 0, mosaic.shape[1] - 1)
    my = np.clip(my.astype(int), 0, mosaic.shape[0] - 1)
    raw = mosaic[my, mx]
    # The tiles give the sea's depth below zero
    sea = raw <= 0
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

    # Highest point away from the edges, where the scale bar and north arrow sit
    inner = np.full(heights.shape, -1.0)
    inner[EDGE_PX:-EDGE_PX, EDGE_PX:-EDGE_PX] = heights[EDGE_PX:-EDGE_PX, EDGE_PX:-EDGE_PX]
    top = np.unravel_index(np.argmax(inner), heights.shape)
    peak = (float(lat[top]), float(lon[top]), float(heights[top]) * M_TO_FT)
    return base64.b64encode(buffer.getvalue()).decode(), peak
