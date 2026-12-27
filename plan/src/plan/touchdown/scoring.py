"""A 100 point score, grades and texts for a touchdown. The score follows the
Landing Performance FlyWithLua script v3.0 (itself from "Landing Rate for Lua"
by Dan Berry), with its narrowbody profile. The touchdown point and centreline
parts and the reweighting are my own."""

from typing import Callable

from ..log.store import Touchdown
from .grades import share_grade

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


def flare(touchdown: Touchdown) -> tuple[str, int]:
    """(label, points out of 15) from the pitch rate at touchdown"""
    q, qrad = abs(touchdown.flare_q), abs(touchdown.flare_qrad)
    if q <= 1.0 and qrad <= 1.0:
        return "Very good", 15
    if q <= 2.0 and qrad <= 1.0:
        return "Good", 12
    if q <= 2.0:
        return "Aggressive", 9
    if qrad <= 1.0:
        return "Early / late", 8
    return "Aggressive", 6


def parts(touchdown: Touchdown) -> list[tuple[str, float, int]]:
    """(measure, points, out of) for each part of the score; touchdown
    point and centreline only on a known runway, crab only in a crosswind"""
    shares = {
        "Touchdown rate": _rate_points(touchdown.vs_fpm) / 40,
        "Peak G": _g_points(touchdown.g) / 20,
        "Float": _float_points(touchdown.float_s) / 15,
        "Flare": flare(touchdown)[1] / 15,
        "Nose lowering": _nose_points(touchdown.nose_rate) / 10,
    }
    if touchdown.runway:
        shares["Touchdown point"] = _point_share(touchdown.past_threshold_ft)
        shares["Centreline"] = _centre_share(touchdown.off_centre_ft)
    if crab_scored(touchdown):
        shares["Crab"] = _crab_share(touchdown.crab)
    return [
        (name, share * WEIGHTS[name], WEIGHTS[name]) for name, share in shares.items()
    ]


def crab_scored(touchdown: Touchdown) -> bool:
    """A crab was measured and the crosswind, when known, calls for a de-crab"""
    if touchdown.crab is None:
        return False
    return (
        touchdown.wind_cross_kt is None
        or abs(touchdown.wind_cross_kt) >= CRAB_MIN_CROSS_KT
    )


def score(touchdown: Touchdown) -> int:
    """Out of 100, scaled up from the parts scored when off a known runway"""
    scored = parts(touchdown)
    total = sum(points for _, points, _ in scored) * 100 / sum(o for _, _, o in scored)
    return max(0, min(100, round(total)))


def rating(touchdown: Touchdown) -> str:
    return next(name for floor, name in RATINGS if touchdown.score >= floor)


def score_grade(touchdown: Touchdown) -> str:
    """ "good", "fair" or "bad" for the overall score"""
    return share_grade(touchdown.score, 100)


def bounces_text(touchdown: Touchdown) -> str:
    """e.g. "2 bounces", empty without any"""
    if not touchdown.bounces:
        return ""
    return f"{touchdown.bounces} bounce{'s' if touchdown.bounces > 1 else ''}"


def point_text(touchdown: Touchdown) -> str:
    """e.g. "1,180 ft past threshold (TDZ)"; needs a runway"""
    past = touchdown.past_threshold_ft
    return f"{abs(past):,.0f} ft {'past' if past >= 0 else 'before'} threshold ({zone(touchdown)})"


def centre_text(touchdown: Touchdown) -> str:
    """e.g. "4 ft R"; needs a runway"""
    side = "R" if touchdown.off_centre_ft >= 0 else "L"
    return f"{abs(touchdown.off_centre_ft):.0f} ft {side}"


def grade(touchdown: Touchdown) -> str:
    if touchdown.vs_fpm >= HARD_FPM or touchdown.g >= HARD_G:
        return "hard"
    if touchdown.vs_fpm >= FIRM_FPM:
        return "firm"
    return "smooth"


def vs_grade(touchdown: Touchdown) -> str:
    """ "good", "fair" or "bad" for the rate alone"""
    if touchdown.vs_fpm >= HARD_FPM:
        return "bad"
    return "fair" if touchdown.vs_fpm >= FIRM_FPM else "good"


def g_grade(touchdown: Touchdown) -> str:
    if touchdown.g >= ROUGH_G:
        return "bad"
    return "fair" if touchdown.g >= FIRM_G else "good"


def point_grade(touchdown: Touchdown) -> str | None:
    """Good near the aiming point, fair elsewhere in the TDZ, bad short
    or long; None off a known runway"""
    if touchdown.past_threshold_ft is None:
        return None
    if zone(touchdown) != "TDZ":
        return "bad"
    return (
        "good" if abs(touchdown.past_threshold_ft - AIM_FT) <= GOOD_POINT_FT else "fair"
    )


def centre_grade(touchdown: Touchdown) -> str | None:
    if touchdown.off_centre_ft is None:
        return None
    off = abs(touchdown.off_centre_ft)
    if off <= GOOD_CENTRE_FT:
        return "good"
    return "fair" if off <= FAIR_CENTRE_FT else "bad"


def crab_text(touchdown: Touchdown) -> str:
    """e.g. "1.5° R", the side the nose points; needs a crab"""
    side = "R" if touchdown.crab >= 0 else "L"
    return f"{abs(touchdown.crab):.1f}° {side}"


def wind_text(touchdown: Touchdown) -> str | None:
    """e.g. "270°/15 kt, 8 kt cross from R"; None without the wind"""
    if touchdown.wind_kt is None:
        return None
    text = f"{touchdown.wind_dir:03.0f}°/{touchdown.wind_kt:.0f} kt"
    if touchdown.wind_cross_kt is not None and round(touchdown.wind_cross_kt):
        side = "R" if touchdown.wind_cross_kt > 0 else "L"
        text += f", {abs(touchdown.wind_cross_kt):.0f} kt cross from {side}"
    return text


def crab_grade(touchdown: Touchdown) -> str | None:
    if touchdown.crab is None:
        return None
    return share_grade(_crab_share(touchdown.crab), 1)


def zone(touchdown: Touchdown) -> str | None:
    """ "short", "TDZ" or "long", None off a known runway"""
    if touchdown.past_threshold_ft is None:
        return None
    if touchdown.past_threshold_ft < 0:
        return "short"
    return "TDZ" if touchdown.past_threshold_ft <= TDZ_FT else "long"


def text(touchdown: Touchdown) -> str:
    """e.g. "92/100 EXCELLENT · 142 fpm smooth · 1.18 g · RW27L 1,180 ft past threshold (TDZ), 4 ft R" """
    parts = [
        f"{touchdown.score}/100 {rating(touchdown)}",
        f"{touchdown.vs_fpm:.0f} fpm {grade(touchdown)}",
        f"{touchdown.g:.2f} g",
    ]
    if touchdown.bounces:
        parts.append(bounces_text(touchdown))
    if touchdown.runway:
        parts.append(
            f"{touchdown.icao} RW{touchdown.runway} {point_text(touchdown)}, {centre_text(touchdown)}"
        )
    return " · ".join(parts)


def compare(previous: Touchdown, current: Touchdown) -> dict[str, tuple[int, int]]:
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
