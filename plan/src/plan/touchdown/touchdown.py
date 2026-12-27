"""Landing rate, g and touchdown point from the sim's datarefs. The touchdown
rate, float, flare and nose lowering measures follow the Landing Performance
FlyWithLua script v3.0 (itself from "Landing Rate for Lua" by Dan Berry)."""

import math
import time
from collections import deque

from ..core.apt import Runway
from ..core.apt import opposite_end
from ..core.units import M_TO_FT
from ..core.units import MS_TO_KT
from ..log.store import Touchdown

# Peak g is gathered for this long after first contact, s
PEAK_G_S = 2
# Without all wheels down this long after contact, the landing is closed
# with the pitch rate then as the nose lowering rate, s
NOSE_TIMEOUT_S = 20
# Float is timed from passing this height above ground to touchdown, m
FLOAT_AGL_M = 15
# Height samples the ground based touchdown rate averages over
AGL_SAMPLES = 30
M_PER_S_TO_FPM = 196.85
# Landing on a runway end means tracking within this of its heading, degrees
MAX_TRACK_DIFF = 30
# Further than this from a runway centreline is not on that runway, m
MAX_OFF_CENTRE_M = 100


def _angle(degrees: float) -> float:
    """Wrapped to -180..180"""
    return (degrees + 180) % 360 - 180


class TouchdownMonitor:
    """Watches the aircraft settle onto the ground; update() returns the
    Touchdown once all wheels are down and the peak g window has passed"""

    def __init__(self):
        self._flying = False
        # (time, height above ground m), the last AGL_SAMPLES
        self._heights = deque(maxlen=AGL_SAMPLES)
        self._float_start = None
        self._touchdown: Touchdown | None = None
        self._contact_time = 0.0
        # Pitch rate the moment all wheels came down
        self._nose_q = None
        self._was_on_ground = True

    def _ground_rate(self, agl_m: float, vs_fpm: float) -> float:
        """Descent rate from the change in height over the recent samples,
        fpm, positive down; the sim's vertical speed without enough samples"""
        if len(self._heights) < 2:
            return -vs_fpm
        span = self._heights[-1][0] - self._heights[0][0]
        if span < 0.001:
            return -vs_fpm
        average = sum(h for _, h in self._heights) / len(self._heights)
        return -(agl_m - average) / (span / 2) * M_PER_S_TO_FPM

    def update(
        self,
        on_ground: float | None,
        all_down: float | None,
        vs_fpm: float | None,
        g: float | None,
        agl_m: float | None,
        lat: float | None,
        lon: float | None,
        pitch: float | None = None,
        bank: float | None = None,
        groundspeed: float | None = None,
        q: float | None = None,
        qrad: float | None = None,
        now: float | None = None,
        heading: float | None = None,
        track: float | None = None,
        wind_dir: float | None = None,
        wind_kt: float | None = None,
    ):
        """heading and track deg true; wind from deg true and kt"""
        if None in (on_ground, vs_fpm, lat, lon):
            return None
        now = time.monotonic() if now is None else now
        on_ground = bool(on_ground)
        if agl_m is not None:
            self._heights.append((now, agl_m))
            # Above the float height, a new approach starts
            if agl_m > FLOAT_AGL_M and self._touchdown is None:
                self._flying = True
                self._float_start = None
            elif self._flying and self._float_start is None:
                self._float_start = now

        if self._touchdown is None:
            if on_ground and not self._was_on_ground and self._flying:
                self._touchdown = Touchdown(
                    vs_fpm=max(self._ground_rate(agl_m or 0.0, vs_fpm), 0),
                    g=g or 1.0,
                    bounces=0,
                    lat=lat,
                    lon=lon,
                    float_s=now - self._float_start if self._float_start else 0.0,
                    flare_q=q or 0.0,
                    flare_qrad=qrad or 0.0,
                    pitch=pitch,
                    bank=bank,
                    groundspeed_kt=groundspeed * MS_TO_KT
                    if groundspeed is not None
                    else None,
                )
                _fill_crab_and_wind(self._touchdown, heading, track, wind_dir, wind_kt)
                self._contact_time = now
        else:
            if g is not None and now - self._contact_time <= PEAK_G_S:
                self._touchdown.g = max(self._touchdown.g, g)
            if not on_ground and self._was_on_ground:
                self._touchdown.bounces += 1
            if all_down and self._nose_q is None:
                self._nose_q = q or 0.0

        self._was_on_ground = on_ground
        if self._touchdown:
            since = now - self._contact_time
            if (all_down and since >= PEAK_G_S) or since >= NOSE_TIMEOUT_S:
                done, self._touchdown = self._touchdown, None
                done.nose_rate = self._nose_q if self._nose_q is not None else q or 0.0
                self._nose_q = None
                self._flying = False
                self._float_start = None
                return done
        return None


def _fill_crab_and_wind(
    touchdown: Touchdown,
    heading: float | None,
    track: float | None,
    wind_dir: float | None,
    wind_kt: float | None,
):
    """Crab from heading and track, and the wind split along and across the
    track, or the heading without one"""
    if heading is not None and track is not None:
        touchdown.crab = _angle(heading - track)
    if wind_dir is None or wind_kt is None:
        return
    touchdown.wind_dir = wind_dir % 360
    touchdown.wind_kt = wind_kt
    along = track if track is not None else heading
    if along is not None:
        relative = math.radians(wind_dir - along)
        touchdown.wind_head_kt = wind_kt * math.cos(relative)
        touchdown.wind_cross_kt = wind_kt * math.sin(relative)


def runway_at(
    ends: dict[str, Runway], lat: float, lon: float, track_true: float
) -> tuple[Runway, float, float] | None:
    """(end, along m, across m) of the runway end (name -> Runway) the
    aircraft is on and heading along, the nearest centreline first; None when
    on none of them"""
    best = None
    for end in ends.values():
        other = opposite_end(ends, end)
        if other is None:
            continue
        along, across, heading = _offsets(end, other, lat, lon)
        if abs((track_true - heading + 180) % 360 - 180) > MAX_TRACK_DIFF:
            continue
        if abs(across) > MAX_OFF_CENTRE_M:
            continue
        if best is None or abs(across) < abs(best[2]):
            best = (end, along, across)
    return best


def locate(
    touchdown: Touchdown, icao: str, ends: dict[str, Runway], track_true: float
) -> bool:
    """Fill the runway and the distances from apt.dat runway ends (name ->
    Runway) at icao, using the end the aircraft tracked along; False when the
    touchdown was on none of them"""
    best = runway_at(ends, touchdown.lat, touchdown.lon, track_true)
    if best is None:
        return False
    end, along, across = best
    touchdown.icao = icao
    touchdown.runway = end.name
    touchdown.past_threshold_ft = (along - end.displaced_m) * M_TO_FT
    touchdown.off_centre_ft = across * M_TO_FT
    return True


def _offsets(
    end: Runway, other: Runway, lat: float, lon: float
) -> tuple[float, float, float]:
    """Distance along the runway from end towards other, distance right of
    its centreline, both m, and its true heading; flat earth is fine over a
    runway's length"""
    scale = math.cos(math.radians(end.lat))
    m_per_deg = 111_320

    def xy(la: float, lo: float):
        return (lo - end.lon) * m_per_deg * scale, (la - end.lat) * m_per_deg

    rx, ry = xy(other.lat, other.lon)
    px, py = xy(lat, lon)
    length = math.hypot(rx, ry)
    ux, uy = rx / length, ry / length
    along = px * ux + py * uy
    across = px * uy - py * ux
    heading = math.degrees(math.atan2(rx, ry)) % 360
    return along, across, heading
