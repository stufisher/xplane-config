import re
from dataclasses import dataclass
from dataclasses import field
from dataclasses import fields
from pathlib import Path

from ruamel.yaml import YAML

DEFAULT_PATH = Path(__file__).resolve().parents[2] / "config.yaml"
OUTPUT_MODES = ("channel_map", "all_channels")
# off; on; auto: quiet in climb and cruise
QUIET_MODES = ("off", "on", "auto")
# Effect gains may boost above 1; the peak limiter still holds the ceiling
EFFECT_GAIN_MAX = 2.0


class ConfigError(ValueError):
    pass


@dataclass
class XPlaneConfig:
    # None: find X-Plane from its beacon
    host: str | None = None
    port: int = 49000
    stale_s: float = 2


@dataclass
class LimiterConfig:
    ceiling: float = 0.9
    peak_release_ms: float = 150
    rms_window_s: float = 3
    rms_threshold_db: float = -6
    rms_attack_s: float = 0.5
    rms_release_s: float = 3


@dataclass
class Config:
    # Substring of the output device name; empty = none chosen
    device: str = ""
    channel: int = 2
    output_mode: str = "channel_map"
    samplerate: int | None = None
    blocksize: int = 256
    xplane: XPlaneConfig = field(default_factory=XPlaneConfig)
    resonance_hz: float = 22.1
    hpf_hz: float = 13
    lpf_hz: float = 100
    resonance_cut_db: float = -6
    master_gain: float = 0.7
    # Silences the engine rumble, see QUIET_MODES
    quiet: str = "off"
    limiter: LimiterConfig = field(default_factory=LimiterConfig)
    # Per-effect settings, each with at least a gain
    effects: dict[str, dict] = field(default_factory=dict)

    def effect(self, name: str) -> dict:
        """An effect's settings; a missing effect has gain 0"""
        return {"gain": 0.0, **self.effects.get(name, {})}

    def settings(self) -> dict[str, float]:
        """Every numeric effect setting but the gains, keyed "effect.key", in config order"""
        return {
            f"{name}.{key}": float(value)
            for name, values in self.effects.items()
            for key, value in values.items()
            if key != "gain"
            and isinstance(value, (int, float))
            and not isinstance(value, bool)
        }

    def set_setting(self, name: str, value: float):
        """An "effect.key" setting"""
        effect, key = name.split(".", 1)
        self.effects.setdefault(effect, {})[key] = value


def _build(cls, data: dict, where: str):
    names = {f.name for f in fields(cls)}
    unknown = set(data) - names
    if unknown:
        raise ConfigError(f"{where}: unknown keys {sorted(unknown)}")
    return cls(**data)


def from_dict(data: dict) -> Config:
    data = dict(data or {})
    data["xplane"] = _build(XPlaneConfig, data.get("xplane") or {}, "xplane")
    data["limiter"] = _build(LimiterConfig, data.get("limiter") or {}, "limiter")
    effects = data.get("effects") or {}
    for name, settings in effects.items():
        if not isinstance(settings, dict) or "gain" not in settings:
            raise ConfigError(f"effects.{name}: needs a gain")
        if not 0 <= settings["gain"] <= EFFECT_GAIN_MAX:
            raise ConfigError(
                f"effects.{name}: gain must be in [0, {EFFECT_GAIN_MAX:g}]"
            )
    data["effects"] = {k: dict(v) for k, v in effects.items()}
    config = _build(Config, data, "config")
    _validate(config)
    return config


def _validate(c: Config):
    if c.channel < 0:
        raise ConfigError("channel must be >= 0")
    if c.output_mode not in OUTPUT_MODES:
        raise ConfigError(f"output_mode must be one of {OUTPUT_MODES}")
    if not 0 < c.limiter.ceiling <= 1:
        raise ConfigError("limiter.ceiling must be in (0, 1]")
    if c.limiter.rms_threshold_db > 0:
        raise ConfigError("limiter.rms_threshold_db must be <= 0")
    if not 0 < c.hpf_hz < c.lpf_hz:
        raise ConfigError("need 0 < hpf_hz < lpf_hz")
    if c.quiet not in QUIET_MODES:
        raise ConfigError(f"quiet must be one of {QUIET_MODES}")
    if not 0 <= c.master_gain <= 1:
        raise ConfigError("master_gain must be in [0, 1]")


def load(path: Path | str | None = None) -> Config:
    path = Path(path) if path else DEFAULT_PATH
    if not path.exists():
        raise ConfigError(f"config not found: {path}")
    return from_dict(YAML(typ="safe").load(path.read_text()))


def _set_number(match: re.Match, value: float) -> str:
    """The matched number, rewritten only if its value changed"""
    old = match[2]
    # + 0.0 turns -0.0 into 0.0, so zero is written as 0
    return match[1] + (
        old if abs(float(old) - value) < 5e-4 else f"{round(value, 3) + 0.0:g}"
    )


def _set_setting(text: str, effect: str, key: str, value: float) -> tuple[str, bool]:
    """One key inside an effect's { … } flow map, which may span lines"""
    block = re.search(rf"(?m)^\s+{re.escape(effect)}:\s*\{{[^}}]*\}}", text)
    if block is None:
        return text, False
    body, n = re.subn(
        rf"(\b{re.escape(key)}:\s*)([-0-9.eE]+)",
        lambda m: _set_number(m, value),
        block[0],
    )
    if n != 1:
        return text, False
    return text[: block.start()] + body + text[block.end() :], True


def save_gains(config: Config, path: Path | str | None = None) -> list[str]:
    """Write master_gain, resonance_hz, resonance_cut_db, every effect gain and numeric effect
    setting into the YAML file by replacing just those numbers, so its
    layout and comments stay as written; returns what it found no line for"""
    path = Path(path) if path else DEFAULT_PATH
    text = path.read_text()
    missing = []
    for key in ("master_gain", "resonance_hz", "resonance_cut_db"):
        value = float(getattr(config, key))
        text, n = re.subn(
            rf"(?m)^({key}:\s*)([-0-9.eE]+)", lambda m: _set_number(m, value), text
        )
        if n != 1:
            missing.append(key)
    for name, settings in config.effects.items():
        pattern = rf"(?m)^(\s+{re.escape(name)}:\s*\{{\s*gain:\s*)([-0-9.eE]+)"
        text, n = re.subn(
            pattern, lambda m: _set_number(m, float(settings["gain"])), text
        )
        if n != 1:
            missing.append(name)
    for name, value in config.settings().items():
        effect, key = name.split(".", 1)
        text, ok = _set_setting(text, effect, key, value)
        if not ok:
            missing.append(name)
    from_dict(YAML(typ="safe").load(text))
    path.write_text(text)
    return missing
