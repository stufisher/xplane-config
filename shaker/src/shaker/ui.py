"""Status panel and live gain tuning in the browser (`shaker --ui`)"""

import asyncio
import logging
import math
import time
from pathlib import Path

from nicegui import app
from nicegui import ui

from . import config as config_mod
from .config import Config

logger = logging.getLogger(__name__)

# ECAM-style panel colours
ECAM_CYAN = "#00e5ff"
PRIMARY_COLOUR = "#00838f"
GOOD, FAIR, BAD = "#4caf50", "#ffc107", "#f44336"

# Output level bar range
FLOOR_DB = -60.0
# A thump shows as "last" for this long
THUMP_SHOW_S = 10.0


def _db(x: float) -> float:
    return 20 * math.log10(x) if x > 1e-6 else -math.inf


class Panel:
    def __init__(self, config: Config, config_path: Path | None, remote: bool = False):
        self.config = config
        self.config_path = config_path
        # Tuning an ESP32 shaker over its API
        self.remote = remote
        # Sliders moved by a read or load, not by hand: nothing to send
        self._syncing = False
        # The last sound to start, once it stopped: (effect, monotonic time seen stopped)
        self._sound_stopped: tuple[str, float] | None = None
        self.output = None
        self.params = None
        self.udp = None
        # Gains, settings, resonance and its cut as loaded or last saved
        self.saved = self._state()
        # Frequencies marked during a sweep
        self.marks: list[float] = []

    def attach(self, output, params, udp):
        self.output, self.params, self.udp = output, params, udp

    def _gains(self) -> dict[str, float]:
        # Config order; thump-only gains (touchdown, gear_lock…) included
        gains = {"master": self.config.master_gain}
        for name in self.config.effects:
            gains[name] = float(self.config.effect(name)["gain"])
        return gains

    def _values(self) -> dict[str, float]:
        """What the dialogs edit: gains by effect, settings as effect.key"""
        return {**self._gains(), **self.config.settings()}

    def _state(self) -> dict[str, float]:
        return {
            **self._values(),
            "resonance_hz": self.config.resonance_hz,
            "resonance_cut_db": self.config.resonance_cut_db,
        }

    @property
    def unsaved(self) -> bool:
        return self._state() != self.saved

    def set_gain(self, name: str, value: float):
        if self.output is None or self._syncing:
            return
        if name == "master":
            self.output.engine.set_master_gain(value)
        else:
            self.output.engine.set_gain(name, value)

    def set_setting(self, name: str, value: float | None):
        if self.output is None or self._syncing or value is None:
            return
        if not self.output.engine.set_setting(name, float(value)):
            where = "device has no entity" if self.remote else "engine doesn't have it"
            ui.notify(f"{name} not applied: the {where}", type="warning")

    def _set(self, name: str, value: float):
        if "." in name:
            self.set_setting(name, value)
        else:
            self.set_gain(name, value)

    def save(self):
        missing = config_mod.save_gains(self.config, self.config_path)
        self.saved = self._state()
        if missing:
            ui.notify(
                f"Saved; no line in the config for: {', '.join(missing)}",
                type="warning",
            )
        else:
            ui.notify("Saved to the config")

    @property
    def solo(self) -> str | None:
        """Effect playing alone, or None; not saved"""
        return self.engine.solo if self.engine is not None else None

    def set_solo(self, name: str | None):
        """Play one effect alone, None for all; gains are left as they are"""
        if self.engine is not None:
            self.engine.solo = name

    def _show(self, sliders: dict):
        """Sliders and fields to the config's values, without sending them"""
        self._syncing = True
        try:
            for name, value in self._values().items():
                if name in sliders:
                    sliders[name].value = value
        finally:
            self._syncing = False

    def read_device(self, sliders: dict):
        """The device's values into the panel (Save then writes them to the config)"""
        if self.udp is None or not self.udp.connected:
            ui.notify("Device not connected", type="warning")
            return
        if not self.udp.read_into(self.config):
            ui.notify("No values from the device yet", type="warning")
            return
        self._show(sliders)
        ui.notify("Read from the device; Save to keep them in the config")

    def send_config(self, sliders: dict):
        """config.yaml as saved into the panel and onto the device, which stores them"""
        if self.udp is None or not self.udp.connected:
            ui.notify("Device not connected", type="warning")
            return
        saved = config_mod.load(self.config_path)
        self.config.master_gain = saved.master_gain
        self.config.resonance_hz = saved.resonance_hz
        self.config.resonance_cut_db = saved.resonance_cut_db
        for name in saved.effects:
            self.config.effects.setdefault(name, {})["gain"] = float(
                saved.effect(name)["gain"]
            )
        for name, value in saved.settings().items():
            self.config.set_setting(name, value)
        missing = self.udp.send_config(self.config)
        self.saved = self._state()
        self._show(sliders)
        if missing:
            ui.notify(
                f"Sent; the device has no entity for: {', '.join(missing)} "
                "(add them to shaker.yaml and reflash)",
                type="warning",
            )
        else:
            ui.notify("Sent config.yaml to the device")

    def revert(self, sliders: dict):
        for name, widget in sliders.items():
            self._set(name, self.saved[name])
            self._syncing = True
            try:
                widget.value = self.saved[name]
            finally:
                self._syncing = False

    def set_quiet(self, mode: str):
        """Quiet off / on / auto, applied at once; not saved to the config"""
        if self.params is None:
            return
        self.params.quiet_mode = self.config.quiet = mode
        self.output.engine.set_params(self.params.snapshot())

    # Calibration

    @property
    def engine(self):
        return self.output.engine if self.output is not None else None

    def start_test(self, kind: str, hz: float | None = None, duration_s: float = 30.0):
        if self.engine is None:
            return
        if kind == "sweep":
            self.marks = []
        self.engine.start_test(kind, hz, duration_s)

    def stop_test(self):
        if self.engine is not None:
            self.engine.stop_test()

    def test_text(self) -> str | None:
        test = self.engine.test if self.engine is not None else None
        if test in ("tone", "sweep"):
            return f"{test} {self.engine.test_hz:.1f} Hz"
        if test == "thump":
            return "thump every 2 s"
        return None

    def mark(self):
        if self.engine is not None and self.engine.test == "sweep":
            self.marks.append(round(self.engine.test_hz, 1))

    def use_resonance(self, hz: float):
        self.engine.set_resonance(hz)
        ui.notify(f"Resonance cut moved to {hz:.1f} Hz; Save to keep it")

    def set_resonance_cut(self, db: float | None):
        if (
            self.engine is None
            or db is None
            or float(db) == self.config.resonance_cut_db
        ):
            return
        self.engine.set_resonance_cut(float(db))

    def status(self) -> dict:
        if self.output is None:
            return {"ready": False}
        engine = self.output.engine
        address = self.udp.address
        last = engine.last_thump
        thump = None
        if last is not None and time.monotonic() - last[0] < THUMP_SHOW_S:
            thump = f"{last[1] or 'test'} {last[2]:.2f}, {time.monotonic() - last[0]:.0f} s ago"
        return {
            "ready": True,
            "online": self.params.online,
            "address": f"{address[0]}:{address[1]}"
            if address
            else "searching (beacon)",
            "replay_t": getattr(self.udp, "t", None),
            "reasons": self.params.mute_reasons,
            "quiet": self.params.quiet,
            "solo": self.solo,
            "out_db": _db(engine.out_rms),
            "gr_db": engine.chain.gain_reduction_db,
            "clips": engine.chain.clips,
            "underruns": engine.underruns,
            "thump": thump,
            "sound": self._sound_text(engine),
            "test": self.test_text(),
        }

    def _sound_text(self, engine) -> str | None:
        """The last continuous sound to start: playing, or how long since it stopped"""
        last = getattr(engine, "last_sound", None)
        if last is None:
            return None
        name = last[1].replace("_", " ")
        now = time.monotonic()
        if last[1] in engine.sounding:
            self._sound_stopped = None
            return f"{name}, playing"
        if self._sound_stopped is None or self._sound_stopped[0] != last[1]:
            self._sound_stopped = (last[1], now)
        ago = now - self._sound_stopped[1]
        return f"{name}, stopped {ago:.0f} s ago" if ago < THUMP_SHOW_S else None

    def page(self):
        ui.page_title("Shaker")
        ui.dark_mode().enable()
        ui.colors(primary=PRIMARY_COLOUR, secondary=ECAM_CYAN)
        with ui.card().classes("w-96"):
            with ui.row().classes("w-full items-center justify-between"):
                ui.label("Bass shaker").classes("text-h6")
                with ui.row().classes("gap-1"):
                    ui.button(
                        "Calibrate",
                        icon="graphic_eq",
                        on_click=lambda: self.calibrate_dialog().open(),
                    ).props("dense")
                    ui.button(
                        "Gains",
                        icon="tune",
                        on_click=lambda: self.gains_dialog().open(),
                    ).props("dense")
                    ui.button(
                        "Settings",
                        icon="settings",
                        on_click=lambda: self.settings_dialog().open(),
                    ).props("dense")
            sim = ui.label()
            state = ui.label().classes("text-subtitle1")
            with ui.row().classes("w-full items-center"):
                ui.label("Quiet engines")
                quiet = ui.toggle(
                    {"off": "Off", "on": "On", "auto": "Auto"},
                    value=self.config.quiet,
                    on_change=lambda e: self.set_quiet(e.value),
                ).props("dense")
            ui.label("Output").classes("text-caption")
            level = ui.linear_progress(value=0, show_value=False).props(
                "size=12px instant-feedback color=secondary"
            )
            out = ui.label().classes("text-caption")
            limiter = ui.label()
            faults = ui.label()
            thump = ui.label()
            sound = ui.label()
            # Replay: scrub bar; seeks on release, follows playback otherwise
            scrub = position = None
            replay = self.udp
            if replay is not None and hasattr(replay, "seek"):
                dragging = [False]

                def on_pan(e):
                    dragging[0] = e.args == "start"

                with ui.row().classes("w-full items-center no-wrap"):
                    ui.button(
                        icon="replay_5", on_click=lambda: replay.seek(replay.t - 5)
                    ).props("flat dense round").tooltip("Back 5 s")
                    pause = (
                        ui.button(icon="pause", on_click=replay.toggle_pause)
                        .props("flat dense round")
                        .tooltip("Pause / play")
                    )
                    scrub = (
                        ui.slider(
                            min=0, max=round(replay.duration, 1), step=0.5, value=0
                        )
                        .props("color=secondary")
                        .classes("grow")
                    )
                    scrub.on("pan", on_pan)
                    scrub.on("change", lambda e: replay.seek(float(e.args)))
                    position = ui.label().classes("text-caption")
                flight = ui.label().classes("text-caption")

        def refresh():
            st = self.status()
            if not st["ready"]:
                state.text = "Audio not running (see terminal)"
                return
            source = "Device" if self.remote else "X-Plane"
            sim.text = (
                f"{source}: {'online' if st['online'] else 'offline'} · {st['address']}"
            )
            # The device's own quiet mode, once it reports it
            if self.params.quiet_mode != quiet.value:
                quiet.value = self.params.quiet_mode
            if st["replay_t"] is not None:
                sim.text += f" · {st['replay_t']:.0f} s"
            sim.style(f"color: {GOOD if st['online'] else FAIR}")
            if st["test"]:
                state.text = f"Calibrating: {st['test']}"
                state.style(f"color: {ECAM_CYAN}")
            elif st["reasons"]:
                state.text = f"Muted ({', '.join(st['reasons'])})"
                state.style(f"color: {FAIR}")
            else:
                state.text = (
                    "Live"
                    + (", engines quiet" if st["quiet"] else "")
                    + (f", solo {st['solo'].replace('_', ' ')}" if st["solo"] else "")
                )
                state.style(f"color: {GOOD}")
            frac = (
                0.0
                if st["out_db"] == -math.inf
                else (st["out_db"] - FLOOR_DB) / -FLOOR_DB
            )
            level.value = min(max(frac, 0.0), 1.0)
            out.text = (
                "silent" if st["out_db"] == -math.inf else f"{st['out_db']:.1f} dBFS"
            )
            limiter.text = f"Limiter: {st['gr_db']:.1f} dB gain reduction"
            faults.text = f"Clips {st['clips']} · underruns {st['underruns']}"
            faults.style(
                f"color: {BAD}" if st["clips"] or st["underruns"] else "color: inherit"
            )
            thump.text = f"Last thump: {st['thump'] or '—'}"
            sound.text = f"Last sound: {st['sound'] or '—'}"
            if scrub is not None:
                if not dragging[0]:
                    scrub.value = round(replay.t, 1)
                position.text = f"{replay.t:.0f} / {replay.duration:.0f} s"
                flight.text = replay.flight() or "—"
                pause.props(f"icon={'play_arrow' if replay.paused else 'pause'}")

        refresh()
        ui.timer(0.5, refresh)

    def gains_dialog(self) -> ui.dialog:
        sliders: dict[str, ui.slider] = {}
        solos: dict[str, ui.button] = {}

        def show_solo():
            for n, b in solos.items():
                b.props(f"color={'secondary' if self.solo == n else 'grey'}")

        def toggle_solo(name: str):
            self.set_solo(None if self.solo == name else name)
            show_solo()

        with ui.dialog() as dialog, ui.card().classes("w-[30rem]"):
            ui.label("Gains").classes("text-h6")
            ui.label(
                "Changes apply live; Save writes them to the config."
                + (
                    " Read device takes the device's values; Send config.yaml loads the config "
                    "and stores it on the device."
                    if self.remote
                    else ""
                )
                + " The ear button plays one effect alone."
            ).classes("text-caption")
            with ui.scroll_area().classes("h-96 w-full"):
                with ui.grid(columns="9rem 1fr 3rem 2rem").classes(
                    "w-full items-center gap-x-2 gap-y-0"
                ):
                    for name, value in self._gains().items():
                        ui.label(name.replace("_", " ")).classes(
                            "font-bold" if name == "master" else ""
                        )
                        top = 1.0 if name == "master" else config_mod.EFFECT_GAIN_MAX
                        slider = ui.slider(
                            min=0,
                            max=top,
                            step=0.05,
                            value=value,
                            on_change=lambda e, n=name: self.set_gain(
                                n, float(e.value)
                            ),
                        )
                        ui.label().bind_text_from(slider, "value", lambda v: f"{v:.2f}")
                        sliders[name] = slider
                        # Solo: play just this effect
                        if name == "master":
                            ui.label()
                        else:
                            solos[name] = (
                                ui.button(
                                    icon="hearing",
                                    on_click=lambda n=name: toggle_solo(n),
                                )
                                .props("flat dense round size=sm")
                                .tooltip("Solo")
                            )
                show_solo()
            with ui.row().classes("w-full justify-end"):
                if self.remote:
                    ui.button(
                        "Read device",
                        icon="download",
                        on_click=lambda: self.read_device(sliders),
                    ).props("flat")
                    ui.button(
                        "Send config.yaml",
                        icon="upload",
                        on_click=lambda: self.send_config(sliders),
                    ).props("flat")
                ui.button("Revert", on_click=lambda: self.revert(sliders)).props("flat")
                ui.button("Save", on_click=self.save)
                ui.button("Close", on_click=dialog.close).props("flat")
        dialog.on("hide", dialog.delete)
        return dialog

    def settings_dialog(self) -> ui.dialog:
        """Each effect's numeric settings from the config, applied live"""
        fields: dict[str, ui.number] = {}
        with ui.dialog() as dialog, ui.card().classes("w-[30rem]"):
            ui.label("Settings").classes("text-h6")
            ui.label(
                "Effect settings from the config; changes apply live, Save writes them to the "
                "config. Only settings already in the config are listed."
                + (
                    " Read device takes the device's values; Send config.yaml loads the config "
                    "and stores it on the device."
                    if self.remote
                    else ""
                )
            ).classes("text-caption")
            with ui.scroll_area().classes("h-96 w-full"):
                effect = None
                for name, value in self.config.settings().items():
                    group, key = name.split(".", 1)
                    if group != effect:
                        effect = group
                        ui.label(group.replace("_", " ")).classes("font-bold mt-2")
                    with ui.row().classes("w-full items-center no-wrap"):
                        ui.label(key.replace("_", " ")).classes("w-48")
                        fields[name] = (
                            ui.number(
                                value=value,
                                min=0,
                                step=0.01,
                                format="%g",
                                on_change=lambda e, n=name: self.set_setting(
                                    n, e.value
                                ),
                            )
                            .props("dense debounce=400")
                            .classes("w-32")
                        )
            with ui.row().classes("w-full justify-end"):
                if self.remote:
                    ui.button(
                        "Read device",
                        icon="download",
                        on_click=lambda: self.read_device(fields),
                    ).props("flat")
                    ui.button(
                        "Send config.yaml",
                        icon="upload",
                        on_click=lambda: self.send_config(fields),
                    ).props("flat")
                ui.button("Revert", on_click=lambda: self.revert(fields)).props("flat")
                ui.button("Save", on_click=self.save)
                ui.button("Close", on_click=dialog.close).props("flat")
        dialog.on("hide", dialog.delete)
        return dialog

    def calibrate_dialog(self) -> ui.dialog:
        with ui.dialog() as dialog, ui.card().classes("w-[28rem]"):
            ui.label("Calibrate").classes("text-h6")
            ui.label(
                "Tone and sweep play at the ceiling with the limiters bypassed, even while "
                "the sim is muted."
                + (
                    " The device stops them when the panel disconnects; "
                    "marks lag the sweep by a fraction of a second."
                    if self.remote
                    else ""
                )
                + " Start with the amp low."
            ).classes("text-caption")
            with ui.row().classes("w-full items-center"):
                hz = ui.number(
                    "Tone Hz",
                    value=self.config.resonance_hz,
                    min=10,
                    max=120,
                    step=0.1,
                    format="%.1f",
                ).classes("w-28")
                ui.button(
                    "Tone",
                    on_click=lambda: self.start_test(
                        "tone", float(hz.value or 0) or None
                    ),
                )
            with ui.row().classes("w-full items-center"):
                duration = ui.select(
                    {30: "30 s", 60: "60 s", 120: "120 s"},
                    value=60,
                    label="Sweep 15 → 120 Hz",
                ).classes("w-36")
                ui.button(
                    "Sweep",
                    on_click=lambda: self.start_test(
                        "sweep", duration_s=float(duration.value)
                    ),
                )
                ui.button("Mark", icon="push_pin", on_click=self.mark).props("outline")
            with ui.row().classes("w-full items-center"):
                ui.button("Thump", on_click=lambda: self.start_test("thump"))
                ui.label("touchdown thump every 2 s, through the limiters").classes(
                    "text-caption"
                )
            now = ui.label().classes("text-subtitle1").style(f"color: {ECAM_CYAN}")
            ui.label(
                "Marked during the sweep (tap one to move the resonance cut there):"
            ).classes("text-caption")
            marks = ui.row().classes("gap-1")
            with ui.row().classes("w-full items-center"):
                resonance = ui.label().classes("text-caption")
                # 0 dB turns the cut off
                cut = ui.number(
                    "Cut dB",
                    value=self.config.resonance_cut_db,
                    min=-12,
                    max=0,
                    step=0.5,
                    format="%.1f",
                    on_change=lambda e: self.set_resonance_cut(e.value),
                ).classes("w-24")
            with ui.row().classes("w-full justify-end"):
                ui.button("Stop", icon="stop", on_click=self.stop_test).props(
                    "color=negative"
                )
                ui.button("Save", on_click=self.save)
                ui.button("Close", on_click=dialog.close).props("flat")
        shown: list[float] = []

        def refresh():
            now.text = self.test_text() or "Stopped"
            resonance.text = f"Resonance cut at {self.config.resonance_hz:.1f} Hz" + (
                " (unsaved)" if self.unsaved else ""
            )
            if cut.value != self.config.resonance_cut_db:
                cut.value = self.config.resonance_cut_db
            if shown != self.marks:
                shown[:] = self.marks
                marks.clear()
                with marks:
                    for f in self.marks:
                        ui.chip(
                            f"{f:.1f} Hz", on_click=lambda f=f: self.use_resonance(f)
                        ).props("clickable")

        refresh()
        timer = ui.timer(0.2, refresh)

        def closed():
            self.stop_test()
            timer.cancel()
            dialog.delete()

        dialog.on("hide", closed)
        return dialog


def run_ui(
    config: Config,
    config_path: Path | None,
    host: str,
    port: int,
    replay_csv: Path | None = None,
    loop: bool = False,
    remote: str | None = None,
    remote_key: str | None = None,
):
    """remote: an ESP32 shaker's host, tuned over its API instead of running here"""
    from .cli import run_shaker
    from .remote import run_remote

    panel = Panel(config, config_path, remote=remote is not None)
    task: asyncio.Task | None = None

    def finished(t: asyncio.Task):
        if not t.cancelled() and t.exception() is not None:
            logger.error(f"Shaker stopped: {t.exception()!r}")

    async def start():
        nonlocal task
        if remote is not None:
            task = asyncio.create_task(
                run_remote(
                    config,
                    remote,
                    remote_key,
                    on_start=panel.attach,
                    replay_csv=replay_csv,
                    loop=loop,
                )
            )
        else:
            task = asyncio.create_task(
                run_shaker(
                    config, on_start=panel.attach, replay_csv=replay_csv, loop=loop
                )
            )
        task.add_done_callback(finished)

    async def stop():
        if task is not None:
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass

    app.on_startup(start)
    app.on_shutdown(stop)
    ui.page("/")(panel.page)
    logger.info(f"Panel on http://{host}:{port}")
    ui.run(host=host, port=port, reload=False, show=False, title="Shaker", favicon="📳")
