import argparse
import asyncio
import importlib.util
import logging
import math
import sys
import time
from pathlib import Path

from . import config as config_mod
from . import drefs
from .engine import DeviceError
from .engine import Output
from .engine import list_output_devices
from .log import CsvSource
from .log import replay
from .log import run_log
from .log import summarize
from .log import timeline
from .log import write_status
from .params import Params
from .udp import UDP

logger = logging.getLogger("shaker")


def _db(x: float) -> str:
    return f"{20 * math.log10(x):6.1f}" if x > 1e-6 else "  -inf"


def status_line(output: Output, extra: str = "") -> str:
    e = output.engine
    return (
        f"{extra}out {_db(e.out_rms)} dBFS  GR {e.chain.gain_reduction_db:5.1f} dB  "
        f"clips {e.chain.clips}  underruns {e.underruns}  errors {e.errors}"
    )


def run_test(config, kind: str, hz: float | None):
    output = Output(config)
    engine = output.engine
    if kind == "tone":
        hz = hz or config.resonance_hz
        print(f"Tone {hz:.1f} Hz at the ceiling. Ctrl-C to stop.")
    elif kind == "sweep":
        print("Sweep 15 → 120 Hz over 30 s. Ctrl-C to stop.")
    else:
        print("Touchdown thump every 2 s. Ctrl-C to stop.")
    engine.start_test(kind, hz)
    print(
        f"Device: {output.device['name']}  channel {config.channel}  {output.fs:.0f} Hz"
    )
    output.start()
    try:
        # A sweep ends by itself
        while engine.test is not None:
            time.sleep(1)
            extra = f"{engine.test_hz:6.1f} Hz  " if kind == "sweep" else ""
            write_status(status_line(output, extra))
    except KeyboardInterrupt:
        pass
    finally:
        output.stop()
        sys.stderr.write("\n")
    _report_error(output)


def _report_error(output: Output):
    if output.engine.last_error is not None:
        logger.error(
            f"Audio callback failed {output.engine.errors}x: {output.engine.last_error!r}"
        )


async def run_shaker(
    config, on_start=None, replay_csv: Path | None = None, loop: bool = False
):
    """Run until cancelled, or until a replayed capture ends; on_start(output,
    params, source) once audio runs. replay_csv plays a --log capture in real
    time in place of X-Plane."""
    output = Output(config)
    engine = output.engine
    params = Params(config, engine)

    def publish():
        engine.set_params(params.snapshot())
        engine.set_muted(params.muted)

    def on_changed(changed: dict):
        events = params.update(changed, time.monotonic())
        publish()
        for event in events:
            engine.push(event)

    def on_online_change(online: bool):
        params.set_online(online)
        publish()

    callbacks = dict(
        on_drefs_changed=on_changed,
        on_online=lambda: on_online_change(True),
        on_offline=lambda: on_online_change(False),
    )
    if replay_csv is not None:

        def on_reset():
            params.reset()
            publish()

        udp = CsvSource(replay_csv, loop=loop, on_reset=on_reset, **callbacks)
        print(
            f"Replaying {replay_csv.name}: {udp.duration:.0f} s{', looping' if loop else ''}"
        )
    else:
        udp = UDP(
            host=config.xplane.host,
            port=config.xplane.port,
            stale_s=config.xplane.stale_s,
            **callbacks,
        )
    udp.set_subscribed_drefs(drefs.RUN_KEYS)
    publish()
    print(
        f"Device: {output.device['name']}  channel {config.channel}  {output.fs:.0f} Hz"
    )
    output.start()
    if on_start is not None:
        on_start(output, params, udp)
    client = asyncio.create_task(udp.socket_client())
    try:
        while not client.done():
            await asyncio.sleep(1)
            reasons = params.mute_reasons
            state = f"muted ({', '.join(reasons)})" if reasons else "live"
            if params.quiet and not reasons:
                state += ", quiet"
            flight = None
            if replay_csv is not None:
                state = f"{udp.t:5.0f} s {state}"
                flight = udp.flight()
            write_status(status_line(output, f"{state:<32}"), flight)
    finally:
        client.cancel()
        await udp.shutdown()
        output.stop()
        sys.stderr.write("\n")
        _report_error(output)


def run():
    parser = argparse.ArgumentParser(
        description="Bass shaker driver for the ToLiss A320"
    )
    parser.add_argument(
        "--config", type=Path, help="config.yaml (default: next to the package)"
    )
    parser.add_argument(
        "--list-devices", action="store_true", help="list output devices"
    )
    parser.add_argument(
        "--test", choices=["tone", "sweep", "thump"], help="calibration signal"
    )
    parser.add_argument(
        "--hz", type=float, help="frequency for --test tone (default resonance_hz)"
    )
    parser.add_argument(
        "--log",
        type=Path,
        metavar="CSV",
        help="capture every subscribed dataref to CSV",
    )
    parser.add_argument(
        "--summarize", type=Path, metavar="CSV", help="per-key stats of a --log capture"
    )
    parser.add_argument(
        "--replay",
        type=Path,
        metavar="CSV",
        help="play a --log capture in real time in place of X-Plane (to a WAV with --wav; "
        "with --remote, to the device as a mock X-Plane)",
    )
    parser.add_argument("--wav", type=Path, help="render --replay offline to this WAV")
    parser.add_argument("--loop", action="store_true", help="repeat --replay")
    parser.add_argument(
        "--timeline",
        type=Path,
        nargs="+",
        metavar="CSV",
        help="write <capture>_timeline.txt next to each capture",
    )
    parser.add_argument(
        "--step", type=float, default=2.0, help="table step for --timeline, s"
    )
    parser.add_argument(
        "--host", help="X-Plane host (default: config, else its beacon)"
    )
    parser.add_argument(
        "--quiet",
        choices=config_mod.QUIET_MODES,
        help="engine rumble: on silences it, auto in climb and cruise (default: config)",
    )
    parser.add_argument(
        "--remote",
        metavar="HOST",
        help="follow and tune an ESP32 shaker over its API (with --ui: in the panel)",
    )
    parser.add_argument(
        "--remote-key", help="its API encryption key (default: $SHAKER_API_KEY)"
    )
    parser.add_argument(
        "--ui", action="store_true", help="run with a status and gains web panel"
    )
    parser.add_argument(
        "--ui-host",
        default="127.0.0.1",
        help="panel listen address (0.0.0.0 for the LAN)",
    )
    parser.add_argument("--ui-port", type=int, default=8090, help="panel port")
    parser.add_argument("-v", "--verbose", action="store_true")
    args = parser.parse_args()

    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )

    if args.list_devices:
        print("\n".join(list_output_devices()))
        return

    if args.timeline:
        for csv_path in args.timeline:
            out = csv_path.with_name(csv_path.stem + "_timeline.txt")
            out.write_text("\n".join(timeline(csv_path, args.step)) + "\n")
            print(f"Wrote {out}")
        return
    if args.summarize:
        print("\n".join(summarize(args.summarize)))
        return
    # The remote connection runs as a background task, so a missing package would only show as "offline"
    if args.remote and importlib.util.find_spec("aioesphomeapi") is None:
        sys.exit("--remote needs aioesphomeapi: pip install -e '.[remote]'")

    try:
        config = config_mod.load(args.config)
    except config_mod.ConfigError as e:
        sys.exit(f"Config error: {e}")
    if args.host:
        config.xplane.host = args.host
    if args.quiet:
        config.quiet = args.quiet

    try:
        if args.replay and args.wav:
            stats = replay(config, args.replay, args.wav)
            print(
                f"Wrote {args.wav}: {stats['seconds']:.1f} s  peak {_db(stats['peak'])} dBFS  "
                f"rms {_db(stats['rms'])} dBFS  clips {stats['clips']}"
            )
        elif args.log:
            asyncio.run(run_log(config, args.log))
        elif args.test:
            run_test(config, args.test, args.hz)
        elif args.ui:
            from .ui import run_ui

            run_ui(
                config,
                args.config,
                args.ui_host,
                args.ui_port,
                args.replay,
                args.loop,
                args.remote,
                args.remote_key,
            )
        elif args.remote:
            from .remote import run_remote

            asyncio.run(
                run_remote(
                    config,
                    args.remote,
                    args.remote_key,
                    replay_csv=args.replay,
                    loop=args.loop,
                )
            )
        else:
            asyncio.run(run_shaker(config, replay_csv=args.replay, loop=args.loop))
    except KeyboardInterrupt:
        pass
    except DeviceError as e:
        sys.exit(str(e))


if __name__ == "__main__":
    run()
