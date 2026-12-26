"""Audio engine: the C++ shaker_engine (built from engine/) and the output stream"""

import time
from dataclasses import dataclass
from dataclasses import field

import numpy as np

from .config import Config

# The C++ engine's fade in from silence and out when stopping
START_FADE_S = 0.5
# Touchdown-style thump decay
THUMP_TAU_S = 0.12


@dataclass
class Event:
    kind: str
    amp: float
    params: dict = field(default_factory=dict)
    # Effect that fired it, for status display
    source: str = ""


class DeviceError(RuntimeError):
    pass


def _cpp_config(config: Config):
    import shaker_engine

    c = shaker_engine.Config()
    for key in (
        "resonance_hz",
        "hpf_hz",
        "lpf_hz",
        "resonance_cut_db",
        "master_gain",
        "blocksize",
    ):
        setattr(c, key, getattr(config, key))
    lim = config.limiter
    c.ceiling = lim.ceiling
    c.peak_release_ms = lim.peak_release_ms
    c.rms_window_s = lim.rms_window_s
    c.rms_threshold_db = lim.rms_threshold_db
    c.rms_attack_s = lim.rms_attack_s
    c.rms_release_s = lim.rms_release_s
    if config.effect("joints").get("source") == "distance":
        c.set("joints", "source_distance", 1.0)
    for name, settings in config.effects.items():
        for key, value in settings.items():
            # Strings (joints source) are set above
            if isinstance(value, (int, float)) and not c.set(name, key, float(value)):
                raise ValueError(f"effects.{name}: unknown effect")
    return c


class _Chain:
    """The Python Chain's status attributes"""

    def __init__(self, cpp):
        self._cpp = cpp

    @property
    def clips(self) -> int:
        return self._cpp.clips

    @property
    def gain_reduction_db(self) -> float:
        return self._cpp.gain_reduction_db


class Engine:
    """The C++ engine. The network side calls set_params, set_muted and
    push(Event); render() runs in the audio thread."""

    def __init__(self, config: Config, fs: float):
        try:
            import shaker_engine
        except ImportError:
            raise DeviceError(
                "The C++ engine is not installed: pip install ./engine"
            ) from None

        self.config = config
        self.fs = fs
        self._cpp = shaker_engine.Engine(_cpp_config(config), fs)
        self.chain = _Chain(self._cpp)
        self.underruns = 0
        self.errors = 0
        self.last_error: Exception | None = None
        self._stopping = False
        self._solo: str | None = None
        self._played = 0
        self._started = 0
        self._last_sound: tuple[float, str] | None = None
        self._last_thump: tuple[float, str, float] | None = None

    def set_params(self, params: dict):
        self._cpp.set_params(params)

    def set_muted(self, muted: bool):
        self._cpp.set_muted(muted)

    def push(self, event):
        if event.kind != "thump":
            return
        self._cpp.push_thump(
            event.amp,
            event.params.get("hz", self.config.resonance_hz),
            event.params.get("tau_s", THUMP_TAU_S),
            event.source,
        )

    def set_gain(self, effect: str, gain: float):
        self.config.effects.setdefault(effect, {})["gain"] = gain
        self._cpp.set_gain(effect, gain)

    def set_setting(self, name: str, value: float) -> bool:
        """An "effect.key" setting already in the config; False if it isn't"""
        effect, key = name.split(".", 1)
        if not self._cpp.set_setting(effect, key, value):
            return False
        self.config.set_setting(name, value)
        return True

    def set_resonance(self, hz: float):
        self.config.resonance_hz = hz
        self._cpp.set_resonance(hz)

    def set_resonance_cut(self, db: float):
        self.config.resonance_cut_db = db
        self._cpp.set_resonance_cut(db)

    def set_master_gain(self, gain: float):
        self.config.master_gain = gain
        self._cpp.set_master_gain(gain)

    @property
    def solo(self) -> str | None:
        """Effect name to play alone, or None"""
        return self._solo

    @solo.setter
    def solo(self, effect: str | None):
        self._solo = effect
        self._cpp.set_solo(effect or "")

    @property
    def stopping(self) -> bool:
        return self._stopping

    @stopping.setter
    def stopping(self, value: bool):
        self._stopping = value
        self._cpp.set_stopping(value)

    # Calibration signals, rendered by the C++ engine

    def start_test(self, kind: str, hz: float | None = None, duration_s: float = 30.0):
        """tone (at hz, default the resonance), sweep (15 → 120 Hz over
        duration_s) or thump"""
        self._cpp.set_test(kind, hz or 0.0, duration_s)

    def stop_test(self):
        self._cpp.set_test("off")

    @property
    def test(self) -> str | None:
        """The signal playing, None once stopped or a sweep has ended"""
        test = self._cpp.test
        return None if test == "off" else test

    @property
    def test_hz(self) -> float:
        return self._cpp.test_hz

    def render(self, n: int) -> np.ndarray:
        out = np.empty(n, dtype=np.float32)
        self._cpp.render(out)
        return out

    @property
    def out_rms(self) -> float:
        return self._cpp.out_rms

    @property
    def silent(self) -> bool:
        return self._cpp.silent

    @property
    def sounding(self) -> set[str]:
        return set(self._cpp.sounding)

    @property
    def last_sound(self) -> tuple[float, str] | None:
        """(monotonic time first seen, effect) of the last continuous sound to start"""
        started = self._cpp.sounds_started
        if started != self._started:
            self._started = started
            self._last_sound = (time.monotonic(), self._cpp.last_sound_effect)
        return self._last_sound

    @property
    def last_thump(self) -> tuple[float, str, float] | None:
        """(monotonic time first seen, source effect, amplitude)"""
        played = self._cpp.thumps_played
        if played != self._played:
            self._played = played
            self._last_thump = (
                time.monotonic(),
                self._cpp.last_thump_effect,
                self._cpp.last_thump_amp,
            )
        return self._last_thump


def query_devices():
    import sounddevice as sd

    return sd.query_devices()


def list_output_devices() -> list[str]:
    lines = []
    for i, d in enumerate(query_devices()):
        if d["max_output_channels"] > 0:
            lines.append(
                f"{i:3d}  {d['name']}  out={d['max_output_channels']}  "
                f"{int(d['default_samplerate'])} Hz"
            )
    return lines


def find_device(name: str) -> tuple[int, dict]:
    """The output device whose name contains `name`. Never falls back to the
    default output."""
    if not name:
        raise DeviceError(
            "No output device set in config.yaml. Output devices:\n"
            + "\n".join(list_output_devices())
        )
    matches = [
        (i, d)
        for i, d in enumerate(query_devices())
        if d["max_output_channels"] > 0 and name.lower() in d["name"].lower()
    ]
    if not matches:
        raise DeviceError(
            f"No output device matching {name!r}. Output devices:\n"
            + "\n".join(list_output_devices())
        )
    return matches[0]


class Output:
    """The sounddevice stream feeding one device channel from an Engine"""

    def __init__(self, config: Config):
        self.config = config
        self.index, self.device = find_device(config.device)
        dev_channels = self.device["max_output_channels"]
        if config.channel >= dev_channels:
            raise DeviceError(
                f"{self.device['name']} has {dev_channels} outputs, "
                f"channel {config.channel} does not exist"
            )
        self.fs = float(config.samplerate or self.device["default_samplerate"])
        self.engine = Engine(config, self.fs)
        self.stream = None

    def _callback(self, outdata, frames, time_info, status):
        if status.output_underflow:
            self.engine.underruns += 1
        try:
            y = self.engine.render(frames)
        except Exception as e:  # noqa: BLE001 keep the stream alive, report later
            self.engine.errors += 1
            self.engine.last_error = e
            outdata.fill(0)
            return
        if outdata.shape[1] == 1:
            outdata[:, 0] = y
        else:
            outdata.fill(0)
            outdata[:, self.config.channel] = y

    def start(self):
        import sounddevice as sd

        dev_channels = self.device["max_output_channels"]
        kwargs = {}
        if self.config.output_mode == "channel_map":
            # One stream channel, mapped to device output `channel`; -1 = unused
            channel_map = [-1] * dev_channels
            channel_map[self.config.channel] = 0
            kwargs["extra_settings"] = sd.CoreAudioSettings(channel_map=channel_map)
            channels = 1
        else:
            channels = self.config.channel + 1
        self.stream = sd.OutputStream(
            device=self.index,
            samplerate=self.fs,
            blocksize=self.config.blocksize,
            channels=channels,
            dtype="float32",
            latency="low",
            callback=self._callback,
            **kwargs,
        )
        self.stream.start()

    def stop(self, timeout_s: float = START_FADE_S + 0.5):
        """Fade out, then close the stream"""
        self.engine.stopping = True
        end = time.monotonic() + timeout_s
        while (
            self.stream is not None
            and not self.engine.silent
            and time.monotonic() < end
        ):
            time.sleep(0.02)
        if self.stream is not None:
            self.stream.stop()
            self.stream.close()
            self.stream = None
