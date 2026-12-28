"""Winds aloft and single fields from X-Plane's real weather GRIB2 files, and
live GFS forecasts fetched from NOAA NOMADS.

Only what those files use is supported: a regular lat/lon grid (template 3.0),
complex packing with spatial differencing (template 5.3) or JPEG 2000 (5.40).
"""

import glob
import io
import logging
import math
import os
import struct
import threading
import time
from dataclasses import dataclass
from datetime import datetime
from datetime import timedelta
from datetime import timezone

import httpx
import numpy as np
from PIL import Image

from .paths import CACHE_DIR
from .units import MS_TO_KT

logger = logging.getLogger(__name__)

# GRIB2 meteorological parameters, discipline 0 category 2
U_WIND, V_WIND = 2, 3
# Discipline 0 category 1: precipitation rate, kg/m²/s
MOISTURE, PRECIP_RATE = 1, 7
# Category 1 too: the part of it from convection, under NOAA's own number as its
# averages are
CONVECTIVE_RATE = 196
# Category 1 too: depth of lying snow, m, without a value at sea
SNOW_DEPTH = 11
# Category 6: cumulonimbus cover, a fraction; category 3: height
CLOUD, CB_COVER = 6, 25
# Category 6 too: cover of low, middle and high cloud, %
LOW_CLOUD, MIDDLE_CLOUD, HIGH_CLOUD = 3, 4, 5
# Category 19: turbulence as eddy dissipation rate, m^(2/3)/s
PHYSICAL, TURBULENCE = 19, 30
# Kept in steps of one part in this, finer than the files'
TURB_STEPS = 200
# Category 0: temperature, K
THERMAL, TEMPERATURE = 0, 0
MASS, HEIGHT = 3, 3
# Category 3 too: pressure, Pa
PRESSURE = 0
# Data template of JPEG 2000 packing
JPEG2000 = 40
# Product template of a value at one moment, not over a period
INSTANT = 0
# and of its average over a period
AVERAGE = 8
# Level types of the ground, and of the base and top of convective cloud
GROUND, CONVECTIVE_BASE, CONVECTIVE_TOP = 1, 242, 243
# Level type of isobaric surfaces, in Pa
ISOBARIC = 100
# Level type of heights above the ground, in m
ABOVE_GROUND = 103

# GFS 1° wind as X-Plane's real weather downloads it, from NOMADS
NOMADS_URL = "https://nomads.ncep.noaa.gov/cgi-bin/filter_gfs_{grid}.pl"
NOMADS_LEVELS_MB = (100, 150, 200, 250, 300, 400, 500, 600, 700, 800, 900, 950)
# A run is published a few hours after its time; older runs are tried in turn
GFS_RUN_HOURS = 6
GFS_RUNS_TRIED = 4
# Forecasts are every 3 hours; the one valid nearest now is used
GFS_STEP_HOURS = 3
LIVE_REFRESH_S = 1800
LIVE_DIR = os.path.join(CACHE_DIR, "gfs")


def pressure_altitude_ft(hpa: float) -> float:
    return 145366.45 * (1 - (hpa / 1013.25) ** 0.190284)


def signed(value: int, bits: int) -> int:
    """GRIB2 stores negative numbers as sign and magnitude, not two's complement"""
    sign = 1 << (bits - 1)
    return -(value & (sign - 1)) if value & sign else value


def unpack_bits(
    data: bytes, starts: np.ndarray, widths: np.ndarray | int
) -> np.ndarray:
    """Unsigned values from the bit each starts at and its width, up to 32"""
    # Eight bytes from the one each value starts in, as one number
    padded = np.frombuffer(data + bytes(8), dtype=np.uint8)
    first = starts // 8
    word = np.zeros(len(starts), dtype=np.uint64)
    for n in range(8):
        word = (word << np.uint64(8)) | padded[first + n]
    shift = (64 - starts % 8 - widths).astype(np.uint64)
    mask = (np.uint64(1) << np.asarray(widths, dtype=np.uint64)) - np.uint64(1)
    return ((word >> shift) & mask).astype(np.int64)


class BitReader:
    def __init__(self, data: bytes, pos: int = 0):
        self._data = data
        self._bit = pos * 8

    def read(self, bits: int) -> int:
        if bits == 0:
            return 0
        start, end = self._bit, self._bit + bits
        chunk = int.from_bytes(self._data[start // 8 : (end + 7) // 8], "big")
        self._bit = end
        return (chunk >> (-end % 8)) & ((1 << bits) - 1)

    def read_many(self, count: int, bits: int):
        """count values of the same width, then on to the next whole byte"""
        values = unpack_bits(self._data, self._bit + np.arange(count) * bits, bits)
        self._bit = (self._bit + count * bits + 7) // 8 * 8
        return values

    @property
    def position(self) -> int:
        return self._bit


@dataclass
class Grid:
    ni: int
    nj: int
    lat1: float
    lon1: float
    di: float
    dj: float
    # Rows run south from lat1 when True
    south: bool


@dataclass
class Message:
    # When the forecast was run and the time it is for, UTC
    run: datetime
    valid: datetime
    # Product template, INSTANT or one over a period
    template: int
    category: int
    parameter: int
    level_type: int
    level: int
    grid: Grid
    section5: bytes
    section7: bytes
    # Which grid points have a value, None when all do
    bitmap: np.ndarray | None


def read_messages(path: str) -> list[Message]:
    """Headers of every message, with the packed data left undecoded"""
    with open(path, "rb") as file:
        data = file.read()
    messages = []
    pos = data.find(b"GRIB")
    while pos >= 0:
        total = struct.unpack(">Q", data[pos + 8 : pos + 16])[0]
        end = pos + total
        p = pos + 16
        run = valid = template = category = parameter = level_type = level = None
        grid = section5 = section7 = bitmap = None
        while p < end - 4:
            length, number = struct.unpack(">IB", data[p : p + 5])
            body = data[p : p + length]
            if number == 1:
                run = datetime(*struct.unpack(">HBBBBB", body[12:19]))
            elif number == 3:
                ni, nj = struct.unpack(">II", body[30:38])
                lat1 = signed(struct.unpack(">I", body[46:50])[0], 32) / 1e6
                lon1 = signed(struct.unpack(">I", body[50:54])[0], 32) / 1e6
                di, dj = (v / 1e6 for v in struct.unpack(">II", body[63:71]))
                grid = Grid(ni, nj, lat1, lon1, di, dj, south=not body[71] & 0x40)
            elif number == 4:
                template = struct.unpack(">H", body[7:9])[0]
                category, parameter = body[9], body[10]
                # In hours in all these files
                valid = run + timedelta(hours=struct.unpack(">I", body[18:22])[0])
                level_type = body[22]
                level = struct.unpack(">I", body[24:28])[0]
            elif number == 5:
                section5 = body
            elif number == 6 and body[5] == 0:
                bits = np.unpackbits(np.frombuffer(body[6:], dtype=np.uint8))
                bitmap = bits[: grid.ni * grid.nj].astype(bool)
            elif number == 7:
                section7 = body
            p += length
        messages.append(
            Message(
                run,
                valid,
                template,
                category,
                parameter,
                level_type,
                level,
                grid,
                section5,
                section7,
                bitmap,
            )
        )
        pos = data.find(b"GRIB", end)
    return messages


def unpack_complex(section5: bytes, section7: bytes, npoints: int):
    """Values of a template 5.3 message: complex packing, spatial differencing"""
    reference = struct.unpack(">f", section5[11:15])[0]
    binary_scale = signed(struct.unpack(">H", section5[15:17])[0], 16)
    decimal_scale = signed(struct.unpack(">H", section5[17:19])[0], 16)
    nbits = section5[19]
    ngroups = struct.unpack(">I", section5[31:35])[0]
    width_reference = section5[35]
    width_bits = section5[36]
    length_reference = struct.unpack(">I", section5[37:41])[0]
    length_increment = section5[41]
    last_length = struct.unpack(">I", section5[42:46])[0]
    length_bits = section5[46]
    order = section5[47]
    extra_octets = section5[48]

    bits = BitReader(section7, 5)
    first_values = [
        signed(bits.read(extra_octets * 8), extra_octets * 8) for _ in range(order)
    ]
    overall_min = signed(bits.read(extra_octets * 8), extra_octets * 8)

    references = bits.read_many(ngroups, nbits)
    widths = bits.read_many(ngroups, width_bits) + width_reference
    lengths = length_reference + bits.read_many(ngroups, length_bits) * length_increment
    lengths[-1] = last_length

    # Each value's width, and the bit it starts at after all those before it
    each_width = np.repeat(widths, lengths)
    starts = bits.position + np.cumsum(each_width) - each_width
    values = np.repeat(references, lengths) + unpack_bits(section7, starts, each_width)
    values = values[:npoints]

    # Undo the spatial differencing; the first values are stored separately
    values[order:] += overall_min
    values[:order] = first_values
    if order == 1:
        values = np.cumsum(values)
    elif order == 2:
        # First differences, then the values
        values[1] -= values[0]
        values[1:] = np.cumsum(values[1:])
        values = np.cumsum(values)

    scale = 2.0**binary_scale
    divisor = 10.0**decimal_scale
    return (reference + values * scale) / divisor


def unpack_jpeg2000(section5: bytes, section7: bytes, npoints: int):
    """Values of a template 5.40 message: one JPEG 2000 image"""
    reference = struct.unpack(">f", section5[11:15])[0]
    binary_scale = signed(struct.unpack(">H", section5[15:17])[0], 16)
    decimal_scale = signed(struct.unpack(">H", section5[17:19])[0], 16)
    # No bits per value: the same value everywhere, without an image
    if section5[19] == 0:
        packed = np.zeros(npoints)
    else:
        packed = np.asarray(Image.open(io.BytesIO(section7[5:]))).astype(float).ravel()
    return (reference + packed * 2.0**binary_scale) / 10.0**decimal_scale


def cubic_weights(f: np.ndarray) -> np.ndarray:
    """Catmull-Rom weights, (4, n), of the points at -1, 0, 1 and 2 for
    fractions f between the middle two"""
    return np.stack(
        [
            ((2 - f) * f - 1) * f / 2,
            ((3 * f - 5) * f * f + 2) / 2,
            ((4 - 3 * f) * f + 1) * f / 2,
            (f - 1) * f * f / 2,
        ]
    )


class ScalarField:
    """One field over the whole globe"""

    def __init__(self, run: datetime, grid: Grid, values: np.ndarray):
        self.run = run
        self.grid = grid
        # (nj, ni)
        self.values = values

    @classmethod
    def decode(cls, message: Message) -> "ScalarField":
        grid = message.grid
        template = struct.unpack(">H", message.section5[9:11])[0]
        unpack = unpack_jpeg2000 if template == JPEG2000 else unpack_complex
        points = grid.ni * grid.nj
        if message.bitmap is None:
            values = unpack(message.section5, message.section7, points)
        else:
            values = np.full(points, np.nan, dtype=np.float32)
            present = np.count_nonzero(message.bitmap)
            values[message.bitmap] = unpack(message.section5, message.section7, present)
        return cls(
            message.run,
            grid,
            np.array(values, dtype=np.float32).reshape(grid.nj, grid.ni),
        )

    def nearest(self, lats: np.ndarray, lons: np.ndarray) -> np.ndarray:
        """Values at the grid point nearest each (lat, lon) pair"""
        g = self.grid
        y = (g.lat1 - lats) / g.dj if g.south else (lats - g.lat1) / g.dj
        j = np.clip(np.rint(y).astype(int), 0, g.nj - 1)
        i = np.rint((lons - g.lon1) % 360 / g.di).astype(int) % g.ni
        return self.values[j, i]

    def sample(self, lats: np.ndarray, lons: np.ndarray) -> np.ndarray:
        """Values at every lat, as rows, and lon, as columns: smooth through
        the grid points, and never beyond the four around each position"""
        g = self.grid
        y = (g.lat1 - lats) / g.dj if g.south else (lats - g.lat1) / g.dj
        y = np.clip(y, 0, g.nj - 1)
        x = ((lons - g.lon1) % 360) / g.di
        j, i = np.floor(y).astype(int), np.floor(x).astype(int)
        # Along each grid row in use first, then between the rows
        first = max(j.min() - 1, 0)
        rows = self.values[first : j.max() + 3]
        west, left, right, east = (rows[:, (i + n) % g.ni] for n in range(-1, 3))
        wx, wy = cubic_weights(x - i), cubic_weights(y - j)[:, :, None]
        smooth = wx[0] * west + wx[1] * left + wx[2] * right + wx[3] * east
        smooth = sum(
            wy[n] * smooth[np.clip(j + n - 1, 0, g.nj - 1) - first] for n in range(4)
        )
        top, bottom = j - first, np.minimum(j + 1, g.nj - 1) - first
        low, high = np.minimum(left, right), np.maximum(left, right)
        return np.clip(
            smooth,
            np.minimum(low[top], low[bottom]),
            np.maximum(high[top], high[bottom]),
        )


class CloudCover:
    """Low, middle and high cloud cover, %, from one GRIB2 file"""

    def __init__(self, path: str):
        # LOW_CLOUD, MIDDLE_CLOUD or HIGH_CLOUD -> its field
        self.fields = {
            m.parameter: ScalarField.decode(m)
            for m in read_messages(path)
            if (m.template, m.category) == (INSTANT, CLOUD)
            and m.parameter in (LOW_CLOUD, MIDDLE_CLOUD, HIGH_CLOUD)
        }
        if len(self.fields) < 3:
            raise ValueError(f"cloud cover missing in {os.path.basename(path)}")
        self.run = self.fields[LOW_CLOUD].run


class TurbulenceAloft:
    """Turbulence at many altitudes from one GRIB2 file, each level decoded on
    first use as that is slow"""

    def __init__(self, path: str):
        # Altitude, ft -> its message, lowest first
        self._messages = {
            pressure_altitude_ft(m.level / 100): m
            for m in sorted(read_messages(path), key=lambda m: -m.level)
            if (m.level_type, m.category, m.parameter)
            == (ISOBARIC, PHYSICAL, TURBULENCE)
        }
        if not self._messages:
            raise ValueError(f"no turbulence in {os.path.basename(path)}")
        self.run = next(iter(self._messages.values())).run
        self.altitudes = list(self._messages)
        self._fields: dict[float, ScalarField] = {}
        self._lock = threading.Lock()

    def field(self, altitude_ft: float) -> ScalarField:
        """The field at one of the altitudes, in steps of 1 / TURB_STEPS and 0
        below the ground"""
        with self._lock:
            if altitude_ft not in self._fields:
                field = ScalarField.decode(self._messages[altitude_ft])
                # A byte a point, as a route needs many levels
                steps = np.clip(np.rint(field.values * TURB_STEPS), 0, 255)
                field.values = steps.astype(np.uint8)
                self._fields[altitude_ft] = field
            return self._fields[altitude_ft]

    def has(self, altitude_ft: float) -> bool:
        """Whether the field at one of the altitudes is decoded"""
        return altitude_ft in self._fields


class WindField:
    """U and V on one isobaric level"""

    def __init__(self, u: Message, v: Message):
        self.u = ScalarField.decode(u)
        self.v = ScalarField.decode(v)

    def at(self, lat: float, lon: float) -> tuple[float, float]:
        """(u, v) in m/s, bilinear between the four surrounding grid points"""
        g = self.u.grid
        y = (g.lat1 - lat) / g.dj if g.south else (lat - g.lat1) / g.dj
        x = ((lon - g.lon1) % 360) / g.di
        j0 = min(max(int(math.floor(y)), 0), g.nj - 2)
        i0 = int(math.floor(x)) % g.ni
        i1 = (i0 + 1) % g.ni
        fy = min(max(y - j0, 0.0), 1.0)
        fx = x - math.floor(x)

        def blend(values: np.ndarray) -> float:
            top = values[j0, i0] * (1 - fx) + values[j0, i1] * fx
            bottom = values[j0 + 1, i0] * (1 - fx) + values[j0 + 1, i1] * fx
            return float(top * (1 - fy) + bottom * fy)

        return blend(self.u.values), blend(self.v.values)


class Winds:
    """Wind at any position and altitude"""

    # UTC time it is for, and the forecast runs it comes from, oldest first
    valid: datetime
    runs: list[datetime]
    # Changes whenever the values can
    version: str
    # From NOAA now, not the sim's files
    live = False

    def level(self, altitude_ft: float) -> tuple[ScalarField, ScalarField]:
        """U and V over the whole globe at the altitude, m/s"""
        fields = self.fields(altitude_ft)
        first = fields[0][1].u
        return tuple(
            ScalarField(
                first.run,
                first.grid,
                sum(weight * getattr(field, name).values for weight, field in fields),
            )
            for name in ("u", "v")
        )

    def fields(self, altitude_ft: float) -> list[tuple[float, WindField]]:
        """[(weight, field)] that make up the wind at the altitude"""
        raise NotImplementedError

    def uv(self, lat: float, lon: float, altitude_ft: float) -> tuple[float, float]:
        """(u, v) in m/s"""
        u = v = 0.0
        for weight, field in self.fields(altitude_ft):
            field_u, field_v = field.at(lat, lon)
            u += weight * field_u
            v += weight * field_v
        return u, v

    def wind(self, lat: float, lon: float, altitude_ft: float) -> tuple[float, float]:
        """(direction the wind blows from in degrees, speed kt)"""
        u, v = self.uv(lat, lon, altitude_ft)
        speed = math.hypot(u, v) * MS_TO_KT
        direction = (math.degrees(math.atan2(-u, -v)) + 360) % 360
        return direction, speed


class WindsAloft(Winds):
    """Winds from one GRIB2 file"""

    def __init__(self, path: str, live: bool = False):
        self.path = path
        self.live = live
        self.version = os.path.basename(path)
        messages = read_messages(path)
        by_level = {}
        for m in messages:
            if m.level_type == ISOBARIC and m.parameter in (U_WIND, V_WIND):
                by_level.setdefault(m.level, {})[m.parameter] = m
        # Lowest altitude first: altitude in ft against the level's field
        self._levels = sorted(
            (
                (
                    pressure_altitude_ft(level / 100),
                    WindField(pair[U_WIND], pair[V_WIND]),
                )
                for level, pair in by_level.items()
                if U_WIND in pair and V_WIND in pair
            ),
            key=lambda level: level[0],
        )
        if not self._levels:
            raise ValueError(f"no winds in {os.path.basename(path)}")
        self.valid = messages[0].valid
        self.runs = [messages[0].run]

    def fields(self, altitude_ft: float) -> list[tuple[float, WindField]]:
        """The levels either side of the altitude, or the nearest one beyond
        them all"""
        levels = self._levels
        if altitude_ft <= levels[0][0]:
            return [(1.0, levels[0][1])]
        for (alt0, field0), (alt1, field1) in zip(levels, levels[1:]):
            if altitude_ft <= alt1:
                f = (altitude_ft - alt0) / (alt1 - alt0)
                return [(1 - f, field0), (f, field1)]
        return [(1.0, levels[-1][1])]


class BlendedWinds(Winds):
    """Winds between the times of several files, as [(weight, winds)]"""

    def __init__(
        self, valid: datetime, version: str, parts: list[tuple[float, WindsAloft]]
    ):
        self.valid = valid
        self.version = version
        self.runs = sorted({run for _, winds in parts for run in winds.runs})
        self.parts = parts

    def fields(self, altitude_ft: float) -> list[tuple[float, WindField]]:
        return [
            (part * weight, field)
            for part, winds in self.parts
            for weight, field in winds.fields(altitude_ft)
        ]


class LiveGfs:
    """A GFS forecast from NOMADS for the time nearest now, from the newest run
    published. refresh() downloads and is slow, so it runs off the UI thread;
    current holds the last one fetched, None without one."""

    # What it is in the log, and its files' prefix, which no other's starts with
    name = prefix = ""
    # As in NOMADS' file names
    grid = ""
    # Variables and levels to download
    params: dict[str, str] = {}

    def __init__(self, directory: str = LIVE_DIR):
        self._directory = directory
        self.current = None
        self._path = None
        self._last_update = 0

    def _read(self, path: str):
        """What current holds, from a downloaded file"""
        raise NotImplementedError

    def refresh(self, force: bool = False):
        """Fetch the forecast once it is LIVE_REFRESH_S old, or now"""
        if not force and time.time() - self._last_update < LIVE_REFRESH_S:
            return
        self._last_update = time.time()
        now = datetime.now(timezone.utc).replace(tzinfo=None)
        step = timedelta(hours=GFS_STEP_HOURS)
        midnight = now.replace(hour=0, minute=0, second=0, microsecond=0)
        valid = midnight + round((now - midnight) / step) * step
        run = midnight + timedelta(hours=now.hour // GFS_RUN_HOURS * GFS_RUN_HOURS)
        for _ in range(GFS_RUNS_TRIED):
            path = self._fetch(run, int((valid - run).total_seconds() // 3600))
            if path:
                if self._path != path:
                    try:
                        self.current = self._read(path)
                    except (OSError, ValueError, IndexError, struct.error):
                        logger.warning(f"Could not read live {self.name} from {path}")
                        os.remove(path)
                        return
                    self._path = path
                    logger.info(f"Live {self.name} from {os.path.basename(path)}")
                    self._remove_others(path)
                return
            run -= timedelta(hours=GFS_RUN_HOURS)
        logger.warning(f"Could not fetch live {self.name}")

    def _fetch(self, run: datetime, hour: int) -> str | None:
        """Path of the run's forecast for hour, downloaded unless already
        cached; None when NOMADS does not have it yet"""
        path = os.path.join(
            self._directory, f"{self.prefix}-{run:%Y%m%d-%H}z-f{hour:03d}.grib"
        )
        if os.path.exists(path):
            return path
        params = {
            "dir": f"/gfs.{run:%Y%m%d}/{run:%H}/atmos",
            "file": f"gfs.t{run:%H}z.pgrb2.{self.grid}.f{hour:03d}",
            **self.params,
        }
        try:
            response = httpx.get(
                NOMADS_URL.format(grid=self.grid), params=params, timeout=60
            )
        except httpx.HTTPError as e:
            logger.warning(f"Could not fetch live {self.name}: {e}")
            return None
        # A run not yet published answers 404 with an HTML page
        if response.status_code != 200 or not response.content.startswith(b"GRIB"):
            logger.debug(f"No GFS {run:%Y%m%d %H}z f{hour:03d} yet")
            return None
        os.makedirs(self._directory, exist_ok=True)
        # Written aside then renamed, so a partial file is never read
        partial = path + ".part"
        with open(partial, "wb") as file:
            file.write(response.content)
        os.replace(partial, path)
        return path

    def _remove_others(self, keep: str):
        for path in glob.glob(os.path.join(self._directory, f"{self.prefix}-*.grib")):
            if path != keep:
                try:
                    os.remove(path)
                except OSError:
                    logger.debug(f"Could not remove {path}")


class LiveWinds(LiveGfs):
    """Live winds aloft"""

    name, prefix, grid = "winds", "gfs", "1p00"
    params = {
        "var_UGRD": "on",
        "var_VGRD": "on",
        "lev_10_m_above_ground": "on",
        **{f"lev_{level}_mb": "on" for level in NOMADS_LEVELS_MB},
    }

    def _read(self, path: str) -> WindsAloft:
        return WindsAloft(path, live=True)
