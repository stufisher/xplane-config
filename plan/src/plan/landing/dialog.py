from typing import Awaitable
from typing import Callable

from nicegui import ui

from ..core.cifp import with_transition
from ..core.fms import FMSPlan
from ..core.plan import Plan
from ..core.types import ArrivalLookup
from ..core.types import MetarLookup
from ..core.weather import metar_wind
from ..planner.generate import Generator
from ..planner.generate import RunwayChange
from ..planner.generate_view import CHANGE_COLOUR
from ..planner.generate_view import approach_text
from ..planner.generate_view import planned_landing
from ..planner.generate_view import runway_change_text
from ..takeoff.airframe import a20n
from ..touchdown.touchdown import Touchdown
from ..ui.text import arrival_fields
from .landing_view import landing_svg


class LandingDialog:
    """Landing popup for the arrival runway, with its approach and STAR"""

    def __init__(
        self,
        plan: Plan,
        generator: Generator,
        metar: MetarLookup,
        shown_arrival: ArrivalLookup,
        diverting: Callable[[], bool],
        runway_change: Callable[[FMSPlan], RunwayChange | None],
        use_arrival: Callable[[str | None, str | None, str | None], Awaitable[None]],
        use_divert_runway: Callable[[str, str | None], None],
        last_touchdown: Callable[[], Touchdown | None],
    ):
        self._plan = plan
        self._generator = generator
        self._metar = metar
        self._shown_arrival = shown_arrival
        self._diverting = diverting
        self._runway_change = runway_change
        self._use_arrival = use_arrival
        self._use_divert_runway = use_divert_runway
        self._last_touchdown = last_touchdown
        self._dialog = None
        self._card = None

    def build(self):
        with ui.dialog() as self._dialog:
            # Scrolls rather than clipping when the app window is short
            self._card = (
                ui.card()
                .classes("gap-1 no-wrap")
                .style("max-height: calc(100vh - 48px); overflow-y: auto")
            )

    def show(self):
        """Landing at the current weight, in the landing config the LDG FLAP 3
        switch selects, on the runway chosen at the top; it starts on the
        arrival in use and Use makes the choice that arrival"""
        plan = self._shown_arrival()
        if not plan or not plan.DESRWY:
            return
        diverting = self._diverting()
        change = self._runway_change(plan)
        runways = self._generator.runway_approaches(plan.ADES)

        def approach_options(rwy: str) -> dict[str | None, str]:
            return {
                name: approach_text(name, cls)
                for name, cls in runways.get(rwy, [])
                if name
            } or {None: "Visual"}

        def star_options(rwy: str) -> dict[str, str]:
            """STARs to rwy, with the planned one kept and "" for none"""
            keys = [
                with_transition(n, t)
                for n, t in self._generator.star_choices(plan.ADES, rwy)
            ]
            current = with_transition(plan.STAR, plan.STARTRANS)
            if rwy == plan.DESRWY and current and current not in keys:
                keys.insert(0, current)
            return {"": "No STAR", **{k: k for k in keys}}

        def default_star(rwy: str) -> str:
            """The STAR joining the planned route to rwy"""
            planned = self._plan.current
            if rwy == plan.DESRWY:
                return with_transition(plan.STAR, plan.STARTRANS)
            return with_transition(
                *self._generator.star_for(
                    planned.ADES,
                    planned.DESRWY,
                    rwy,
                    planned.STAR,
                    planned.STARTRANS,
                    [w.name for w in planned.waypoints],
                )
            )

        self._card.clear()
        with self._card:
            title = ui.label("").classes("text-base")
            if change:
                ui.label(
                    runway_change_text(
                        self._generator,
                        plan,
                        change,
                        metar_wind(self._metar(plan.ADES)),
                    )
                ).classes("text-xs").style(
                    f"white-space: pre-line; color: {CHANGE_COLOUR}"
                )
            with ui.row().classes("w-full items-center no-wrap"):
                runway_select = ui.select(
                    {rwy: rwy for rwy in runways} or {plan.DESRWY: plan.DESRWY},
                    value=plan.DESRWY,
                    label="Runway",
                ).props("dense")
                options = approach_options(plan.DESRWY)
                approach_select = (
                    ui.select(
                        options,
                        value=plan.APP if plan.APP in options else next(iter(options)),
                        label="Approach",
                    )
                    .props("dense")
                    .style("min-width: 180px")
                )
            stars = star_options(plan.DESRWY)
            star_select = (
                ui.select(
                    stars,
                    value=with_transition(plan.STAR, plan.STARTRANS),
                    label="STAR",
                )
                .props("dense")
                .style("min-width: 180px")
            )
            # A diversion is flown on vectors, without a STAR
            star_select.set_visibility(not diverting)
            with ui.column().classes("gap-0 shrink-0"):
                # Built by landing_svg from numbers and escaped text; inline, so
                # a change replaces the markup without reloading an image
                ldg_svg = ui.html("", sanitize=False).style("width: 400px")
                ldg_missing = ui.label("")
                ldg_missing.set_visibility(False)

            def draw():
                """The landing on the selected runway"""
                runway = runway_select.value
                title.set_text(f"{plan.ADES} {runway} landing")
                planned = planned_landing(
                    self._generator,
                    plan.ADES,
                    runway,
                    self._metar(plan.ADES),
                    self._plan.weight_kg or a20n.mlw,
                    self._plan.landing_conf,
                    self._plan.landing_vls,
                )
                if planned is None:
                    ldg_missing.set_text(f"{runway} is not in the sim's apt.dat")
                    ldg_missing.set_visibility(True)
                    ldg_svg.set_visibility(False)
                    return
                ldg_flap_3 = self._plan.landing_conf == "3"
                ldg_svg.set_content(
                    landing_svg(planned, ldg_flap_3, self._last_touchdown())
                )
                ldg_svg.set_visibility(True)
                ldg_missing.set_visibility(False)

            def runway_picked():
                rwy = runway_select.value
                options = approach_options(rwy)
                approach_select.set_options(options, value=next(iter(options)))
                stars = star_options(rwy)
                star = default_star(rwy)
                star_select.set_options(stars, value=star if star in stars else "")
                draw()

            def take_proposal():
                runway_select.value = change.runway
                options = approach_options(change.runway)
                approach_select.set_options(
                    options,
                    value=change.approach
                    if change.approach in options
                    else next(iter(options)),
                )

            runway_select.on_value_change(runway_picked)
            with ui.row().classes("gap-1"):
                if change:
                    ui.button("Proposed", on_click=take_proposal).props("outline dense")
                if diverting:
                    ui.button(
                        "Use",
                        on_click=lambda: self._use_divert_runway(
                            runway_select.value, approach_select.value
                        ),
                    ).props("dense")
                else:
                    ui.button(
                        "Use",
                        on_click=lambda: self._use_arrival(
                            runway_select.value,
                            approach_select.value,
                            star_select.value,
                        ),
                    ).props("dense")
                    reset = ui.button(
                        "Reset to plan",
                        on_click=lambda: self._use_arrival(None, None, None),
                    )
                    reset.props("flat dense")
                    reset.set_enabled(
                        arrival_fields(plan) != arrival_fields(self._plan.current)
                    )
                ui.button("Close", on_click=self._dialog.close).props("flat dense")
            draw()
        self._dialog.open()
