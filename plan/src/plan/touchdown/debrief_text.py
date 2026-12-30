"""The debrief's wording: each check's title, target, tip and what was flown,
from the check's name, measures and faults. The replay page and the landings
review both take it from here."""

import math
from decimal import ROUND_HALF_UP
from decimal import Decimal
from typing import Any
from typing import Callable

from ..approach.gate import checks as gate_checks

Measures = dict[str, Any]

TITLES = {
    "gate_1000": "1000 ft gate",
    "gate_500": "500 ft gate",
    "final": "Final approach, 500–50 ft",
    "flare": "Flare",
    "retard": "Thrust to idle",
    "td_sink": "Touchdown sink",
    "td_g": "Load at touchdown",
    "td_pitch": "Pitch at touchdown",
    "td_point": "Touchdown point",
    "centreline": "Centreline",
    "crab": "Crab at touchdown",
    "bounce": "Bounce",
    "nose": "Nose wheel",
    "reverse": "Reverse",
    "reverse_70": "Reverse by 70 kt",
}

_GATE_TARGET = (
    "Vapp −5/+10 kt, sink ≤ 1000 fpm, bank ≤ 7°, planned landing flap, gear down"
)
TARGETS = {
    "gate_1000": _GATE_TARGET,
    "gate_500": _GATE_TARGET,
    "final": "sink ≤ 1000 fpm, bank ≤ 7°, Vapp −5/+10 kt",
    "flare": "start about 30 ft, a few degrees nose up, held",
    "retard": "about 20 ft, at the RETARD callout",
    "td_sink": "≤ 360 fpm typical, above 600 firm",
    "td_g": "≤ 2.0 g; above 2.6 g a hard-landing inspection",
    "td_pitch": "about +3° to +5°; tailstrike from 11.7°",
    "td_point": "around the aiming point, within the touchdown zone",
    "centreline": "within about 3 m",
    "crab": "under about 2°: de-crab in the flare",
    "bounce": "none",
    "nose": "a few seconds after the mains, lowered smoothly",
    "reverse": "selected promptly after touchdown",
    "reverse_70": "reverse idle by 70 kt",
}

# Each fault as the landings review names it
FAULTS = {
    "speed": "Speed outside Vapp −5/+10 kt",
    "sink": "Sink rate over 1000 fpm",
    "bank": "Bank over 7°",
    "flap": "Not in the planned landing flap",
    "gear": "Gear not down",
    "glideslope": "Glideslope beyond 1 dot",
    "localizer": "Localizer beyond 0.25 dot",
    "flared high": "Flare started above 40 ft",
    "flared late": "Flare started below 20 ft",
    "nose hardly up": "Nose hardly came up in the flare",
    "no flare": "No flare",
    "idle after touchdown": "Thrust still on at touchdown",
    "idle early": "Thrust to idle above 30 ft",
    "idle late": "Thrust to idle below 10 ft",
    "firm": "Touchdown sink over 360 fpm",
    "hard g": "Load over 2.0 g at touchdown",
    "nose low": "Touched down nose-low",
    "flat": "Touchdown pitch under +3°",
    "pitch high": "Touchdown pitch high",
    "short": "Short of the threshold",
    "long": "Beyond the touchdown zone",
    "left": "Left of the centreline",
    "right": "Right of the centreline",
    "crab": "Crab over 2° at touchdown",
    "bounce": "Bounced",
    "nose with mains": "Nose wheel down with the mains",
    "nose quick": "Nose lowered quickly",
    "reverse late": "Reverse selected late",
    "no reverse": "Reverse not used",
    "max reverse below 70": "Max reverse below 70 kt",
}

_CENTRELINE_TIP = "Track the centreline through the flare with the rudder and roll."
# The tip for each check's fault, None without one. The gates' and the final
# approach's quote the landing's own figures, so tip() writes those
TIPS: dict[str, dict[str | None, str]] = {
    "flare": {
        None: "Good flare.",
        "nose hardly up": "The nose hardly came up: raise it 2–3° and hold it as the flare law lowers it.",
        "flared high": "Flared high: start nearer 30 ft so it doesn't float.",
        "flared late": "Flared late: start about 30 ft.",
        "no flare": "Raise the nose 2–3° from about 30 ft and hold it as the flare law lowers it.",
    },
    "retard": {
        None: "On time.",
        "idle after touchdown": "Thrust still on at touchdown makes it float and bounce: idle at the RETARD call.",
        "idle early": "Early: speed bleeds off before the flare.",
        "idle late": "Late: idle at the RETARD call.",
    },
    "td_sink": {
        None: "Smooth.",
        "firm": "Flare a little earlier and hold the attitude rather than pushing.",
    },
    "td_g": {
        None: "Fine.",
        "hard g": "A firm arrival: see the sink rate and flare.",
    },
    "td_pitch": {
        None: "Mains first, nose up.",
        "nose low": "Nose-low: the nose wheel took the load. Raise the nose in the flare.",
        "flat": "Flat: a little more nose up in the flare.",
        "pitch high": "High: tailstrike risk.",
    },
    "td_point": {
        None: "In the touchdown zone.",
        "short": "Short of the threshold.",
        "long": "Long: a float uses runway.",
    },
    "centreline": {
        None: "On the centreline.",
        "left": _CENTRELINE_TIP,
        "right": _CENTRELINE_TIP,
    },
    "crab": {
        None: "Aligned.",
        "crab": "Use rudder in the flare to line the nose up with the runway.",
    },
    "bounce": {
        "bounce": "After a bounce keep the pitch and idle thrust; after a high one, go around.",
    },
    "nose": {
        None: "Lowered smoothly.",
        "nose with mains": "The nose wheel landed with or before the mains: flare to a nose-up attitude.",
        "nose quick": "Lower the nose a little more gently.",
    },
    "reverse": {
        None: "",
        "reverse late": "",
        "no reverse": "Select reverse after touchdown.",
    },
    "reverse_70": {
        None: "",
        "max reverse below 70": "Bring the levers to reverse idle passing 70 kt.",
    },
}


def fmt(v: float | None, d: int = 0) -> str:
    """v to d decimals, halves away from zero as the viewer's toFixed"""
    if v is None or not math.isfinite(v):
        return "—"
    # -0 prints as 0
    return str(Decimal(v + 0.0).quantize(Decimal(1).scaleb(-d), rounding=ROUND_HALF_UP))


def signed(v: float, d: int = 0) -> str:
    return ("+" if v > 0 else "") + fmt(v, d)


def _gate(m: Measures) -> str:
    return ", ".join(
        f"{c.name.lower()} {c.value}" for c in gate_checks(m["gate"]) if c.value != "-"
    )


def _final(m: Measures) -> str:
    vapp = f" (Vapp {fmt(m['vapp'])})" if m["vapp"] is not None else ""
    return (
        f"max sink {fmt(m['sink_fpm'])} fpm, max bank {fmt(m['bank'], 1)}°,"
        f" IAS {fmt(m['ias_min'])}–{fmt(m['ias_max'])}{vapp}"
    )


def _flare(m: Measures) -> str:
    pitch = (
        f", pitch {signed(m['pitch_50'], 1)}° → {signed(m['pitch_td'], 1)}°"
        if m["pitch_50"] is not None
        else ""
    )
    if m["height_ft"] is None:
        return "no flare seen" + pitch
    return f"started at {fmt(m['height_ft'])} ft" + (
        f"{pitch} at touchdown" if pitch else ""
    )


def _retard(m: Measures) -> str:
    if "after_s" in m:
        return f"{fmt(m['after_s'], 1)} s after touchdown"
    if m["height_ft"] is None:
        return "not at idle at touchdown"
    return f"at {fmt(m['height_ft'])} ft"


def _crab(m: Measures) -> str:
    cross = m["cross_kt"]
    wind = f", {fmt(abs(cross))} kt crosswind" if cross is not None else ""
    return f"{fmt(m['deg'], 1)}°{wind}"


def _nose(m: Measures) -> str:
    after = m["after_s"]
    if after <= 0:
        return f"nose first, {fmt(-after, 2)} s before the mains"
    return f"{fmt(after, 1)} s after the mains"


# What was flown, from a check's measures
_FLOWN: dict[str, Callable[[Measures], str]] = {
    "gate_1000": _gate,
    "gate_500": _gate,
    "final": _final,
    "flare": _flare,
    "retard": _retard,
    "td_sink": lambda m: f"{fmt(m['sink_fpm'])} fpm",
    "td_g": lambda m: f"{fmt(m['g'], 2)} g",
    "td_pitch": lambda m: f"{signed(m['pitch'], 1)}°",
    "td_point": lambda m: f"{fmt(m['past_m'])} m past the threshold",
    "centreline": lambda m: (
        f"{fmt(abs(m['right_m']), 1)} m {'left' if m['right_m'] < 0 else 'right'}"
    ),
    "crab": _crab,
    "bounce": lambda m: (
        f"{m['contacts']} more contact{'s' if m['contacts'] > 1 else ''}"
    ),
    "nose": _nose,
    "reverse": lambda m: (
        f"{fmt(m['after_s'], 1)} s after touchdown"
        if m["after_s"] is not None
        else "not used"
    ),
    "reverse_70": lambda m: (
        f"max reverse at {fmt(m['ias'])} kt"
        if m["ias"] is not None
        else "reverse idle by 70 kt"
    ),
}


def flown(check_name: str, m: Measures, own: Measures | None = None) -> str:
    """What was flown; own as Check.own"""
    text = _FLOWN[check_name](m)
    if own and own.get("ideal_m") is not None:
        text += f" (ideal {fmt(own['ideal_m'])} m)"
    return text


def target(check_name: str, m: Measures, own: Measures | None = None) -> str:
    """The check's target, with the landing's own figures given own"""
    if "gate" in m and m["gate"].gs_dev_dots is not None:
        return TARGETS[check_name] + ", G/S within 1 dot, LOC within 0.25 dot"
    if own and check_name == "final":
        return (
            f"sink ≤ 1000 fpm (about {fmt(own['path_fpm'])} on the"
            f" {fmt(own['gs_deg'], 1)}° path), bank ≤ 7°, Vapp −5/+10 kt"
        )
    if own and check_name == "td_point":
        return f"around the aiming point {own['aim_m']} m, within the TDZ to {own['tdz_m']} m"
    return TARGETS[check_name]


def tip(check_name: str, m: Measures, faults: list[str], own: Measures) -> str:
    """The advice for one landing's check"""
    tail = (
        f" The {own['tail_kt']} kt tailwind adds groundspeed, sink rate and float."
        if own.get("tail_kt")
        else ""
    )
    if check_name.startswith("gate_"):
        if not faults:
            return "Stable."
        where = "In IMC" if check_name == "gate_1000" else "Below 500 ft"
        return f"Not stable ({', '.join(faults)}). {where} that calls for a go-around."
    if check_name == "final":
        tips = []
        if "sink" in faults:
            tips.append(
                f"Sink reached {fmt(m['sink_fpm'])} fpm at {fmt(own['sink_ft'])} ft;"
                f" at this groundspeed the path needs about {fmt(own['path_fpm'])} fpm."
            )
        if "bank" in faults:
            tips.append(f"Bank reached {fmt(m['bank'], 1)}°.")
        if "speed" in faults:
            tips.append(
                f"Speed ranged {signed(m['ias_min'] - m['vapp'])} to"
                f" {signed(m['ias_max'] - m['vapp'])} kt on Vapp."
            )
        return (
            " ".join(tips) + (tail if "sink" in faults else "")
            if tips
            else "Steady down to the flare."
        )
    text = TIPS[check_name][faults[0] if faults else None]
    return text + tail if faults == ["long"] else text
