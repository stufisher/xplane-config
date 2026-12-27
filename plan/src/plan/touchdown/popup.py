import logging
from typing import Callable

from nicegui import ui

from ..approach.view import approach_live_html
from ..core.plan import Plan
from ..core.types import MetarLookup
from ..log.store import Gate
from ..log.store import Touchdown
from ..planner.generate import Generator
from ..planner.generate_view import planned_landing
from ..takeoff.airframe import a20n
from . import scoring
from .score import landing_detail_html
from .score import landing_html
from .touchdown import locate

logger = logging.getLogger(__name__)

# Seconds the landing popup stays up after touchdown
LANDING_POPUP_S = 30


class LandingScore:
    """The landing line under the route progress and its score popup, for
    the last landing compared with the one before"""

    def __init__(
        self,
        plan: Plan,
        generator: Generator,
        metar: MetarLookup,
        divert_icao: Callable[[], str | None],
        replay: Callable[[], None] | None = None,
        replay_saved: Callable[[], bool] | None = None,
    ):
        self._plan = plan
        self._generator = generator
        self._metar = metar
        self._divert_icao = divert_icao
        # Opens the last landing's replay
        self._replay = replay
        # Whether that replay is saved yet
        self._replay_saved = replay_saved
        self.last: Touchdown | None = None
        self.previous: Touchdown | None = None
        # Gates of the approach being flown, and of the last landing's
        self._gates: list[Gate] = []
        self.last_gates: list[Gate] = []
        # The line shows the approach being flown, not the last landing
        self._showing_approach = False
        self._row = None
        self._line = None

    def build(self):
        """Rate, g and touchdown point of the last landing, with arrows
        against the one before; the X hides it"""
        with ui.row().classes("w-full items-center no-wrap gap-1") as self._row:
            # Built by landing_html from escaped values
            self._line = (
                ui.html("", sanitize=False)
                .classes("text-xs cursor-pointer")
                # The score of the last landing, not the approach being flown
                .on("click", lambda: None if self._showing_approach else self.show())
            )
            self._line.tooltip("Score breakdown")
            ui.button(icon="close", on_click=self.hide).props(
                "flat round dense size=xs"
            ).tooltip("Hide; the landing stays in the runway popup")
        self._row.set_visibility(False)

    def on_gate(self, approach: int, gates: list[Gate]):
        """The approach being flown: the line shows each gate as it's passed,
        and after a go-around waits for the next approach's first gate"""
        self._gates = gates
        if gates or approach > 1:
            self._showing_approach = True
            self._line.set_content(approach_live_html(approach, gates))
            self._row.set_visibility(True)
        elif self._showing_approach:
            # A new flight
            self._showing_approach = False
            self._row.set_visibility(False)

    def on_touchdown(self, touchdown: Touchdown, track_true: float | None):
        """Show the landing, placed on a runway of the destination, diversion
        or nearest airport"""
        icaos = [
            self._divert_icao(),
            self._plan.current.ADES if self._plan.current else None,
            self._generator.nearest_airport(
                touchdown.lat, touchdown.lon, scheduled_only=False
            ),
        ]
        if track_true is not None:
            for icao in dict.fromkeys(i for i in icaos if i):
                if locate(
                    touchdown, icao, self._generator.runway_ends(icao), track_true
                ):
                    break
        if touchdown.runway:
            planned = planned_landing(
                self._generator,
                touchdown.icao,
                f"RW{touchdown.runway}",
                self._metar(touchdown.icao),
                self._plan.weight_kg or a20n.mlw,
                self._plan.landing_conf,
                self._plan.landing_vls,
            )
            if planned:
                touchdown.vapp = planned.speeds.vapp
                touchdown.headwind = planned.speeds.headwind
        touchdown.score = scoring.score(touchdown)
        self.previous, self.last = self.last, touchdown
        self.last_gates, self._gates = self._gates, []
        self._showing_approach = False
        logger.info(f"Landing: {scoring.text(touchdown)}")
        self._line.set_content(landing_html(touchdown, self.previous, self.last_gates))
        self._row.set_visibility(True)
        self.show(close_after=LANDING_POPUP_S)

    def show(self, close_after: float | None = None):
        """Score breakdown of the last landing; close_after closes it on its
        own after that many seconds"""
        touchdown = self.last
        if touchdown is None:
            return
        # Called from the dataref callback too, outside any UI context
        with self._row:
            with ui.dialog() as dialog, ui.card().classes("text-sm"):
                ui.label("Landing").classes("text-h6")
                # Built by landing_detail_html from escaped values
                ui.html(
                    landing_detail_html(touchdown, self.previous, self.last_gates),
                    sanitize=False,
                )
                with ui.row().classes("w-full justify-end"):
                    if self._replay:
                        replay = ui.button(
                            "Replay", icon="3d_rotation", on_click=self._replay
                        ).props("flat")
                        if self._replay_saved:
                            # Greyed out until the rollout ends and the replay is
                            # saved, then pulsing if that happens while it's open
                            replay.tooltip("Saved once the rollout ends")
                            replay.set_enabled(self._replay_saved())

                            def refresh():
                                saved = self._replay_saved()
                                if saved and not replay.enabled:
                                    replay.classes("animate-pulse").props(
                                        "color=primary"
                                    )
                                replay.set_enabled(saved)

                            ui.timer(1, refresh)
                    ui.button("Close", on_click=dialog.close).props("flat")
                if close_after:
                    ui.timer(close_after, dialog.close, once=True)
            dialog.on("hide", dialog.delete)
            dialog.open()

    def hide(self):
        """Hide the landing line; the landing is kept for the runway popup
        and the next landing's comparison"""
        self._row.set_visibility(False)
