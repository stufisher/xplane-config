from typing import TYPE_CHECKING
from typing import Awaitable
from typing import Callable

from nicegui import ui

from ..checklist.checks import arrival_landing
from ..core.fms import FMSPlan
from ..core.plan import Plan
from ..core.types import MetarLookup
from ..core.weather import metar_wind
from ..planner.generate import Generator
from ..planner.generate_view import BRAKE_COLOURS
from ..planner.generate_view import CHANGE_COLOUR
from ..planner.generate_view import approach_colour
from ..planner.generate_view import approach_tip
from ..planner.generate_view import landing_text
from ..planner.generate_view import wind_tip
from ..route.divert import DivertTarget
from ..ui.style import DIVERT_COLOUR
from ..ui.style import OVERRIDE_COLOUR
from ..ui.text import arrival_fields
from ..ui.text import plan_detail

if TYPE_CHECKING:
    from .in_use import RouteInUse


class RouteLines:
    """DEP and ARR lines: runways, procedures and approach, with the
    runways red when the wind favours another"""

    def __init__(
        self,
        plan: Plan,
        generator: Generator,
        in_use: "RouteInUse",
        metar: MetarLookup,
        divert_target: Callable[[], DivertTarget | None],
        on_departure: Callable[[], Awaitable[None]],
        on_approach: Callable[[], Awaitable[None]],
        on_arrival: Callable[[], None],
        on_depart_here: Callable[[], Awaitable[None]],
        on_airport: Callable[[str], Awaitable[None]],
        on_procedure: Callable[[str], Awaitable[None]],
    ):
        self._plan = plan
        self._generator = generator
        self._in_use = in_use
        self._metar = metar
        self._divert_target = divert_target
        self._on_departure = on_departure
        self._on_approach = on_approach
        self._on_arrival = on_arrival
        self._on_depart_here = on_depart_here
        # Opens an airport's chart
        self._on_airport = on_airport
        # Opens the chart of the route's "SID" or "STAR"
        self._on_procedure = on_procedure
        self._dep_link = None
        self._dep_rwy = None
        self._dep_tip = None
        self._sid = None
        self._dep_changed = None
        self._dep_changed_tip = None
        self._arr_link = None
        self._arr = None
        self._arr_dot = None
        self._app = None
        self._app_tip = None
        self._des_rwy = None
        self._brake = None
        self._brake_tip = None
        self._arr_end = None
        self._arr_changed = None
        self._arr_changed_tip = None

    def build(self):
        with ui.column().classes("flex-1 min-w-0 gap-0").style("font-size: 0.85rem;"):
            # Bold marks the labels with a hover tooltip
            with ui.row().classes("w-full gap-x-1 gap-y-0"):
                # A click opens the departure airport's chart
                self._dep_link = (
                    ui.label("DEP")
                    .classes("cursor-pointer underline")
                    .on(
                        "click",
                        lambda: self._open_airport(self._in_use.arrival(), "ADEP"),
                    )
                )
                here = ui.button(
                    icon="my_location", on_click=self._on_depart_here
                ).props("flat round dense size=xs")
                here.tooltip(
                    "Local flight from the airport and runway the aircraft is on"
                )
                # Red when the wind favours another runway; a
                # click shows the takeoff and lets another
                # runway and SID be chosen
                self._dep_rwy = (
                    ui.label("")
                    .classes("cursor-pointer underline")
                    .on("click", self._on_departure)
                )
                with self._dep_rwy:
                    # Every runway's wind
                    self._dep_tip = ui.tooltip("").style(
                        "white-space: pre-line; font-size: 0.85rem"
                    )
                ui.label("·")
                # A click opens the SID's chart
                self._sid = ui.label("").on("click", lambda: self._on_procedure("SID"))
                # Marks a departure changed in the takeoff popup
                self._dep_changed = ui.label("↻").style(f"color: {OVERRIDE_COLOUR}")
                with self._dep_changed:
                    self._dep_changed_tip = ui.tooltip("").style(
                        "white-space: pre-line; font-size: 0.85rem"
                    )
                self._dep_changed.set_visibility(False)
            with ui.row().classes("w-full gap-x-1 gap-y-0"):
                # A click opens the arrival airport's chart, the diversion's
                # while diverting
                self._arr_link = (
                    ui.label("ARR")
                    .classes("cursor-pointer underline")
                    .on(
                        "click",
                        lambda: self._open_airport(self._in_use.shown(), "ADES"),
                    )
                )
                # The STAR, a click opening its chart, or the diversion airport
                self._arr = ui.label("").on("click", lambda: self._on_procedure("STAR"))
                self._arr_dot = ui.label("·")
                # A click opens the approach chart
                self._app = (
                    ui.label("")
                    .classes("font-bold cursor-pointer underline")
                    .on("click", self._on_approach)
                )
                with self._app:
                    # Every runway's wind and approaches
                    self._app_tip = ui.tooltip("").style(
                        "white-space: pre-line; font-size: 0.85rem"
                    )
                ui.label("·")
                # Red when the wind favours another runway; a
                # click shows the landing and lets another
                # runway and approach be chosen
                self._des_rwy = (
                    ui.label("")
                    .classes("cursor-pointer underline")
                    .on("click", self._on_arrival)
                )
                # Autobrake the landing calc suggests for the runway
                self._brake = ui.label("")
                with self._brake:
                    self._brake_tip = ui.tooltip("").style(
                        "white-space: pre-line; font-size: 0.85rem"
                    )
                self._arr_end = ui.label("")
                # Marks an arrival changed in the landing popup
                self._arr_changed = ui.label("↻").style(f"color: {OVERRIDE_COLOUR}")
                with self._arr_changed:
                    self._arr_changed_tip = ui.tooltip("").style(
                        "white-space: pre-line; font-size: 0.85rem"
                    )
                self._arr_changed.set_visibility(False)

    def _update_departure(self):
        """Departure line: the runway red when the wind favours another, and
        a mark when the departure was changed in the takeoff popup"""
        plan = self._in_use.arrival()
        if not plan:
            return
        (_, dep_rwy, sid), _ = plan_detail(plan)
        self._dep_rwy.set_text(dep_rwy)
        self._sid.set_text(sid)
        self._set_link(self._sid, bool(plan.SID))
        self._dep_tip.set_text(
            wind_tip(self._generator, plan.ADEP, metar_wind(self._metar(plan.ADEP)))
        )
        if self._in_use.departure_change(plan):
            self._dep_rwy.style(f"color: {CHANGE_COLOUR}").classes("font-bold")
        else:
            self._dep_rwy.style("color: inherit").classes(remove="font-bold")
        planned = self._plan.current
        changed = (plan.DEPRWY, plan.SID, plan.SIDTRANS) != (
            planned.DEPRWY,
            planned.SID,
            planned.SIDTRANS,
        )
        self._dep_changed.set_visibility(changed)
        if changed:
            (start, rwy, sid), _ = plan_detail(planned)
            self._dep_changed_tip.set_text(
                f"Changed for the weather, in plan only\nPlanned: {start} {rwy} · {sid}"
            )

    def update(self):
        """Arrival line: approach coloured by its type, from ILS (green) to
        manual (red), the runway red when the wind now favours another, and a
        mark when the arrival was changed in the landing popup"""
        if not self._plan.current:
            return
        self._update_departure()
        plan = self._in_use.shown()
        if not plan.ADES:
            self._show_no_arrival()
            return
        _, (arr_start, app, des_rwy, arr_end) = plan_detail(plan)
        # Diverting, the line names the diversion airport in the divert colour
        if self._divert_target():
            link, arr_start = "DIVERT", plan.ADES
            colour = DIVERT_COLOUR
        else:
            link = "ARR"
            colour = "inherit"
        self._arr_link.set_text(link)
        self._arr_link.style(f"color: {colour}")
        self._arr.style(f"color: {colour}")
        wind = metar_wind(self._metar(plan.ADES))
        approach = self._generator.approach_class(plan.ADES, plan.APP)
        self._arr.set_text(arr_start)
        self._set_link(self._arr, bool(plan.STAR))
        self._arr_dot.set_visibility(True)
        self._app.set_text(f"{app} {approach.kind}" if plan.APP else approach.kind)
        self._app.style(f"color: {approach_colour(approach.tier)}")
        self._app_tip.set_text(approach_tip(self._generator, plan.ADES, wind))
        self._des_rwy.set_text(des_rwy)
        self._arr_end.set_text(arr_end)
        if self._in_use.runway_change(plan):
            self._des_rwy.style(f"color: {CHANGE_COLOUR}").classes("font-bold")
        else:
            self._des_rwy.style("color: inherit").classes(remove="font-bold")
        self._update_brake(plan)
        planned = self._plan.current
        changed = not self._divert_target() and arrival_fields(plan) != arrival_fields(
            planned
        )
        self._arr_changed.set_visibility(changed)
        if changed:
            _, (star, app, rwy, _) = plan_detail(planned)
            self._arr_changed_tip.set_text(
                f"Changed for the weather, in plan only\nPlanned: ARR {star} · {app} · {rwy}"
            )

    def _update_brake(self, plan: FMSPlan):
        """Suggested autobrake for the arrival runway, blank without a
        landing calc"""
        landing = arrival_landing(self._plan, self._generator, plan)
        if landing is None:
            self._brake.set_text("")
            self._brake_tip.set_text("")
            return
        text, tip = landing_text(landing)
        self._brake.set_text(text)
        self._brake.style(f"color: {BRAKE_COLOURS[landing.brake.mode]}")
        self._brake_tip.set_text(tip)

    @staticmethod
    def _set_link(label: ui.label, linked: bool):
        """Style label as a link only when there's a chart to open"""
        if linked:
            label.classes("cursor-pointer underline")
        else:
            label.classes(remove="cursor-pointer underline")

    async def _open_airport(self, plan: FMSPlan | None, field: str):
        """Chart of the plan's ADEP or ADES, nothing without one"""
        icao = getattr(plan, field, None) if plan else None
        if icao:
            await self._on_airport(icao)

    def _show_no_arrival(self):
        """A local flight, until it diverts somewhere"""
        self._arr_link.set_text("ARR")
        self._arr_link.style("color: inherit")
        self._arr.set_text("no destination")
        self._arr.style("color: inherit")
        self._set_link(self._arr, False)
        self._arr_dot.set_visibility(False)
        self._app.set_text("")
        self._app_tip.set_text("")
        self._des_rwy.set_text("")
        self._brake.set_text("")
        self._brake_tip.set_text("")
        self._arr_end.set_text("")
        self._arr_changed.set_visibility(False)
