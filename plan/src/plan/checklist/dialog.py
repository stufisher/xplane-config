from typing import Callable

from nicegui import app
from nicegui import ui

from ..core.plan import Plan
from ..core.types import ArrivalLookup
from ..fuel.model import FuelPlan
from ..planner.generate import Generator
from ..ui.style import ECAM_CYAN
from ..ui.style import NOTE_COLOUR
from . import checks
from . import phase
from .checks import Check
from .checks import lined_up_runway
from .checks import plan_check
from .checks import plan_needs
from .model import AuditItem
from .model import ChecklistState
from .model import Item
from .model import dref_key
from .model import load
from .model import subscriptions

TICKED = "#4caf50"
# Where the docked choice is kept between page loads
DOCKED_KEY = "checklist_docked"
# Not as planned but safe
WARNING_COLOUR = "#ffeb3b"
ALERT_COLOUR = "#f44336"


def check_style(check: Check) -> tuple[str, str]:
    """(colour, icon) of a plan check's pill, so colour isn't the only cue"""
    if check.alert:
        return ALERT_COLOUR, "cancel"
    if check.warning:
        return WARNING_COLOUR, "warning"
    if check.ok is True:
        return TICKED, "check_circle"
    if check.ok is False:
        return NOTE_COLOUR, "warning"
    return "grey", "help"


class ChecklistDialog:
    """Checklist popup, or docked under the map: one checklist at a time in
    flight order. Items on the current phase's checklist, and the one shown,
    tick themselves from the sim; a click ticks or unticks any item and wins
    over the sim. It turns to the phase's checklist as the flight moves on"""

    def __init__(
        self,
        plan: Plan,
        generator: Generator,
        fuel_plan: Callable[[], FuelPlan | None] | None = None,
        arrival: ArrivalLookup | None = None,
    ):
        self._plan = plan
        self._generator = generator
        # The route's fuel plan, for the fuel check
        self._fuel_plan = fuel_plan
        # The route in use, with the departure and arrival chosen in the
        # popups and the diversion's arrival while diverting
        self._arrival = arrival
        self._state = ChecklistState(load())
        plan.add_subscriptions(
            subscriptions(self._state.checklists)
            + checks.SUBSCRIPTIONS
            + phase.SUBSCRIPTIONS
        )
        # The open popup, so the button doesn't stack a second one, and the
        # shown checklist's redraw
        self._dialog = None
        self._redraw = None
        # The docked half under the map, and resizing the map around it
        self._dock = None
        # Where the popup is made, as the button that undocks is cleared away
        # with the dock
        self._anchor = None
        self._resize_map = lambda: None
        # Items the sim ticked since the last redraw, which flash once
        self._flash: set[tuple[int, int]] = set()
        # (list on screen, whether it was complete) at the last update, to turn
        # the page when a list held behind the phase gets finished
        self._held: tuple[int, bool] | None = None

    def reset(self):
        """Unticks everything, for a new flight"""
        self._state.reset()

    def audit(self) -> list[AuditItem]:
        """Missed and unconfirmed items of the phases followed"""
        return self._state.audit()

    def _value(self, dref: str):
        return self._plan.dref_value(dref_key(dref))

    def _check(self, name: str | None):
        return plan_check(
            name, self._plan, self._generator, self._fuel_plan, self._arrival
        )

    def _plan_ok(self, item: Item) -> bool | None:
        """Whether the item's plan value matches the sim, None when unknown"""
        check = self._check(item.plan)
        return None if check is None else check.ok

    def update(self):
        """Follows the flight phase and ticks from the sim, open or not;
        called every second"""
        state = self._state
        changed = state.update_skips(
            self._value, lambda name: plan_needs(name, self._plan, self._arrival)
        )
        current = state.phase
        sample = phase.sample(self._plan.dref_value)
        if sample:
            current = phase.sim_phase(current, sample)
        # On a departure runway before the takeoff roll is line-up, finished
        # taxi checklist or not
        if current in phase.LINEUP_FROM and lined_up_runway(
            self._plan, self._generator
        ):
            current = "lineup"
        # Past each phase whose checklists are done or skipped
        while current in phase.DONE_BY_CHECKLIST and all(
            state.complete(c) for c in state.of_phase(current)
        ):
            current = phase.next_phase(current)
        # Lists to tick from the sim this time
        sensed = set()
        if current != state.phase:
            # The lists of the phases moved past are sensed once more, as the
            # sim can jump several phases, like loading the app in cruise, and
            # what's still set then, like the radar, ticks
            passed = phase.PHASES[
                phase.PHASES.index(state.phase) : phase.PHASES.index(current)
            ]
            sensed |= {c for p in passed for c in state.of_phase(p)}
            # One phase on, an unfinished list on screen stays until it's done;
            # a jump of several phases, like loading the app mid-flight, turns
            one_step = phase.next_phase(state.phase) == current
            state.phase = current
            if not (one_step and not state.complete(state.selected)):
                self._turn_to_phase()
            changed = True
        sensed |= set(state.of_phase(state.phase))
        # The list on screen, or one held from a phase just passed
        if self._open or self._phase_index(state.selected) <= phase.PHASES.index(
            state.phase
        ):
            sensed.add(state.selected)
        before = set(state.sensed)
        for c in sensed:
            changed |= state.update_sensed(c, self._value, self._plan_ok)
        if self._open:
            self._flash |= state.sensed - before
        # Finishing a list behind the phase turns to the phase's list
        complete = state.complete(state.selected)
        if (
            complete
            and self._held == (state.selected, False)
            and self._phase_index(state.selected) < phase.PHASES.index(state.phase)
        ):
            self._turn_to_phase()
            changed = True
            complete = state.complete(state.selected)
        self._held = (state.selected, complete)
        if sample:
            state.followed.add(state.phase)
        if changed and self._redraw:
            self._redraw()

    def _phase_index(self, checklist: int) -> int:
        return phase.PHASES.index(self._state.checklists[checklist].phase)

    def _turn_to_phase(self):
        """Shows the phase's first list still to do, past skipped ones"""
        state = self._state
        lists = state.of_phase(state.phase)
        to_do = [c for c in lists if not state.complete(c)]
        if lists:
            state.selected = (to_do or lists)[0]

    @property
    def _open(self) -> bool:
        """Whether the checklist is on screen, in the popup or docked"""
        return self._redraw is not None

    @property
    def docked(self) -> bool:
        return bool(app.storage.general.get(DOCKED_KEY, False))

    def build_dock(self, resize_map: Callable[[], None]):
        """The docked half under the map, hidden until shown; resize_map
        refits the map to the space left"""
        self._resize_map = resize_map
        self._anchor = ui.context.slot.parent
        self._dock = (
            ui.column()
            .classes("ecam text-sm no-wrap w-full gap-1")
            .style("flex: 1 1 0; min-height: 0")
        )
        self._dock.set_visibility(False)

    def toggle(self):
        """Opens the checklist, or closes it when already open"""
        if self._open:
            self.close()
        else:
            self.show()

    def close(self):
        if self._dialog is not None:
            dialog = self._dialog
            dialog.close()
            self._popup_closed(dialog)
        elif self._open and self._dock is not None:
            self._dock.clear()
            self._dock.set_visibility(False)
            self._redraw = None
            self._resize_map()

    def _popup_closed(self, dialog: ui.dialog):
        if self._dialog is not dialog:
            return
        self._dialog = None
        self._redraw = None
        dialog.delete()

    def _set_docked(self, docked: bool):
        """Moves the checklist under the map or back into the popup"""
        self.close()
        app.storage.general[DOCKED_KEY] = docked
        self.show()

    def show(self):
        if self._open:
            return
        if self.docked and self._dock is not None:
            self._dock.set_visibility(True)
            with self._dock:
                redraw, update_checks = self._build(docked=True)
            self._redraw = redraw
            self.update()
            update_checks()
            self._resize_map()
            return
        anchor = self._anchor or ui.context.slot.parent
        with (
            anchor,
            ui.dialog().props("seamless position=right") as dialog,
            # Fixed height so the popup doesn't resize between checklists; the
            # items scroll inside it
            ui.card()
            .classes("ecam text-sm no-wrap")
            .style("width: 480px; height: min(720px, 90vh)"),
        ):
            redraw, update_checks = self._build(docked=False)
        # Value turns False however it closes: the close button, the checklist
        # button, or the browser
        dialog.on_value_change(
            lambda e: None if e.value else self._popup_closed(dialog)
        )
        self._dialog = dialog
        self._redraw = redraw
        self.update()
        update_checks()
        dialog.open()

    def _build(self, docked: bool):
        """The checklist in the current container; (redraw, update_checks)"""
        state = self._state
        checklists = state.checklists
        # Pills comparing an item's plan value with the sim, by item:
        # (pill, icon, label)
        check_pills = {}

        def update_checks():
            for (index, i), (pill, icon, label) in check_pills.items():
                check = self._check(checklists[index].items[i].plan)
                if label.text != check.text:
                    label.set_text(check.text)
                colour, name = check_style(check)
                if icon.name != name:
                    icon.set_name(name)
                pill.style(f"color: {colour}")

        def page_label(index: int):
            checklist = checklists[index]
            mark = " ✓" if state.complete(index) else ""
            return f"{checklist.name} · {state.done(index)}/{len(checklist.items)} done{mark}"

        def redraw():
            picker.set_options(
                {index: page_label(index) for index in range(len(checklists))},
                value=state.selected,
            )
            previous.set_enabled(state.selected > 0)
            following.set_enabled(state.selected < len(checklists) - 1)
            progress.set_value(
                state.done(state.selected) / len(checklists[state.selected].items)
            )
            phases.refresh()
            items.refresh()
            update_checks()

        def go(index: int | None):
            if index is None or index == state.selected:
                return
            state.selected = index
            redraw()

        def toggle(index: int, item: int):
            state.toggle(index, item)
            redraw()

        def reset(index: int | None = None):
            state.reset(index)
            self.update()
            redraw()

        @ui.refreshable
        def phases():
            """One segment per flight phase: passed green, current cyan"""
            now = phase.PHASES.index(state.phase)
            with ui.row().classes("w-full no-wrap gap-1 items-center"):
                for p, name in enumerate(phase.PHASES):
                    kind = "passed" if p < now else "current" if p == now else ""
                    with ui.element("div").classes(f"phase-seg {kind}"):
                        ui.tooltip(name.replace("_", " ").upper())
            ui.label(state.phase.replace("_", " ").upper()).classes(
                "text-xs self-end"
            ).style(f"color: {ECAM_CYAN}")

        @ui.refreshable
        def items():
            index = state.selected
            checklist = checklists[index]
            check_pills.clear()
            # Items left to do on top, in list order, the first one boxed;
            # done and skipped ones below a divider
            finished = [
                i
                for i in range(len(checklist.items))
                if state.is_ticked(index, i) or state.is_skipped(index, i)
            ]
            to_do = [i for i in range(len(checklist.items)) if i not in finished]
            for i in to_do:
                item_row(index, i, i == to_do[0])
            if state.complete(index):
                ui.label(f"{checklist.name} CHECKLIST COMPLETE").classes(
                    "complete w-full text-center q-my-md"
                )
            elif finished:
                with ui.row().classes("w-full items-center no-wrap gap-2 q-mt-md"):
                    ui.separator().classes("divider-line")
                    ui.label(f"DONE {len(finished)}").classes("text-xs text-grey")
                    ui.separator().classes("divider-line")
            for i in finished:
                item_row(index, i, False)
            self._flash.clear()
            with ui.row().classes("w-full justify-end"):
                ui.button("Reset list", on_click=lambda: reset(index)).props(
                    "flat dense color=grey-5"
                )

        def item_row(index: int, i: int, is_next: bool):
            """One item: its tick box, name, result and plan pill"""
            item = checklists[index].items[i]
            ticked = state.is_ticked(index, i)
            sensed = state.is_sensed(index, i)
            skipped = state.is_skipped(index, i) and not ticked
            kind = "done" if ticked else "skipped" if skipped else ""
            if is_next:
                kind += " next"
            if (index, i) in self._flash:
                kind += " flash"
            with (
                ui.row()
                .classes(
                    f"w-full items-center no-wrap gap-3 cursor-pointer py-2 px-1 {kind}"
                )
                .on("click", lambda _, i=i: toggle(index, i))
            ):
                icon = (
                    "check_box"
                    if ticked
                    else "remove"
                    if skipped
                    else "check_box_outline_blank"
                )
                ui.icon(icon)
                with ui.column().classes("gap-0 grow"):
                    with ui.row().classes("w-full no-wrap gap-0"):
                        ui.label(item.item).classes("font-bold")
                        ui.element("div").classes("leader")
                        ui.label("NOT REQUIRED" if skipped else item.result).classes(
                            "result"
                        )
                        if sensed:
                            ui.icon("sensors", size="xs").classes(
                                "self-center q-ml-xs"
                            ).tooltip("Ticked from the sim")
                        elif ticked:
                            ui.icon("touch_app", size="xs").classes(
                                "self-center q-ml-xs"
                            ).tooltip("Ticked by hand")
                    if self._check(item.plan):
                        with ui.row().classes("pill text-xs no-wrap") as pill:
                            pill_icon = ui.icon("help", size="xs")
                            pill_label = ui.label("")
                        check_pills[(index, i)] = (pill, pill_icon, pill_label)
                    if item.note:
                        ui.label(item.note).classes("text-xs text-grey")

        with ui.row().classes("w-full items-center"):
            ui.label("CHECKLIST").classes("text-h6 grow")
            ui.button("Reset all", on_click=lambda: reset()).props(
                "flat dense color=grey-5"
            ).tooltip("Untick every checklist")
            ui.button(
                icon="open_in_new" if docked else "call_to_action",
                on_click=lambda: self._set_docked(not docked),
            ).props("flat dense color=grey-5").tooltip(
                "Undock into a popup" if docked else "Dock under the map"
            )
            ui.button(icon="close", on_click=self.close).props(
                "flat dense color=grey-5"
            )
        with ui.column().classes("w-full gap-0"):
            phases()
        # Previous and next step through the checklists in flight order;
        # the picker jumps to any of them
        with ui.row().classes("w-full items-center no-wrap gap-1"):
            previous = ui.button(
                icon="chevron_left", on_click=lambda: go(state.selected - 1)
            ).props("flat dense color=grey-5")
            picker = (
                ui.select(
                    {index: page_label(index) for index in range(len(checklists))},
                    value=state.selected,
                    on_change=lambda e: go(e.value),
                )
                .props("dense outlined")
                .classes("grow")
            )
            following = ui.button(
                icon="chevron_right", on_click=lambda: go(state.selected + 1)
            ).props("flat dense color=grey-5")
        progress = ui.linear_progress(
            state.done(state.selected) / len(checklists[state.selected].items),
            show_value=False,
            size="3px",
        ).props("color=green track-color=grey-9 instant-feedback")
        with (
            ui.column()
            .classes("w-full gap-0 no-wrap")
            .style("flex: 1 1 0; min-height: 0; overflow-y: auto")
        ):
            items()
        ui.timer(1, lambda: (self.update(), update_checks()))
        previous.set_enabled(state.selected > 0)
        following.set_enabled(state.selected < len(checklists) - 1)
        return redraw, update_checks
