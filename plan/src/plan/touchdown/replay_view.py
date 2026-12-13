"""The replay page for a recorded landing: its samples in the runway frame,
the runway and its glidepath, and the landing's events, inlined into the
viewer with three.js so the page needs no network."""

import json
import math
import os
from pathlib import Path
from statistics import median

from ..core.apt import parse_airport_data
from ..core.cifp import leg_from_row
from ..core.xplane import XPlanePaths
from .replay import LandingRecording, LandingSample
from .touchdown import _offsets, runway_at

VIEWER_DIR = Path(__file__).parent / "viewer"
FT = 0.3048
M_TO_FT = 1 / FT

# The viewer's A320: metres from its reference point on the fuselage axis,
# x forward, y right, gear in GEAR order
GEAR = ["N", "L", "R"]
AIRCRAFT = {
    "type": "A320",
    "ref_height_m": 4.0,
    "gear_x_m": [11.43, -1.2, -1.2],
    "gear_y_m": [0.0, -3.8, 3.8],
}
MAINS = (1, 2)
# X-Plane gear index of the nose, left and right main; unverified
GEAR_INDEX = (0, 1, 2)
# A strut compressed more than this carries weight, m; to check on a real landing
STRUT_CONTACT_M = 0.005
# The viewer's thrust scale: 0 IDLE, CL and FLX/MCT detents, 1 TOGA, negative
# reverse down to -1 MAX REV
SCALE_CL, SCALE_MCT, SCALE_REV_IDLE = 0.56, 0.78, 0.15
# A reverser counts as deployed past this, 0..1
REV_DEPLOYED = 0.05
# A flare is pitch rising faster than this, deg/s over 1 s, below this
# height above the threshold, ft
FLARE_RATE = 0.8
FLARE_BELOW_FT = 80
# Glidepath threshold crossing height when only the CIFP angle is known, ft:
# the nominal design value, shown as such
CIFP_TCH_FT = 50

_ils_index: dict[str, dict[tuple[str, str], tuple[float, float, float]]] = {}


def _ils(paths: XPlanePaths, icao: str, runway: str):
    """(lat, lon, angle) of runway's glideslope antenna in earth_nav.dat, or
    None; the file's glideslopes are indexed once"""
    if paths.earth_nav not in _ils_index:
        index = {}
        try:
            with open(paths.earth_nav, encoding="utf-8", errors="replace") as f:
                for line in f:
                    if not line.lstrip().startswith("6 "):
                        continue
                    p = line.split()
                    if len(p) > 10:
                        # Bearing field: angle × 100000 + true bearing
                        angle = (float(p[6]) // 1000) / 100
                        index[(p[8], p[10])] = (float(p[1]), float(p[2]), angle)
        except OSError:
            pass
        _ils_index[paths.earth_nav] = index
    return _ils_index[paths.earth_nav].get((icao, runway))


def _cifp_angle(paths: XPlanePaths, icao: str, runway: str) -> float | None:
    """Vertical path angle coded at the runway fix of an approach to runway"""
    try:
        with open(os.path.join(paths.cifp, f"{icao}.dat")) as f:
            for line in f:
                kind, _, rest = line.partition(":")
                p = rest.split(",")
                if kind == "APPCH" and len(p) > 28:
                    leg = leg_from_row(p)
                    if leg.fix == f"RW{runway}" and leg.angle:
                        return leg.angle
    except OSError:
        pass
    return None


def _markings(length_m: float) -> tuple[int, int]:
    """(aiming point, touchdown zone length), m past the threshold, painted
    for a runway this long (ICAO Annex 14)"""
    aim = 400 if length_m >= 2400 else 300 if length_m >= 1200 else 250
    pairs = 6 if length_m >= 2400 else 4 if length_m >= 1500 else 3 if length_m >= 1200 else 2
    return aim, pairs * 150


def _wheel_z(h, pitch, bank, i):
    """Height of gear i's uncompressed wheel bottom above the runway with the
    reference point at h, m; bank applied first, then pitch, as the viewer does"""
    th, ph = math.radians(pitch), math.radians(bank)
    x, y, z = AIRCRAFT["gear_x_m"][i], AIRCRAFT["gear_y_m"][i], -AIRCRAFT["ref_height_m"]
    return h + x * math.sin(th) + (z * math.cos(ph) - y * math.sin(ph)) * math.cos(th)


def _filled(samples: list[LandingSample], name: str, default=0.0) -> list:
    """name's values, gaps taking the value before them, or after for the first"""
    values = [getattr(s, name) for s in samples]
    first = next((v for v in values if v is not None), default)
    out, last = [], first
    for v in values:
        last = v if v is not None else last
        out.append(last)
    return out


def _thrust(lever, reverser, detents) -> float:
    """Lever ratio and reverser deployment on the viewer's -1..1 scale, the
    forward range mapped through ToLiss's detents when known"""
    if reverser > REV_DEPLOYED:
        return -reverser * (SCALE_REV_IDLE + (1 - SCALE_REV_IDLE) * lever)
    idle, cl, mct = detents
    if None in (idle, cl, mct) or not idle < cl < mct < 1:
        return lever
    if lever <= cl:
        return SCALE_CL * max(0.0, lever - idle) / (cl - idle)
    if lever <= mct:
        return SCALE_CL + (SCALE_MCT - SCALE_CL) * (lever - cl) / (mct - cl)
    return SCALE_MCT + (1 - SCALE_MCT) * (lever - mct) / (1 - mct)


def _events(samples: list[dict]) -> list[dict]:
    events = {}

    def at(label, i):
        events.setdefault(label, samples[i]["t"])

    contact = next((i for i, s in enumerate(samples) if any(s["on_ground"])), None)
    airborne = samples[:contact] if contact is not None else samples
    for gate in (1000, 500):
        if samples[0]["h_ft"] >= gate:
            i = next((i for i, s in enumerate(airborne) if s["h_ft"] <= gate), None)
            if i is not None:
                at(f"{gate} ft", i)
    for i in range(1, len(airborne)):
        if airborne[i - 1]["ap"] and not airborne[i]["ap"]:
            at("AP off", i)
            break
    for i in range(len(airborne) - 10):
        if airborne[i]["h_ft"] < FLARE_BELOW_FT and airborne[i + 10]["pitch"] - airborne[i]["pitch"] >= FLARE_RATE:
            at("Flare", i)
            break
    above = False
    for i, s in enumerate(samples):
        above = above or min(s["thr1"], s["thr2"]) > 0.1
        if above and max(s["thr1"], s["thr2"]) <= 0.02 and s["thr1"] >= 0:
            at("RETARD", i)
            break
    if contact is not None:
        for k, label in ((1, "L main"), (2, "R main"), (0, "Nose")):
            i = next((i for i, s in enumerate(samples) if s["on_ground"][k]), None)
            if i is not None:
                at(label, i)
        after = list(enumerate(samples))[contact:]
        for label, hit in (
            ("Spoilers", lambda s: s["speedbrake"] >= 0.5),
            ("Reverse", lambda s: min(s["thr1"], s["thr2"]) < -0.05),
            ("70 kt", lambda s: s["ias_kt"] < 70),
        ):
            i = next((i for i, s in after if hit(s)), None)
            if i is not None:
                at(label, i)
    return [{"t": t, "label": label} for label, t in sorted(events.items(), key=lambda e: e[1])]


def replay_data(
    paths: XPlanePaths, recording: LandingRecording, icaos: list[str], vapp_kt=None
) -> dict | None:
    """The viewer's data for a recording on a runway of the first of icaos it
    landed on; None when it touched down on none of them"""
    samples = recording.samples
    contact = next(
        (s for s in samples if any((v or 0) > STRUT_CONTACT_M for v in (s.strut0, s.strut1, s.strut2))),
        None,
    ) or min(samples, key=lambda s: s.agl_ft if s.agl_ft is not None else math.inf)
    track = contact.track if contact.track is not None else contact.heading
    if track is None:
        return None
    found = None
    for icao in dict.fromkeys(i for i in icaos if i):
        ends, _ = parse_airport_data(paths.apt, icao)
        best = runway_at(ends, contact.lat, contact.lon, track)
        if best:
            end = best[0]
            other = next(o for o in ends.values() if o.rwy_idx == end.rwy_idx and o.rwy_dir != end.rwy_dir)
            found = icao, end, other
            break
    if found is None:
        return None
    icao, end, other = found
    length_m = _offsets(end, other, other.lat, other.lon)[0] - end.displaced_m
    rwy_hdg = _offsets(end, other, end.lat, end.lon)[2]

    pitch, bank = _filled(samples, "pitch"), _filled(samples, "bank")
    heading = _filled(samples, "heading", rwy_hdg)
    alt_m = [v * FT for v in _filled(samples, "alt_ft")]
    agl_m = [v * FT for v in _filled(samples, "agl_ft")]
    struts = [_filled(samples, f"strut{GEAR_INDEX[k]}", None) for k in range(3)]
    has_struts = all(v is not None for column in struts for v in column)

    # Runway elevation under the reference point: where the mains' wheels,
    # their struts compressed, sit on the runway while all carry weight; else
    # where X-Plane puts the ground, the reference point at its ride height
    ground_m = None
    if has_struts:
        down = [i for i in range(len(samples)) if all(struts[k][i] > STRUT_CONTACT_M for k in range(3))]
        if down:
            ground_m = median(
                alt_m[i] + max(_wheel_z(0, pitch[i], bank[i], k) + struts[k][i] for k in MAINS) for i in down
            )
    if ground_m is None:
        tail = range(max(0, len(samples) - 20), len(samples))
        ground_m = median(alt_m[i] - agl_m[i] for i in tail) - (
            AIRCRAFT["ref_height_m"] - median(agl_m[i] for i in tail)
        )

    detents = (recording.thr_idle, recording.thr_cl, recording.thr_mct)
    columns = {
        name: _filled(samples, name)
        for name in ("ias_kt", "gs_kt", "vs_fpm", "g", "flap", "thr1", "thr2", "rev1", "rev2", "ap",
                     "gear_lever", "gear_ind_n", "gear_ind_l", "gear_ind_r", "door_n", "door_l", "door_r")
    }
    columns["g"] = _filled(samples, "g", 1.0)
    columns["gear_lever"] = _filled(samples, "gear_lever", 1)
    for name in ("gear_ind_n", "gear_ind_l", "gear_ind_r"):
        columns[name] = _filled(samples, name, 2)
    speedbrake = [
        s.speedbrake if s.speedbrake is not None else max(0.0, s.speedbrake_lever or 0.0) for s in samples
    ]
    out = []
    for i, s in enumerate(samples):
        along, across, _ = _offsets(end, other, s.lat, s.lon)
        h_m = alt_m[i] - ground_m
        if has_struts:
            strut = [max(0.0, struts[k][i]) for k in range(3)]
            on_ground = [int(v > STRUT_CONTACT_M) for v in strut]
        else:
            strut = [0.0, 0.0, 0.0]
            on_ground = [int(_wheel_z(h_m, pitch[i], bank[i], k) <= 0.05) for k in range(3)]
        c = {name: column[i] for name, column in columns.items()}
        ind = [c["gear_ind_n"], c["gear_ind_l"], c["gear_ind_r"]]
        out.append({
            "t": s.t,
            "x_m": round(along - end.displaced_m, 2),
            "y_m": round(across, 2),
            "h_ft": round(h_m * M_TO_FT, 1),
            "pitch": round(pitch[i], 2),
            "bank": round(bank[i], 2),
            "hdg_rel": round((heading[i] - rwy_hdg + 180) % 360 - 180, 2),
            "ias_kt": c["ias_kt"],
            "gs_kt": c["gs_kt"],
            "vs_fpm": c["vs_fpm"],
            "g": c["g"],
            "flap": c["flap"],
            "gear_down": int(all(v >= 2 for v in ind)),
            "gear_lever": c["gear_lever"],
            "gear_ind": ind,
            "gear_door": [c["door_n"], c["door_l"], c["door_r"]],
            "speedbrake": round(speedbrake[i], 3),
            "thr1": round(_thrust(c["thr1"], c["rev1"], detents), 3),
            "thr2": round(_thrust(c["thr2"], c["rev2"], detents), 3),
            "ap": int(bool(c["ap"])),
            "on_ground": on_ground,
            "strut_m": [round(v, 3) for v in strut],
            "gs_dev_dots": s.gs_dev_dots,
            "loc_dev_dots": s.loc_dev_dots,
        })

    aim, tdz = _markings(length_m)
    gs_deg, tch_ft = None, None
    ils = _ils(paths, icao, end.name)
    if ils:
        gs_deg = ils[2]
        along = _offsets(end, other, ils[0], ils[1])[0] - end.displaced_m
        tch_ft = round(along * math.tan(math.radians(gs_deg)) * M_TO_FT, 1)
    else:
        gs_deg = _cifp_angle(paths, icao, end.name)
        tch_ft = CIFP_TCH_FT if gs_deg else None
    return {
        "icao": icao,
        "runway": {
            "name": end.name,
            "length_m": round(length_m),
            "width_m": end.width_m,
            "elevation_ft": round(ground_m * M_TO_FT),
            "gs_deg": gs_deg,
            "tch_ft": tch_ft,
            "gs_source": "ILS" if ils else "CIFP" if gs_deg else None,
            "aiming_point_m": aim,
            "tdz_m": tdz,
        },
        "vapp_kt": vapp_kt,
        "gear": GEAR,
        "aircraft": AIRCRAFT,
        "events": _events(out),
        "samples": out,
    }


def render_page(data: dict) -> str:
    """The viewer with three.js and data inlined"""
    template = (VIEWER_DIR / "viewer_template.html").read_text()
    # Keep "</script" out of the inline script blocks
    three = (VIEWER_DIR / "three.bundle.min.js").read_text().replace("</script", "<\\/script")
    blob = json.dumps(data, separators=(",", ":")).replace("</", "<\\/")
    return template.replace("/*__THREE__*/", three, 1).replace("/*__DATA__*/", blob, 1)
