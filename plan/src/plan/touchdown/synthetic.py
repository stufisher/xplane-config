"""A synthetic A320 landing: 1000 ft to 30 kt on a 3000 m runway, 15 kt
crosswind from the left. Gives the offline flights a replay, and without its
noise the replay's ideal landing for a runway, Vapp and wind."""

import math
import random
from functools import cache
from typing import TYPE_CHECKING

from ..core.apt import Runway
from ..core.units import FT_TO_M
from ..core.units import KT_TO_MS
from ..log.store import LandingRecording
from ..log.store import LandingSample
from .geometry import GEAR_X_M
from .geometry import MAINS
from .geometry import REF_HEIGHT_M
from .geometry import lowest_main
from .geometry import wheel_z
from .touchdown import _offsets

if TYPE_CHECKING:
    from .replay_view import ReplayEvent
    from .replay_view import ReplaySample

G = 9.80665

RUNWAY = {
    "name": "27L",
    "length_m": 3000,
    "width_m": 45,
    "elevation_ft": 400,
    "gs_deg": 3.0,
    "tch_ft": 50,
    "aiming_point_m": 400,
    "tdz_m": 900,
}
VAPP_KT = 137
HEADWIND_KT = 10
XWIND_KT = 15  # from the left

DT = 0.01
OUT_EVERY = 10  # 10 Hz samples
START_FT = 1000
AP_OFF_FT = 600
FLARE_FT = 30
RETARD_FT = 20
END_GS_KT = 30

FLARE_TAU_S = 2.0
TD_VS_FPM = -120
FLARE_PITCH = 5.0
GROUND_PITCH = 0.25  # nose strut ~0.15 m with the mains at ~0.2 m
DECRAB_BANK = -1.3  # left wing down into the wind

THR_CL = 0.56  # lever in the CL detent (A/THR active)
THR_REV_IDLE = -0.15
MAIN_STATIC_M = 0.2  # main strut compression at rest
GEAR_OMEGA = 3.6  # vertical settling after contact, rad/s
GEAR_ZETA = 0.45
AUTOBRAKE_MED = 3.0  # m/s²


def smooth(u: float) -> float:
    u = min(max(u, 0.0), 1.0)
    return u * u * (3 - 2 * u)


class Wobble:
    """Smooth pseudo-random signal: a few sines with random phases."""

    def __init__(self, rng: random.Random, amp: float, periods: list[float]):
        self.parts = [
            (amp / len(periods), 2 * math.pi / p, rng.uniform(0, 2 * math.pi))
            for p in periods
        ]

    def __call__(self, t: float):
        return sum(a * math.sin(w * t + ph) for a, w, ph in self.parts)


def simulate(
    gs_deg: float = RUNWAY["gs_deg"],
    tch_ft: float = RUNWAY["tch_ft"],
    vapp_kt: float = VAPP_KT,
    headwind_kt: float = HEADWIND_KT,
    cross_kt: float = -XWIND_KT,
    noise: float = 1.0,
) -> "tuple[list[ReplaySample], list[ReplayEvent]]":
    """Samples and events in the viewer's runway frame. cross_kt is from the
    right; noise 0 flies it exactly"""
    rng = random.Random(27)  # noqa: S311 - simulated flying
    tan_gs = math.tan(math.radians(gs_deg))
    tch = tch_ft * FT_TO_M
    approach_gs = (vapp_kt - headwind_kt) * KT_TO_MS
    crab = math.degrees(math.asin(max(-0.5, min(0.5, cross_kt / vapp_kt))))
    # Into wind, the synthetic landing's 1.3° for its 15 kt
    decrab_bank = max(-3.0, min(3.0, DECRAB_BANK * -cross_kt / XWIND_KT))

    def gauss(sd: float) -> float:
        return rng.gauss(0, sd) * noise

    w_gs = Wobble(rng, 1.5 * KT_TO_MS * noise, [17, 31])
    w_ias = Wobble(rng, 1.5 * noise, [3.1, 7.3, 13])
    w_dev = Wobble(rng, 4.0 * noise, [29, 47])
    w_pitch = Wobble(rng, 0.5 * noise, [6.1, 11])
    w_bank = Wobble(rng, 3.0 * noise, [5.3, 9.7, 14])
    w_hdg = Wobble(rng, 1.0 * noise, [19, 27])
    w_y = Wobble(rng, 4.0 * noise, [41, 63])
    w_rudder = Wobble(rng, 0.4 * noise, [4.3, 7.7])

    t = 0.0
    x = -(START_FT * FT_TO_M - tch) / tan_gs
    h = START_FT * FT_TO_M
    gs = approach_gs
    vz = -gs * tan_gs
    y = w_y(0)
    pitch, bank, hdg = 2.5, 0.0, crab
    thr, ap, speedbrake = THR_CL, 1, 0.0
    accel_z = 0.0
    phase = "approach"
    events = {}
    touched = [False, False, False]
    flare = retard = td = None
    abrake_t = rev_t = slow_t = None
    samples: "list[ReplaySample]" = []
    step = 0

    def event(label: str):
        events.setdefault(label, round(t, 2))

    while True:
        ra_ft = lowest_main(h, pitch, bank) / FT_TO_M
        if phase == "approach":
            gs = approach_gs + w_gs(t)
            dev = w_dev(t) * min(1.0, ra_ft / 300)
            dev_rate = (w_dev(t + DT) - w_dev(t)) / DT * min(1.0, ra_ft / 300)
            new_vz = -gs * tan_gs + 0.25 * (tch - x * tan_gs + dev - h) + dev_rate
            accel_z = (new_vz - vz) / DT if step else 0.0
            vz = new_vz
            pitch = 2.5 + w_pitch(t)
            bank = w_bank(t)
            hdg = crab + w_hdg(t)
            y = w_y(t)
            if ra_ft <= 1000:
                event("1000 ft")
            if ra_ft <= AP_OFF_FT and ap:
                ap = 0
                event("AP off")
            if ra_ft <= 500:
                event("500 ft")
            if ra_ft <= FLARE_FT:
                phase = "flare"
                event("Flare")
                flare = dict(t=t, vz=vz, pitch=pitch, bank=bank, hdg=hdg, y=y)
        elif phase == "flare":
            tf = t - flare["t"]
            vtd = TD_VS_FPM * FT_TO_M / 60
            new_vz = vtd + (flare["vz"] - vtd) * math.exp(-tf / FLARE_TAU_S)
            accel_z = (new_vz - vz) / DT
            vz = new_vz
            pitch = flare["pitch"] + (FLARE_PITCH - flare["pitch"]) * smooth(tf / 3.0)
            hdg = flare["hdg"] * (1 - smooth(tf / 4.0)) - 0.5 * smooth(tf / 4.0)
            bank = flare["bank"] + (decrab_bank - flare["bank"]) * smooth(tf / 2.5)
            y = flare["y"] + (-1.5 * noise - flare["y"]) * smooth(tf / 5.0)
            if ra_ft <= RETARD_FT and retard is None:
                retard = t
                event("RETARD")
            if retard is not None:
                thr = THR_CL * (1 - smooth((t - retard) / 0.8))
                gs -= 0.45 * DT
        else:
            tg = t - td["t"]
            pitch_go = smooth((tg - 1.0) / 2.4)
            pitch = td["pitch"] + (GROUND_PITCH - td["pitch"]) * pitch_go
            bank = td["bank"] * math.exp(-tg / 0.3)
            hdg = td["hdg"] * math.exp(-tg / 1.5) + w_rudder(t) * (1 - math.exp(-tg))
            y = td["y"] + (-0.8 * noise - td["y"]) * smooth(tg / 10.0)

            # Vertical: settle towards the static main strut compression.
            th = math.radians(pitch)
            x_m = GEAR_X_M[MAINS[0]]
            h_eq = -MAIN_STATIC_M - x_m * math.sin(th) + REF_HEIGHT_M * math.cos(th)
            accel_z = -(GEAR_OMEGA**2) * (h - h_eq) - 2 * GEAR_ZETA * GEAR_OMEGA * vz
            vz += accel_z * DT

            speedbrake = smooth((tg - 0.4) / 0.6)
            if tg >= 0.4:
                event("Spoilers")
            if tg >= 1.0 and rev_t is None:
                rev_t = t
                event("Reverse")
            if abrake_t is None and tg >= 2.4:
                abrake_t = t
            ias_kt = gs / KT_TO_MS + headwind_kt
            if ias_kt <= 70 and slow_t is None:
                slow_t = t
                event("70 kt")
            if slow_t is not None:
                thr = -1 + (1 + THR_REV_IDLE) * smooth((t - slow_t) / 0.6)
            elif rev_t is not None:
                thr = -smooth((t - rev_t) / 0.4)

            q = (gs / td["gs"]) ** 2
            aero = (0.5 + 1.0 * speedbrake) * q
            rev = 0.0
            if rev_t is not None:
                rev = 1.0 * smooth((t - rev_t) / 2.5) * (1.0 if slow_t is None else 0.2)
            decel = aero + rev
            if abrake_t is not None:
                decel = max(decel, AUTOBRAKE_MED * smooth((t - abrake_t) / 1.5))
            gs -= decel * DT

        # Per-gear contact, at the simulation's resolution.
        for i, label in enumerate(("Nose", "L main", "R main")):
            if not touched[i] and wheel_z(h, pitch, bank, i) <= 0:
                touched[i] = True
                event(label)
        if phase == "flare" and any(touched[i] for i in MAINS):
            phase = "ground"
            td = dict(t=t, pitch=pitch, bank=bank, hdg=hdg, y=y, gs=gs)

        if step % OUT_EVERY == 0:
            struts = [max(0.0, -wheel_z(h, pitch, bank, i)) for i in range(3)]
            on_ground = [1 if s > 0 else 0 for s in struts]
            noisy_g = (
                1 + accel_z / G + (gauss(0.008) if phase != "ground" else gauss(0.015))
            )
            samples.append(
                {
                    "t": round(t, 2),
                    "x_m": round(x, 2),
                    "y_m": round(y, 2),
                    "h_ft": round(h / FT_TO_M, 2),
                    "pitch": round(pitch + gauss(0.04), 2),
                    "bank": round(bank + gauss(0.04), 2),
                    "hdg_rel": round(hdg, 2),
                    "ias_kt": round(
                        gs / KT_TO_MS + headwind_kt + w_ias(t) + gauss(0.3), 1
                    ),
                    "gs_kt": round(gs / KT_TO_MS, 1),
                    "vs_fpm": round(
                        vz / FT_TO_M * 60
                        + gauss(20)
                        + (30 * noise * math.sin(t * 1.7) if phase != "ground" else 0)
                    ),
                    "g": round(noisy_g, 3),
                    "flap": 4,
                    "gear_down": 1,
                    "gear_lever": 1,
                    "gear_ind": [2, 2, 2],
                    "gear_door": [0, 0, 0],
                    "speedbrake": round(speedbrake, 3),
                    "thr1": round(thr, 3),
                    "thr2": round(thr, 3),
                    "ap": ap,
                    "on_ground": on_ground,
                    "strut_m": [round(s, 3) for s in struts],
                }
            )
            if phase == "ground" and gs <= END_GS_KT * KT_TO_MS:
                break

        x += gs * math.cos(math.radians(hdg)) * DT if phase == "ground" else gs * DT
        h += vz * DT
        t += DT
        step += 1

    order = sorted(events.items(), key=lambda e: e[1])
    return samples, [{"t": tt, "label": label} for label, tt in order]


# ToLiss's thrust lever detents as the sim reports them: idle, CL, MCT
TOLISS_DETENTS = (0.309, 0.686, 0.849)


@cache
def _simulated():
    return simulate()


def recording_on(end: Runway, other: Runway, elevation_ft: float) -> LandingRecording:
    """The landing as the recorder would have saved it on apt.dat runway end
    (towards other), its threshold elevation_ft"""
    samples, _ = _simulated()
    rwy_hdg = _offsets(end, other, end.lat, end.lon)[2]
    hdg = math.radians(rwy_hdg)
    m_per_deg = 111_320
    out = []
    for s in samples:
        x, y = s["x_m"] + end.displaced_m, s["y_m"]
        north = x * math.cos(hdg) - y * math.sin(hdg)
        east = x * math.sin(hdg) + y * math.cos(hdg)
        lever = _lever(s["thr1"])
        strut = s["strut_m"]
        out.append(
            LandingSample(
                t=s["t"],
                lat=end.lat + north / m_per_deg,
                lon=end.lon + east / (m_per_deg * math.cos(math.radians(end.lat))),
                alt_ft=round(elevation_ft + s["h_ft"], 1),
                agl_ft=round(s["h_ft"] - REF_HEIGHT_M / FT_TO_M, 1),
                pitch=s["pitch"],
                bank=s["bank"],
                heading=(rwy_hdg + s["hdg_rel"]) % 360,
                track=rwy_hdg,
                ias_kt=s["ias_kt"],
                gs_kt=s["gs_kt"],
                vs_fpm=s["vs_fpm"],
                g=s["g"],
                flap=s["flap"],
                spoiler_l=s["speedbrake"],
                spoiler_r=s["speedbrake"],
                speedbrake_lever=-0.5,
                thr1=lever,
                thr2=lever,
                ap=s["ap"],
                gear_lever=1,
                gear_ind_n=2,
                gear_ind_l=2,
                gear_ind_r=2,
                door_n=0.0,
                door_l=0.0,
                door_r=0.0,
                strut0=strut[0],
                strut1=strut[1],
                strut2=strut[2],
            )
        )
    idle, cl, mct = TOLISS_DETENTS
    return LandingRecording(samples=out, thr_idle=idle, thr_cl=cl, thr_mct=mct)


def _lever(thr: float) -> float:
    """The viewer's -1..1 thrust as ToLiss's lever ratio: reverse below the
    idle detent down to 0 at MAX REV, forward through its detents"""
    idle, cl, mct = TOLISS_DETENTS
    if thr < 0:
        amount = (-thr - 0.15) / 0.85
        return round(min(idle - 0.011, idle * (1 - amount)), 3)
    if thr <= 0.56:
        return round(idle + (cl - idle) * thr / 0.56, 3)
    if thr <= 0.78:
        return round(cl + (mct - cl) * (thr - 0.56) / 0.22, 3)
    return round(mct + (1 - mct) * (thr - 0.78) / 0.22, 3)
