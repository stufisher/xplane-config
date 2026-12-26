"""--log: capture dataref changes to CSV"""

import asyncio
import bisect
import csv
import logging
import sys
import time
from pathlib import Path

from . import drefs
from .config import Config
from .udp import UDP

logger = logging.getLogger(__name__)


_status_lines = 1


def write_status(line: str, above: str | None = None):
    """Rewrite the status line in place; above adds a line over it"""
    global _status_lines
    if above is None:
        sys.stderr.write("\r" + line + "   ")
    else:
        up = "\x1b[1A" if _status_lines == 2 else ""
        sys.stderr.write(f"{up}\r\x1b[2K{above}\n\x1b[2K{line}")
        _status_lines = 2
    sys.stderr.flush()


class Capture:
    """Writes t,key,value rows for every changed value; t is seconds since
    the capture started"""

    def __init__(self, path: Path):
        self.file = open(path, "w", newline="")
        self.writer = csv.writer(self.file)
        self.writer.writerow(["t", "key", "value"])
        self.start = time.monotonic()
        self.first_packet: float | None = None
        self.rows = 0

    def on_changed(self, changed: dict):
        now = time.monotonic()
        if self.first_packet is None:
            self.first_packet = now
        t = f"{now - self.start:.3f}"
        for key, value in changed.items():
            self.writer.writerow([t, drefs.name_of(key), value])
        self.rows += len(changed)

    def close(self):
        self.file.close()


def rate_report(udp: UDP, seconds: float) -> list[str]:
    """Measured values per second per key, received whether changed or not"""
    lines = []
    for key in udp.drefs:
        _, _, requested = key.split(",")
        hz = udp.received[key] / seconds if seconds > 0 else 0.0
        lines.append(f"{hz:6.1f} Hz (req {requested:>2})  {drefs.name_of(key)}")
    return lines


async def run_log(config: Config, path: Path):
    capture = Capture(path)
    udp = UDP(
        host=config.xplane.host,
        port=config.xplane.port,
        stale_s=config.xplane.stale_s,
        on_drefs_changed=capture.on_changed,
    )
    udp.set_subscribed_drefs(drefs.keys(drefs.ALL))
    client = asyncio.create_task(udp.socket_client())
    try:
        while True:
            await asyncio.sleep(1)
            state = "online " if udp.online else "offline"
            sys.stderr.write(f"\r{state}  rows {capture.rows}  ")
            sys.stderr.flush()
    finally:
        client.cancel()
        await udp.shutdown()
        capture.close()
        sys.stderr.write("\n")
        if capture.first_packet is not None:
            seconds = time.monotonic() - capture.first_packet
            print(f"Measured rates over {seconds:.0f} s:")
            print("\n".join(rate_report(udp, seconds)))
        print(f"Wrote {capture.rows} rows to {path}")


def read_rows(path: Path) -> list[tuple[float, str, float]]:
    with open(path, newline="") as f:
        reader = csv.reader(f)
        next(reader, None)
        rows = [(float(t), key, float(value)) for t, key, value in reader]
    rows.sort(key=lambda r: r[0])
    return rows


# Distinct values are listed when there are at most this many
MAX_LISTED = 8


def summarize(path: Path) -> list[str]:
    """Per key: min / max / mean of logged values, distinct count (listed
    when few), changes per second and first + last change time. The CSV
    only holds changes, so the rate is a change rate; --log prints the
    received rate."""
    by_key: dict[str, list[tuple[float, float]]] = {}
    for t, key, value in read_rows(path):
        by_key.setdefault(key, []).append((t, value))
    lines = [
        f"{'key':<52} {'min':>10} {'max':>10} {'mean':>10} {'n':>4} {'chg/s':>6} "
        f"{'first':>8} {'last':>8}  values"
    ]
    for key in sorted(by_key):
        ts = [t for t, _ in by_key[key]]
        vs = [v for _, v in by_key[key]]
        distinct = sorted(set(vs))
        span = ts[-1] - ts[0]
        rate = (len(ts) - 1) / span if span > 0 else 0.0
        listed = (
            " ".join(f"{v:g}" for v in distinct) if len(distinct) <= MAX_LISTED else ""
        )
        lines.append(
            f"{key:<52} {min(vs):>10.4g} {max(vs):>10.4g} {sum(vs) / len(vs):>10.4g} "
            f"{len(distinct):>4} {rate:>6.1f} {ts[0]:>8.1f} {ts[-1]:>8.1f}  {listed}"
        )
    return lines


def replay(config: Config, path: Path, wav: Path, fs: float = 48000) -> dict:
    """Run a captured log through params, effects and the DSP chain offline
    and write a mono float WAV. Returns output stats."""
    import numpy as np
    from scipy.io import wavfile

    from .engine import Engine
    from .params import Params

    rows = read_rows(path)
    if not rows:
        raise ValueError(f"{path}: no rows")
    fs = float(config.samplerate or fs)
    engine = Engine(config, fs)
    params = Params(config, engine)
    params.set_online(True)
    n = config.blocksize
    end = rows[-1][0] + 1.0
    blocks = []
    i = 0
    t = 0.0
    while t < end:
        t += n / fs
        changed = {}
        while i < len(rows) and rows[i][0] <= t:
            changed[rows[i][1]] = rows[i][2]
            i += 1
        if changed:
            events = params.update(changed, t)
            engine.set_params(params.snapshot())
            engine.set_muted(params.muted)
            for event in events:
                engine.push(event)
        blocks.append(engine.render(n))
    out = np.concatenate(blocks)
    wavfile.write(wav, int(fs), out)
    return {
        "seconds": len(out) / fs,
        "peak": float(np.max(np.abs(out))),
        "rms": float(np.sqrt(np.mean(np.square(out, dtype=np.float64)))),
        "clips": engine.chain.clips,
    }


# Pausing a replay sets this as the sim's own pause would
PAUSED_KEY = "sim/time/paused"


class CsvSource:
    """Plays a --log capture in real time in place of the UDP client, with
    the same callbacks; with loop it starts over at the end. seek() jumps to
    a capture time: on_reset() clears the params, then every key's value at
    that time arrives as one update, so no edge (thump) fires from the jump.
    pause() holds the position and sends sim/time/paused = 1, so the shaker
    mutes as for a paused sim."""

    def __init__(
        self,
        path: Path,
        on_drefs_changed,
        on_online=None,
        on_offline=None,
        loop: bool = False,
        on_reset=None,
    ):
        self.path = path
        self.rows = read_rows(path)
        if not self.rows:
            raise ValueError(f"{path}: no rows")
        self.times = [r[0] for r in self.rows]
        self.on_drefs_changed = on_drefs_changed
        self.on_online = on_online
        self.on_offline = on_offline
        self.on_reset = on_reset
        self.loop = loop
        self.online = False
        # Capture time of the last rows played, s
        self.t = 0.0
        self._seek_to: float | None = None
        self._wake = asyncio.Event()
        self.paused = False
        # Pause state last sent as sim/time/paused
        self._paused_sent = False
        # Every key's value at t, for the flight status
        self.values: dict[str, float] = {}

    @property
    def address(self) -> tuple[str, str]:
        return ("replay", self.path.name)

    @property
    def duration(self) -> float:
        return self.rows[-1][0]

    def set_subscribed_drefs(self, drefs: list[str]):
        pass

    def flight(self) -> str:
        return flight_status(self.values)

    def _set_online(self, online: bool):
        self.online = online
        callback = self.on_online if online else self.on_offline
        if callback is not None:
            callback()

    def set_paused(self, paused: bool):
        self.paused = paused
        self._wake.set()

    def toggle_pause(self):
        self.set_paused(not self.paused)

    def _value_at(self, key: str, t: float, default: float = 0.0) -> float:
        """The capture's value of key at time t"""
        for i in range(bisect.bisect_right(self.times, t) - 1, -1, -1):
            if self.rows[i][1] == key:
                return self.rows[i][2]
        return default

    def seek(self, t: float):
        """Continue playing from capture time t (s)"""
        self._seek_to = min(max(t, 0.0), self.duration)
        self._wake.set()

    def _jump(self, t: float) -> int:
        """Params reset to the capture's state at t; returns the next row"""
        i = bisect.bisect_right(self.times, t)
        state = {}
        for _, key, value in self.rows[:i]:
            state[key] = value
        self.t = t
        self.values = dict(state)
        if self.on_reset is not None:
            self.on_reset()
        self.on_drefs_changed(state)
        return i

    async def socket_client(self):
        """Returns at the end of the capture unless looping"""
        self._set_online(True)
        start = time.monotonic()
        i = 0
        while True:
            if self._seek_to is not None:
                t, self._seek_to = self._seek_to, None
                i = self._jump(t)
                start = time.monotonic() - t
                # The jump sent the capture's own pause value
                self._paused_sent = False
                continue
            if self.paused != self._paused_sent:
                self._paused_sent = self.paused
                value = 1.0 if self.paused else self._value_at(PAUSED_KEY, self.t)
                self.on_drefs_changed({PAUSED_KEY: value})
                if not self.paused:
                    start = time.monotonic() - self.t
            if self.paused:
                self._wake.clear()
                await self._wake.wait()
                continue
            if i >= len(self.rows):
                if not self.loop:
                    break
                self._seek_to = 0.0
                continue
            t = self.rows[i][0]
            delay = start + t - time.monotonic()
            if delay > 0:
                # A seek wakes the wait early
                self._wake.clear()
                try:
                    await asyncio.wait_for(self._wake.wait(), delay)
                    continue
                except asyncio.TimeoutError:
                    pass
            changed = {}
            while i < len(self.rows) and self.rows[i][0] <= t:
                changed[self.rows[i][1]] = self.rows[i][2]
                i += 1
            self.t = t
            self.values.update(changed)
            self.on_drefs_changed(changed)
        self._set_online(False)

    async def shutdown(self):
        pass


def _flaps(v: dict[str, float]) -> str | None:
    """Flap config from the lever, else from flap and slat positions"""
    lever = v.get("AirbusFBW/FlapLeverRatio")
    if lever is not None:
        return ["0", "1", "2", "3", "FULL"][min(max(round(lever * 4), 0), 4)]
    flap = v.get("sim/flightmodel2/controls/flap1_deploy_ratio")
    slat = v.get("sim/flightmodel2/controls/slat1_deploy_ratio", 0.0)
    if flap is None:
        return None
    # 0.29 CONF 1+F, 0.43 CONF 2, 0.71 CONF 3, 1 FULL
    for above, name in ((0.9, "FULL"), (0.6, "3"), (0.36, "2"), (0.1, "1+F")):
        if flap > above:
            return name
    return "1" if slat > 0.1 else "0"


def flight_status(v: dict[str, float]) -> str:
    """One line of aircraft state from dataref values by name; keys not
    present are left out"""
    parts = []
    if "sim/flightmodel/failures/onground_any" in v:
        on_ground = v["sim/flightmodel/failures/onground_any"] > 0.5
        if on_ground and v.get("sim/flightmodel2/gear/on_ground[0]", 1.0) < 0.5:
            parts.append("MAINS")
        else:
            parts.append("GND" if on_ground else "AIR")
        if on_ground:
            parts.append(
                f"{v.get('sim/flightmodel2/position/groundspeed', 0.0) * MS_TO_KT_LOG:3.0f} kt GS"
            )
        else:
            parts.append(
                f"{v.get('sim/flightmodel/position/indicated_airspeed', 0.0):3.0f} kt IAS"
            )
            parts.append(
                f"{v.get('sim/flightmodel/position/vh_ind_fpm', 0.0):+5.0f} fpm"
            )
    n1 = [v.get(f"AirbusFBW/fmod/eng/N1Array[{i}]") for i in range(2)]
    if None not in n1:
        parts.append(f"N1 {n1[0]:3.0f}/{n1[1]:<3.0f}")
    if any(v.get(f"AirbusFBW/ENGRevArray[{i}]", 0) > 0.5 for i in range(2)):
        parts.append("REV")
    gear = [
        v.get(k)
        for k in (
            "AirbusFBW/NoseGearInd",
            "AirbusFBW/LeftGearInd",
            "AirbusFBW/RightGearInd",
        )
    ]
    if None not in gear:
        parts.append(
            "gear "
            + (
                "DN"
                if all(g == 2 for g in gear)
                else "UP"
                if all(g == 0 for g in gear)
                else "TRANSIT"
            )
        )
    flaps = _flaps(v)
    if flaps is not None:
        parts.append(f"flaps {flaps}")
    speedbrake = v.get("sim/cockpit2/controls/speedbrake_ratio", 0.0)
    if speedbrake < -0.1:
        parts.append("spoilers ARM")
    elif speedbrake > 0.01:
        parts.append(f"speedbrake {speedbrake * 100:.0f}%")
    # 0.8 deployed
    if v.get("anim/spoiler/1", 0.0) > 0.4:
        parts.append("GND SPLR")
    if v.get("AirbusFBW/ParkBrake", 0.0) > 0.5:
        parts.append("PARK BRK")
    else:
        brake = max(
            v.get("AirbusFBW/TotLeftBrake", 0.0), v.get("AirbusFBW/TotRightBrake", 0.0)
        )
        if brake > 0.02:
            parts.append(f"brakes {brake * 100:.0f}%")
    if v.get("AirbusFBW/APUAvail", 0.0) > 0.5:
        parts.append("APU")
    if v.get("sim/time/paused", 0.0) > 0.5:
        parts.append("PAUSED")
    return "  ".join(parts)


# Keys with at most this many distinct values are listed change by change
STATE_MAX_VALUES = 8
# Continuous keys crossing zero more often than this are summarised
MAX_ZERO_EDGES = 40
ZERO = 1e-3
# Rates and accelerations swing both ways: not on/off signals, tables only
TABLE_ONLY = {
    "sim/flightmodel/position/Prad",
    "sim/flightmodel/position/Qrad",
    "sim/flightmodel/forces/g_axil",
    "sim/flightmodel/forces/g_nrml",
    "sim/flightmodel/position/vh_ind_fpm",
    "sim/flightmodel/position/indicated_airspeed",
}


def _short(name: str) -> str:
    return (
        name.replace("AirbusFBW/fmod/", "")
        .replace("AirbusFBW/", "")
        .replace("sim/", "")
    )


def timeline(path: Path, step_s: float = 2.0) -> list[str]:
    """Readable timeline of a capture: state changes and on/off edges,
    then per-group tables every step_s with ground speed for context"""
    import bisect

    rows = read_rows(path)
    by_key: dict[str, list[tuple[float, float]]] = {}
    for t, key, value in rows:
        by_key.setdefault(key, []).append((t, value))
    moved = {k for k, s in by_key.items() if len({v for _, v in s}) > 1}

    lines = [
        f"Timeline of {path.name}: {rows[-1][0]:.0f} s, {len(by_key)} keys, {len(moved)} moved",
        "",
    ]
    lines.append("== Events (state changes; on/off of continuous values)")
    events = []
    for key in sorted(moved):
        series = by_key[key]
        if len({v for _, v in series}) <= STATE_MAX_VALUES:
            for i, (t, v) in enumerate(series):
                if i:
                    events.append((t, _short(key), f"{series[i - 1][1]:g} → {v:g}"))
            continue
        if key in TABLE_ONLY:
            continue
        # "Off" is relative to the key's own range, so values hovering
        # near zero don't flood the list
        zero = max(ZERO, 0.05 * max(abs(v) for _, v in series))
        edges = []
        for (t0, v0), (t, v) in zip(series, series[1:]):
            if (abs(v0) < zero) != (abs(v) < zero):
                edges.append((t, "on" if abs(v) >= zero else "off", v))
        if len(edges) > MAX_ZERO_EDGES:
            events.append(
                (
                    edges[0][0],
                    _short(key),
                    f"{len(edges) // 2} on/off pulses until {edges[-1][0]:.1f} s",
                )
            )
        else:
            events += [(t, _short(key), f"{what} ({v:g})") for t, what, v in edges]
    for t, key, what in sorted(events):
        lines.append(f"{t:8.1f}  {key:<44} {what}")

    def at(series, t):
        i = bisect.bisect_right(series, (t, float("inf"))) - 1
        return series[i][1] if i >= 0 else None

    context = [
        ("gs_kt", "sim/flightmodel2/position/groundspeed", MS_TO_KT_LOG),
        ("gnd", "sim/flightmodel/failures/onground_any", 1.0),
    ]
    groups = [
        ("Ground", drefs.GROUND),
        ("Engines", drefs.ENGINES),
        ("Hydraulics", drefs.HYDRAULICS),
        ("Brakes", drefs.BRAKES),
        ("Speed / turbulence / buffet", drefs.SPEED + drefs.TURBULENCE),
        ("Gear / flaps / spoilers", drefs.MECHANICAL),
    ]
    end = rows[-1][0]
    for title, group in groups:
        keys = [drefs.name_of(k) for k in drefs.keys(group)]
        keys = [k for k in keys if k in moved and by_key[k] is not None]
        if not keys:
            continue
        lines += ["", f"== {title}"]
        for i, k in enumerate(keys):
            lines.append(f"   c{i:<2} {_short(k)}")
        lines.append(
            "      t  gs_kt gnd "
            + " ".join(f"{'c' + str(i):>8}" for i in range(len(keys)))
        )
        t = 0.0
        while t <= end:
            ctx = []
            for _, key, scale in context:
                v = at(by_key.get(key, []), t)
                ctx.append("" if v is None else f"{v * scale:.0f}")
            vals = []
            for k in keys:
                v = at(by_key[k], t)
                vals.append(f"{'':>8}" if v is None else f"{v:8.4g}")
            lines.append(f"{t:7.0f} {ctx[0]:>6} {ctx[1]:>3} " + " ".join(vals))
            t += step_s
    return lines


MS_TO_KT_LOG = 1.943844
