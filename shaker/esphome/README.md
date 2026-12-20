# Shaker on an ESP32 (ESPHome)

The shaker's C++ engine (`../engine/src`) driven by `xplane_client` in UDP
mode, out over I2S to a PCM5102A DAC. Gains and settings come from
`shaker.yaml` (same names as `config.yaml`); no Home Assistant API.

## Install

ESPHome only copies files at a component's top level, so the engine sources
go flat into the component directory. From the shaker repo, with `HOME_DIR`
being the directory holding your ESPHome YAMLs (`libs/home/components` under
it, as for `fcu_mk2.yaml`):

```sh
mkdir -p "$HOME_DIR/libs/home/components/shaker"
cp esphome/components/shaker/__init__.py \
   esphome/components/shaker/shaker_component.h \
   esphome/components/shaker/shaker_component.cpp \
   engine/src/*.h engine/src/*.cpp \
   "$HOME_DIR/libs/home/components/shaker/"
cp esphome/shaker.yaml "$HOME_DIR/"
```

`xplane_client` must already be in `libs/home/components` (from
fcu_mk2/firmware/components). Re-copy the engine files after any engine
change.

`secrets.yaml` needs `wifi_ssid`, `wifi_password`, `shaker_ota` and
`shaker_api_key` (a 32-byte base64 key, e.g. `openssl rand -base64 32`).

## Wiring

Classic dual-core ESP32 (`board: esp32dev`) or an S3, driving a Pimoroni
pHAT DAC (PCM5102A, Raspberry Pi pHAT format), wire its 40-pin Pi header
by pin number: ([pinout.xyz](https://pinout.xyz/pinout/phat_dac)):

| Signal | pHAT pin (Pi GPIO) | ESP32 (default, change in `shaker.yaml`) |
|---|---|---|
| BCK | 12 (GPIO18) | GPIO26 (`bclk_pin`) |
| LRCK / WS | 35 (GPIO19) | GPIO25 (`lrclk_pin`) |
| DIN | 40 (GPIO21) | GPIO22 (`dout_pin`) |
| 5 V | 2 or 4 | 5V / VIN |
| GND | 6 (or any Pi GND pin) | GND |

- The pHAT needs 5 V; the I2S lines are 3.3 V.
- Output: the pHAT's RCA output to the amp. The same signal goes
  out on both channels; the amp in mono mode takes the left one.

## First flash

1. Amp volume low.
2. Watch the log: every 10 s the shaker prints its state, output level,
   gain reduction and **render time per block** against the block budget
   (128 samples at 16 kHz = 8000 µs). Above ~50 % max, raise `blocksize`
   or lower `sample_rate`.
3. Muted until X-Plane data arrives (the client's connect trigger), then it
   fades in.

## Notes

- g_nrml, lgthumping, on-ground and g_axil subscribe at 30 Hz and
  vh_ind_fpm at 20 Hz, as in the desktop shaker (X-Plane caps these at
  the sim's frame rate); the rest use `xplane_client`'s default 10 Hz. Needs an
  `xplane_client` whose `register_numeric_listener` takes a rate.
- The YAML must not set `on_websocket_connect` / `on_websocket_disconnect`
  on `xplane_client`: each trigger drives one automation and the shaker
  uses both.
- Audio runs on its own task (core `audio_core`, default 1). ESPHome's loop
  task may share that core; check render times and underruns in the log.

## Remote (`shaker --remote`)

The component adds entities on the native API: a number per gain
("Gain <effect>"), "Master gain", "Resonance", "Resonance cut", a "Quiet" select, and
"Status", "Output level", "Gain reduction", "Clips" and "Render load"
(published every second). Numbers and quiet are kept in flash once changed,
so they override the YAML values after the first change.

"Solo" (one effect alone, or none), "Test" (off, tone, sweep, thump), "Test
tone Hz" and "Test sweep s" are live only and reset on reboot; "Test Hz"
reports the tone or sweep frequency playing. These are the engine's
calibration signals, as `shaker --test`: tone and sweep (15 → 120 Hz) play
at the ceiling with the limiters bypassed, thump is a touchdown thump every
2 s through the limiters. All play through a sim mute, and the device stops
a test when no API client is connected.

On the desktop (`pip install -e '.[remote]'`):

```sh
export SHAKER_API_KEY=...            # or --remote-key
shaker --remote shaker.local         # status line in the terminal
shaker --remote shaker.local --ui    # the panel: gains, settings, quiet, status
```

In the panel's Gains and Settings dialogs, changes apply live on the
device. Settings lists each effect's numeric settings (such as
`touchdown.fpm_full_scale`); only those in `shaker.yaml` have an entity on
the device, so add a setting there and reflash before tuning it. **Read
device** copies the device's values into the panel, **Save** writes the
panel's values to `config.yaml`, and **Send config.yaml** reloads the
config and sends every value to the device, which stores them.
