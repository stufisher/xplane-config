"""The replay page for a recorded landing: its samples in the runway frame,
the runway and its glidepath, and the landing's events, inlined into the
viewer with three.js so the page needs no network."""

import base64
import bisect
import json
import math
from pathlib import Path
from statistics import median
from typing import Any
from typing import NotRequired
from typing import Sequence
from typing import TypedDict

import numpy as np

from ..core import terrain
from ..core.apt import Runway
from ..core.apt import opposite_end
from ..core.apt import parse_airport_data
from ..core.cifp import leg_from_row
from ..core.cifp import procedure_rows
from ..core.earth_nav import read_ils
from ..core.units import FT_TO_M
from ..core.units import M_TO_FT
from ..core.xplane import XPlanePaths
from ..log.store import LandingRecording
from ..log.store import LandingSample
from .debrief import LIMITS
from .debrief import Contact
from .debrief import DebriefItem
from .debrief import debrief
from .geometry import GEAR
from .geometry import GEAR_X_M
from .geometry import GEAR_Y_M
from .geometry import MAINS
from .geometry import REF_HEIGHT_M
from .geometry import lowest_main
from .geometry import wheel_z
from .synthetic import simulate
from .touchdown import _offsets
from .touchdown import runway_at


class ReplaySample(TypedDict):
    """The aircraft at a moment, x from the threshold and y right of the
    centreline"""

    t: float
    x_m: float
    y_m: float
    h_ft: float
    pitch: float
    bank: float
    hdg_rel: float
    ias_kt: float
    gs_kt: float
    vs_fpm: float
    g: float
    flap: float
    gear_down: int
    gear_lever: float
    # The gear lists are in GEAR order
    gear_ind: list[float]
    gear_door: list[float]
    speedbrake: float
    thr1: float
    thr2: float
    ap: int
    on_ground: list[int]
    strut_m: list[float]
    # The synthetic landing has no deviations
    gs_dev_dots: NotRequired[float | None]
    loc_dev_dots: NotRequired[float | None]
    # Lower main wheel's height, added once the rest is known
    wheel_m: NotRequired[float]


class ReplayEvent(TypedDict):
    t: float
    label: str


class ReplayRunway(TypedDict):
    name: str
    length_m: float
    width_m: float
    elevation_ft: float
    gs_deg: float
    tch_ft: float
    # "ILS", "CIFP" or "est."
    gs_source: str
    aiming_point_m: float
    tdz_m: float


class ReplayWind(TypedDict):
    head_kt: float
    # From the right
    cross_kt: float | None


class ReplayTerrain(TypedDict):
    x0: float
    z0: float
    step: float
    nx: int
    nz: int
    unit: float
    shift_m: float
    # Both base64
    sea: str
    h: str


class ReplayIdeal(TypedDict):
    vapp_kt: float
    # What was estimated: "Vapp", "wind"
    estimated: list[str]
    contact_t: float | None
    events: list[ReplayEvent]
    # IDEAL_KEYS and wheel_m of each sample
    samples: list[dict[str, float]]


class ReplayScore(TypedDict):
    value: int
    rating: str
    colour: str


class ReplayOther(TypedDict):
    """Another landing for the ghost to fly"""

    id: int
    label: str


class ReplayData(TypedDict):
    """What the viewer is given"""

    icao: str
    runway: ReplayRunway
    vapp_kt: float | None
    landing_conf: str | None
    # The runway's glideslope antenna, (lat, lon, angle)
    ils: tuple[float, float, float | None] | None
    wind: ReplayWind | None
    gear: Sequence[str]
    aircraft: dict[str, Any]
    events: list[ReplayEvent]
    samples: list[ReplaySample]
    main_contact_t: float | None
    ideal: ReplayIdeal
    terrain: ReplayTerrain | None
    limits: dict[str, float]
    # Added from debrief()
    debrief: NotRequired[list[DebriefItem]]
    contacts: NotRequired[list[Contact]]
    # Added by Replays
    score: NotRequired[ReplayScore]
    start_t: NotRequired[float | None]
    others: NotRequired[list[ReplayOther]]


VIEWER_DIR = Path(__file__).parent / "viewer"

# The viewer's A320, its gear in GEAR order
AIRCRAFT = {
    "type": "A320",
    "ref_height_m": REF_HEIGHT_M,
    "gear_x_m": GEAR_X_M,
    "gear_y_m": GEAR_Y_M,
}
# Strut index of the nose, left and right main; the nose's reads 0
GEAR_INDEX = (0, 1, 2)
# A strut compressed more than this carries weight, m; to check on a real landing
STRUT_CONTACT_M = 0.005
# Most a wheel placed by the geometry compresses its strut, m
MAX_STRUT_M = 0.6
# Runway surface heights are taken in steps this long, m
PROFILE_BIN_M = 50
# The viewer's thrust scale: 0 IDLE, CL and FLX/MCT detents, 1 TOGA, negative
# reverse down to -1 MAX REV
SCALE_CL, SCALE_MCT, SCALE_REV_IDLE = 0.56, 0.78, 0.15
# A lever this far below the idle detent is in reverse, ratio
DETENT_TOLERANCE = 0.01
# A flare is pitch rising faster than this, deg/s over 1 s, below this
# height above the threshold, ft
FLARE_RATE = 0.8
FLARE_BELOW_FT = 80
# Glidepath threshold crossing height when only the CIFP angle is known, ft:
# the nominal design value, shown as such
CIFP_TCH_FT = 50
# Without an ILS or a chart angle the glidepath is estimated as the usual one
EST_GS_DEG = 3.0
# The ideal landing's Vapp without a logged one: the flown IAS between these
# heights above the runway, ft
EST_VAPP_FROM_FT, EST_VAPP_TO_FT = 1000, 100
# Terrain round the approach: from this far before the threshold to this far
# past the runway end, this far either side, on this grid, m
TERRAIN_BEFORE_M, TERRAIN_AFTER_M, TERRAIN_SIDE_M, TERRAIN_STEP_M = (
    27_800,
    5_600,
    4_600,
    80,
)
# Ground round the runway is held this far below it so the runway draws on
# top, m, inside a strip this far beyond its sides and ends, blending out to
# the terrain over TERRAIN_BLEND_M
RUNWAY_BED_M, RUNWAY_MARGIN_SIDE_M, RUNWAY_MARGIN_END_M, TERRAIN_BLEND_M = (
    0.4,
    60,
    300,
    400,
)
# The terrain eases back to the flat ground beyond it over this much of its edge, m
TERRAIN_EDGE_M = 1_500
# Heights are sent in this many m per step, as 16 bit integers
TERRAIN_UNIT_M = 0.5
# Ideal landing values the viewer uses
IDEAL_KEYS = (
    "t",
    "x_m",
    "y_m",
    "h_ft",
    "pitch",
    "bank",
    "hdg_rel",
    "ias_kt",
    "vs_fpm",
    "g",
    "thr1",
)


def _ils(paths: XPlanePaths, icao: str, runway: str):
    """(lat, lon, angle) of runway's glideslope antenna, or None"""
    ils = read_ils(paths.earth_nav).get(icao, {}).get(runway)
    return (*ils.antenna, ils.glideslope) if ils and ils.antenna else None


def _cifp_angle(paths: XPlanePaths, icao: str, runway: str) -> float | None:
    """Vertical path angle coded at the runway fix of an approach to runway"""
    for _, _, row in procedure_rows(paths.cifp, icao, ("APPCH",)):
        leg = leg_from_row(row)
        if leg.fix == f"RW{runway}" and leg.angle:
            return leg.angle
    return None


def _markings(length_m: float) -> tuple[int, int]:
    """(aiming point, touchdown zone length), m past the threshold, painted
    for a runway this long (ICAO Annex 14)"""
    aim = 400 if length_m >= 2400 else 300 if length_m >= 1200 else 250
    pairs = (
        6
        if length_m >= 2400
        else 4
        if length_m >= 1500
        else 3
        if length_m >= 1200
        else 2
    )
    return aim, pairs * 150


def _lowest_main(sample: ReplaySample) -> float:
    """The lower main wheel's height above the runway at a sample, m"""
    height = lowest_main(
        sample["h_ft"] * FT_TO_M, sample["pitch"], sample["bank"], sample["strut_m"]
    )
    return round(height, 3)


def _filled(
    samples: list[LandingSample], name: str, default: float = 0.0
) -> list[float]:
    """name's values, gaps taking the value before them, or after for the first"""
    values = [getattr(s, name) for s in samples]
    first = next((v for v in values if v is not None), default)
    out, last = [], first
    for v in values:
        last = v if v is not None else last
        out.append(last)
    return out


def _thrust(
    lever: float, detents: tuple[float | None, float | None, float | None]
) -> float:
    """Lever ratio on the viewer's -1..1 scale through ToLiss's detents, as it
    is without them. ToLiss puts reverse below its idle detent, 0 being MAX REV"""
    idle, cl, mct = detents
    if None in (idle, cl, mct) or not 0 < idle < cl < mct < 1:
        return lever
    if lever < idle - DETENT_TOLERANCE:
        return -(SCALE_REV_IDLE + (1 - SCALE_REV_IDLE) * (idle - lever) / idle)
    if lever <= cl:
        return SCALE_CL * max(0.0, lever - idle) / (cl - idle)
    if lever <= mct:
        return SCALE_CL + (SCALE_MCT - SCALE_CL) * (lever - cl) / (mct - cl)
    return SCALE_MCT + (1 - SCALE_MCT) * (lever - mct) / (1 - mct)


def _events(samples: list[ReplaySample]) -> list[ReplayEvent]:
    events = {}

    def at(label: str, i: int):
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
        if (
            airborne[i]["h_ft"] < FLARE_BELOW_FT
            and airborne[i + 10]["pitch"] - airborne[i]["pitch"] >= FLARE_RATE
        ):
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
    return [
        {"t": t, "label": label}
        for label, t in sorted(events.items(), key=lambda e: e[1])
    ]


def replay_data(
    paths: XPlanePaths,
    recording: LandingRecording,
    icaos: list[str],
    vapp_kt: float | None = None,
    wind: tuple[float, float | None] | None = None,
    terrain: bool = True,
    landing_conf: str | None = None,
    ils: bool = False,
) -> ReplayData | None:
    """The viewer's data for a recording on a runway of the first of icaos it
    landed on; None when it touched down on none of them. wind is the
    touchdown's (headwind, crosswind from the right) in kt; terrain=False
    leaves the terrain out. landing_conf is the planned one, 3 or FULL, and
    ils whether an ILS was flown, so its deviations count at the gates"""
    samples = recording.samples
    contact = next(
        (
            s
            for s in samples
            if any((v or 0) > STRUT_CONTACT_M for v in (s.strut0, s.strut1, s.strut2))
        ),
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
            other = opposite_end(ends, end)
            found = icao, end, other
            break
    if found is None:
        return None
    icao, end, other = found
    length_m = _offsets(end, other, other.lat, other.lon)[0] - end.displaced_m
    rwy_hdg = _offsets(end, other, end.lat, end.lon)[2]

    pitch, bank = _filled(samples, "pitch"), _filled(samples, "bank")
    heading = _filled(samples, "heading", rwy_hdg)
    alt_m = [v * FT_TO_M for v in _filled(samples, "alt_ft")]
    agl_m = [v * FT_TO_M for v in _filled(samples, "agl_ft")]
    frame = [_offsets(end, other, s.lat, s.lon)[:2] for s in samples]
    xs = [along - end.displaced_m for along, _ in frame]
    on_runway = [
        0 <= xs[i] <= length_m and abs(frame[i][1]) <= end.width_m / 2
        for i in range(len(samples))
    ]
    # A strut that never compresses while another does isn't reported; its
    # wheel is then placed by the geometry
    struts = [
        [v or 0.0 for v in _filled(samples, f"strut{GEAR_INDEX[k]}", 0.0)]
        for k in range(3)
    ]
    reported = [max(column) > STRUT_CONTACT_M for column in struts]
    mains_down = [
        all(struts[k][i] > STRUT_CONTACT_M for k in MAINS) for i in range(len(samples))
    ]

    # X-Plane's runway surface isn't flat, so heights are taken from the
    # ground under the aircraft along the runway, in PROFILE_BIN_M steps from
    # samples over it, held level before and beyond them. Ground off the
    # runway is left out, as it can lie well below it
    bins: dict[int, list[float]] = {}
    for i in range(len(samples)):
        if on_runway[i]:
            bins.setdefault(int(xs[i] // PROFILE_BIN_M), []).append(alt_m[i] - agl_m[i])
    profile = sorted(((b + 0.5) * PROFILE_BIN_M, median(v)) for b, v in bins.items())

    def surface(x: float):
        if not profile:
            return min(alt_m[i] - agl_m[i] for i in range(len(samples)))
        if x <= profile[0][0]:
            return profile[0][1]
        if x >= profile[-1][0]:
            return profile[-1][1]
        j = bisect.bisect_right([px for px, _ in profile], x)
        (x0, z0), (x1, z1) = profile[j - 1], profile[j]
        return z0 + (z1 - z0) * (x - x0) / (x1 - x0)

    above = [alt_m[i] - surface(xs[i]) for i in range(len(samples))]

    # The reference point's height above that surface: the offset that puts
    # the mains' wheels, struts compressed, on it while they're down on the
    # runway; without struts, while X-Plane has the aircraft on the ground
    def wheels_at(i: int):
        return above[i] + max(
            wheel_z(0, pitch[i], bank[i], k) + struts[k][i] for k in MAINS
        )

    if all(reported[k] for k in MAINS):
        down = [i for i in range(len(samples)) if mains_down[i] and on_runway[i]]
    else:
        down = [i for i in range(len(samples)) if on_runway[i] and agl_m[i] < 0.3]
    if not down:
        down = [i for i in range(len(samples)) if mains_down[i]] or [
            min(range(len(samples)), key=lambda i: agl_m[i])
        ]
    offset_m = median(wheels_at(i) for i in down)
    threshold_m = surface(0)

    detents = (recording.thr_idle, recording.thr_cl, recording.thr_mct)
    columns = {
        name: _filled(samples, name)
        for name in (
            "ias_kt",
            "gs_kt",
            "vs_fpm",
            "g",
            "flap",
            "thr1",
            "thr2",
            "ap",
            "gear_lever",
            "gear_ind_n",
            "gear_ind_l",
            "gear_ind_r",
            "door_n",
            "door_l",
            "door_r",
        )
    }
    columns["g"] = _filled(samples, "g", 1.0)
    columns["gear_lever"] = _filled(samples, "gear_lever", 1)
    for name in ("gear_ind_n", "gear_ind_l", "gear_ind_r"):
        columns[name] = _filled(samples, name, 2)
    # Spoiler panels, scaled to their peak (0.8 deployed); the lower wing's,
    # as a panel also moves alone for roll; the lever's deployment without them
    panels = [min((v or 0.0) for v in (s.spoiler_l, s.spoiler_r)) for s in samples]
    peak = max(panels, default=0.0)
    has_panels = any(
        s.spoiler_l is not None or s.spoiler_r is not None for s in samples
    )
    speedbrake = [
        min(1.0, v / peak)
        if has_panels and peak > 0
        else 0.0
        if has_panels
        else max(0.0, s.speedbrake_lever or 0.0)
        for v, s in zip(panels, samples)
    ]
    out: list[ReplaySample] = []
    for i, s in enumerate(samples):
        h_m = above[i] - offset_m
        strut = [
            struts[k][i]
            if reported[k]
            else min(MAX_STRUT_M, max(0.0, -wheel_z(h_m, pitch[i], bank[i], k)))
            for k in range(3)
        ]
        strut = [max(0.0, v) for v in strut]
        on_ground = [int(v > STRUT_CONTACT_M) for v in strut]
        c = {name: column[i] for name, column in columns.items()}
        ind = [c["gear_ind_n"], c["gear_ind_l"], c["gear_ind_r"]]
        out.append(
            {
                "t": s.t,
                "x_m": round(xs[i], 2),
                "y_m": round(frame[i][1], 2),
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
                "thr1": round(_thrust(c["thr1"], detents), 3),
                "thr2": round(_thrust(c["thr2"], detents), 3),
                "ap": int(bool(c["ap"])),
                "on_ground": on_ground,
                "strut_m": [round(v, 3) for v in strut],
                "gs_dev_dots": s.gs_dev_dots,
                "loc_dev_dots": s.loc_dev_dots,
            }
        )
        out[-1]["wheel_m"] = _lowest_main(out[-1])

    ground_msl = [alt_m[i] - agl_m[i] for i in range(len(samples))]
    # Matched to X-Plane's ground where the aircraft was on the runway, else
    # anywhere along its path
    match = [i for i in range(len(samples)) if on_runway[i] and agl_m[i] < 5] or list(
        range(len(samples))
    )
    grid = (
        None
        if not terrain
        else _terrain(
            end,
            rwy_hdg,
            length_m,
            end.width_m,
            np.array([samples[i].lat for i in match]),
            np.array([samples[i].lon for i in match]),
            np.array([ground_msl[i] for i in match]),
            np.array([px for px, _ in profile]) if profile else None,
            np.array([pz for _, pz in profile]) if profile else None,
            surface(0),
        )
    )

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
    gs_source = "ILS" if ils else "CIFP" if gs_deg else "est."
    if not gs_deg:
        gs_deg, tch_ft = EST_GS_DEG, CIFP_TCH_FT
    data: ReplayData = {
        "icao": icao,
        "runway": {
            "name": end.name,
            "length_m": round(length_m),
            "width_m": end.width_m,
            "elevation_ft": round(threshold_m * M_TO_FT),
            "gs_deg": gs_deg,
            "tch_ft": tch_ft,
            "gs_source": gs_source,
            "aiming_point_m": aim,
            "tdz_m": tdz,
        },
        "vapp_kt": vapp_kt,
        "landing_conf": landing_conf,
        "ils": ils,
        "wind": {"head_kt": wind[0], "cross_kt": wind[1]} if wind else None,
        "gear": GEAR,
        "aircraft": AIRCRAFT,
        "events": _events(out),
        "samples": out,
        # First main gear contact, to line another landing up with this one
        "main_contact_t": next(
            (
                s["t"]
                for s in out
                if any(s["on_ground"][k] for k, name in enumerate(GEAR) if name != "N")
            ),
            None,
        ),
        "ideal": _ideal(out, gs_deg, tch_ft, vapp_kt, wind),
        "terrain": grid,
        "limits": LIMITS,
    }
    checked = debrief(data)
    data["debrief"] = checked["items"]
    data["contacts"] = checked["contacts"]
    return data


def _terrain(
    end: Runway,
    rwy_hdg: float,
    length_m: float,
    width_m: float,
    lats: np.ndarray,
    lons: np.ndarray,
    ground_msl: np.ndarray,
    profile_x: np.ndarray | None,
    profile_z: np.ndarray | None,
    level_m: float,
) -> ReplayTerrain | None:
    """Heights round the approach in the viewer's frame, m above the runway:
    the open elevation tiles shifted to agree with X-Plane's ground at lats,
    lons, the runway's bed levelled; None without tiles"""
    xs = np.arange(
        -TERRAIN_BEFORE_M,
        length_m + TERRAIN_AFTER_M + TERRAIN_STEP_M,
        TERRAIN_STEP_M,
        dtype=float,
    )
    zs = np.arange(
        -TERRAIN_SIDE_M, TERRAIN_SIDE_M + TERRAIN_STEP_M, TERRAIN_STEP_M, dtype=float
    )
    gx, gz = np.meshgrid(xs, zs)
    # Runway frame to lat/lon, flat earth from the runway end
    hdg = math.radians(rwy_hdg)
    along = gx + end.displaced_m
    north = along * math.cos(hdg) - gz * math.sin(hdg)
    east = along * math.sin(hdg) + gz * math.cos(hdg)
    m_per_deg = 111_320
    lat = end.lat + north / m_per_deg
    lon = end.lon + east / (m_per_deg * math.cos(math.radians(end.lat)))
    found = terrain.heights(
        np.concatenate([lat.ravel(), lats]), np.concatenate([lon.ravel(), lons])
    )
    if found is None:
        return None
    tiles, water = found
    # The tiles give the sea bed; the sea's surface is what shows
    tiles = np.maximum(tiles, 0.0)
    dem, under_path = tiles[: lat.size].reshape(lat.shape), tiles[lat.size :]
    water = water[: lat.size].reshape(lat.shape)
    shift = float(np.median(ground_msl - under_path))
    # Relative to the runway surface as the aircraft's heights are
    surface = np.interp(gx, profile_x, profile_z) if profile_x is not None else level_m
    h = dem + shift - surface

    # Runway bed, levelled and blended out
    out_x = np.maximum(
        0, np.maximum(-RUNWAY_MARGIN_END_M - gx, gx - length_m - RUNWAY_MARGIN_END_M)
    )
    out_z = np.maximum(0, np.abs(gz) - width_m / 2 - RUNWAY_MARGIN_SIDE_M)
    w = np.clip(np.hypot(out_x, out_z) / TERRAIN_BLEND_M, 0, 1)
    w = w * w * (3 - 2 * w)
    h = -RUNWAY_BED_M + (h + RUNWAY_BED_M) * w
    # Eased back to the flat ground at the edges
    edge = (
        np.minimum.reduce([gx - xs[0], xs[-1] - gx, gz - zs[0], zs[-1] - gz])
        / TERRAIN_EDGE_M
    )
    e = np.clip(edge, 0, 1)
    h = h * (e * e * (3 - 2 * e))

    q = np.clip(np.round(h / TERRAIN_UNIT_M), -32768, 32767).astype("<i2")
    return {
        "x0": float(xs[0]),
        "z0": float(zs[0]),
        "step": TERRAIN_STEP_M,
        "nx": len(xs),
        "nz": len(zs),
        "unit": TERRAIN_UNIT_M,
        "shift_m": round(shift, 1),
        # Sea and lakes, by cell, to draw as water
        "sea": base64.b64encode(np.packbits(water.ravel())).decode(),
        "h": base64.b64encode(q.tobytes()).decode(),
    }


def _ideal(
    samples: list[ReplaySample],
    gs_deg: float,
    tch_ft: float,
    vapp_kt: float | None,
    wind: tuple[float, float | None] | None,
) -> ReplayIdeal:
    """The synthetic landing flown exactly for this glidepath, Vapp and wind,
    noting what was estimated"""
    est = []
    if vapp_kt is None:
        flown = [
            s["ias_kt"]
            for s in samples
            if s["ias_kt"] is not None
            and EST_VAPP_TO_FT <= s["h_ft"] <= EST_VAPP_FROM_FT
        ]
        vapp_kt = round(median(flown)) if flown else 137
        est.append("Vapp")
    if wind is None:
        wind = (0.0, 0.0)
        est.append("wind")
    ideal, events = simulate(
        gs_deg=gs_deg,
        tch_ft=tch_ft,
        vapp_kt=vapp_kt,
        headwind_kt=wind[0],
        cross_kt=wind[1] or 0.0,
        noise=0,
    )
    contact = min(
        (e["t"] for e in events if e["label"] in ("L main", "R main")), default=None
    )
    return {
        "vapp_kt": vapp_kt,
        "estimated": est,
        "contact_t": contact,
        "events": events,
        "samples": [
            {**{k: s[k] for k in IDEAL_KEYS}, "wheel_m": _lowest_main(s)} for s in ideal
        ],
    }


def render_page(data: ReplayData) -> str:
    """The viewer with three.js and data inlined"""
    template = (VIEWER_DIR / "viewer_template.html").read_text()
    # Keep "</script" out of the inline script blocks
    three = (
        (VIEWER_DIR / "three.bundle.min.js")
        .read_text()
        .replace("</script", "<\\/script")
    )
    blob = json.dumps(data, separators=(",", ":")).replace("</", "<\\/")
    return template.replace("/*__THREE__*/", three, 1).replace("/*__DATA__*/", blob, 1)
