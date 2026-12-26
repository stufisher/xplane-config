from typing import Awaitable
from typing import Callable

from nicegui import ui

from ..core.cifp import with_transition
from ..core.fms import FMSPlan
from ..core.plan import Plan
from ..core.types import ArrivalLookup
from ..core.types import MetarLookup
from ..core.weather import icing_reason
from ..core.weather import is_wet
from ..core.weather import metar_wind
from ..core.weather import wet_reason
from ..planner.generate import DepartureChange
from ..planner.generate import Generator
from ..planner.generate_view import CHANGE_COLOUR
from ..planner.generate_view import runway_wind
from ..ui.style import NOTE_COLOUR
from ..ui.widgets import ToggleButton
from .view import takeoff_svg


class TakeoffDialog:
    """Takeoff popup for the departure runway, and the PERF page it writes"""

    def __init__(
        self,
        plan: Plan,
        generator: Generator,
        metar: MetarLookup,
        arrival: ArrivalLookup,
        departure_change: Callable[[FMSPlan], DepartureChange | None],
        use_departure: Callable[[str | None, str | None], Awaitable[None]],
        busy: Callable[[bool], None],
    ):
        self._plan = plan
        self._generator = generator
        self._metar = metar
        self._arrival = arrival
        self._departure_change = departure_change
        self._use_departure = use_departure
        self._busy = busy
        # Takeoff conditions, set in the takeoff popup; wet follows the
        # departure METAR until set by hand, which lasts until another plan
        self._wet_override: bool | None = None
        self._flaps = 1
        self._packs = True
        self._anti_ice = False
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

    def reset_wet(self):
        """Wet follows the departure's METAR until set by hand again"""
        self._wet_override = None

    def wet(self, icao: str) -> bool:
        """Wet as set in the takeoff popup, else as the METAR reports"""
        if self._wet_override is not None:
            return self._wet_override
        return is_wet(self._metar(icao))

    async def update_mcdu_perf(self):
        self._busy(True)
        await self._plan.mcdu_perf(
            to_flaps=self._flaps,
            runway_condition=1 if self.wet(self._arrival().ADEP) else 0,
            packs=self._packs,
            anti_ice=self._anti_ice,
            plan=self._arrival(),
        )
        self._busy(False)

    async def show(self):
        """Takeoff on the departure runway in use, calculated from the sim's
        weight and CG and the METAR, with the runway, SID and conditions to
        choose; Use makes the runway and SID the departure in use"""
        plan = self._arrival()
        if not plan or not plan.DEPRWY:
            ui.notify("No departure runway in the plan", type="warning")
            return
        planned = self._plan.current
        change = self._departure_change(plan)
        runways = sorted(self._generator.runway_approaches(plan.ADEP)) or [plan.DEPRWY]

        def sid_options(rwy: str) -> dict[str, str]:
            keys = [
                with_transition(n, t)
                for n, t in self._generator.sid_choices(plan.ADEP, rwy)
            ]
            current = with_transition(plan.SID, plan.SIDTRANS)
            if rwy == plan.DEPRWY and current and current not in keys:
                keys.insert(0, current)
            return {"": "No SID", **{k: k for k in keys}}

        self._card.clear()
        with self._card:
            title = ui.label("").classes("text-base")
            if change:
                wind = metar_wind(self._metar(plan.ADEP))
                sid = with_transition(change.sid, change.sid_trans) or "no SID"
                on_runway = runway_wind(
                    self._generator.runway_heading(plan.ADEP, change.runway), wind
                )
                ui.label(
                    f"Tailwind {change.tailwind:.0f}kt on {plan.DEPRWY}\n"
                    f"Proposed: {change.runway} · {sid}"
                    + (f"\n{change.runway} · {on_runway}" if on_runway else "")
                ).classes("text-xs").style(
                    f"white-space: pre-line; color: {CHANGE_COLOUR}"
                )
            # Wet set from the METAR, and icing conditions anti-ice may need
            notes = (
                ui.label("")
                .classes("text-xs")
                .style(f"white-space: pre-line; color: {NOTE_COLOUR}")
            )
            with ui.row().classes("w-full items-center no-wrap"):
                runway_select = ui.select(
                    {r: r for r in runways}, value=plan.DEPRWY, label="Runway"
                ).props("dense")
                options = sid_options(plan.DEPRWY)
                current_sid = with_transition(plan.SID, plan.SIDTRANS)
                sid_select = (
                    ui.select(
                        options,
                        value=current_sid if current_sid in options else "",
                        label="SID",
                    )
                    .props("dense")
                    .style("min-width: 160px")
                )
                flaps = (
                    ui.select(
                        {1: "1+F", 2: "2", 3: "3"}, value=self._flaps, label="Flaps"
                    )
                    .props("dense")
                    .style("min-width: 70px")
                )
                with ui.button_group():
                    wet = ToggleButton(icon="umbrella", state=self.wet(plan.ADEP))
                    wet.tooltip("Runway wet, from the METAR until set")
                    packs = ToggleButton(icon="hvac", state=self._packs)
                    packs.tooltip("Packs")
                    anti_ice = ToggleButton(icon="ac_unit", state=self._anti_ice)
                    anti_ice.tooltip("Anti ice")
            with ui.column().classes("gap-0 shrink-0"):
                # Built by takeoff_svg from numbers and escaped text; inline, so
                # a change replaces the markup without reloading an image
                to_svg = ui.html("", sanitize=False).style("width: 440px")
                to_missing = ui.label("").classes("text-xs")
                to_missing.set_visibility(False)

            # Calculations can overlap while one runs; only the latest is shown
            drawing = {"latest": 0}

            def show_notes():
                metar = self._metar(plan.ADEP)
                lines = []
                wet_from = wet_reason(metar)
                if self._wet_override is None and wet.value and wet_from:
                    lines.append(f"Wet set from the METAR ({wet_from})")
                icing = icing_reason(metar)
                if icing and not anti_ice.value:
                    lines.append(
                        f"Icing conditions possible ({icing}): consider engine anti-ice"
                    )
                notes.set_text("\n".join(lines))
                notes.set_visibility(bool(lines))

            async def calculate():
                show_notes()
                self._flaps = flaps.value
                self._packs, self._anti_ice = packs.value, anti_ice.value
                drawing["latest"] += 1
                mine = drawing["latest"]
                runway = runway_select.value
                title.set_text(f"{plan.ADEP} {runway} takeoff")
                takeoff = await self._plan.calc_takeoff(
                    plan.ADEP,
                    runway,
                    self._flaps,
                    1 if wet.value else 0,
                    self._packs,
                    self._anti_ice,
                )
                # Without speeds, still the runway and its wind
                if takeoff is None:
                    takeoff = await self._plan.takeoff_runway(plan.ADEP, runway)
                if mine != drawing["latest"]:
                    return
                if takeoff is None:
                    to_missing.set_text(f"{runway} is not in the sim's apt.dat")
                    to_missing.set_visibility(True)
                    to_svg.set_visibility(False)
                    return
                to_svg.set_content(takeoff_svg(takeoff))
                to_svg.set_visibility(True)
                to_missing.set_visibility(False)

            async def runway_picked():
                rwy = runway_select.value
                options = sid_options(rwy)
                sid, trans = self._generator.sid_for(
                    plan.ADEP, rwy, plan.SID, plan.SIDTRANS
                )
                wanted = with_transition(sid, trans)
                sid_select.set_options(
                    options, value=wanted if wanted in options else ""
                )
                await calculate()

            def take_proposal():
                runway_select.value = change.runway

            def wet_set():
                self._wet_override = wet.value

            runway_select.on_value_change(runway_picked)
            # After ToggleButton's own handler, so value is the new state
            wet.on("click", wet_set)
            for toggle in (wet, packs, anti_ice):
                toggle.on("click", calculate)
            flaps.on_value_change(calculate)
            with ui.row().classes("gap-1"):
                if change:
                    ui.button("Proposed", on_click=take_proposal).props("outline dense")
                ui.button(
                    "Use",
                    on_click=lambda: self._use_departure(
                        runway_select.value, sid_select.value
                    ),
                ).props("dense")
                reset = ui.button(
                    "Reset to plan", on_click=lambda: self._use_departure(None, None)
                ).props("flat dense")
                reset.set_enabled(
                    (plan.DEPRWY, plan.SID, plan.SIDTRANS)
                    != (planned.DEPRWY, planned.SID, planned.SIDTRANS)
                )
                ui.button("To MCDU", on_click=self.update_mcdu_perf).props(
                    "flat dense"
                ).tooltip("Write this takeoff to the MCDU PERF page")
                ui.button("Close", on_click=self._dialog.close).props("flat dense")
        self._dialog.open()
        await calculate()
