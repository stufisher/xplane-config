"""--remote: follow and tune the ESP32 shaker over ESPHome's native API
(aioesphomeapi; optional dep `remote`). Entities are matched by the names
the shaker component gives them (esphome/components/shaker)."""

import asyncio
import logging
import math
import os
import sys
from pathlib import Path

from .config import Config
from .log import write_status

logger = logging.getLogger(__name__)

API_PORT = 6053
RETRY_S = 5.0
KEY_ENV = "SHAKER_API_KEY"

STATUS = "Status"
QUIET = "Quiet"
SOLO = "Solo"
TEST = "Test"
# What the next tone or sweep plays; the frequency playing
TEST_TONE_HZ = "Test tone Hz"
TEST_SWEEP_S = "Test sweep s"
TEST_HZ = "Test Hz"
# engine.h Engine::SWEEP_F0_HZ
SWEEP_F0_HZ = 15.0
MASTER = "Master gain"
RESONANCE = "Resonance"
RESONANCE_CUT = "Resonance cut"
GAIN_PREFIX = "Gain "
# "Setting <effect> <key>"
SETTING_PREFIX = "Setting "
SENSORS = {
    "Output level": "out_db",
    "Gain reduction": "gr_db",
    "Clips": "clips",
    "Render load": "load",
}


class Remote:
    """Connection to the device, reconnecting while it is away. The
    device's gains are kept apart from config: read_into copies them over,
    send_config sends config's to the device."""

    def __init__(
        self, config: Config, host: str, port: int = API_PORT, key: str | None = None
    ):
        self.config = config
        self.host = host
        self.port = port
        self.key = key or os.environ.get(KEY_ENV)
        self.client = None
        self.connected = False
        # Entity name → key, and key → name
        self.keys: dict[str, int] = {}
        self.names: dict[int, str] = {}
        self.status = ""
        self.quiet_mode = config.quiet
        # Effect playing alone, or None; calibration signal off / tone /
        # sweep / thump and its frequency
        self.solo: str | None = None
        self.test = "off"
        self.test_hz = 0.0
        self.values = {"out_db": -math.inf, "gr_db": 0.0, "clips": 0.0, "load": 0.0}
        # As the device last reported: "master", "resonance_hz",
        # "resonance_cut_db", effect gains
        # and "effect.key" settings
        self.device: dict[str, float] = {}

    @property
    def address(self) -> tuple[str, int]:
        return (self.host, self.port)

    # Device status

    @property
    def mute_reasons(self) -> list[str]:
        """From the status text: "live" or "muted: offline, paused", plus "; quiet" """
        if not self.connected:
            return ["device offline"]
        head = self.status.split(";", 1)[0].strip()
        if head.startswith("muted:"):
            return [r.strip() for r in head[len("muted:") :].split(",") if r.strip()]
        return []

    @property
    def quiet(self) -> bool:
        return self.status.endswith("; quiet")

    # Commands

    def _send_number(self, name: str, value: float):
        key = self.keys.get(name)
        if self.client is None or not self.connected or key is None:
            logger.warning(f"Not connected; {name} not sent")
            return
        self.client.number_command(key, value)

    def set_gain(self, effect: str, gain: float):
        self.config.effects.setdefault(effect, {})["gain"] = gain
        self._send_number(GAIN_PREFIX + effect, gain)

    def set_master_gain(self, gain: float):
        self.config.master_gain = gain
        self._send_number(MASTER, gain)

    def set_setting(self, name: str, value: float) -> bool:
        """An "effect.key" setting; False if the device has no entity for it"""
        entity = SETTING_PREFIX + name.replace(".", " ", 1)
        if entity not in self.keys:
            return False
        self.config.set_setting(name, value)
        self._send_number(entity, value)
        return True

    def set_resonance(self, hz: float):
        self.config.resonance_hz = hz
        self._send_number(RESONANCE, hz)

    def set_resonance_cut(self, db: float):
        self.config.resonance_cut_db = db
        self._send_number(RESONANCE_CUT, db)

    def _send_select(self, name: str, option: str) -> bool:
        key = self.keys.get(name)
        if self.client is None or not self.connected or key is None:
            logger.warning(f"Not connected; {name} not sent")
            return False
        self.client.select_command(key, option)
        return True

    def set_quiet(self, mode: str):
        self._send_select(QUIET, mode)

    def set_solo(self, effect: str | None):
        """One effect alone, None for all; the device doesn't store it"""
        if self._send_select(SOLO, effect or "none"):
            # Shown at once; the device's state confirms it
            self.solo = effect

    def start_test(self, kind: str, hz: float | None = None, duration_s: float = 30.0):
        """tone (at hz, default resonance_hz), sweep (over duration_s) or
        thump; the device stops it when no API client is left"""
        if kind == "tone":
            hz = hz or self.config.resonance_hz
            self._send_number(TEST_TONE_HZ, hz)
        elif kind == "sweep":
            hz = SWEEP_F0_HZ
            self._send_number(TEST_SWEEP_S, duration_s)
        if self._send_select(TEST, kind):
            # Shown at once; the device's states follow
            self.test = kind
            self.test_hz = hz or 0.0

    def stop_test(self):
        if self._send_select(TEST, "off"):
            self.test = "off"

    def read_into(self, config: Config) -> int:
        """Copy the device's gains, settings, master gain and resonance into
        config; returns how many it had"""
        for name, value in self.device.items():
            if name == "master":
                config.master_gain = value
            elif name == "resonance_hz":
                config.resonance_hz = value
            elif name == "resonance_cut_db":
                config.resonance_cut_db = value
            elif "." in name:
                config.set_setting(name, value)
            else:
                config.effects.setdefault(name, {})["gain"] = value
        return len(self.device)

    def send_config(self, config: Config) -> list[str]:
        """Send config's gains, settings, master gain and resonance; the
        device stores each one. Returns the settings it has no entity for"""
        self._send_number(MASTER, config.master_gain)
        self._send_number(RESONANCE, config.resonance_hz)
        self._send_number(RESONANCE_CUT, config.resonance_cut_db)
        for name in config.effects:
            self._send_number(GAIN_PREFIX + name, float(config.effect(name)["gain"]))
        missing = []
        for name, value in config.settings().items():
            entity = SETTING_PREFIX + name.replace(".", " ", 1)
            if entity in self.keys:
                self._send_number(entity, value)
            else:
                missing.append(name)
        return missing

    # Connection

    def _on_state(self, state):
        name = self.names.get(state.key)
        if name is None or getattr(state, "missing_state", False):
            return
        value = state.state
        if name == STATUS:
            self.status = value
        elif name == QUIET:
            self.quiet_mode = value
        elif name == SOLO:
            self.solo = None if value == "none" else value
        elif name == TEST:
            self.test = value
        elif name == TEST_HZ:
            self.test_hz = float(value)
        elif name == MASTER:
            self.device["master"] = float(value)
        elif name == RESONANCE:
            self.device["resonance_hz"] = float(value)
        elif name == RESONANCE_CUT:
            self.device["resonance_cut_db"] = float(value)
        elif name.startswith(GAIN_PREFIX):
            self.device[name[len(GAIN_PREFIX) :]] = float(value)
        elif name.startswith(SETTING_PREFIX):
            self.device[name[len(SETTING_PREFIX) :].replace(" ", ".", 1)] = float(value)
        elif name in SENSORS:
            self.values[SENSORS[name]] = float(value)

    async def run(self, on_connect=None):
        """Connect and follow states until cancelled; on_connect() once the
        first states have arrived after each connect"""
        from aioesphomeapi import APIClient

        while True:
            stopped = asyncio.Event()

            async def on_stop(expected: bool):
                stopped.set()

            client = APIClient(
                self.host, self.port, None, noise_psk=self.key, client_info="shaker"
            )
            try:
                await client.connect(on_stop=on_stop, login=True)
                entities, _ = await client.list_entities_services()
                self.keys = {e.name: e.key for e in entities}
                self.names = {e.key: e.name for e in entities}
                missing = [n for n in (STATUS, QUIET, MASTER) if n not in self.keys]
                if missing:
                    logger.warning(
                        f"{self.host}: no {', '.join(missing)} entity; is this the shaker?"
                    )
                self.client = client
                client.subscribe_states(self._on_state)
                self.connected = True
                logger.info(f"Connected to {self.host}:{self.port}")
                await asyncio.sleep(0.5)
                if on_connect is not None:
                    on_connect()
                await stopped.wait()
                logger.warning(f"Lost {self.host}, retrying in {RETRY_S:.0f} s")
            except asyncio.CancelledError:
                raise
            except Exception as e:  # noqa: BLE001 any connect failure: retry
                logger.warning(f"{self.host}: {e!r}, retrying in {RETRY_S:.0f} s")
            finally:
                self.connected = False
                self.client = None
                try:
                    await client.disconnect()
                except Exception:  # noqa: BLE001, S110 - already gone
                    pass
            await asyncio.sleep(RETRY_S)


# The interfaces ui.Panel uses (output.engine, params, udp), over a Remote


class _RemoteChain:
    def __init__(self, remote: Remote):
        self._remote = remote

    @property
    def gain_reduction_db(self) -> float:
        return self._remote.values["gr_db"]

    @property
    def clips(self) -> int:
        return int(self._remote.values["clips"])


class RemoteEngine:
    """Gains, solo, calibration signals and status of the device in
    engine.Engine's shape"""

    source = None
    last_thump = None
    last_sound = None
    sounding: set = set()
    underruns = 0
    fs = 0.0

    def __init__(self, remote: Remote):
        self.remote = remote
        self.chain = _RemoteChain(remote)

    def set_gain(self, effect: str, gain: float):
        self.remote.set_gain(effect, gain)

    def set_master_gain(self, gain: float):
        self.remote.set_master_gain(gain)

    def set_setting(self, name: str, value: float) -> bool:
        return self.remote.set_setting(name, value)

    def set_resonance(self, hz: float):
        self.remote.set_resonance(hz)

    def set_resonance_cut(self, db: float):
        self.remote.set_resonance_cut(db)

    def set_params(self, params: dict):
        pass

    @property
    def solo(self) -> str | None:
        return self.remote.solo

    @solo.setter
    def solo(self, effect: str | None):
        self.remote.set_solo(effect)

    def start_test(self, kind: str, hz: float | None = None, duration_s: float = 30.0):
        self.remote.start_test(kind, hz, duration_s)

    def stop_test(self):
        self.remote.stop_test()

    @property
    def test(self) -> str | None:
        return None if self.remote.test == "off" else self.remote.test

    @property
    def test_hz(self) -> float:
        return self.remote.test_hz

    @property
    def out_rms(self) -> float:
        db = self.remote.values["out_db"]
        return 0.0 if db == -math.inf or db <= -120 else 10 ** (db / 20)


class RemoteOutput:
    def __init__(self, remote: Remote):
        self.engine = RemoteEngine(remote)


class RemoteParams:
    """params.Params' status attributes, from the device"""

    def __init__(self, remote: Remote):
        self.remote = remote

    @property
    def online(self) -> bool:
        return self.remote.connected and "offline" not in self.remote.mute_reasons

    @property
    def mute_reasons(self) -> list[str]:
        return self.remote.mute_reasons

    @property
    def quiet(self) -> bool:
        return self.remote.quiet

    @property
    def quiet_mode(self) -> str:
        return self.remote.quiet_mode

    @quiet_mode.setter
    def quiet_mode(self, mode: str):
        self.remote.set_quiet(mode)

    def snapshot(self) -> dict:
        return {}


class RemoteReplay:
    """A Remote plus a MockSim's replay controls, for the panel"""

    def __init__(self, remote: Remote, sim):
        self.remote = remote
        self.sim = sim

    def __getattr__(self, name):
        return getattr(self.remote, name)

    @property
    def t(self) -> float:
        return self.sim.t

    @property
    def duration(self) -> float:
        return self.sim.duration

    @property
    def paused(self) -> bool:
        return self.sim.paused

    def seek(self, t: float):
        self.sim.seek(t)

    def flight(self) -> str:
        return self.sim.flight()

    def toggle_pause(self):
        self.sim.toggle_pause()


def status_line(remote: Remote, sim=None) -> str:
    v = remote.values
    if not remote.connected:
        state = "device offline"
    else:
        state = remote.status or "?"
    if sim is not None:
        state = f"{sim.t:5.0f} s {state}"
    out = f"{v['out_db']:6.1f}" if v["out_db"] > -120 else "  -inf"
    return (
        f"{state:<32} out {out} dBFS  GR {v['gr_db']:5.1f} dB  clips {int(v['clips'])}  "
        f"load {v['load']:3.0f}%"
    )


async def run_remote(
    config: Config,
    host: str,
    key: str | None = None,
    on_start=None,
    replay_csv: Path | None = None,
    loop: bool = False,
):
    """Follow the device until cancelled, or until a replayed capture ends;
    on_start(output, params, source) once, as run_shaker's. replay_csv plays
    a --log capture to the device as a mock X-Plane."""
    remote = Remote(config, host, key=key)
    sim = None
    if replay_csv is not None:
        from .mocksim import MockSim

        sim = MockSim(replay_csv, loop=loop)
        print(
            f"Replaying {replay_csv.name} to {host}: {sim.duration:.0f} s{', looping' if loop else ''}"
        )
    if on_start is not None:
        on_start(
            RemoteOutput(remote),
            RemoteParams(remote),
            remote if sim is None else RemoteReplay(remote, sim),
        )
    task = asyncio.create_task(remote.run())
    playing = asyncio.create_task(sim.run()) if sim is not None else None
    try:
        while playing is None or not playing.done():
            await asyncio.sleep(1)
            write_status(
                status_line(remote, sim), sim.flight() if sim is not None else None
            )
        playing.result()
    finally:
        task.cancel()
        if playing is not None:
            playing.cancel()
        sys.stderr.write("\n")
