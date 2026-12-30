"""A landing's debrief: checks by phase against LIMITS, each at the moment
it's about, from the replay's samples in the runway frame. Airbus figures
where known, otherwise typical values; LANDING_REPLAY.md lists the sources.
The flight log stores the checks as figures, and debrief_text words them."""

import math
from dataclasses import dataclass
from dataclasses import field
from enum import IntEnum
from typing import TYPE_CHECKING
from typing import Any
from typing import Iterable
from typing import NamedTuple
from typing import TypedDict

from ..approach.gate import MAX_BANK_DEG
from ..approach.gate import MAX_SINK_FPM
from ..approach.gate import VAPP_ABOVE_KT
from ..approach.gate import VAPP_BELOW_KT
from ..approach.gate import failures
from ..core.units import FT_TO_M
from ..core.units import KT_TO_FPM
from ..log.store import DAY_S
from ..log.store import Gate
from . import debrief_text
from .geometry import wheel_z

if TYPE_CHECKING:
    from .replay_view import ReplayData
    from .replay_view import ReplayEvent


class Grade(IntEnum):
    """How a check went, as the flight log stores it"""

    OK = 0
    WARN = 1
    BAD = 2


@dataclass
class Check:
    """One check of the landing, in figures; debrief_text words it"""

    # Key of debrief_text.TITLES
    check_name: str
    # Seconds into the replay
    t: float
    # None when it can't be graded
    grade: Grade | None
    # What was flown, by name; for a saved gate, the Gate itself
    measures: dict[str, Any]
    # Keys of debrief_text.FAULTS
    faults: list[str]
    # Figures of this runway, wind and path that only the replay page quotes,
    # so the flight log leaves them out
    own: dict[str, Any] = field(default_factory=dict)


class DebriefItem(TypedDict):
    """A check as the replay page shows it"""

    key: str
    t: float
    title: str
    # ok, warn or bad
    grade: str | None
    flown: str
    target: str
    tip: str


class Contact(TypedDict):
    """A wheel touching the runway"""

    # Index into GEAR
    k: int
    name: str
    t: float


class Debrief(NamedTuple):
    checks: list[Check]
    contacts: list[Contact]


class LandingState(TypedDict):
    """The aircraft at a time, between two samples"""

    t: float
    # Index of the sample before it
    i: int
    x: float
    y: float
    pitch: float
    bank: float
    hdg: float
    vs: float
    thr1: float
    thr2: float


D2R = math.pi / 180

# Targets, under the viewer's names as it grades its HUD with them too; the
# approach's are the stabilised gates'
LIMITS = {
    "gateFt": 1000,
    "flareFt": 50,
    "iasLo": -VAPP_BELOW_KT,
    "iasHi": VAPP_ABOVE_KT,
    "iasNear": 5,
    "sinkGate": MAX_SINK_FPM,
    "sinkOk": 360,
    "sinkHard": 600,
    "pitchLo": 3,
    "pitchHi": 9,
    "tailstrike": 11.7,
    "bank": MAX_BANK_DEG,
    "gOk": 2.0,
    "gHard": 2.6,
    "gAfterTdS": 5,
    "maxRevKt": 70,
}
L = LIMITS
# The gates' checks by the fault each finds
GATE_FAULTS = {
    "Speed": "speed",
    "Sink": "sink",
    "Bank": "bank",
    "Flaps": "flap",
    "Gear": "gear",
    "Glide path": "glideslope",
    "Localizer": "localizer",
}


def js_round(v: float) -> int:
    """Halves up, as the viewer's Math.round"""
    return math.floor(v + 0.5)


def rounded(v: float | None) -> float | None:
    """A measure without its float noise; fine enough that rounding it again
    to show it gives the same figure"""
    return None if v is None else round(v, 6)


def worst(grades: Iterable[Grade | None]) -> Grade:
    return max((g for g in grades if g is not None), default=Grade.OK)


class _Landing:
    """The replay's samples as columns"""

    def __init__(self, data: "ReplayData"):
        self.s = data["samples"]
        self.n = len(self.s)
        self.gear = data["gear"]

        def col(k: str) -> list[float]:
            return [v if (v := s.get(k)) is not None else 0.0 for s in self.s]

        self.t, self.x, self.y, self.h = col("t"), col("x_m"), col("y_m"), col("h_ft")
        self.pitch, self.bank, self.hdg = col("pitch"), col("bank"), col("hdg_rel")
        self.ias, self.gs, self.vs, self.g = (
            col("ias_kt"),
            col("gs_kt"),
            col("vs_fpm"),
            col("g"),
        )
        self.thr1, self.thr2 = col("thr1"), col("thr2")
        self.wheels = col("wheel_m")
        gears = range(len(self.gear))
        self.strut = [[s["strut_m"][k] for s in self.s] for k in gears]
        self.gnd = [[s["on_ground"][k] for s in self.s] for k in gears]
        self.events = sorted(data.get("events") or [], key=lambda e: e["t"])
        self.contacts = self._contacts()
        self.first_td = self.contacts[0]["t"] if self.contacts else None

    def wheel_z_at(self, i: int, k: int) -> float:
        return wheel_z(self.h[i] * FT_TO_M, self.pitch[i], self.bank[i], k)

    def _contacts(self) -> list[Contact]:
        """Every 0→1 contact per gear, timed between samples from the wheel geometry"""
        out = []
        for k, name in enumerate(self.gear):
            for i in range(1, self.n):
                if not self.gnd[k][i] or self.gnd[k][i - 1]:
                    continue
                z0, z1 = self.wheel_z_at(i - 1, k), self.wheel_z_at(i, k)
                t = self.t[i]
                if z0 > 0 and z1 < z0:
                    t = self.t[i - 1] + (self.t[i] - self.t[i - 1]) * min(
                        1, z0 / (z0 - z1)
                    )
                out.append({"k": k, "name": name, "t": t})
        return sorted(out, key=lambda c: c["t"])

    def locate(self, t: float) -> tuple[int, float]:
        if t <= self.t[0]:
            return 0, 0.0
        if t >= self.t[-1]:
            return self.n - 1, 0.0
        lo, hi = 0, self.n - 1
        while hi - lo > 1:
            m = (lo + hi) >> 1
            if self.t[m] <= t:
                lo = m
            else:
                hi = m
        return lo, (t - self.t[lo]) / (self.t[hi] - self.t[lo])

    def state(self, t: float) -> LandingState:
        i, f = self.locate(t)

        def lerp(a: list[float]):
            return a[i] + (a[i + 1] - a[i]) * f if f and i < self.n - 1 else a[i]

        def lerp_angle(a: list[float]):
            if not f or i >= self.n - 1:
                return a[i]
            return a[i] + ((a[i + 1] - a[i] + 540) % 360 - 180) * f

        return {
            "t": t,
            "i": i,
            "x": lerp(self.x),
            "y": lerp(self.y),
            "pitch": lerp(self.pitch),
            "bank": lerp(self.bank),
            "hdg": lerp_angle(self.hdg),
            "vs": lerp(self.vs),
            "thr1": lerp(self.thr1),
            "thr2": lerp(self.thr2),
        }

    def wheels_at(self, i: int) -> float:
        """Lowest main wheel above the runway, ft"""
        return max(0.0, self.wheels[i]) / FT_TO_M

    def height_at(self, t: float) -> float:
        return self.wheels_at(self.locate(t)[0])

    def event(self, label: str) -> "ReplayEvent | None":
        return next((e for e in self.events if e["label"] == label), None)


def _sink_grade(fpm: float) -> Grade:
    if fpm <= L["sinkOk"]:
        return Grade.OK
    return Grade.WARN if fpm <= L["sinkHard"] else Grade.BAD


def _pitch_grade(deg: float) -> Grade:
    if L["pitchLo"] <= deg <= L["pitchHi"]:
        return Grade.OK
    return Grade.WARN if 0 <= deg < L["tailstrike"] else Grade.BAD


def saved_gates(
    gates: list[Gate], landed_z: float | None, landed_t: float
) -> list[Check]:
    """An approach's gates as the approach monitor saved them. landed_z is
    when the flight landed, sim zulu seconds, and landed_t the same moment
    in the replay, which can start below a gate"""
    checks = []
    for gate in gates:
        if gate.stable is None:
            continue
        t = 0.0
        if gate.z is not None and landed_z is not None:
            t = max(0.0, landed_t - (landed_z - gate.z) % DAY_S)
        checks.append(
            Check(
                f"gate_{gate.gate_ft}",
                t,
                Grade.OK if gate.stable else Grade.BAD,
                {"gate": gate},
                [] if gate.stable else [GATE_FAULTS[c.name] for c in failures(gate)],
            )
        )
    return checks


def debrief(data: "ReplayData") -> Debrief:
    """The landing's checks below 500 ft and its wheel contacts"""
    a = _Landing(data)
    checks: list[Check] = []

    def add(
        check_name: str,
        t: float,
        grade: Grade | None,
        measures: dict[str, Any],
        *faults: str | None,
        **own: Any,
    ):
        checks.append(
            Check(check_name, t, grade, measures, [f for f in faults if f], own)
        )

    vapp = data.get("vapp_kt")
    wind = data.get("wind")
    rw = data["runway"]
    tail_kt = (
        js_round(-wind["head_kt"])
        if wind and wind.get("head_kt") is not None and wind["head_kt"] < -2
        else 0
    )
    t0, first_td = a.t[0], a.first_td

    # Final approach, 500 ft (or the start) to 50 ft
    start = (a.event("500 ft") or {"t": t0})["t"]
    i50 = next(
        (
            i
            for i in range(a.n)
            if a.t[i] > start
            and not any(g[i] for g in a.gnd)
            and a.wheels_at(i) < L["flareFt"]
        ),
        -1,
    )
    if i50 > 0:
        span = [i for i in range(i50) if a.t[i] >= start]
        if span:
            i_sink = min(span, key=lambda i: a.vs[i])
            i_bank = max(span, key=lambda i: abs(a.bank[i]))
            lo, hi = min(a.ias[i] for i in span), max(a.ias[i] for i in span)
            sink, bank = -a.vs[i_sink], abs(a.bank[i_bank])
            speed = (
                None
                if vapp is None
                else Grade.OK
                if lo - vapp >= L["iasLo"] and hi - vapp <= L["iasHi"]
                else Grade.WARN
                if lo - vapp >= L["iasLo"] - L["iasNear"]
                and hi - vapp <= L["iasHi"] + L["iasNear"]
                else Grade.BAD
            )
            over_sink, over_bank = sink > L["sinkGate"], bank > L["bank"]
            add(
                "final",
                a.t[i_sink] if over_sink else a.t[i_bank] if over_bank else start,
                Grade.BAD if over_sink or over_bank else worst([speed]),
                {
                    "sink_fpm": rounded(sink),
                    "bank": rounded(bank),
                    "ias_min": rounded(lo),
                    "ias_max": rounded(hi),
                    "vapp": vapp,
                },
                "sink" if over_sink else None,
                "bank" if over_bank else None,
                "speed" if speed else None,
                sink_ft=a.wheels_at(i_sink),
                path_fpm=js_round(
                    a.gs[i_sink] * KT_TO_FPM * math.tan(rw["gs_deg"] * D2R) / 10
                )
                * 10,
                gs_deg=rw["gs_deg"],
                tail_kt=tail_kt,
            )
    if first_td is None:
        return Debrief(checks, a.contacts)

    # Flare and retard
    st0 = a.state(first_td)
    flare = a.event("Flare")
    pitch50 = a.pitch[i50] if i50 > 0 else None
    pitches = {"pitch_50": rounded(pitch50), "pitch_td": rounded(st0["pitch"])}
    if flare and flare["t"] <= first_td:
        hf = a.height_at(flare["t"])
        gain = st0["pitch"] - pitch50 if pitch50 is not None else None
        grade = worst(
            [
                Grade.OK
                if 20 <= hf <= 40
                else Grade.WARN
                if 10 <= hf <= 60
                else Grade.BAD,
                None
                if gain is None
                else Grade.OK
                if gain >= 1
                else Grade.WARN
                if gain >= 0
                else Grade.BAD,
            ]
        )
        add(
            "flare",
            flare["t"],
            grade,
            {"height_ft": rounded(hf), **pitches},
            None
            if grade == Grade.OK
            else "nose hardly up"
            if gain is not None and gain < 1
            else "flared high"
            if hf > 40
            else "flared late",
        )
    else:
        add(
            "flare",
            a.t[i50] if i50 > 0 else first_td,
            Grade.BAD,
            {"height_ft": None, **pitches},
            "no flare",
        )
    retard = a.event("RETARD")
    if retard and retard["t"] > first_td:
        add(
            "retard",
            retard["t"],
            Grade.BAD,
            {"after_s": rounded(retard["t"] - first_td)},
            "idle after touchdown",
        )
    elif retard:
        hr = a.height_at(retard["t"])
        add(
            "retard",
            retard["t"],
            Grade.OK if 10 <= hr <= 30 else Grade.WARN,
            {"height_ft": rounded(hr)},
            "idle early" if hr > 30 else "idle late" if hr < 10 else None,
        )
    elif max(st0["thr1"], st0["thr2"]) > 0.02:
        # Still not at idle
        add(
            "retard",
            first_td,
            Grade.BAD,
            {"height_ft": None},
            "idle after touchdown",
        )

    # Touchdown
    grade = _sink_grade(-st0["vs"])
    add(
        "td_sink",
        first_td,
        grade,
        {"sink_fpm": rounded(-st0["vs"])},
        "firm" if grade else None,
    )
    window = [
        i for i in range(a.n) if first_td - 0.2 <= a.t[i] <= first_td + L["gAfterTdS"]
    ]
    i_peak = max(window, key=lambda i: a.g[i]) if window else 0
    g_peak = a.g[i_peak]
    grade = (
        Grade.OK
        if g_peak <= L["gOk"]
        else Grade.WARN
        if g_peak <= L["gHard"]
        else Grade.BAD
    )
    add(
        "td_g",
        a.t[i_peak],
        grade,
        {"g": rounded(g_peak)},
        "hard g" if grade else None,
    )
    p = st0["pitch"]
    grade = _pitch_grade(p)
    add(
        "td_pitch",
        first_td,
        grade,
        {"pitch": rounded(p)},
        None
        if not grade
        else "nose low"
        if p < 0
        else "flat"
        if p < L["pitchLo"]
        else "pitch high",
    )
    aim, tdz, x0 = rw["aiming_point_m"], rw["tdz_m"], st0["x"]
    ideal = data.get("ideal")
    ideal_x = None
    if ideal and ideal.get("contact_t") is not None:
        ideal_x = next(
            (s["x_m"] for s in ideal["samples"] if s["t"] >= ideal["contact_t"]), None
        )
    add(
        "td_point",
        first_td,
        Grade.OK
        if 0 <= x0 <= tdz
        else Grade.WARN
        if tdz < x0 <= tdz + 300
        else Grade.BAD,
        {"past_m": rounded(x0)},
        "short" if x0 < 0 else "long" if x0 > tdz else None,
        aim_m=aim,
        tdz_m=tdz,
        ideal_m=ideal_x,
        tail_kt=tail_kt,
    )
    y = st0["y"]
    grade = Grade.OK if abs(y) <= 3 else Grade.WARN if abs(y) <= 7 else Grade.BAD
    add(
        "centreline",
        first_td,
        grade,
        {"right_m": rounded(y)},
        None if not grade else "left" if y < 0 else "right",
    )
    crab = abs(st0["hdg"])
    add(
        "crab",
        first_td,
        Grade.OK if crab <= 2 else Grade.WARN if crab <= 5 else Grade.BAD,
        {
            "deg": rounded(crab),
            "cross_kt": rounded(wind.get("cross_kt")) if wind else None,
        },
        "crab" if crab > 2 else None,
    )
    firsts = sorted(
        (
            c
            for c in (
                next((c for c in a.contacts if c["k"] == k), None)
                for k in range(len(a.gear))
            )
            if c
        ),
        key=lambda c: c["t"],
    )
    again = [c for c in a.contacts if c not in firsts]
    if again:
        add("bounce", again[0]["t"], Grade.BAD, {"contacts": len(again)}, "bounce")
    nose = next((c for c in firsts if a.gear[c["k"]] == "N"), None)
    main = next((c for c in firsts if a.gear[c["k"]] != "N"), None)
    if nose and main:
        d = nose["t"] - main["t"]
        add(
            "nose",
            nose["t"],
            Grade.BAD if d <= 0.3 else Grade.WARN if d < 1.5 else Grade.OK,
            {"after_s": rounded(d)},
            "nose with mains" if d <= 0.3 else "nose quick" if d < 1.5 else None,
        )

    # Rollout
    rev = a.event("Reverse")
    if not rev:
        add("reverse", first_td, Grade.WARN, {"after_s": None}, "no reverse")
    else:
        d = rev["t"] - first_td
        add(
            "reverse",
            rev["t"],
            Grade.OK if d <= 3 else Grade.WARN,
            {"after_s": rounded(d)},
            "reverse late" if d > 3 else None,
        )
        i_max = next(
            (
                i
                for i in range(a.n)
                if a.t[i] > first_td
                and a.ias[i] < L["maxRevKt"]
                and min(a.thr1[i], a.thr2[i]) < -0.9
            ),
            None,
        )
        if i_max is None:
            add("reverse_70", rev["t"], Grade.OK, {"ias": None})
        else:
            add(
                "reverse_70",
                a.t[i_max],
                Grade.WARN,
                {"ias": rounded(a.ias[i_max])},
                "max reverse below 70",
            )
    return Debrief(checks, a.contacts)


def debrief_item(check: Check) -> DebriefItem:
    """The check in words, for the replay page"""
    name, m = check.check_name, check.measures
    return {
        "key": name,
        "t": check.t,
        "title": debrief_text.TITLES[name],
        "grade": None if check.grade is None else check.grade.name.lower(),
        "flown": debrief_text.flown(name, m, check.own),
        "target": debrief_text.target(name, m, check.own),
        "tip": debrief_text.tip(name, m, check.faults, check.own),
    }
