"""A landing's debrief: checks by phase against LIMITS, each at the moment
it's about, from the replay's samples in the runway frame. Airbus figures
where known, otherwise typical values; LANDING_REPLAY.md lists the sources.
The replay page shows the checks and the landings review counts their
faults across landings."""

import math
from decimal import ROUND_HALF_UP
from decimal import Decimal
from typing import TYPE_CHECKING
from typing import Iterable
from typing import Literal
from typing import TypedDict

from ..approach.gate import MAX_BANK_DEG
from ..approach.gate import MAX_SINK_FPM
from ..approach.gate import VAPP_ABOVE_KT
from ..approach.gate import VAPP_BELOW_KT
from ..approach.gate import Gate
from ..approach.gate import checks as gate_checks
from ..core.units import FT_TO_M
from ..core.units import KT_TO_FPM
from .geometry import wheel_z

if TYPE_CHECKING:
    from .replay_view import ReplayData
    from .replay_view import ReplayEvent

Grade = Literal["ok", "warn", "bad"]


class DebriefItem(TypedDict):
    """One check of the landing"""

    key: str
    # Seconds into the replay
    t: float
    title: str
    # None when it can't be graded
    grade: Grade | None
    flown: str
    target: str
    tip: str
    # The check's measure, in its own unit
    value: float | None
    # Keys of FAULTS
    faults: list[str]


class Contact(TypedDict):
    """A wheel touching the runway"""

    # Index into GEAR
    k: int
    name: str
    t: float


class Debrief(TypedDict):
    items: list[DebriefItem]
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
    ias: float
    vs: float
    thr1: float
    thr2: float
    flap: float
    gear_ind: list[float]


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
RANK = {"ok": 0, "warn": 1, "bad": 2}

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


def fmt(v: float | None, d: int = 0) -> str:
    """v to d decimals, halves away from zero as the viewer's toFixed"""
    if v is None or not math.isfinite(v):
        return "—"
    # -0 prints as 0
    return str(Decimal(v + 0.0).quantize(Decimal(1).scaleb(-d), rounding=ROUND_HALF_UP))


def js_round(v: float) -> int:
    """Halves up, as the viewer's Math.round"""
    return math.floor(v + 0.5)


def signed(v: float, d: int = 0) -> str:
    return ("+" if v > 0 else "") + fmt(v, d)


def worst(grades: Iterable[Grade | None]) -> Grade:
    out = "ok"
    for g in grades:
        if g and RANK[g] > RANK[out]:
            out = g
    return out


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
        self.thr1, self.thr2, self.flap = col("thr1"), col("thr2"), col("flap")
        self.wheels = col("wheel_m")
        self.gs_dev = [s.get("gs_dev_dots") for s in self.s]
        self.loc_dev = [s.get("loc_dev_dots") for s in self.s]
        self.gear_lever = [s.get("gear_lever") for s in self.s]
        gears = range(len(self.gear))
        self.strut = [[s["strut_m"][k] for s in self.s] for k in gears]
        self.gnd = [[s["on_ground"][k] for s in self.s] for k in gears]
        self.gear_ind = [
            [(s.get("gear_ind") or [2] * len(self.gear))[k] for s in self.s]
            for k in gears
        ]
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
            "ias": lerp(self.ias),
            "vs": lerp(self.vs),
            "thr1": lerp(self.thr1),
            "thr2": lerp(self.thr2),
            "flap": lerp(self.flap),
            "gear_ind": [a[i] for a in self.gear_ind],
        }

    def wheels_at(self, i: int) -> float:
        """Lowest main wheel above the runway, ft"""
        return max(0.0, self.wheels[i]) / FT_TO_M

    def height_at(self, t: float) -> float:
        return self.wheels_at(self.locate(t)[0])

    def event(self, label: str) -> "ReplayEvent | None":
        return next((e for e in self.events if e["label"] == label), None)


def _grade(name: str, st: LandingState, ph: str, vapp: float | None) -> Grade | None:
    """The viewer's colours for a value in a phase: approach below the gate,
    flare below 50 ft"""
    flying = ph in ("approach", "flare")
    sink = -st["vs"]
    if name == "ias":
        if not flying or vapp is None:
            return None
        d = st["ias"] - vapp
        if L["iasLo"] <= d <= L["iasHi"]:
            return "ok"
        return (
            "warn"
            if L["iasLo"] - L["iasNear"] <= d <= L["iasHi"] + L["iasNear"]
            else "bad"
        )
    if name == "vs":
        if ph == "approach":
            return "ok" if sink <= L["sinkGate"] else "bad"
        if ph == "flare":
            return (
                "ok"
                if sink <= L["sinkOk"]
                else "warn"
                if sink <= L["sinkHard"]
                else "bad"
            )
        return None
    if name == "pitch":
        p = st["pitch"]
        if ph == "flare":
            if p < 0:
                return "bad"
            if p < L["pitchLo"]:
                return "warn"
            if p <= L["pitchHi"]:
                return "ok"
            return "warn" if p < L["tailstrike"] else "bad"
        return "bad" if ph and p >= L["tailstrike"] else None
    return None


def debrief(data: "ReplayData") -> Debrief:
    """The landing's checks, each {key, t, title, grade, flown, target, tip,
    value, faults}, and its wheel contacts. value is the check's measure;
    faults name what was outside the target, as FAULTS keys"""
    a = _Landing(data)
    items: list[DebriefItem] = []

    def item(
        key: str,
        t: float,
        title: str,
        grade: Grade | None,
        flown: str,
        target: str,
        tip: str,
        value: float | None = None,
        faults: Iterable[str | None] = (),
    ):
        items.append(
            {
                "key": key,
                "t": t,
                "title": title,
                "grade": grade,
                "flown": flown,
                "target": target,
                "tip": tip,
                "value": value,
                "faults": [f for f in faults if f],
            }
        )

    vapp = data.get("vapp_kt")
    wind = data.get("wind")
    rw = data["runway"]
    tail_kt = (
        js_round(-wind["head_kt"])
        if wind and wind.get("head_kt") is not None and wind["head_kt"] < -2
        else 0
    )
    tail_note = (
        f" The {tail_kt} kt tailwind adds groundspeed, sink rate and float."
        if tail_kt
        else ""
    )
    t0, first_td = a.t[0], a.first_td

    # Stabilised gates
    for ft in (1000, 500):
        ev = a.event(f"{ft} ft")
        key = f"gate_{ft}"
        if not ev:
            item(
                key,
                t0,
                f"{ft} ft gate",
                None,
                "not recorded",
                "",
                "The recording starts below this height.",
            )
            continue
        st = a.state(ev["t"])
        lever = a.gear_lever[st["i"]]
        ils = data.get("ils")
        found = gate_checks(
            Gate(
                approach=1,
                gate_ft=ft,
                landing_conf=data.get("landing_conf"),
                ias_kt=st["ias"],
                vapp_kt=vapp,
                vs_fpm=st["vs"],
                flap_lever=st["flap"] / 4,
                gear_down=all(v >= 2 for v in st["gear_ind"]),
                gear_lever_down=None if lever is None else lever != 0,
                bank_deg=st["bank"],
                gs_dev_dots=a.gs_dev[st["i"]] if ils else None,
                loc_dev_dots=a.loc_dev[st["i"]] if ils else None,
            )
        )
        failed = [GATE_FAULTS[c.name] for c in found if c.ok is False]
        has_dev = any(c.name == "Glide path" and c.ok is not None for c in found)
        # A speed only just outside is amber, as on the HUD
        grades = [
            _grade("ias", st, "approach", vapp) if fault == "speed" else "bad"
            for fault in failed
        ]
        item(
            key,
            ev["t"],
            f"{ft} ft gate",
            worst(grades),
            ", ".join(f"{c.name.lower()} {c.value}" for c in found if c.value != "-"),
            "Vapp −5/+10 kt, sink ≤ 1000 fpm, bank ≤ 7°, planned landing flap, gear down"
            + (", G/S within 1 dot, LOC within 0.25 dot" if has_dev else ""),
            f"Not stable ({', '.join(failed)}). {'In IMC' if ft == 1000 else 'Below 500 ft'} that calls for a go-around."
            if failed
            else "Stable.",
            faults=failed,
        )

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
            expect = (
                js_round(a.gs[i_sink] * KT_TO_FPM * math.tan(rw["gs_deg"] * D2R) / 10)
                * 10
            )
            speed = (
                None
                if vapp is None
                else (
                    "ok"
                    if lo - vapp >= L["iasLo"] and hi - vapp <= L["iasHi"]
                    else "warn"
                    if lo - vapp >= L["iasLo"] - L["iasNear"]
                    and hi - vapp <= L["iasHi"] + L["iasNear"]
                    else "bad"
                )
            )
            over_sink, over_bank = sink > L["sinkGate"], bank > L["bank"]
            tips = []
            if over_sink:
                tips.append(
                    f"Sink reached {fmt(sink)} fpm at {fmt(a.wheels_at(i_sink))} ft; "
                    f"at this groundspeed the path needs about {fmt(expect)} fpm."
                )
            if over_bank:
                tips.append(f"Bank reached {fmt(bank, 1)}°.")
            if speed and speed != "ok":
                tips.append(
                    f"Speed ranged {signed(lo - vapp)} to {signed(hi - vapp)} kt on Vapp."
                )
            item(
                "final",
                a.t[i_sink] if over_sink else a.t[i_bank] if over_bank else start,
                "Final approach, 500–50 ft",
                worst(
                    ["bad" if over_sink else "ok", "bad" if over_bank else "ok", speed]
                ),
                f"max sink {fmt(sink)} fpm, max bank {fmt(bank, 1)}°, IAS {fmt(lo)}–{fmt(hi)}"
                + (f" (Vapp {fmt(vapp)})" if vapp is not None else ""),
                f"sink ≤ 1000 fpm (about {fmt(expect)} on the {fmt(rw['gs_deg'], 1)}° path), bank ≤ 7°, Vapp −5/+10 kt",
                " ".join(tips) + (tail_note if over_sink else "")
                if tips
                else "Steady down to the flare.",
                value=sink,
                faults=[
                    "sink" if over_sink else None,
                    "bank" if over_bank else None,
                    "speed" if speed and speed != "ok" else None,
                ],
            )
    if first_td is None:
        return {"items": items, "contacts": a.contacts}

    # Flare and retard
    st0 = a.state(first_td)
    flare = a.event("Flare")
    pitch50 = a.pitch[i50] if i50 > 0 else None
    gain = st0["pitch"] - pitch50 if pitch50 is not None else None
    pitch_text = (
        f", pitch {signed(pitch50, 1)}° → {signed(st0['pitch'], 1)}°"
        if gain is not None
        else ""
    )
    flare_target = "start about 30 ft, a few degrees nose up, held"
    if flare and flare["t"] <= first_td:
        hf = a.height_at(flare["t"])
        gr = worst(
            [
                "ok" if 20 <= hf <= 40 else "warn" if 10 <= hf <= 60 else "bad",
                None
                if gain is None
                else "ok"
                if gain >= 1
                else "warn"
                if gain >= 0
                else "bad",
            ]
        )
        flat = gain is not None and gain < 1
        fault = (
            None
            if gr == "ok"
            else "nose hardly up"
            if flat
            else "flared high"
            if hf > 40
            else "flared late"
        )
        item(
            "flare",
            flare["t"],
            "Flare",
            gr,
            f"started at {fmt(hf)} ft"
            + (f"{pitch_text} at touchdown" if gain is not None else ""),
            flare_target,
            "Good flare."
            if gr == "ok"
            else "The nose hardly came up: raise it 2–3° and hold it as the flare law lowers it."
            if flat
            else "Flared high: start nearer 30 ft so it doesn't float."
            if hf > 40
            else "Flared late: start about 30 ft.",
            value=hf,
            faults=[fault],
        )
    else:
        item(
            "flare",
            a.t[i50] if i50 > 0 else first_td,
            "Flare",
            "bad",
            "no flare seen" + pitch_text,
            flare_target,
            "Raise the nose 2–3° from about 30 ft and hold it as the flare law lowers it.",
            faults=["no flare"],
        )
    retard = a.event("RETARD")
    retard_target = "about 20 ft, at the RETARD callout"
    if retard:
        after = retard["t"] > first_td
        hr = 0.0 if after else a.height_at(retard["t"])
        gr = "bad" if after else "ok" if 10 <= hr <= 30 else "warn"
        fault = (
            None
            if gr == "ok"
            else "idle after touchdown"
            if after
            else "idle early"
            if hr > 30
            else "idle late"
        )
        item(
            "retard",
            retard["t"],
            "Thrust to idle",
            gr,
            f"{fmt(retard['t'] - first_td, 1)} s after touchdown"
            if after
            else f"at {fmt(hr)} ft",
            retard_target,
            "On time."
            if gr == "ok"
            else "Thrust still on at touchdown makes it float and bounce: idle at the RETARD call."
            if after
            else "Early: speed bleeds off before the flare."
            if hr > 30
            else "Late: idle at the RETARD call.",
            value=hr,
            faults=[fault],
        )
    elif max(st0["thr1"], st0["thr2"]) > 0.02:
        item(
            "retard",
            first_td,
            "Thrust to idle",
            "bad",
            "not at idle at touchdown",
            retard_target,
            "Thrust still on at touchdown makes it float and bounce.",
            faults=["idle after touchdown"],
        )

    # Touchdown
    sink_g = _grade("vs", st0, "flare", vapp)
    item(
        "td_sink",
        first_td,
        "Touchdown sink",
        sink_g,
        f"{fmt(-st0['vs'])} fpm",
        "≤ 360 fpm typical, above 600 firm",
        "Smooth."
        if sink_g == "ok"
        else "Flare a little earlier and hold the attitude rather than pushing.",
        value=-st0["vs"],
        faults=["firm" if sink_g != "ok" else None],
    )
    window = [
        i for i in range(a.n) if first_td - 0.2 <= a.t[i] <= first_td + L["gAfterTdS"]
    ]
    i_peak = max(window, key=lambda i: a.g[i]) if window else 0
    g_peak = a.g[i_peak]
    g_g = "ok" if g_peak <= L["gOk"] else "warn" if g_peak <= L["gHard"] else "bad"
    item(
        "td_g",
        a.t[i_peak],
        "Load at touchdown",
        g_g,
        f"{fmt(g_peak, 2)} g",
        "≤ 2.0 g; above 2.6 g a hard-landing inspection",
        "Fine." if g_g == "ok" else "A firm arrival: see the sink rate and flare.",
        value=g_peak,
        faults=["hard g" if g_g != "ok" else None],
    )
    p = st0["pitch"]
    p_g = _grade("pitch", st0, "flare", vapp)
    p_fault = (
        None
        if p_g == "ok"
        else "nose low"
        if p < 0
        else "flat"
        if p < L["pitchLo"]
        else "pitch high"
    )
    item(
        "td_pitch",
        first_td,
        "Pitch at touchdown",
        p_g,
        f"{signed(p, 1)}°",
        "about +3° to +5°; tailstrike from 11.7°",
        "Mains first, nose up."
        if p_g == "ok"
        else "Nose-low: the nose wheel took the load. Raise the nose in the flare."
        if p < 0
        else "Flat: a little more nose up in the flare."
        if p < L["pitchLo"]
        else "High: tailstrike risk.",
        value=p,
        faults=[p_fault],
    )
    aim, tdz, x0 = rw["aiming_point_m"], rw["tdz_m"], st0["x"]
    x_g = (
        "bad" if x0 < 0 else "ok" if x0 <= tdz else "warn" if x0 <= tdz + 300 else "bad"
    )
    ideal = data.get("ideal")
    ideal_x = None
    if ideal and ideal.get("contact_t") is not None:
        ideal_x = next(
            (s["x_m"] for s in ideal["samples"] if s["t"] >= ideal["contact_t"]), None
        )
    item(
        "td_point",
        first_td,
        "Touchdown point",
        x_g,
        f"{fmt(x0)} m past the threshold"
        + (f" (ideal {fmt(ideal_x)} m)" if ideal_x is not None else ""),
        f"around the aiming point {aim} m, within the TDZ to {tdz} m",
        "In the touchdown zone."
        if x_g == "ok"
        else "Short of the threshold."
        if x0 < 0
        else "Long: a float uses runway." + tail_note,
        value=x0,
        faults=[None if x_g == "ok" else "short" if x0 < 0 else "long"],
    )
    off = abs(st0["y"])
    c_g = "ok" if off <= 3 else "warn" if off <= 7 else "bad"
    side = "left" if st0["y"] < 0 else "right"
    item(
        "centreline",
        first_td,
        "Centreline",
        c_g,
        f"{fmt(off, 1)} m {side}",
        "within about 3 m",
        "On the centreline."
        if off <= 3
        else "Track the centreline through the flare with the rudder and roll.",
        value=st0["y"],
        faults=[side if c_g != "ok" else None],
    )
    cross = wind.get("cross_kt") if wind else None
    crab = abs(st0["hdg"])
    item(
        "crab",
        first_td,
        "Crab at touchdown",
        "ok" if crab <= 2 else "warn" if crab <= 5 else "bad",
        f"{fmt(crab, 1)}°"
        + (f", {fmt(abs(cross))} kt crosswind" if cross is not None else ""),
        "under about 2°: de-crab in the flare",
        "Aligned."
        if crab <= 2
        else "Use rudder in the flare to line the nose up with the runway.",
        value=crab,
        faults=["crab" if crab > 2 else None],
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
        item(
            "bounce",
            again[0]["t"],
            "Bounce",
            "bad",
            f"{len(again)} more contact{'s' if len(again) > 1 else ''}",
            "none",
            "After a bounce keep the pitch and idle thrust; after a high one, go around.",
            value=len(again),
            faults=["bounce"],
        )
    nose = next((c for c in firsts if a.gear[c["k"]] == "N"), None)
    main = next((c for c in firsts if a.gear[c["k"]] != "N"), None)
    if nose and main:
        d = nose["t"] - main["t"]
        gr = "bad" if d <= 0.3 else "warn" if d < 1.5 else "ok"
        item(
            "nose",
            nose["t"],
            "Nose wheel",
            gr,
            f"nose first, {fmt(-d, 2)} s before the mains"
            if d <= 0
            else f"{fmt(d, 1)} s after the mains",
            "a few seconds after the mains, lowered smoothly",
            "The nose wheel landed with or before the mains: flare to a nose-up attitude."
            if d <= 0.3
            else "Lower the nose a little more gently."
            if d < 1.5
            else "Lowered smoothly.",
            value=d,
            faults=[
                "nose with mains" if d <= 0.3 else "nose quick" if d < 1.5 else None
            ],
        )

    # Rollout
    rev = a.event("Reverse")
    if not rev:
        item(
            "reverse",
            first_td,
            "Reverse",
            "warn",
            "not used",
            "selected promptly after touchdown",
            "Select reverse after touchdown.",
            faults=["no reverse"],
        )
    else:
        d = rev["t"] - first_td
        item(
            "reverse",
            rev["t"],
            "Reverse",
            "ok" if d <= 3 else "warn",
            f"{fmt(d, 1)} s after touchdown",
            "selected promptly after touchdown",
            "",
            value=d,
            faults=["reverse late" if d > 3 else None],
        )
        i_max = next(
            (
                i
                for i in range(a.n)
                if a.t[i] > first_td
                and a.ias[i] < L["maxRevKt"]
                and min(a.thr1[i], a.thr2[i]) < -0.9
            ),
            -1,
        )
        item(
            "reverse_70",
            a.t[i_max] if i_max >= 0 else rev["t"],
            "Reverse by 70 kt",
            "warn" if i_max >= 0 else "ok",
            f"max reverse at {fmt(a.ias[i_max])} kt"
            if i_max >= 0
            else "reverse idle by 70 kt",
            "reverse idle by 70 kt",
            "Bring the levers to reverse idle passing 70 kt." if i_max >= 0 else "",
            value=a.ias[i_max] if i_max >= 0 else None,
            faults=["max reverse below 70" if i_max >= 0 else None],
        )
    return {"items": items, "contacts": a.contacts}
