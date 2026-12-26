import time
from typing import Callable

from nicegui import run
from nicegui import ui

from ..core.fms import Waypoint
from ..core.grib import Winds
from ..core.plan import Plan
from ..core.types import MetarLookup
from ..fuel.model import alternate_fl
from ..planner.enroute import enroute_wind
from ..planner.enroute import route_points
from ..planner.generate import Generator
from ..route.divert import Divert
from ..ui.style import OVERRIDE_COLOUR
from .model import Alternate
from .model import alternates

# The alternates are found again this often, for weather changes, s
ALTERNATES_REFRESH_S = 300


class AlternatePanel:
    """ALTN on the fuel line: the alternate for the current plan, picked by
    hand or the nearest suitable one"""

    def __init__(
        self,
        plan: Plan,
        generator: Generator,
        divert: Divert,
        metar: MetarLookup,
        winds_aloft: Callable[[], Winds | None],
        on_change: Callable[[], None],
    ):
        self._plan = plan
        self._generator = generator
        self._divert = divert
        self._metar = metar
        self._winds_aloft = winds_aloft
        self._on_change = on_change
        # Suitable alternates for a destination, nearest first, the ICAO they
        # were found for, and the one picked in the alternate popup by plan
        # file, none following the nearest
        self._alternates: list[Alternate] = []
        self._found_for = None
        self._picks: dict[str, Alternate] = {}
        # When the alternates were last found, monotonic s
        self._found_at = 0.0
        self._line = None
        self._tip = None

    def build(self):
        # A click picks another alternate
        self._line = (
            ui.label("-").classes("cursor-pointer underline").on("click", self.show)
        )
        with self._line:
            self._tip = ui.tooltip("").style(
                "white-space: pre-line; font-size: 0.85rem"
            )

    async def refresh(self):
        """Find the alternates again when the destination changed or they
        are stale, as the weather decides which are suitable"""
        stale = time.monotonic() - self._found_at > ALTERNATES_REFRESH_S
        await self.update(force=stale)

    def alternate(self) -> Alternate | None:
        """The alternate picked for the current plan, else the nearest
        suitable one"""
        plan = self._plan.current
        if not plan or not plan.ADES:
            return None
        picked = self._picks.get(plan.file_path)
        if picked:
            return picked
        return self._alternates[0] if self._alternates else None

    def tailwind(self, altn: Alternate) -> float:
        """Average tailwind, kt, from the destination to altn at its cruise
        level from winds aloft; 0 without them"""
        winds = self._winds_aloft()
        dest = self._generator.airports.get(self._plan.current.ADES)
        there = self._generator.airports.get(altn.icao)
        if not winds or not dest or not there:
            return 0.0
        altitude = alternate_fl(altn.distance_nm) * 100
        path = [
            Waypoint(
                1,
                self._plan.current.ADES,
                dest["latitude"],
                dest["longitude"],
                altitude=altitude,
            ),
            Waypoint(
                1, altn.icao, there["latitude"], there["longitude"], altitude=altitude
            ),
        ]
        wind = enroute_wind(route_points(path, step=5), winds)
        return wind.component if wind else 0.0

    async def update(self, force: bool = False):
        """Suitable alternates for the destination, found again when it
        changes or force is set, as when the weather changes"""
        plan = self._plan.current
        if not plan:
            return
        if not plan.ADES:
            # A local flight has nothing to find alternates for
            self._found_for = None
            self._alternates = []
            self.update_line()
            self._on_change()
            return
        if not force and self._found_for == plan.ADES:
            return
        self._found_for = plan.ADES
        self._found_at = time.monotonic()
        found = await run.io_bound(
            alternates, self._divert, self._generator, plan.ADES, self._metar
        )
        if self._found_for == plan.ADES:
            self._alternates = found
        self.update_line()
        self._on_change()

    def update_line(self):
        """ALTN line: the alternate, marked when picked by hand; the tooltip
        gives its runway and autobrake at MLW"""
        altn = self.alternate()
        if altn is None:
            self._line.set_text("-")
            self._tip.set_text("No suitable alternate found")
            return
        picked = self._plan.current.file_path in self._picks
        self._line.set_text(altn.label)
        # Picked by hand, in the colour of other changes made in plan
        self._line.style(f"color: {OVERRIDE_COLOUR if picked else 'inherit'}")
        self._tip.set_text(
            f"{altn.full_label}\n{altn.runway} with {altn.brake} autobrake at MLW"
            + ("\nPicked by hand" if picked else "")
        )

    def show(self):
        """Pick the alternate from the suitable ones, or go back to the nearest"""
        plan = self._plan.current
        if not plan or not self._alternates:
            ui.notify("No suitable alternates found", type="warning")
            return
        options = {
            a.icao: f"{a.full_label} · {a.runway} {a.brake}" for a in self._alternates
        }
        current = self.alternate()

        def changed():
            self.update_line()
            self._on_change()

        def use():
            picked = next(a for a in self._alternates if a.icao == choice.value)
            if picked is self._alternates[0]:
                self._picks.pop(plan.file_path, None)
            else:
                self._picks[plan.file_path] = picked
            dialog.close()
            changed()

        def nearest():
            self._picks.pop(plan.file_path, None)
            dialog.close()
            changed()

        with (
            ui.dialog() as dialog,
            ui.card().classes("text-sm").style("min-width: 420px"),
        ):
            ui.label(f"Alternate for {plan.ADES}").classes("text-h6")
            choice = ui.select(
                options, value=current.icao if current else None
            ).classes("w-full")
            ui.label(
                "Airline airports 20 nm or more away, with a runway that stops the "
                "aircraft at MLW in their weather"
            ).classes("text-xs")
            with ui.row().classes("w-full justify-end gap-2"):
                ui.button("Use", on_click=use).props("dense")
                ui.button("Nearest", on_click=nearest).props("flat dense")
                ui.button("Close", on_click=dialog.close).props("flat dense")
        dialog.on("hide", dialog.delete)
        dialog.open()
