"""Records each landing at 10 Hz for the 3D replay, from 1100 ft above the
ground to the end of the rollout. Samples keep the sim's own values; the
replay works out the runway frame."""

import time
from collections import deque
from dataclasses import dataclass

from ..approach import drefs as approach_drefs
from ..core.types import DrefLookup
from ..core.units import M_TO_FT
from ..core.units import MS_TO_KT
from . import drefs as touchdown_drefs
from . import replay_drefs as drefs

SAMPLE_S = 0.1
# Recording starts below this height above ground, ft: above the 1000 ft gate,
# which is measured from the airport elevation rather than the ground here
START_FT = 1100
# Climbing back above this before touching down drops the approach, ft
ABORT_FT = 2000
# After first contact the recording ends below this groundspeed on the
# ground, kt, or this long after first contact, s
END_GS_KT = 30
END_CONTACT_S = 90
# At most this many samples, 10 min; the oldest go first
MAX_SAMPLES = 6000


@dataclass
class LandingSample:
    """One sample as the sim gives it; None for what it didn't send"""

    # Seconds from the first sample
    t: float
    lat: float
    lon: float
    # Above mean sea level and above the ground, ft
    alt_ft: float | None = None
    agl_ft: float | None = None
    # Degrees; heading and track true
    pitch: float | None = None
    bank: float | None = None
    heading: float | None = None
    track: float | None = None
    ias_kt: float | None = None
    gs_kt: float | None = None
    vs_fpm: float | None = None
    g: float | None = None
    # Flap lever, 0 to 4 (FULL)
    flap: float | None = None
    # One spoiler panel per wing as ToLiss animates it, and the speedbrake
    # lever, -0.5 armed
    spoiler_l: float | None = None
    spoiler_r: float | None = None
    speedbrake_lever: float | None = None
    # Thrust lever ratio, 0 MAX REV, then idle, CL, MCT at ToLiss's detents, 1 TOGA
    thr1: float | None = None
    thr2: float | None = None
    ap: int | None = None
    # Gear lever, 1 down; indicators 0 up, 1 in transit, 2 down and locked;
    # doors non zero while open
    gear_lever: int | None = None
    gear_ind_n: int | None = None
    gear_ind_l: int | None = None
    gear_ind_r: int | None = None
    door_n: float | None = None
    door_l: float | None = None
    door_r: float | None = None
    # Strut compression, m: 1 the left main, 2 the right; 0, the nose, reads 0.
    # Non zero while the wheel carries weight
    strut0: float | None = None
    strut1: float | None = None
    strut2: float | None = None
    # NAV1 deviations, dots; None without a glideslope received
    gs_dev_dots: float | None = None
    loc_dev_dots: float | None = None


@dataclass
class LandingRecording:
    samples: list[LandingSample]
    # Monotonic time of first contact, to match it with the touchdown logged
    contact_at: float | None = None
    # ToLiss's thrust lever detents on the lever ratio
    thr_idle: float | None = None
    thr_cl: float | None = None
    thr_mct: float | None = None


def _round(value: float | None, digits: int) -> float | None:
    return None if value is None else round(value, digits)


def _int(value: float | None) -> int | None:
    return None if value is None else int(round(value))


class LandingRecorder:
    """Fed every dataref update; update() returns the LandingRecording once
    the rollout ends"""

    def __init__(self):
        self._reset()

    def _reset(self):
        self._samples: deque[LandingSample] = deque(maxlen=MAX_SAMPLES)
        self._start = None
        self._next = 0.0
        self._contact = None

    def go_around(self):
        """Drops the approach being recorded"""
        self._reset()

    def update(
        self, read: DrefLookup, now: float | None = None
    ) -> LandingRecording | None:
        """read gives a subscribed key's value"""
        now = time.monotonic() if now is None else now
        agl_m, on_ground = (
            read(touchdown_drefs.AGL_DREF),
            read(touchdown_drefs.ONGROUND_DREF),
        )
        if agl_m is None or on_ground is None:
            return None
        agl_ft = agl_m * M_TO_FT
        if self._start is None:
            if on_ground or agl_ft > START_FT:
                return None
            self._start = self._next = now
        if self._contact is None:
            if agl_ft > ABORT_FT:
                self._reset()
                return None
            if on_ground:
                self._contact = now

        if now >= self._next:
            sample = self._sample(read, now - self._start, agl_ft)
            if sample:
                self._samples.append(sample)
            self._next += SAMPLE_S
            if self._next <= now:
                # Updates stalled: carry on from now rather than catch up
                self._next = now + SAMPLE_S

        if self._contact is None:
            return None
        gs = read(drefs.GROUNDSPEED_DREF)
        slow = bool(on_ground) and gs is not None and gs * MS_TO_KT < END_GS_KT
        if not (slow or now - self._contact >= END_CONTACT_S):
            return None
        recording = LandingRecording(
            samples=list(self._samples),
            contact_at=self._contact,
            thr_idle=read(drefs.DETENT_DREFS["idle"]),
            thr_cl=read(drefs.DETENT_DREFS["cl"]),
            thr_mct=read(drefs.DETENT_DREFS["mct"]),
        )
        self._reset()
        return recording

    def _sample(
        self, read: DrefLookup, t: float, agl_ft: float
    ) -> LandingSample | None:
        lat, lon = read(drefs.LAT_DREF), read(drefs.LON_DREF)
        if lat is None or lon is None:
            return None
        elevation, gs, flap = (
            read(drefs.ELEVATION_DREF),
            read(drefs.GROUNDSPEED_DREF),
            read(drefs.FLAP_LEVER_DREF),
        )
        thr = [read(d) for d in drefs.THROTTLE_DREFS]
        ind = [read(d) for d in approach_drefs.GEAR_IND_DREFS]
        door = [read(d) for d in drefs.GEAR_DOOR_DREFS]
        strut = [read(d) for d in drefs.STRUT_DREFS]
        aps = [read(d) for d in drefs.AP_DREFS]
        has_gs = bool(read(approach_drefs.GS_RECEIVED_DREF))
        return LandingSample(
            t=round(t, 2),
            lat=lat,
            lon=lon,
            alt_ft=_round(elevation * M_TO_FT if elevation is not None else None, 1),
            agl_ft=round(agl_ft, 1),
            pitch=read(touchdown_drefs.PITCH_DREF),
            bank=read(touchdown_drefs.BANK_DREF),
            heading=read(touchdown_drefs.HEADING_DREF),
            track=read(touchdown_drefs.TRACK_DREF),
            ias_kt=read(drefs.IAS_DREF),
            gs_kt=_round(gs * MS_TO_KT if gs is not None else None, 1),
            vs_fpm=read(touchdown_drefs.VS_DREF),
            g=read(touchdown_drefs.G_DREF),
            flap=_round(flap * 4 if flap is not None else None, 2),
            spoiler_l=read(drefs.SPOILER_DREFS[0]),
            spoiler_r=read(drefs.SPOILER_DREFS[1]),
            speedbrake_lever=read(drefs.SPEEDBRAKE_LEVER_DREF),
            thr1=thr[0],
            thr2=thr[1],
            ap=None if all(a is None for a in aps) else int(any(aps)),
            gear_lever=_int(read(approach_drefs.GEAR_LEVER_DREF)),
            gear_ind_n=_int(ind[0]),
            gear_ind_l=_int(ind[1]),
            gear_ind_r=_int(ind[2]),
            door_n=door[0],
            door_l=door[1],
            door_r=door[2],
            strut0=strut[0],
            strut1=strut[1],
            strut2=strut[2],
            gs_dev_dots=read(approach_drefs.GS_DEV_DREF) if has_gs else None,
            loc_dev_dots=read(approach_drefs.LOC_DEV_DREF) if has_gs else None,
        )
