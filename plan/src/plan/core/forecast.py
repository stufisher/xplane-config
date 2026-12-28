"""Forecast fields from X-Plane's real weather GRIB2 files, blended by time
between the files either side of now, as the sim does, and live ones from NOAA."""

import glob
import logging
import os
import re
import struct
import threading
from dataclasses import dataclass
from datetime import datetime
from datetime import timedelta
from typing import Iterable

import numpy as np

from .grib import ABOVE_GROUND
from .grib import AVERAGE
from .grib import CB_COVER
from .grib import CLOUD
from .grib import CONVECTIVE_BASE
from .grib import CONVECTIVE_RATE
from .grib import CONVECTIVE_TOP
from .grib import GROUND
from .grib import HEIGHT
from .grib import HIGH_CLOUD
from .grib import INSTANT
from .grib import LOW_CLOUD
from .grib import MASS
from .grib import MIDDLE_CLOUD
from .grib import MOISTURE
from .grib import PRECIP_RATE
from .grib import PRESSURE
from .grib import SNOW_DEPTH
from .grib import TEMPERATURE
from .grib import THERMAL
from .grib import TURB_STEPS
from .grib import BlendedWinds
from .grib import CloudCover
from .grib import Grid
from .grib import LiveGfs
from .grib import Message
from .grib import ScalarField
from .grib import TurbulenceAloft
from .grib import WindsAloft
from .grib import pressure_altitude_ft
from .grib import read_messages

logger = logging.getLogger(__name__)

# Forecasts are blended in steps of this, so the map changes only so often
STEP_MINUTES = 15
# Files further apart than this are not blended; the nearer one is used
MAX_GAP = timedelta(hours=9)
FILE_TIME = re.compile(r"GRIB-(\d{4})-(\d\d)-(\d\d)-(\d\d)\.(\d\d)-ZULU-")
# kg/m²/s of water is mm/s
MM_PER_HOUR = 3600
CM_PER_M = 100
# File kind of the depth of lying snow
SNOW = "snod-v2"
# File kind -> (template, category, parameter) of its field
KINDS = {
    "prcp": (INSTANT, MOISTURE, PRECIP_RATE),
    "cbcv-v2": (INSTANT, CLOUD, CB_COVER),
    "cbtp-v2": (INSTANT, MASS, HEIGHT),
    "temp-v2": (INSTANT, THERMAL, TEMPERATURE),
    SNOW: (INSTANT, MOISTURE, SNOW_DEPTH),
}
# File kinds of several fields, read as WindsAloft, TurbulenceAloft and CloudCover
WINDS, TURB, CLOUDS = "wind-v2", "turb-v2", "ccov"
# What a file is read as
Aloft = ScalarField | WindsAloft | TurbulenceAloft | CloudCover
# Kinds with several levels -> the (level type, level) used
LEVELS = {"temp-v2": (ABOVE_GROUND, 2)}

# Level of cloud -> its level type
CLOUD_LAYERS = {LOW_CLOUD: 214, MIDDLE_CLOUD: 224, HIGH_CLOUD: 234}

# Cover from which there is CB to show
CB_FROM = 0.25
# Eddy dissipation rate from which turbulence is moderate and severe, for a
# medium-sized aircraft
MODERATE_TURB, SEVERE_TURB = 0.20, 0.45
# TODO: confirm the unit of the CB tops in X-Plane's files by flying past one.
# They are labelled as metres, which is far too high, and read as feet they are
# about a third below NOAA's pressures for the same clouds. True scales them to
# match NOAA, False takes them as feet
SCALE_CB_TOPS = True
CB_TOP_FT = 1.55 if SCALE_CB_TOPS else 1
# NOAA's recipe for CB, cb_cover() in its post-processor's CLDRAD.f: cover from
# the average convective precipitation, 1e-6 kg/m²/s, on a log scale
CB_RATES = (1.6, 3.6, 8.1, 18.5, 39, 89, 197, 440, 984)
CB_COVERS = (0, 0.1, 0.2, 0.3, 0.4, 0.5, 0.6, 0.7, 0.8)
# and only in cloud that tops out above, and is deeper than, these, Pa
CB_TOP_PA, CB_DEPTH_PA = 40000, 30000
# Least distance between labelled tops, on the ground and on screen
LABEL_SPACING_NM = 120
LABEL_SPACING_PX = 90
# Only the highest top in each block this size can be labelled
LABEL_BLOCK_DEG = 1
# At zoom 0, where the world is one 256 px tile
EQUATOR_NM_PER_PX = 360 * 60 / 256


@dataclass
class Forecast:
    """A field at one time, from one file or a blend of two"""

    # UTC time it is for
    valid: datetime
    # Forecast runs it comes from, oldest first
    runs: list[datetime]
    # Changes whenever the values can
    version: str
    # (weight, field)
    parts: list[tuple[float, ScalarField]]
    scale: float
    # Whether it is NOAA's, not the sim's
    live: bool = False

    def sample(self, lats: np.ndarray, lons: np.ndarray) -> np.ndarray:
        """Values at every lat, as rows, and lon, as columns"""
        return self.scale * sum(
            weight * field.sample(lats, lons) for weight, field in self.parts
        )


def snow_field(message: Message) -> ScalarField:
    """Snow depth with 0 at sea, as sampling would spread the missing values
    there over the coast"""
    field = ScalarField.decode(message)
    field.values = np.nan_to_num(field.values)
    return field


def files_for(directory: str, kind: str, now: datetime):
    """(valid time, [(weight, path)]) of the kind's files to use at now, None
    without any"""
    files = []
    for path in glob.glob(
        os.path.join(glob.escape(directory), f"GRIB-*-ZULU-{kind}.grib")
    ):
        match = FILE_TIME.match(os.path.basename(path))
        if match:
            files.append((datetime(*map(int, match.groups())), path))
    if not files:
        return None
    step = now.replace(
        minute=now.minute // STEP_MINUTES * STEP_MINUTES, second=0, microsecond=0
    )
    before = max((f for f in files if f[0] <= step), default=None)
    after = min((f for f in files if f[0] > step), default=None)
    if before and after and before[0] < step and after[0] - before[0] <= MAX_GAP:
        weight = (step - before[0]) / (after[0] - before[0])
        return step, [(1 - weight, before[1]), (weight, after[1])]
    valid, path = min((f for f in (before, after) if f), key=lambda f: abs(f[0] - step))
    return valid, [(1.0, path)]


class Storms:
    """CB cover and tops, the higher of the files at each point, as averaging
    thins out storms that move between them. Tops are in feet."""

    def __init__(
        self,
        valid: datetime,
        runs: list[datetime],
        version: str,
        covers: list[ScalarField],
        tops: list[np.ndarray],
        live: bool = False,
    ):
        self.live = live
        self.valid = valid
        self.runs = runs
        self.version = version
        grid = covers[0].grid
        # Below 0 where there is no CB
        cover = np.maximum(np.maximum.reduce([field.values for field in covers]), 0)
        self._cover = ScalarField(runs[-1], grid, cover)
        self._labels: dict[int, list[tuple[float, float, int]]] = {}
        self._lock = threading.Lock()
        levels = np.round(np.maximum.reduce(tops) / 1000) * 10
        self._levels = ScalarField(runs[-1], grid, levels)
        self._peaks = _peaks(grid, cover, levels)

    def sample(self, lats: np.ndarray, lons: np.ndarray) -> np.ndarray:
        """Cover, 0 to 1, at every lat, as rows, and lon, as columns"""
        return self._cover.sample(lats, lons)

    def at(self, lats: np.ndarray, lons: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        """(cover, top as a flight level) at each (lat, lon) pair"""
        return self._cover.nearest(lats, lons), self._levels.nearest(lats, lons)

    def labels(self, zoom: int) -> list[tuple[float, float, int]]:
        """(lat, lon, top as a flight level) of the tops to show at a map zoom,
        highest first and spaced so that they don't overlap"""
        with self._lock:
            if zoom not in self._labels:
                self._labels[zoom] = self._spaced(
                    LABEL_SPACING_PX * EQUATOR_NM_PER_PX / 2**zoom
                )
            return self._labels[zoom]

    def _spaced(self, equator_nm: float):
        lats, lons, levels = self._peaks
        lat, lon = np.radians(lats), np.radians(lons)
        points = np.stack(
            [np.cos(lat) * np.cos(lon), np.cos(lat) * np.sin(lon), np.sin(lat)], 1
        )
        # The map stretches with latitude, so a pixel is fewer nm further north
        spacing = np.maximum(LABEL_SPACING_NM, equator_nm * np.cos(lat))
        nearest = np.cos(np.minimum(np.radians(spacing / 60), np.pi))
        free = np.ones(len(lats), dtype=bool)
        labels = []
        for n in range(len(lats)):
            if free[n]:
                labels.append((float(lats[n]), float(lons[n]), int(levels[n])))
                free &= points @ points[n] < nearest[n]
        return labels


def _peaks(
    grid: Grid, cover: np.ndarray, levels: np.ndarray
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """(lats, lons, flight levels) of the highest top in each block of the grid
    with CB, the one with most cover among equals, highest first"""
    j, i = np.nonzero(cover >= CB_FROM)
    order = np.lexsort((-cover[j, i], -levels[j, i]))
    j, i = j[order], i[order]
    block = round(LABEL_BLOCK_DEG / grid.di)
    _, first = np.unique(j // block * grid.ni + i // block, return_index=True)
    first.sort()
    j, i = j[first], i[first]
    lats = grid.lat1 + j * grid.dj * (-1 if grid.south else 1)
    return lats, (grid.lon1 + i * grid.di + 180) % 360 - 180, levels[j, i]


class Turbulence:
    """Turbulence at many altitudes, between the times of the files"""

    def __init__(
        self, valid: datetime, version: str, parts: list[tuple[float, TurbulenceAloft]]
    ):
        self.valid = valid
        self.version = version
        self.runs = sorted({levels.run for _, levels in parts})
        self._parts = parts

    def altitude(self, altitude_ft: float) -> float:
        """The altitude nearest this one that there is a forecast for"""
        return min(self._parts[0][1].altitudes, key=lambda a: abs(a - altitude_ft))

    def level(self, altitude_ft: float) -> ScalarField:
        """The field nearest the altitude; slow the first time for each"""
        nearest = self.altitude(altitude_ft)
        fields = [(weight, levels.field(nearest)) for weight, levels in self._parts]
        first = fields[0][1]
        values = sum(
            weight / TURB_STEPS * field.values.astype(np.float32)
            for weight, field in fields
        )
        return ScalarField(first.run, first.grid, values)

    def load(self, altitudes: Iterable[float]):
        """Decode the levels nearest the altitudes, for at(); slow"""
        for altitude in {self.altitude(a) for a in altitudes}:
            for _, levels in self._parts:
                levels.field(altitude)

    def at(
        self, lats: np.ndarray, lons: np.ndarray, altitude_ft: float
    ) -> np.ndarray | None:
        """Values at each (lat, lon) pair from the level nearest the altitude,
        None unless it is loaded"""
        nearest = self.altitude(altitude_ft)
        if not all(levels.has(nearest) for _, levels in self._parts):
            return None
        return sum(
            weight / TURB_STEPS * levels.field(nearest).nearest(lats, lons)
            for weight, levels in self._parts
        )


class SimForecast:
    """Forecasts from the sim's real weather folder"""

    def __init__(self, directory: str):
        self._directory = directory
        # Kind -> path -> (modified time, field) of the files in use
        self._fields: dict[str, dict[str, tuple[int, Aloft]]] = {}
        self._lock = threading.Lock()
        self._storms: Storms | None = None

    def precipitation(self, now: datetime) -> Forecast | None:
        """Precipitation rate, mm/h, at now (UTC), None without a readable file"""
        return self._forecast("prcp", now, MM_PER_HOUR)

    def temperature(self, now: datetime) -> Forecast | None:
        """Temperature 2 m above the ground, K, at now (UTC), None without a
        readable file"""
        return self._forecast("temp-v2", now)

    def snow_depth(self, now: datetime) -> Forecast | None:
        """Depth of lying snow, cm, at now (UTC), None without a readable file"""
        return self._forecast(SNOW, now, CM_PER_M)

    def _forecast(self, kind: str, now: datetime, scale: float = 1) -> Forecast | None:
        found = self._read(kind, now)
        if found is None:
            return None
        valid, version, weighted = found
        return Forecast(
            valid=valid,
            runs=sorted({field.run for _, field in weighted}),
            version=version,
            parts=weighted,
            scale=scale,
        )

    def winds(self, now: datetime) -> BlendedWinds | None:
        """Winds aloft at now (UTC), None without a readable file"""
        found = self._read(WINDS, now)
        return BlendedWinds(*found) if found else None

    def turbulence(self, now: datetime) -> Turbulence | None:
        """Turbulence at now (UTC), None without a readable file"""
        found = self._read(TURB, now)
        return Turbulence(*found) if found else None

    def clouds(self, now: datetime) -> dict[int, Forecast] | None:
        """LOW_CLOUD, MIDDLE_CLOUD and HIGH_CLOUD -> its cover, 0 to 1, at now
        (UTC), None without a readable file"""
        found = self._read(CLOUDS, now)
        if found is None:
            return None
        valid, version, weighted = found
        return {
            level: Forecast(
                valid=valid,
                runs=sorted({cover.run for _, cover in weighted}),
                version=version,
                parts=[(weight, cover.fields[level]) for weight, cover in weighted],
                scale=0.01,
            )
            for level in weighted[0][1].fields
        }

    def storms(self, now: datetime) -> Storms | None:
        """CB cover and tops at now (UTC), None without readable files"""
        cover, tops = self._read("cbcv-v2", now), self._read("cbtp-v2", now)
        if cover is None or tops is None:
            return None
        valid, version, covers = cover
        _, tops_version, tops = tops
        version = f"{version}-{tops_version}"
        known = self._storms
        if known and known.version == version:
            return known
        self._storms = storms = Storms(
            valid=valid,
            runs=sorted({field.run for _, field in covers}),
            version=version,
            covers=[field for _, field in covers],
            tops=[field.values * CB_TOP_FT for _, field in tops],
        )
        return storms

    def _read(self, kind: str, now: datetime):
        """(valid time, version, [(weight, field)]) of the kind at now, None
        without a readable file"""
        with self._lock:
            found = files_for(self._directory, kind, now)
            if found is None:
                return None
            valid, weighted = found
            try:
                fields = {path: self._field(kind, path) for _, path in weighted}
            except (OSError, ValueError, IndexError, struct.error) as e:
                logger.warning(f"Could not read the {kind} forecast: {e}")
                return None
            self._fields[kind] = fields
        version = "-".join(
            [f"{valid:%Y%m%d%H%M}", *(str(modified) for modified, _ in fields.values())]
        )
        return valid, version, [(weight, fields[path][1]) for weight, path in weighted]

    def _field(self, kind: str, path: str) -> tuple[int, Aloft]:
        modified = os.stat(path).st_mtime_ns
        known = self._fields.get(kind, {}).get(path)
        if known and known[0] == modified:
            return known
        if kind == WINDS:
            return modified, WindsAloft(path)
        if kind == TURB:
            return modified, TurbulenceAloft(path)
        if kind == CLOUDS:
            return modified, CloudCover(path)
        for message in read_messages(path):
            if (message.template, message.category, message.parameter) != KINDS[kind]:
                continue
            if LEVELS.get(kind) in (None, (message.level_type, message.level)):
                decode = snow_field if kind == SNOW else ScalarField.decode
                return modified, decode(message)
        raise ValueError(f"nothing to use in {os.path.basename(path)}")


@dataclass
class LiveFields:
    """One live forecast, as SimForecast's methods give the sim's"""

    precipitation: Forecast
    temperature: Forecast
    snow_depth: Forecast
    clouds: dict[int, Forecast]
    storms: Storms


class LiveForecast(LiveGfs):
    """Live precipitation, temperature, snow depth, cloud, and CB estimated by
    NOAA's recipe"""

    name, prefix, grid = "forecast", "forecast", "0p25"
    params = {
        name: "on"
        for name in (
            "var_PRATE",
            "var_CPRAT",
            "var_TMP",
            "var_SNOD",
            "var_LCDC",
            "var_MCDC",
            "var_HCDC",
            "var_PRES",
            "lev_surface",
            "lev_2_m_above_ground",
            "lev_low_cloud_layer",
            "lev_middle_cloud_layer",
            "lev_high_cloud_layer",
            "lev_convective_cloud_bottom_level",
            "lev_convective_cloud_top_level",
        )
    }

    def _read(self, path: str) -> LiveFields:
        messages = {
            (m.template, m.category, m.parameter, m.level_type): m
            for m in read_messages(path)
        }

        def message(*key: int) -> Message:
            if key not in messages:
                raise ValueError(f"{key} missing in {os.path.basename(path)}")
            return messages[key]

        def field(*key: int) -> ScalarField:
            return ScalarField.decode(message(*key))

        rain = field(INSTANT, MOISTURE, PRECIP_RATE, GROUND)
        valid = messages[INSTANT, MOISTURE, PRECIP_RATE, GROUND].valid
        version = "live_" + os.path.splitext(os.path.basename(path))[0]

        def forecast(values: ScalarField, scale: float = 1) -> Forecast:
            return Forecast(
                valid, [rain.run], version, [(1.0, values)], scale, live=True
            )

        cover, tops = estimated_cb(
            field(AVERAGE, MOISTURE, CONVECTIVE_RATE, GROUND).values,
            field(INSTANT, MASS, PRESSURE, CONVECTIVE_BASE).values,
            field(INSTANT, MASS, PRESSURE, CONVECTIVE_TOP).values,
        )
        return LiveFields(
            precipitation=forecast(rain, MM_PER_HOUR),
            temperature=forecast(field(INSTANT, THERMAL, TEMPERATURE, ABOVE_GROUND)),
            snow_depth=forecast(
                snow_field(message(INSTANT, MOISTURE, SNOW_DEPTH, GROUND)), CM_PER_M
            ),
            clouds={
                level: forecast(field(INSTANT, CLOUD, level, layer), 0.01)
                for level, layer in CLOUD_LAYERS.items()
            },
            storms=Storms(
                valid,
                [rain.run],
                version,
                covers=[ScalarField(rain.run, rain.grid, cover)],
                tops=[tops],
                live=True,
            ),
        )


def estimated_cb(
    rate: np.ndarray, base: np.ndarray, top: np.ndarray
) -> tuple[np.ndarray, np.ndarray]:
    """(cover, top in feet) of CB from the average convective precipitation,
    kg/m²/s, and the convective cloud's base and top, Pa, NaN without any; both
    0 where there is no CB"""
    cover = np.interp(
        np.log(np.maximum(rate, 1e-12) * 1e6), np.log(CB_RATES), CB_COVERS
    )
    storm = (cover > 0) & (top < CB_TOP_PA) & (base - top > CB_DEPTH_PA)
    height = pressure_altitude_ft(np.where(storm, top, 101325) / 100)
    return np.where(storm, cover, 0).astype(np.float32), np.where(storm, height, 0)
