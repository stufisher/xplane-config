"""Forecast fields from X-Plane's real weather GRIB2 files, blended by time
between the files either side of now, as the sim does."""

from dataclasses import dataclass
from datetime import datetime, timedelta
import glob
import logging
import os
import re
import struct
import threading

from .grib import INSTANT, MOISTURE, PRECIP_RATE, ScalarField, read_messages

logger = logging.getLogger(__name__)

# Forecasts are blended in steps of this, so the map changes only so often
STEP_MINUTES = 15
# Files further apart than this are not blended; the nearer one is used
MAX_GAP = timedelta(hours=9)
FILE_TIME = re.compile(r"GRIB-(\d{4})-(\d\d)-(\d\d)-(\d\d)\.(\d\d)-ZULU-")
# kg/m²/s of water is mm/s
MM_PER_HOUR = 3600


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

    def sample(self, lats, lons):
        """Values at every lat, as rows, and lon, as columns"""
        return self.scale * sum(
            weight * field.sample(lats, lons) for weight, field in self.parts
        )


def files_for(directory: str, kind: str, now: datetime):
    """(valid time, [(weight, path)]) of the kind's files to use at now, None
    without any"""
    files = []
    for path in glob.glob(os.path.join(glob.escape(directory), f"GRIB-*-ZULU-{kind}.grib")):
        match = FILE_TIME.match(os.path.basename(path))
        if match:
            files.append((datetime(*map(int, match.groups())), path))
    if not files:
        return None
    step = now.replace(minute=now.minute // STEP_MINUTES * STEP_MINUTES, second=0, microsecond=0)
    before = max((f for f in files if f[0] <= step), default=None)
    after = min((f for f in files if f[0] > step), default=None)
    if before and after and before[0] < step and after[0] - before[0] <= MAX_GAP:
        weight = (step - before[0]) / (after[0] - before[0])
        return step, [(1 - weight, before[1]), (weight, after[1])]
    valid, path = min((f for f in (before, after) if f), key=lambda f: abs(f[0] - step))
    return valid, [(1.0, path)]


class SimForecast:
    """Forecasts from the sim's real weather folder"""

    def __init__(self, directory: str):
        self._directory = directory
        # Path -> (modified time, field) of the files in use
        self._fields: dict[str, tuple[int, ScalarField]] = {}
        self._lock = threading.Lock()

    def precipitation(self, now: datetime) -> Forecast | None:
        """Precipitation rate, mm/h, at now (UTC), None without a readable file"""
        with self._lock:
            found = files_for(self._directory, "prcp", now)
            if found is None:
                return None
            valid, weighted = found
            try:
                fields = {path: self._field(path) for _, path in weighted}
            except (OSError, ValueError, IndexError, struct.error) as e:
                logger.warning(f"Could not read the precipitation forecast: {e}")
                return None
            self._fields = fields
        return Forecast(
            valid=valid,
            runs=sorted({field.run for _, field in fields.values()}),
            version="-".join(
                [f"{valid:%Y%m%d%H%M}", *(str(modified) for modified, _ in fields.values())]
            ),
            parts=[(weight, fields[path][1]) for weight, path in weighted],
            scale=MM_PER_HOUR,
        )

    def _field(self, path: str) -> tuple[int, ScalarField]:
        modified = os.stat(path).st_mtime_ns
        known = self._fields.get(path)
        if known and known[0] == modified:
            return known
        for message in read_messages(path):
            if (message.template, message.category, message.parameter) == (
                INSTANT, MOISTURE, PRECIP_RATE
            ):
                return modified, ScalarField(message)
        raise ValueError(f"no precipitation rate in {os.path.basename(path)}")
