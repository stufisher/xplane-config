"""A synthetic A320 landing: 1000 ft to 30 kt on a 3000 m runway, 15 kt
crosswind from the left. Feeds the viewer prototype and gives the offline
flights a replay."""

from functools import cache
import math
import random

from .replay import LandingRecording, LandingSample
from .touchdown import _offsets

FT = 0.3048
KT = 0.514444
G = 9.80665

RUNWAY = {
    "name": "27L", "length_m": 3000, "width_m": 45, "elevation_ft": 400,
    "gs_deg": 3.0, "tch_ft": 50, "aiming_point_m": 400, "tdz_m": 900,
}
VAPP_KT = 137
HEADWIND_KT = 10
XWIND_KT = 15  # from the left

# Mock A320 geometry, metres from the reference point (fuselage axis, near
# the CG): x forward, y right. Gear order matches GEAR.
GEAR = ["N", "L", "R"]
REF_HEIGHT_M = 4.0  # reference point above ground, struts extended, level
GEAR_X_M = [11.43, -1.2, -1.2]
GEAR_Y_M = [0.0, -3.8, 3.8]
MAINS = (1, 2)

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
CRAB_DEG = -math.degrees(math.asin(XWIND_KT / VAPP_KT))
DECRAB_BANK = -1.3  # left wing down into the wind

THR_CL = 0.56  # lever in the CL detent (A/THR active)
THR_REV_IDLE = -0.15
MAIN_STATIC_M = 0.2  # main strut compression at rest
GEAR_OMEGA = 3.6  # vertical settling after contact, rad/s
GEAR_ZETA = 0.45
AUTOBRAKE_MED = 3.0  # m/s²


def smooth(u):
    u = min(max(u, 0.0), 1.0)
    return u * u * (3 - 2 * u)


def wheel_z(h, pitch, bank, i):
    """Height of gear i's uncompressed wheel bottom above the runway, m.

    Bank is applied first, then pitch: the same order the viewer uses.
    """
    th, ph = math.radians(pitch), math.radians(bank)
    x, y, z = GEAR_X_M[i], GEAR_Y_M[i], -REF_HEIGHT_M
    z1 = z * math.cos(ph) - y * math.sin(ph)
    return h + x * math.sin(th) + z1 * math.cos(th)


def mains_height(h, pitch, bank):
    return min(wheel_z(h, pitch, bank, i) for i in MAINS)


class Wobble:
    """Smooth pseudo-random signal: a few sines with random phases."""

    def __init__(self, rng, amp, periods):
        self.parts = [(amp / len(periods), 2 * math.pi / p, rng.uniform(0, 2 * math.pi))
                      for p in periods]

    def __call__(self, t):
        return sum(a * math.sin(w * t + ph) for a, w, ph in self.parts)


def simulate():
    rng = random.Random(27)
    tan_gs = math.tan(math.radians(RUNWAY["gs_deg"]))
    tch = RUNWAY["tch_ft"] * FT

    w_gs = Wobble(rng, 1.5 * KT, [17, 31])
    w_ias = Wobble(rng, 1.5, [3.1, 7.3, 13])
    w_dev = Wobble(rng, 4.0, [29, 47])
    w_pitch = Wobble(rng, 0.5, [6.1, 11])
    w_bank = Wobble(rng, 3.0, [5.3, 9.7, 14])
    w_hdg = Wobble(rng, 1.0, [19, 27])
    w_y = Wobble(rng, 4.0, [41, 63])
    w_rudder = Wobble(rng, 0.4, [4.3, 7.7])

    t = 0.0
    x = -(START_FT * FT - tch) / tan_gs
    h = START_FT * FT
    gs = 127 * KT
    vz = -gs * tan_gs
    y = w_y(0)
    pitch, bank, hdg = 2.5, 0.0, CRAB_DEG
    thr, ap, speedbrake = THR_CL, 1, 0.0
    accel_z = 0.0
    phase = "approach"
    events = {}
    touched = [False, False, False]
    flare = retard = td = None
    abrake_t = rev_t = slow_t = None
    samples = []
    step = 0

    def event(label):
        events.setdefault(label, round(t, 2))

    while True:
        ra_ft = mains_height(h, pitch, bank) / FT
        if phase == "approach":
            gs = 127 * KT + w_gs(t)
            dev = w_dev(t) * min(1.0, ra_ft / 300)
            dev_rate = (w_dev(t + DT) - w_dev(t)) / DT * min(1.0, ra_ft / 300)
            new_vz = -gs * tan_gs + 0.25 * (tch - x * tan_gs + dev - h) + dev_rate
            accel_z = (new_vz - vz) / DT if step else 0.0
            vz = new_vz
            pitch = 2.5 + w_pitch(t)
            bank = w_bank(t)
            hdg = CRAB_DEG + w_hdg(t)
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
            vtd = TD_VS_FPM * FT / 60
            new_vz = vtd + (flare["vz"] - vtd) * math.exp(-tf / FLARE_TAU_S)
            accel_z = (new_vz - vz) / DT
            vz = new_vz
            pitch = flare["pitch"] + (FLARE_PITCH - flare["pitch"]) * smooth(tf / 3.0)
            hdg = flare["hdg"] * (1 - smooth(tf / 4.0)) - 0.5 * smooth(tf / 4.0)
            bank = flare["bank"] + (DECRAB_BANK - flare["bank"]) * smooth(tf / 2.5)
            y = flare["y"] + (-1.5 - flare["y"]) * smooth(tf / 5.0)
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
            y = td["y"] + (-0.8 - td["y"]) * smooth(tg / 10.0)

            # Vertical: settle towards the static main strut compression.
            th = math.radians(pitch)
            x_m = GEAR_X_M[MAINS[0]]
            h_eq = -MAIN_STATIC_M - x_m * math.sin(th) + REF_HEIGHT_M * math.cos(th)
            accel_z = (-GEAR_OMEGA ** 2 * (h - h_eq)
                       - 2 * GEAR_ZETA * GEAR_OMEGA * vz)
            vz += accel_z * DT

            speedbrake = smooth((tg - 0.4) / 0.6)
            if tg >= 0.4:
                event("Spoilers")
            if tg >= 1.0 and rev_t is None:
                rev_t = t
                event("Reverse")
            if abrake_t is None and tg >= 2.4:
                abrake_t = t
            ias_kt = gs / KT + HEADWIND_KT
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
            noisy_g = 1 + accel_z / G + (rng.gauss(0, 0.008) if phase != "ground" else rng.gauss(0, 0.015))
            samples.append({
                "t": round(t, 2),
                "x_m": round(x, 2), "y_m": round(y, 2), "h_ft": round(h / FT, 2),
                "pitch": round(pitch + rng.gauss(0, 0.04), 2),
                "bank": round(bank + rng.gauss(0, 0.04), 2),
                "hdg_rel": round(hdg, 2),
                "ias_kt": round(gs / KT + HEADWIND_KT + w_ias(t) + rng.gauss(0, 0.3), 1),
                "gs_kt": round(gs / KT, 1),
                "vs_fpm": round(vz / FT * 60 + rng.gauss(0, 20) + (30 * math.sin(t * 1.7) if phase != "ground" else 0)),
                "g": round(noisy_g, 3),
                "flap": 4, "gear_down": 1, "gear_lever": 1,
                "gear_ind": [2, 2, 2], "gear_door": [0, 0, 0],
                "speedbrake": round(speedbrake, 3),
                "thr1": round(thr, 3), "thr2": round(thr, 3),
                "ap": ap,
                "on_ground": on_ground,
                "strut_m": [round(s, 3) for s in struts],
            })
            if phase == "ground" and gs <= END_GS_KT * KT:
                break

        x += gs * math.cos(math.radians(hdg)) * DT if phase == "ground" else gs * DT
        h += vz * DT
        t += DT
        step += 1

    order = sorted(events.items(), key=lambda e: e[1])
    return samples, [{"t": tt, "label": label} for label, tt in order]


def build():
    samples, events = simulate()
    return {
        "runway": RUNWAY,
        "vapp_kt": VAPP_KT,
        "gear": GEAR,
        "aircraft": {"type": "A320", "ref_height_m": REF_HEIGHT_M,
                     "gear_x_m": GEAR_X_M, "gear_y_m": GEAR_Y_M},
        "events": events,
        "samples": samples,
    }


@cache
def _simulated():
    return simulate()


def recording_on(end, other, elevation_ft: float) -> LandingRecording:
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
        thr = s["thr1"]
        # The viewer's scale: forward is the lever ratio, reverse the lever
        # past REV IDLE with the reversers deployed
        reverse = thr < 0
        lever = (-thr - 0.15) / 0.85 if reverse else thr
        strut = s["strut_m"]
        out.append(LandingSample(
            t=s["t"],
            lat=end.lat + north / m_per_deg,
            lon=end.lon + east / (m_per_deg * math.cos(math.radians(end.lat))),
            alt_ft=round(elevation_ft + s["h_ft"], 1),
            agl_ft=round(s["h_ft"] - REF_HEIGHT_M / FT, 1),
            pitch=s["pitch"],
            bank=s["bank"],
            heading=(rwy_hdg + s["hdg_rel"]) % 360,
            track=rwy_hdg,
            ias_kt=s["ias_kt"],
            gs_kt=s["gs_kt"],
            vs_fpm=s["vs_fpm"],
            g=s["g"],
            flap=s["flap"],
            speedbrake=s["speedbrake"],
            speedbrake_lever=-0.5 if s["speedbrake"] == 0 else s["speedbrake"],
            thr1=round(max(0.0, lever), 3),
            thr2=round(max(0.0, lever), 3),
            rev1=1.0 if reverse else 0.0,
            rev2=1.0 if reverse else 0.0,
            ap=s["ap"],
            gear_lever=1,
            gear_ind_n=2, gear_ind_l=2, gear_ind_r=2,
            door_n=0.0, door_l=0.0, door_r=0.0,
            strut0=strut[0], strut1=strut[1], strut2=strut[2],
        ))
    # No thrust detents: the lever ratio is then shown as it is
    return LandingRecording(samples=out)
