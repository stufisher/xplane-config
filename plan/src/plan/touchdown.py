"""Landing rate, g and touchdown point from the sim's datarefs."""

from dataclasses import dataclass
import math
import time

M_TO_FT = 3.28084
# Above this height the aircraft counts as flying, so a takeoff roll or taxi
# never reads as a landing, ft
AIRBORNE_AGL_FT = 50
# Peak g and bounces are gathered for this long after first contact, s
SETTLE_S = 3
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
# Rough landing grades, fpm
FIRM_FPM = 360
HARD_FPM = 600
HARD_G = 2.6


@dataclass
class Touchdown:
    # Descent rate at first contact, fpm, positive down
    vs_fpm: float
    # Peak normal load after contact
    g: float
    # Times back in the air before settling
    bounces: int
    lat: float
    lon: float
    # Filled by locate(): runway end name (27L), distance past its threshold
    # and off the centreline (positive right), ft
    icao: str | None = None
    runway: str | None = None
    past_threshold_ft: float | None = None
    off_centre_ft: float | None = None

    @property
    def grade(self) -> str:
        if self.vs_fpm >= HARD_FPM or self.g >= HARD_G:
            return "hard"
        if self.vs_fpm >= FIRM_FPM:
            return "firm"
        return "smooth"

    @property
    def vs_grade(self) -> str:
        """"good", "fair" or "bad" for the rate alone"""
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
        return "good" if abs(self.past_threshold_ft - AIM_FT) <= GOOD_POINT_FT else "fair"

    @property
    def centre_grade(self) -> str | None:
        if self.off_centre_ft is None:
            return None
        off = abs(self.off_centre_ft)
        if off <= GOOD_CENTRE_FT:
            return "good"
        return "fair" if off <= FAIR_CENTRE_FT else "bad"

    @property
    def zone(self) -> str | None:
        """"short", "TDZ" or "long", None off a known runway"""
        if self.past_threshold_ft is None:
            return None
        if self.past_threshold_ft < 0:
            return "short"
        return "TDZ" if self.past_threshold_ft <= TDZ_FT else "long"

    def text(self) -> str:
        """e.g. "142 fpm smooth · 1.18 g · RW27L 1,180 ft past threshold (TDZ), 4 ft R" """
        parts = [f"{self.vs_fpm:.0f} fpm {self.grade}", f"{self.g:.2f} g"]
        if self.bounces:
            parts.append(f"{self.bounces} bounce{'s' if self.bounces > 1 else ''}")
        if self.runway:
            past = self.past_threshold_ft
            where = f"{abs(past):,.0f} ft {'past' if past >= 0 else 'before'} threshold"
            side = "R" if self.off_centre_ft >= 0 else "L"
            parts.append(
                f"{self.icao} RW{self.runway} {where} ({self.zone}), "
                f"{abs(self.off_centre_ft):.0f} ft {side}"
            )
        return " · ".join(parts)


def compare(previous: "Touchdown", current: "Touchdown") -> dict[str, tuple[int, int]]:
    """For each measure, (direction the value moved: 1 up, -1 down, 0 same,
    and whether that's better: 1, worse: -1, or no change: 0) against the
    previous landing. Lower rate, g and centreline offset are better, and a
    touchdown nearer the aiming point; the point only counts on a runway."""

    def move(before, after, better_when_lower=True, closeness=None):
        if before is None or after is None:
            return None
        direction = (after > before) - (after < before)
        if closeness is None:
            quality = -direction if better_when_lower else direction
        else:
            quality = (closeness(before) > closeness(after)) - (closeness(before) < closeness(after))
        return direction, quality

    result = {
        "vs": move(round(previous.vs_fpm), round(current.vs_fpm)),
        "g": move(round(previous.g, 2), round(current.g, 2)),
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
    return {k: v for k, v in result.items() if v is not None}


class TouchdownMonitor:
    """Watches the aircraft settle onto the ground; update() returns the
    Touchdown once the SETTLE_S after first contact have passed"""

    def __init__(self):
        self._flying = False
        # Vertical speed of the last airborne sample, fpm; at contact the
        # sim's own value is already easing off
        self._last_vs = None
        self._touchdown: Touchdown | None = None
        self._contact_time = 0.0
        self._was_on_ground = True

    def update(self, on_ground, vs_fpm, g, agl_ft, lat, lon, now=None):
        if None in (on_ground, vs_fpm, lat, lon):
            return None
        now = time.monotonic() if now is None else now
        on_ground = bool(on_ground)
        if not on_ground:
            if agl_ft is not None and agl_ft > AIRBORNE_AGL_FT:
                self._flying = True
            self._last_vs = vs_fpm

        if self._touchdown is None:
            if on_ground and not self._was_on_ground and self._flying:
                descent = -(self._last_vs if self._last_vs is not None else vs_fpm)
                self._touchdown = Touchdown(
                    vs_fpm=max(descent, 0), g=g or 1.0, bounces=0, lat=lat, lon=lon
                )
                self._contact_time = now
        else:
            if g is not None:
                self._touchdown.g = max(self._touchdown.g, g)
            if not on_ground and self._was_on_ground:
                self._touchdown.bounces += 1

        self._was_on_ground = on_ground
        if self._touchdown and now - self._contact_time >= SETTLE_S:
            done, self._touchdown = self._touchdown, None
            self._flying = False
            self._last_vs = None
            return done
        return None


def locate(touchdown: Touchdown, icao: str, ends, track_true: float) -> bool:
    """Fill the runway and the distances from apt.dat runway ends (name ->
    Runway) at icao, using the end the aircraft tracked along; False when the
    touchdown was on none of them"""
    best = None
    for end in ends.values():
        other = next(
            (o for o in ends.values() if o.rwy_idx == end.rwy_idx and o.rwy_dir != end.rwy_dir),
            None,
        )
        if other is None:
            continue
        along, across, heading = _offsets(end, other, touchdown.lat, touchdown.lon)
        if abs((track_true - heading + 180) % 360 - 180) > MAX_TRACK_DIFF:
            continue
        if abs(across) > MAX_OFF_CENTRE_M:
            continue
        if best is None or abs(across) < abs(best[2]):
            best = (end, along, across)
    if best is None:
        return False
    end, along, across = best
    touchdown.icao = icao
    touchdown.runway = end.name
    touchdown.past_threshold_ft = (along - end.displaced_m) * M_TO_FT
    touchdown.off_centre_ft = across * M_TO_FT
    return True


def _offsets(end, other, lat, lon):
    """Distance along the runway from end towards other, distance right of
    its centreline, both m, and its true heading; flat earth is fine over a
    runway's length"""
    scale = math.cos(math.radians(end.lat))
    m_per_deg = 111_320

    def xy(la, lo):
        return (lo - end.lon) * m_per_deg * scale, (la - end.lat) * m_per_deg

    rx, ry = xy(other.lat, other.lon)
    px, py = xy(lat, lon)
    length = math.hypot(rx, ry)
    ux, uy = rx / length, ry / length
    along = px * ux + py * uy
    across = px * uy - py * ux
    heading = math.degrees(math.atan2(rx, ry)) % 360
    return along, across, heading
