"""Landing rate, g, touchdown point and a 100 point score from the sim's
datarefs. The touchdown rate, float, flare and nose lowering measures and
the score follow the Landing Performance FlyWithLua script v3.0 (itself from
"Landing Rate for Lua" by Dan Berry), with its narrowbody profile. The
touchdown point and centreline parts and the reweighting are my own."""

import math
import time
from collections import deque
from typing import Callable

from sqlalchemy import Connection
from sqlalchemy import ForeignKey
from sqlalchemy import event
from sqlalchemy.orm import Mapped
from sqlalchemy.orm import Mapper
from sqlalchemy.orm import mapped_column

from ..core.apt import Runway
from ..core.apt import opposite_end
from ..core.database import Base
from ..core.units import M_TO_FT
from ..core.units import MS_TO_KT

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
# Narrowbody profile: touchdown rate scoring full between these, fpm, and
# float full between these, s
RATE_MIN, RATE_MAX = 70, 220
FLOAT_MIN, FLOAT_MAX = 3.0, 7.5
# Points out of 100 for each part. The script's own weights (40/20/15/15/10)
# are scaled down to make room for touchdown point, centreline and crab
WEIGHTS = {
    "Touchdown rate": 30,
    "Peak G": 15,
    "Float": 10,
    "Flare": 10,
    "Nose lowering": 5,
    "Touchdown point": 12,
    "Centreline": 8,
    "Crab": 10,
}
# Score bands, from the top
RATINGS = (
    (98, "EXCEPTIONAL"),
    (93, "EXCELLENT"),
    (85, "VERY GOOD"),
    (75, "GOOD"),
    (65, "FIRM"),
    (50, "HARD"),
    (0, "VERY HARD"),
)
# Landing on a runway end means tracking within this of its heading, degrees
MAX_TRACK_DIFF = 30
# Further than this from a runway centreline is not on that runway, m
MAX_OFF_CENTRE_M = 100
# Touchdown zone length from the threshold (ICAO Annex 14 TDZ markings), ft
TDZ_FT = 3000
# Aiming point, ft past the threshold; a touchdown nearer it counts as better
AIM_FT = 1000
# Rough grades for each part of a landing, my own choices: g up to the first
# is smooth and up to the second firm; touchdown within the first band of
# the aiming point good and inside the TDZ acceptable; centreline offset up
# to the first good and the second acceptable, ft
FIRM_G, ROUGH_G = 1.4, 1.8
GOOD_POINT_FT = 700
GOOD_CENTRE_FT, FAIR_CENTRE_FT = 10, 25
# Crab at contact, deg: full points up to the first, half at the second,
# none at the third
GOOD_CRAB, FAIR_CRAB, MAX_CRAB = 2.0, 5.0, 10.0
# Crab is scored only from this crosswind up, kt; below it holding the
# centreline needs no de-crab
CRAB_MIN_CROSS_KT = 5.0
# Rough landing grades, fpm
FIRM_FPM = 360
HARD_FPM = 600
HARD_G = 2.6


class Touchdown(Base):
    __tablename__ = "touchdowns"

    flight_id: Mapped[int] = mapped_column(
        ForeignKey("flights.id", ondelete="CASCADE"),
        primary_key=True,
        init=False,
        repr=False,
    )
    vs_fpm: Mapped[float] = mapped_column(
        comment="Descent rate at first contact, fpm, positive down"
    )
    g: Mapped[float] = mapped_column(comment="Peak normal load after contact")
    bounces: Mapped[int] = mapped_column(
        comment="Times back in the air before settling"
    )
    lat: Mapped[float]
    lon: Mapped[float]
    # Filled by locate()
    icao: Mapped[str | None] = mapped_column(default=None)
    runway: Mapped[str | None] = mapped_column(
        default=None, comment="Runway end name, 27L"
    )
    past_threshold_ft: Mapped[float | None] = mapped_column(default=None)
    off_centre_ft: Mapped[float | None] = mapped_column(
        default=None, comment="Positive right of the centreline"
    )
    float_s: Mapped[float] = mapped_column(
        default=0.0, comment="Seconds from FLOAT_AGL_M to touchdown"
    )
    flare_q: Mapped[float] = mapped_column(
        default=0.0, comment="Pitch rate at touchdown, deg/s"
    )
    flare_qrad: Mapped[float] = mapped_column(
        default=0.0, comment="Pitch rate at touchdown, rad/s"
    )
    nose_rate: Mapped[float] = mapped_column(
        default=0.0, comment="Pitch rate when all wheels came down, deg/s"
    )
    pitch: Mapped[float | None] = mapped_column(default=None)
    bank: Mapped[float | None] = mapped_column(default=None)
    groundspeed_kt: Mapped[float | None] = mapped_column(default=None)
    # Filled after locate()
    vapp: Mapped[float | None] = mapped_column(
        default=None, comment="VAPP for the runway, kt"
    )
    headwind: Mapped[float | None] = mapped_column(
        default=None, comment="Headwind on the runway from its METAR, kt"
    )
    crab: Mapped[float | None] = mapped_column(
        default=None,
        comment="Heading less ground track at contact, deg, positive nose right",
    )
    wind_dir: Mapped[float | None] = mapped_column(
        default=None, comment="Sim wind at contact, from deg true"
    )
    wind_kt: Mapped[float | None] = mapped_column(default=None)
    wind_head_kt: Mapped[float | None] = mapped_column(
        default=None, comment="Sim wind along the track"
    )
    wind_cross_kt: Mapped[float | None] = mapped_column(
        default=None, comment="Sim wind across the track, positive from the right"
    )
    saved_score: Mapped[int | None] = mapped_column(
        "score", init=False, repr=False, default=None, comment="score when it was saved"
    )

    @property
    def flare(self) -> tuple[str, int]:
        """(label, points out of 15) from the pitch rate at touchdown"""
        q, qrad = abs(self.flare_q), abs(self.flare_qrad)
        if q <= 1.0 and qrad <= 1.0:
            return "Very good", 15
        if q <= 2.0 and qrad <= 1.0:
            return "Good", 12
        if q <= 2.0:
            return "Aggressive", 9
        if qrad <= 1.0:
            return "Early / late", 8
        return "Aggressive", 6

    @property
    def parts(self) -> list[tuple[str, float, int]]:
        """(measure, points, out of) for each part of the score; touchdown
        point and centreline only on a known runway, crab only in a crosswind"""
        shares = {
            "Touchdown rate": _rate_points(self.vs_fpm) / 40,
            "Peak G": _g_points(self.g) / 20,
            "Float": _float_points(self.float_s) / 15,
            "Flare": self.flare[1] / 15,
            "Nose lowering": _nose_points(self.nose_rate) / 10,
        }
        if self.runway:
            shares["Touchdown point"] = _point_share(self.past_threshold_ft)
            shares["Centreline"] = _centre_share(self.off_centre_ft)
        if self.crab_scored:
            shares["Crab"] = _crab_share(self.crab)
        return [
            (name, share * WEIGHTS[name], WEIGHTS[name])
            for name, share in shares.items()
        ]

    @property
    def crab_scored(self) -> bool:
        """A crab was measured and the crosswind, when known, calls for a de-crab"""
        if self.crab is None:
            return False
        return (
            self.wind_cross_kt is None or abs(self.wind_cross_kt) >= CRAB_MIN_CROSS_KT
        )

    @property
    def score(self) -> int:
        """Out of 100, scaled up from the parts scored when off a known runway"""
        parts = self.parts
        total = (
            sum(points for _, points, _ in parts) * 100 / sum(o for _, _, o in parts)
        )
        return max(0, min(100, round(total)))

    @property
    def rating(self) -> str:
        return next(name for floor, name in RATINGS if self.score >= floor)

    @property
    def score_grade(self) -> str:
        """ "good", "fair" or "bad" for the overall score"""
        return share_grade(self.score, 100)

    @property
    def bounces_text(self) -> str:
        """e.g. "2 bounces", empty without any"""
        if not self.bounces:
            return ""
        return f"{self.bounces} bounce{'s' if self.bounces > 1 else ''}"

    @property
    def point_text(self) -> str:
        """e.g. "1,180 ft past threshold (TDZ)"; needs a runway"""
        past = self.past_threshold_ft
        return f"{abs(past):,.0f} ft {'past' if past >= 0 else 'before'} threshold ({self.zone})"

    @property
    def centre_text(self) -> str:
        """e.g. "4 ft R"; needs a runway"""
        side = "R" if self.off_centre_ft >= 0 else "L"
        return f"{abs(self.off_centre_ft):.0f} ft {side}"

    @property
    def grade(self) -> str:
        if self.vs_fpm >= HARD_FPM or self.g >= HARD_G:
            return "hard"
        if self.vs_fpm >= FIRM_FPM:
            return "firm"
        return "smooth"

    @property
    def vs_grade(self) -> str:
        """ "good", "fair" or "bad" for the rate alone"""
        if self.vs_fpm >= HARD_FPM:
            return "bad"
        return "fair" if self.vs_fpm >= FIRM_FPM else "good"

    @property
    def g_grade(self) -> str:
        if self.g >= ROUGH_G:
            return "bad"
        return "fair" if self.g >= FIRM_G else "good"

    @property
    def point_grade(self) -> str | None:
        """Good near the aiming point, fair elsewhere in the TDZ, bad short
        or long; None off a known runway"""
        if self.past_threshold_ft is None:
            return None
        if self.zone != "TDZ":
            return "bad"
        return (
            "good" if abs(self.past_threshold_ft - AIM_FT) <= GOOD_POINT_FT else "fair"
        )

    @property
    def centre_grade(self) -> str | None:
        if self.off_centre_ft is None:
            return None
        off = abs(self.off_centre_ft)
        if off <= GOOD_CENTRE_FT:
            return "good"
        return "fair" if off <= FAIR_CENTRE_FT else "bad"

    @property
    def crab_text(self) -> str:
        """e.g. "1.5° R", the side the nose points; needs a crab"""
        side = "R" if self.crab >= 0 else "L"
        return f"{abs(self.crab):.1f}° {side}"

    @property
    def wind_text(self) -> str | None:
        """e.g. "270°/15 kt, 8 kt cross from R"; None without the wind"""
        if self.wind_kt is None:
            return None
        text = f"{self.wind_dir:03.0f}°/{self.wind_kt:.0f} kt"
        if self.wind_cross_kt is not None and round(self.wind_cross_kt):
            side = "R" if self.wind_cross_kt > 0 else "L"
            text += f", {abs(self.wind_cross_kt):.0f} kt cross from {side}"
        return text

    @property
    def crab_grade(self) -> str | None:
        if self.crab is None:
            return None
        return share_grade(_crab_share(self.crab), 1)

    @property
    def zone(self) -> str | None:
        """ "short", "TDZ" or "long", None off a known runway"""
        if self.past_threshold_ft is None:
            return None
        if self.past_threshold_ft < 0:
            return "short"
        return "TDZ" if self.past_threshold_ft <= TDZ_FT else "long"

    def text(self) -> str:
        """e.g. "92/100 EXCELLENT · 142 fpm smooth · 1.18 g · RW27L 1,180 ft past threshold (TDZ), 4 ft R" """
        parts = [
            f"{self.score}/100 {self.rating}",
            f"{self.vs_fpm:.0f} fpm {self.grade}",
            f"{self.g:.2f} g",
        ]
        if self.bounces:
            parts.append(self.bounces_text)
        if self.runway:
            parts.append(
                f"{self.icao} RW{self.runway} {self.point_text}, {self.centre_text}"
            )
        return " · ".join(parts)


@event.listens_for(Touchdown, "before_insert")
def _save_score(_mapper: Mapper, _connection: Connection, touchdown: Touchdown):
    touchdown.saved_score = touchdown.score


def compare(previous: "Touchdown", current: "Touchdown") -> dict[str, tuple[int, int]]:
    """For each measure, (direction the value moved: 1 up, -1 down, 0 same,
    and whether that's better: 1, worse: -1, or no change: 0) against the
    previous landing. Lower rate, g and centreline offset are better, and a
    touchdown nearer the aiming point; the point only counts on a runway."""

    def move(
        before: float | None,
        after: float | None,
        better_when_lower: bool = True,
        closeness: Callable[[float], float] | None = None,
    ) -> tuple[int, int] | None:
        if before is None or after is None:
            return None
        direction = (after > before) - (after < before)
        if closeness is None:
            quality = -direction if better_when_lower else direction
        else:
            quality = (closeness(before) > closeness(after)) - (
                closeness(before) < closeness(after)
            )
        return direction, quality

    result = {
        "vs": move(round(previous.vs_fpm), round(current.vs_fpm)),
        "g": move(round(previous.g, 2), round(current.g, 2)),
        "score": move(previous.score, current.score, better_when_lower=False),
    }
    if previous.runway and current.runway:
        result["point"] = move(
            round(previous.past_threshold_ft),
            round(current.past_threshold_ft),
            closeness=lambda ft: abs(ft - AIM_FT),
        )
        result["centre"] = move(
            round(abs(previous.off_centre_ft)), round(abs(current.off_centre_ft))
        )
    if previous.crab is not None and current.crab is not None:
        result["crab"] = move(round(abs(previous.crab), 1), round(abs(current.crab), 1))
    return {k: v for k, v in result.items() if v is not None}


def _clamp(v: float, low: float, high: float) -> float:
    return max(low, min(high, v))


def _rate_points(rate: float) -> float:
    """Out of 40: full between RATE_MIN and RATE_MAX, a little less when
    softer, falling to 0 by RATE_MAX + 400"""
    if rate <= RATE_MIN:
        return 32 + 8 * rate / max(RATE_MIN, 1)
    if rate <= RATE_MAX:
        return 40
    if rate <= RATE_MAX + 100:
        return 40 - 12 * (rate - RATE_MAX) / 100
    if rate <= RATE_MAX + 250:
        return 28 - 18 * (rate - RATE_MAX - 100) / 150
    if rate <= RATE_MAX + 400:
        return 10 - 10 * (rate - RATE_MAX - 250) / 150
    return 0


def _g_points(g: float) -> float:
    """Out of 20: full from 0.90 to 1.25 g"""
    g = abs(g)
    if 0.90 <= g <= 1.25:
        return 20
    if g < 0.90:
        return _clamp(20 - (0.90 - g) * 30, 8, 20)
    if g <= 1.45:
        return 20 - (g - 1.25) * 35
    if g <= 1.75:
        return 13 - (g - 1.45) * 30
    return 2


def _float_points(seconds: float) -> float:
    """Out of 15: full from FLOAT_MIN to FLOAT_MAX"""
    if FLOAT_MIN <= seconds <= FLOAT_MAX:
        return 15
    if seconds < FLOAT_MIN:
        return _clamp(15 - (FLOAT_MIN - seconds) * 2, 9, 15)
    return _clamp(15 - (seconds - FLOAT_MAX) * 2, 0, 15)


# The least share of the points that is good, and fair
GOOD_SHARE, FAIR_SHARE = 0.85, 0.65


def share_grade(points: float, out_of: float) -> str:
    """ "good", "fair" or "bad" for the share of the points scored"""
    share = points / out_of
    return "good" if share >= GOOD_SHARE else "fair" if share >= FAIR_SHARE else "bad"


def _point_share(past_ft: float) -> float:
    """Full within GOOD_POINT_FT of the aiming point, half at the ends of
    the TDZ, nothing short or another AIM_FT beyond the TDZ"""
    off = abs(past_ft - AIM_FT)
    if past_ft < 0 or past_ft > TDZ_FT + AIM_FT:
        return 0.0
    if off <= GOOD_POINT_FT:
        return 1.0
    if past_ft <= TDZ_FT:
        edge = AIM_FT if past_ft < AIM_FT else TDZ_FT - AIM_FT
        return 1 - 0.5 * (off - GOOD_POINT_FT) / (edge - GOOD_POINT_FT)
    return 0.5 * (1 - (past_ft - TDZ_FT) / AIM_FT)


def _centre_share(off_ft: float) -> float:
    """Full up to GOOD_CENTRE_FT, half at FAIR_CENTRE_FT, nothing at twice that"""
    off = abs(off_ft)
    if off <= GOOD_CENTRE_FT:
        return 1.0
    if off <= FAIR_CENTRE_FT:
        return 1 - 0.5 * (off - GOOD_CENTRE_FT) / (FAIR_CENTRE_FT - GOOD_CENTRE_FT)
    return max(0.0, 0.5 * (1 - (off - FAIR_CENTRE_FT) / FAIR_CENTRE_FT))


def _crab_share(crab: float) -> float:
    """Full up to GOOD_CRAB, half at FAIR_CRAB, nothing from MAX_CRAB"""
    off = abs(crab)
    if off <= GOOD_CRAB:
        return 1.0
    if off <= FAIR_CRAB:
        return 1 - 0.5 * (off - GOOD_CRAB) / (FAIR_CRAB - GOOD_CRAB)
    return max(0.0, 0.5 * (1 - (off - FAIR_CRAB) / (MAX_CRAB - FAIR_CRAB)))


def _angle(degrees: float) -> float:
    """Wrapped to -180..180"""
    return (degrees + 180) % 360 - 180


def _nose_points(rate: float) -> float:
    """Out of 10: full up to 2.5 deg/s"""
    n = abs(rate)
    if n <= 2.5:
        return 10
    if n <= 4.0:
        return 10 - (n - 2.5) * 2
    if n <= 6.0:
        return 7 - (n - 4.0) * 1.5
    return _clamp(4 - (n - 6.0) * 0.8, 0, 4)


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
