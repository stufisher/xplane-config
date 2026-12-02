from nicegui import ui

from ..core.plan import Plan
from ..planner.generate import Generator
from ..ui.style import NOTE_COLOUR
from . import checks, phase
from .checks import plan_check
from .model import ChecklistState, dref_key, load, subscriptions

TICKED = "#4caf50"
SKIPPED = "grey"
CHECK_COLOURS = {True: TICKED, False: NOTE_COLOUR, None: "grey"}
# Not as planned but safe
WARNING_COLOUR = "#ffeb3b"


class ChecklistDialog:
    """Checklist popup: one checklist at a time in flight order. Items on the
    current phase's checklist, and the one shown, tick themselves from the sim;
    a click ticks or unticks any item and wins over the sim. The popup turns
    to the phase's checklist as the flight moves on"""

    def __init__(self, plan: Plan, generator: Generator):
        self._plan = plan
        self._generator = generator
        self._state = ChecklistState(load())
        plan.add_subscriptions(
            subscriptions(self._state.checklists) + checks.SUBSCRIPTIONS + phase.SUBSCRIPTIONS
        )
        # The open popup, so the button doesn't stack a second one, and its redraw
        self._dialog = None
        self._redraw = None

    def reset(self):
        """Unticks everything, for a new flight"""
        self._state.reset()

    def _value(self, dref: str):
        return self._plan.dref_value(dref_key(dref))

    def update(self):
        """Follows the flight phase and ticks from the sim, open or not;
        called every second"""
        state = self._state
        changed = state.update_skips(self._value)
        current = state.phase
        sample = phase.sample(self._plan.dref_value)
        if sample:
            current = phase.sim_phase(current, sample)
        if current in phase.DONE_BY_CHECKLIST and all(
            state.complete(c) for c in state.of_phase(current)
        ):
            current = phase.next_phase(current)
        if current != state.phase:
            state.phase = current
            lists = state.of_phase(current)
            if lists:
                state.selected = lists[0]
            changed = True
        sensed = set(state.of_phase(state.phase))
        if self._dialog is not None:
            sensed.add(state.selected)
        for c in sensed:
            changed |= state.update_sensed(c, self._value)
        if changed and self._redraw:
            self._redraw()

    def show(self):
        if self._dialog is not None:
            return
        state = self._state
        checklists = state.checklists
        # Labels comparing an item's plan value with the sim, by item
        check_labels = {}

        def update_checks():
            for (index, i), label in check_labels.items():
                check = plan_check(checklists[index].items[i].plan, self._plan, self._generator)
                if label.text != check.text:
                    label.set_text(check.text)
                colour = WARNING_COLOUR if check.warning else CHECK_COLOURS[check.ok]
                label.style(f"color: {colour}")

        def page_label(index):
            checklist = checklists[index]
            mark = " ✓" if state.complete(index) else ""
            return f"{checklist.name} {state.done(index)}/{len(checklist.items)}{mark}"

        def redraw():
            picker.set_options(
                {index: page_label(index) for index in range(len(checklists))},
                value=state.selected,
            )
            previous.set_enabled(state.selected > 0)
            following.set_enabled(state.selected < len(checklists) - 1)
            items.refresh()
            update_checks()

        def go(index):
            if index is None or index == state.selected:
                return
            state.selected = index
            redraw()

        def toggle(index, item):
            state.toggle(index, item)
            redraw()

        def reset(index=None):
            state.reset(index)
            self.update()
            redraw()

        @ui.refreshable
        def items():
            index = state.selected
            checklist = checklists[index]
            check_labels.clear()
            for i, item in enumerate(checklist.items):
                ticked = state.is_ticked(index, i)
                sensed = state.is_sensed(index, i)
                skipped = state.is_skipped(index, i) and not ticked
                colour = TICKED if ticked else SKIPPED if skipped else "inherit"
                with (
                    ui.row()
                    .classes("w-full items-center no-wrap gap-3 cursor-pointer py-2 px-1")
                    .style(f"color: {colour}")
                    .on("click", lambda _, i=i: toggle(index, i))
                ):
                    icon = "check_box" if ticked else "remove" if skipped else "check_box_outline_blank"
                    ui.icon(icon)
                    with ui.column().classes("gap-0 grow"):
                        with ui.row().classes("w-full no-wrap"):
                            ui.label(item.item).classes("font-bold grow")
                            ui.label("NOT REQUIRED" if skipped else item.result)
                            if sensed:
                                ui.label("SIM").classes("text-xs text-grey self-center").tooltip(
                                    "Ticked from the sim"
                                )
                        if plan_check(item.plan, self._plan, self._generator):
                            check_labels[(index, i)] = ui.label("").classes("text-xs")
                        if item.note:
                            ui.label(item.note).classes("text-xs text-grey")
            with ui.row().classes("w-full justify-end"):
                ui.button("Reset list", on_click=lambda: reset(index)).props("flat dense")

        with (
            ui.dialog().props("seamless position=right") as dialog,
            # Fixed height so the popup doesn't resize between checklists; the
            # items scroll inside it
            ui.card().classes("text-sm no-wrap").style("width: 460px; height: min(720px, 90vh)"),
        ):
            with ui.row().classes("w-full items-center"):
                ui.label("Checklist").classes("text-h6 grow")
                ui.button("Reset all", on_click=lambda: reset()).props(
                    "flat dense"
                ).tooltip("Untick every checklist")
                ui.button(icon="close", on_click=dialog.close).props("flat dense")
            # Previous and next step through the checklists in flight order;
            # the picker jumps to any of them
            with ui.row().classes("w-full items-center no-wrap gap-1"):
                previous = ui.button(
                    icon="chevron_left", on_click=lambda: go(state.selected - 1)
                ).props("flat dense")
                picker = ui.select(
                    {index: page_label(index) for index in range(len(checklists))},
                    value=state.selected,
                    on_change=lambda e: go(e.value),
                ).props("dense outlined").classes("grow")
                following = ui.button(
                    icon="chevron_right", on_click=lambda: go(state.selected + 1)
                ).props("flat dense")
            with ui.column().classes("w-full gap-0 no-wrap").style(
                "flex: 1 1 0; min-height: 0; overflow-y: auto"
            ):
                items()
            ui.timer(1, lambda: (self.update(), update_checks()))
            previous.set_enabled(state.selected > 0)
            following.set_enabled(state.selected < len(checklists) - 1)

        def closed():
            self._dialog = None
            self._redraw = None
            dialog.delete()

        dialog.on("hide", closed)
        self._dialog = dialog
        self._redraw = redraw
        self.update()
        update_checks()
        dialog.open()
