# shaker

Tactile bass shaker driver for the ToLiss A320 in X-Plane 12. It subscribes
to datarefs over UDP, mostly ToLiss's own `AirbusFBW/fmod/*` sound drivers,
synthesizes low-frequency effects in real time and plays them into a bass
shaker.

Effects: ground roll, runway joints, touchdown, engines (spool, start,
reverse, APU), takeoff shove, PTU, brakes, gear, flaps and slats, spoilers,
speedbrake and flap buffet, airflow, airframe shake and turbulence, and the
heave of flap extension and rotation.

It runs two ways:

- **Desktop**: a Python process playing through an audio interface output
  into an amp and the shaker.
- **ESP32**: an ESPHome component on a pHAT DAC, driven by `xplane_client`.
  See [esphome/README.md](esphome/README.md).

Both run the C++ engine in `engine/`.

## Hardware

```
shaker output ──▶ AIYIMA A07 MAX (mono mode, left) ──▶ XCITE XBS100-4
```

## Install (desktop)

```sh
pip install -e .                # add [ui] for the web panel, [remote] for --remote
pip install ./engine            # the C++ audio engine
```

Building the engine is covered in [engine/README.md](engine/README.md).

## Configure

`config.yaml` holds the output device, the X-Plane host, the resonance,
filters, limiter and a gain per effect (0 disables one).

```yaml
device: "<audio interface>"   # substring of the output device name
channel: 2                    # 0-based device channel feeding the amp
output_mode: all_channels     # or channel_map (CoreAudio)
xplane: { host: null, port: 49000, stale_s: 2 }   # null = find the sim by its beacon
```

`shaker --list-devices` prints the device names.

## Run

```sh
shaker                          # follow X-Plane and play
shaker --ui                     # plus a web panel: status, live gains and settings, calibration
shaker --test sweep             # 15 → 120 Hz sweep; put the strongest Hz in resonance_hz
shaker --test tone [--hz 40]    # steady tone
shaker --test thump             # a touchdown thump every 2 s
shaker --quiet auto             # silence the engine rumble in climb and cruise
shaker --remote shaker.local    # follow and tune the ESP32 shaker
```

Captures for working without the sim:

```sh
shaker --log out.csv            # record every subscribed dataref
shaker --summarize out.csv      # per-dataref ranges and rates
shaker --replay out.csv         # play a capture in place of X-Plane (--loop, --wav out.wav)
shaker --timeline out.csv       # write out_timeline.txt: state changes and edges
shaker --remote shaker.local --replay out.csv   # play a capture to the ESP32 as a mock X-Plane
```

With `--remote`, `--replay` sends X-Plane's beacon and answers the device's
UDP subscriptions, so X-Plane must not be running. A device still following
the sim looks for a beacon again after 30 s without data, or on reboot. Add
`--ui` for the scrub bar and pause.

Example captures are in `capture/`.
