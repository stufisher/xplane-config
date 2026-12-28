import csv
import gzip
import io
import logging
import math
import os
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime
from datetime import timedelta
from datetime import timezone
from functools import lru_cache
from itertools import islice
from typing import Callable
from typing import Sequence

import httpx
from metar import Metar

from .forecast import LiveFields
from .forecast import LiveForecast
from .forecast import SimForecast
from .grib import LiveWinds
from .grib import Winds
from .xplane import XPlanePaths

logger = logging.getLogger(__name__)

# Reports older than this, against the time of the METAR file, are ignored;
# stations that stopped reporting stay in X-Plane's file with their last one
MAX_METAR_AGE = timedelta(minutes=90)
# Every current METAR worldwide, updated by aviationweather.gov each minute
LIVE_METAR_URL = "https://aviationweather.gov/data/cache/metars.cache.csv.gz"
LIVE_REFRESH_S = 300

# (direction, degrees true, None when variable; speed, kt)
Wind = tuple[float | None, float]


def sorted_listing_by_creation_time(directory: str) -> list[str]:
    def get_creation_time(item: str) -> float:
        item_path = os.path.join(directory, item)
        return os.path.getmtime(item_path)

    items = os.listdir(directory)
    sorted_items = sorted(items)
    return sorted_items


def get_lines_iterator(filename: str, n: int = 3):
    with open(filename) as fp:
        for line in fp:
            yield [line] + list(islice(fp, n - 1))


@lru_cache(maxsize=16384)
def parse_metar(report: str, month: int | None, year: int | None) -> Metar.Metar:
    """The parsed report, kept as every station's is read again and again"""
    return Metar.Metar(report, month=month, year=year)


class Weather:
    def __init__(self, path: str | None = None):
        self._path = path if path is not None else XPlanePaths().real_weather
        self._weather_cache = {}
        # UTC time in the name of the METAR file in use
        self._file_time = None
        self._last_update = 0
        self._update_weather()

    def _update_weather(self):
        if time.time() - self._last_update < 60:
            return
        logger.debug("Updating weather")
        metars = []
        for file in sorted_listing_by_creation_time(self._path):
            if file.startswith("metar"):
                metars.append(file)

        # The folder has no METARs until X-Plane first downloads real weather
        if not metars:
            logger.warning(f"No METAR files in {self._path}")
            self._last_update = time.time()
            return

        last = metars[-1]
        stamp = re.search(r"(\d{4})-(\d\d)-(\d\d)-(\d\d)\.(\d\d)", last)
        self._file_time = datetime(*map(int, stamp.groups())) if stamp else None
        for lines in get_lines_iterator(os.path.join(self._path, last)):
            metar = lines[1].split(" ")
            self._weather_cache[metar[0]] = lines[1].strip()

        self._last_update = time.time()

    def stations(self):
        """ICAO codes of every station in the latest METAR file"""
        self._update_weather()
        return list(self._weather_cache)

    def get_forecast(self, airport: str):
        self._update_weather()
        try:
            metar_string = self._weather_cache[airport]
        except KeyError:
            logger.warning(f"Could not get weather for {airport}")
            return
        if self._file_time is None:
            month = year = None
        else:
            # Reports carry only the day, so the month comes from the file; a
            # day after the file's is from the month before
            month, year = self._file_time.month, self._file_time.year
            day = re.match(r"\S+ (\d\d)\d{4}Z", metar_string)
            if day and int(day.group(1)) > self._file_time.day:
                month, year = (12, year - 1) if month == 1 else (month - 1, year)
        try:
            metar = parse_metar("METAR " + metar_string, month, year)
        except Metar.ParserError:
            # Some stations send reports with missing groups the parser rejects
            logger.debug(f"Could not parse weather for {airport}")
            return None
        if (
            self._file_time
            and metar.time
            and self._file_time - metar.time > MAX_METAR_AGE
        ):
            logger.debug(f"Ignoring {airport} report from {metar.time:%d %H:%M}Z")
            return None
        return metar


class LiveWeather:
    """Current METARs from aviationweather.gov. refresh() downloads them and
    is slow, so it runs off the UI thread; lookups only read the last fetch."""

    def __init__(self, url: str = LIVE_METAR_URL):
        self._url = url
        # ICAO -> (raw report, observation time UTC)
        self._reports = {}
        self._last_update = 0

    @property
    def ready(self) -> bool:
        return bool(self._reports)

    def refresh(self, force: bool = False):
        """Download the reports once they are LIVE_REFRESH_S old, or now"""
        if not force and time.time() - self._last_update < LIVE_REFRESH_S:
            return
        try:
            response = httpx.get(self._url, timeout=30, follow_redirects=True)
            response.raise_for_status()
            text = gzip.decompress(response.content).decode()
        except (httpx.HTTPError, OSError) as e:
            logger.warning(f"Could not fetch live METARs: {e}")
            return
        reports = {}
        for row in csv.DictReader(io.StringIO(text)):
            station, raw = row.get("station_id"), row.get("raw_text")
            if not station or not raw:
                continue
            try:
                observed = datetime.strptime(
                    row["observation_time"][:19], "%Y-%m-%dT%H:%M:%S"
                )
            except (KeyError, ValueError):
                continue
            # A station can have a METAR and a later SPECI; the newest counts
            if station not in reports or observed > reports[station][1]:
                reports[station] = (raw, observed)
        self._reports = reports
        self._last_update = time.time()
        logger.info(f"Fetched {len(reports)} live METARs")

    def stations(self):
        """ICAO codes of every station with a live report"""
        return list(self._reports)

    def get_forecast(self, airport: str):
        report = self._reports.get(airport)
        if report is None:
            return None
        raw, observed = report
        now = datetime.now(timezone.utc).replace(tzinfo=None)
        if now - observed > MAX_METAR_AGE:
            logger.debug(f"Ignoring {airport} report from {observed:%d %H:%M}Z")
            return None
        if not raw.startswith(("METAR ", "SPECI ")):
            raw = "METAR " + raw
        try:
            return parse_metar(raw, observed.month, observed.year)
        except Metar.ParserError:
            logger.debug(f"Could not parse weather for {airport}")
            return None


# Precipitation that leaves a runway wet or worse
WET_PRECIP = ("RA", "DZ", "SN", "SG", "PL", "GR", "GS", "UP")


class WeatherSource:
    """METARs and winds aloft from the sim's real weather, or live ones while
    live weather is on"""

    def __init__(self, real_weather: str, now: Callable[[], datetime]):
        # The sim's UTC time
        self._now = now
        # The sim's METARs, which takeoff performance always uses as they are
        # what the aircraft flies in
        self.sim = Weather(real_weather)
        self._live_metars = LiveWeather()
        self._live_winds = LiveWinds()
        self._live_forecast = LiveForecast()
        self._sim_forecast = SimForecast(real_weather)
        # Live weather replaces the sim's for display and planning
        self.live = False
        # One download at a time: browsers sharing this wait for it, then find
        # it done
        self._refresh_lock = threading.Lock()

    @property
    def _metars(self):
        return self._live_metars if self.live else self.sim

    def refresh(self, force: bool = False) -> bool:
        """Fetch live METARs, winds and forecast when due; False when there are
        no METARs to use"""
        with self._refresh_lock, ThreadPoolExecutor() as pool:
            sources = (self._live_metars, self._live_winds, self._live_forecast)
            list(pool.map(lambda source: source.refresh(force), sources))
        return self._live_metars.ready

    def forecast(self, icao: str):
        """Latest METAR for any airport, None when there is none"""
        return self._metars.get_forecast(icao)

    def metar(self, icao: str):
        """Latest METAR, live or from the sim's real weather, None without one"""
        try:
            return self.forecast(icao)
        except Exception:
            logger.debug(f"No weather for {icao}")
            return None

    def stations(self):
        """ICAO codes with METARs"""
        return self._metars.stations()

    def winds_aloft(self) -> Winds | None:
        """Live GFS winds while live weather is on, else those of the sim's
        real weather for now, None without either"""
        if self.live and self._live_winds.current:
            return self._live_winds.current
        return self._sim_forecast.winds(self._now())

    @property
    def _live_fields(self) -> LiveFields | None:
        """The live forecast while live weather is on, None without one"""
        return self._live_forecast.current if self.live else None

    def precipitation(self, now: datetime):
        """Forecast precipitation rate, mm/h: NOAA's latest while live weather
        is on, else the sim's real weather at now (UTC), None without either;
        slow when files change, so it runs off the UI thread"""
        live = self._live_fields
        return live.precipitation if live else self._sim_forecast.precipitation(now)

    def turbulence(self, now: datetime):
        """Forecast turbulence aloft at now (UTC), always the sim's"""
        return self._sim_forecast.turbulence(now)

    def clouds(self, now: datetime):
        """Forecast low, middle and high cloud, as precipitation() gives the rain"""
        live = self._live_fields
        return live.clouds if live else self._sim_forecast.clouds(now)

    def ground_temperature(self, now: datetime):
        """Forecast temperature 2 m above the ground, K, as precipitation()
        gives the rain"""
        live = self._live_fields
        return live.temperature if live else self._sim_forecast.temperature(now)

    def snow_depth(self, now: datetime):
        """Forecast depth of lying snow, cm, as precipitation() gives the rain"""
        live = self._live_fields
        return live.snow_depth if live else self._sim_forecast.snow_depth(now)

    def storms(self, now: datetime):
        """Forecast CB cover and tops, as precipitation() gives the rain"""
        live = self._live_fields
        return live.storms if live else self._sim_forecast.storms(now)


def is_wet(metar: Metar.Metar | None) -> bool:
    """True when the METAR reports precipitation at the field"""
    if not metar:
        return False
    for _, descriptor, precip, _, _ in metar.weather:
        if descriptor != "VC" and any(p in (precip or "") for p in WET_PRECIP):
            return True
    return False


def wet_reason(metar: Metar.Metar | None) -> str:
    """The METAR's precipitation that makes the runway wet, e.g. "-RA"; ""
    when there is none"""
    if not metar:
        return ""
    for intensity, descriptor, precip, _, _ in metar.weather:
        if descriptor != "VC" and any(p in (precip or "") for p in WET_PRECIP):
            return f"{intensity or ''}{descriptor or ''}{precip}"
    return ""


# Icing conditions for engine anti-ice, as I recall the Airbus FCOM: OAT at or
# below this, °C, with visible moisture
ICING_OAT_C = 10
# Visibility below this counts as visible moisture, m
ICING_VISIBILITY_M = 1600


def icing_reason(metar: Metar.Metar | None) -> str:
    """Why the METAR suggests icing conditions on the ground, e.g. "OAT 3°C,
    BR"; "" when it doesn't or lacks the temperature"""
    if not metar or not metar.temp:
        return ""
    oat = metar.temp.value("C")
    if oat > ICING_OAT_C:
        return ""
    moisture = []
    for intensity, descriptor, precip, obscuration, _ in metar.weather:
        if descriptor == "VC":
            continue
        if precip or obscuration in ("FG", "BR"):
            moisture.append(
                f"{intensity or ''}{descriptor or ''}{precip or ''}{obscuration or ''}"
            )
    if metar.vis and metar.vis.value("M") < ICING_VISIBILITY_M:
        moisture.append(f"visibility {metar.vis.value('M'):.0f}m")
    if not moisture:
        return ""
    return f"OAT {oat:.0f}°C, " + ", ".join(dict.fromkeys(moisture))


def metar_wind(metar: Metar.Metar | None) -> Wind | None:
    """(direction or None when variable, speed kt), None without a METAR"""
    if not metar or not metar.wind_speed:
        return None
    direction = metar.wind_dir.value() if metar.wind_dir else None
    return direction, metar.wind_speed.value("KT")


def metar_qnh(metar: Metar.Metar | None) -> float | None:
    """QNH, hPa, None without one; A (inHg) reports are converted"""
    if not metar or not metar.press:
        return None
    return metar.press.value("MB")


def metar_temp(metar: Metar.Metar | None) -> float | None:
    """Temperature, °C, None without one"""
    if not metar or not metar.temp:
        return None
    return metar.temp.value("C")


@dataclass
class Challenge:
    # Higher is harder; 0 is benign
    score: int
    # Short reasons, e.g. "X22 G35 V600 C300 TS"
    notes: str
    # The worst hazard as one symbol
    icon: str = "☀"

    @property
    def summary(self) -> str:
        """Icon then notes, a thin space apart to keep the pair narrow"""
        return f"{self.icon}{ICON_GAP}{self.notes}".strip()


# Thin space between an icon and its text
ICON_GAP = "\u2009"

# Hazards from worst to mildest, each with its icon
HAZARD_ICONS = {
    "storm": "⛈",
    "frozen": "❄",
    "obscured": "🌫",
    "wind": "💨",
    "rain": "🌧",
}


def wind_components(wind: Wind | None, heading_true: float) -> tuple[float, float]:
    """(headwind, crosswind) in kt, negative for a tailwind and from the left,
    of a METAR's (direction or None, speed) wind on a true heading, as METAR
    directions are true; zeros when calm or variable"""
    if not wind or wind[0] is None:
        return 0.0, 0.0
    direction, speed = wind
    relative = math.radians(direction - heading_true)
    return speed * math.cos(relative), speed * math.sin(relative)


def crosswind(
    wind_dir: float | None, wind_kt: float, runway_headings: Sequence[float]
) -> float:
    """Smallest crosswind over the runways' true headings; variable wind
    counts in full"""
    if not runway_headings:
        return 0
    if wind_dir is None:
        return wind_kt
    return min(
        abs(wind_components((wind_dir, wind_kt), heading)[1])
        for heading in runway_headings
    )


def challenge(metar: Metar.Metar | None, runway_headings: Sequence[float]) -> Challenge:
    """How hard the METAR makes an arrival on the best aligned of the runways,
    by their true headings.

    Without a METAR the score is -1, so unknown weather sorts below calm.
    """
    if not metar:
        return Challenge(-1, "no METAR", "❔")
    score, notes, hazards = 0, [], set()

    wind = metar_wind(metar)
    gust = metar.wind_gust.value("KT") if metar.wind_gust else 0
    if wind:
        cross = crosswind(wind[0], max(wind[1], gust), runway_headings)
        if cross >= 15:
            score += 3 if cross >= 25 else 2
            notes.append(f"X{cross:.0f}")
            hazards.add("wind")
    if gust >= 25:
        score += 3 if gust >= 35 else 2
        notes.append(f"G{gust:.0f}")
        hazards.add("wind")

    vis = metar.vis.value("M") if metar.vis else None
    if vis is not None and vis < 5000:
        score += 3 if vis < 800 else 2 if vis < 1500 else 1
        notes.append(f"V{vis:.0f}")
        if vis < 1500:
            hazards.add("obscured")

    # Ceiling is the lowest broken, overcast or vertical visibility layer
    ceilings = [
        height.value("FT")
        for cover, height, _ in metar.sky
        if cover in ("BKN", "OVC", "VV") and height is not None
    ]
    if ceilings and min(ceilings) < 1000:
        ceiling = min(ceilings)
        score += 3 if ceiling < 200 else 2 if ceiling < 500 else 1
        notes.append(f"C{ceiling:.0f}")
        if ceiling < 500:
            hazards.add("obscured")

    # Cumulonimbus and towering cumulus, even with no storm in the weather
    cloud_types = {cloud for _, _, cloud in metar.sky if cloud}
    if "CB" in cloud_types:
        score += 2
        notes.append("CB")
        hazards.add("storm")
    elif "TCU" in cloud_types:
        score += 1
        notes.append("TCU")
        hazards.add("rain")

    for intensity, descriptor, precip, obscuration, _ in metar.weather:
        precip = precip or ""
        if descriptor == "TS":
            score += 3
            notes.append("TS")
            hazards.add("storm")
        if descriptor == "FZ" or any(p in precip for p in ("SN", "SG", "PL", "GR")):
            score += 2
            notes.append(f"{descriptor or ''}{precip}" or "FZ")
            hazards.add("frozen")
        elif intensity == "+" and precip:
            score += 1
            notes.append(f"+{precip}")
            hazards.add("rain")
        elif precip:
            hazards.add("rain")
        if obscuration == "FG":
            score += 1
            notes.append("FG")
            hazards.add("obscured")
    icon = next((i for h, i in HAZARD_ICONS.items() if h in hazards), "☀")
    return Challenge(score, " ".join(dict.fromkeys(notes)), icon)


if __name__ == "__main__":
    weather = Weather()
    lsgg = weather.get_forecast("LSGG")
    print(lsgg)
