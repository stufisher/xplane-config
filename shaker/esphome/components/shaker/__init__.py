"""Bass shaker: the shaker C++ engine fed by xplane_client, out over I2S.

Gains and settings come from the YAML (same names as the shaker's
config.yaml). The engine sources (engine/src in the shaker repo) sit flat in
this directory next to this file; see esphome/README.md."""

import esphome.codegen as cg
import esphome.config_validation as cv
from esphome import pins
from esphome.components import number
from esphome.components import select
from esphome.components import sensor
from esphome.components import text_sensor
from esphome.components.esp32 import include_builtin_idf_component
from esphome.components.xplane_client import CONF_XPLANE_CLIENT_ID
from esphome.components.xplane_client import XPlaneClient
from esphome.const import CONF_ID
from esphome.const import STATE_CLASS_MEASUREMENT

DEPENDENCIES = ["xplane_client"]
AUTO_LOAD = ["number", "select", "sensor", "text_sensor"]

shaker_ns = cg.esphome_ns.namespace("shaker_device")
ShakerComponent = shaker_ns.class_("ShakerComponent", cg.Component)
ShakerNumber = shaker_ns.class_("ShakerNumber", number.Number)
ShakerQuietSelect = shaker_ns.class_("ShakerQuietSelect", select.Select)
ShakerSoloSelect = shaker_ns.class_("ShakerSoloSelect", select.Select)
ShakerTestSelect = shaker_ns.class_("ShakerTestSelect", select.Select)

CONF_BCLK_PIN = "bclk_pin"
CONF_LRCLK_PIN = "lrclk_pin"
CONF_DOUT_PIN = "dout_pin"
CONF_SAMPLE_RATE = "sample_rate"
CONF_BLOCKSIZE = "blocksize"
CONF_AUDIO_CORE = "audio_core"
CONF_QUIET = "quiet"
CONF_LIMITER = "limiter"
CONF_EFFECTS = "effects"
CONF_GAIN = "gain"
CONF_SOURCE = "source"
# Entities for shaker --remote; their object ids are what remote.py looks for
CONF_STATUS = "status"
CONF_OUTPUT_LEVEL = "output_level"
CONF_GAIN_REDUCTION = "gain_reduction"
CONF_CLIPS = "clips"
CONF_RENDER_LOAD = "render_load"
CONF_QUIET_SELECT = "quiet_select"
CONF_SOLO_SELECT = "solo_select"
CONF_TEST_SELECT = "test_select"
CONF_TEST_HZ = "test_hz"
CONF_NUMBERS = "numbers"
# ShakerNumber::MASTER, RESONANCE, SETTING, TEST_TONE_HZ, TEST_SWEEP_S, RESONANCE_CUT
NUMBER_MASTER = -1
NUMBER_RESONANCE = -2
NUMBER_SETTING = -3
NUMBER_TEST_TONE_HZ = -4
NUMBER_TEST_SWEEP_S = -5
NUMBER_RESONANCE_CUT = -6
# Range of the effect setting numbers
SETTING_MAX = 10000.0

QUIET_MODES = {"off": 0, "on": 1, "auto": 2}
# engine/src/engine.cpp TEST_NAMES
TEST_MODES = ["off", "tone", "sweep", "thump"]

# engine/src/config.cpp EFFECT_NAMES
EFFECTS = [
    "ground_roll",
    "joints",
    "touchdown",
    "engines",
    "takeoff_shove",
    "reverse",
    "engine_start",
    "apu",
    "ptu",
    "brakes",
    "park_brake",
    "brake_fan",
    "turbulence",
    "wake",
    "speedbrake",
    "stall",
    "gear_transit",
    "gear_lock",
    "gear_rattle",
    "flap_motor",
    "ground_spoilers",
    "airflow",
    "flap_buffet",
    "airframe",
    "heave",
]

# Top-level settings and their defaults, as config.yaml
GLOBALS = {
    "resonance_hz": 22.1,
    "hpf_hz": 13.0,
    "lpf_hz": 100.0,
    "resonance_cut_db": -6.0,
    "master_gain": 0.7,
}
# Effect gains may boost above 1; the peak limiter still holds the ceiling
EFFECT_GAIN_MAX = 2.0

LIMITER = {
    "ceiling": 0.9,
    "peak_release_ms": 150.0,
    "rms_window_s": 3.0,
    "rms_threshold_db": -6.0,
    "rms_attack_s": 0.5,
    "rms_release_s": 3.0,
}


def _effect(value):
    """gain (0..EFFECT_GAIN_MAX) plus numeric settings; joints also takes source"""
    value = cv.Schema(
        {cv.Required(CONF_GAIN): cv.float_range(min=0, max=EFFECT_GAIN_MAX)},
        extra=cv.ALLOW_EXTRA,
    )(value)
    out = {}
    for key, v in value.items():
        if key == CONF_SOURCE:
            out[key] = cv.one_of("lgthumping", "distance")(v)
        else:
            out[cv.string_strict(key)] = cv.float_(v)
    return out


def _add_numbers(config):
    """A number per gain (object id gain_<effect>), master_gain, resonance, its cut, the
    test tone's frequency, the test sweep's length and effect setting in the
    YAML ("Setting <effect> <key>", keyed effect.key)"""
    schema = number.number_schema(ShakerNumber)
    numbers = {
        "master_gain": schema({"name": "Master gain"}),
        "resonance": schema({"name": "Resonance"}),
        "resonance_cut": schema({"name": "Resonance cut"}),
        "test_tone_hz": schema({"name": "Test tone Hz"}),
        "test_sweep_s": schema({"name": "Test sweep s"}),
    }
    for name in EFFECTS:
        numbers[name] = schema({"name": f"Gain {name}"})
    for name, settings in config[CONF_EFFECTS].items():
        for key in settings:
            if key not in (CONF_GAIN, CONF_SOURCE):
                numbers[f"{name}.{key}"] = schema({"name": f"Setting {name} {key}"})
    config[CONF_NUMBERS] = numbers
    return config


_SCHEMA = cv.Schema(
    {
        cv.GenerateID(): cv.declare_id(ShakerComponent),
        cv.GenerateID(CONF_XPLANE_CLIENT_ID): cv.use_id(XPlaneClient),
        cv.Required(CONF_BCLK_PIN): pins.internal_gpio_output_pin_number,
        cv.Required(CONF_LRCLK_PIN): pins.internal_gpio_output_pin_number,
        cv.Required(CONF_DOUT_PIN): pins.internal_gpio_output_pin_number,
        # All content is below ~100 Hz
        cv.Optional(CONF_SAMPLE_RATE, default=16000): cv.int_range(min=8000, max=48000),
        cv.Optional(CONF_BLOCKSIZE, default=128): cv.int_range(min=32, max=1024),
        cv.Optional(CONF_AUDIO_CORE, default=1): cv.int_range(min=0, max=1),
        cv.Optional(CONF_QUIET, default="auto"): cv.enum(QUIET_MODES),
        **{cv.Optional(k, default=v): cv.float_ for k, v in GLOBALS.items()},
        cv.Optional(CONF_LIMITER, default={}): cv.Schema(
            {cv.Optional(k, default=v): cv.float_ for k, v in LIMITER.items()}
        ),
        cv.Optional(CONF_EFFECTS, default={}): cv.Schema(
            {cv.Optional(name): _effect for name in EFFECTS}
        ),
        cv.Optional(CONF_QUIET_SELECT, default={"name": "Quiet"}): select.select_schema(
            ShakerQuietSelect
        ),
        cv.Optional(CONF_SOLO_SELECT, default={"name": "Solo"}): select.select_schema(
            ShakerSoloSelect
        ),
        cv.Optional(CONF_TEST_SELECT, default={"name": "Test"}): select.select_schema(
            ShakerTestSelect
        ),
        cv.Optional(
            CONF_STATUS, default={"name": "Status"}
        ): text_sensor.text_sensor_schema(),
        cv.Optional(
            CONF_OUTPUT_LEVEL, default={"name": "Output level"}
        ): sensor.sensor_schema(
            unit_of_measurement="dBFS",
            accuracy_decimals=1,
            state_class=STATE_CLASS_MEASUREMENT,
        ),
        cv.Optional(
            CONF_GAIN_REDUCTION, default={"name": "Gain reduction"}
        ): sensor.sensor_schema(
            unit_of_measurement="dB",
            accuracy_decimals=1,
            state_class=STATE_CLASS_MEASUREMENT,
        ),
        cv.Optional(CONF_CLIPS, default={"name": "Clips"}): sensor.sensor_schema(
            accuracy_decimals=0
        ),
        cv.Optional(
            CONF_RENDER_LOAD, default={"name": "Render load"}
        ): sensor.sensor_schema(
            unit_of_measurement="%",
            accuracy_decimals=0,
            state_class=STATE_CLASS_MEASUREMENT,
        ),
        cv.Optional(CONF_TEST_HZ, default={"name": "Test Hz"}): sensor.sensor_schema(
            unit_of_measurement="Hz", accuracy_decimals=1
        ),
    }
).extend(cv.COMPONENT_SCHEMA)

CONFIG_SCHEMA = cv.All(_SCHEMA, _add_numbers)


async def to_code(config):
    var = cg.new_Pvariable(config[CONF_ID])
    await cg.register_component(var, config)
    await cg.register_parented(var, config[CONF_XPLANE_CLIENT_ID])
    # ESPHome leaves the IDF I2S driver out of the build unless a component asks for it
    include_builtin_idf_component("esp_driver_i2s")

    cg.add(
        var.set_pins(
            config[CONF_BCLK_PIN], config[CONF_LRCLK_PIN], config[CONF_DOUT_PIN]
        )
    )
    cg.add(
        var.set_audio(
            config[CONF_SAMPLE_RATE], config[CONF_BLOCKSIZE], config[CONF_AUDIO_CORE]
        )
    )
    cg.add(var.set_quiet(config[CONF_QUIET]))
    for key in GLOBALS:
        cg.add(var.set_setting(key, config[key]))
    for key, value in config[CONF_LIMITER].items():
        cg.add(var.set_setting(key, value))
    for name, settings in config[CONF_EFFECTS].items():
        for key, value in settings.items():
            if key == CONF_SOURCE:
                if value == "distance":
                    cg.add(var.set_effect(name, "source_distance", 1.0))
            else:
                cg.add(var.set_effect(name, key, value))
    # Before xplane_client's setup builds its subscriptions
    cg.add(var.register_drefs())

    for key, conf in config[CONF_NUMBERS].items():
        setting = None
        if "." in key:
            setting = key.split(".", 1)
            what, lo, hi, step = NUMBER_SETTING, 0.0, SETTING_MAX, 0.001
        elif key == "resonance":
            what, lo, hi, step = NUMBER_RESONANCE, 10.0, 60.0, 0.1
        elif key == "resonance_cut":
            what, lo, hi, step = NUMBER_RESONANCE_CUT, -12.0, 0.0, 0.5
        elif key == "test_tone_hz":
            what, lo, hi, step = NUMBER_TEST_TONE_HZ, 10.0, 120.0, 0.1
        elif key == "test_sweep_s":
            what, lo, hi, step = NUMBER_TEST_SWEEP_S, 10.0, 300.0, 1.0
        elif key == "master_gain":
            what, lo, hi, step = NUMBER_MASTER, 0.0, 1.0, 0.01
        else:
            what, lo, hi, step = EFFECTS.index(key), 0.0, EFFECT_GAIN_MAX, 0.01
        n = await number.new_number(conf, min_value=lo, max_value=hi, step=step)
        await cg.register_parented(n, var)
        cg.add(n.set_what(what))
        if setting is not None:
            cg.add(n.set_setting(EFFECTS.index(setting[0]), setting[1]))
        cg.add(var.add_number(n))

    quiet = await select.new_select(
        config[CONF_QUIET_SELECT], options=list(QUIET_MODES)
    )
    await cg.register_parented(quiet, var)
    cg.add(var.set_quiet_select(quiet))

    solo = await select.new_select(config[CONF_SOLO_SELECT], options=["none", *EFFECTS])
    await cg.register_parented(solo, var)
    cg.add(var.set_solo_select(solo))

    test = await select.new_select(config[CONF_TEST_SELECT], options=TEST_MODES)
    await cg.register_parented(test, var)
    cg.add(var.set_test_select(test))

    status = await text_sensor.new_text_sensor(config[CONF_STATUS])
    level = await sensor.new_sensor(config[CONF_OUTPUT_LEVEL])
    gain_reduction = await sensor.new_sensor(config[CONF_GAIN_REDUCTION])
    clips = await sensor.new_sensor(config[CONF_CLIPS])
    load = await sensor.new_sensor(config[CONF_RENDER_LOAD])
    cg.add(var.set_status_sensors(status, level, gain_reduction, clips, load))
    test_hz = await sensor.new_sensor(config[CONF_TEST_HZ])
    cg.add(var.set_test_hz_sensor(test_hz))
