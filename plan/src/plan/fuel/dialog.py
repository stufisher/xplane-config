import asyncio
from typing import TYPE_CHECKING

from nicegui import ui

from ..core.plan import Plan
from ..takeoff.airframe import a20n
from ..ui.style import NOTE_COLOUR
from ..ui.widgets import disable
from .model import FuelPlan
from .model import layout
from .svg import WIDTH as TANKS_WIDTH
from .svg import tanks_svg

if TYPE_CHECKING:
    from .panel import FuelPanel

# Fuel within this of the target needs no loading, kg
FUEL_TOLERANCE_KG = 50
# A tank within this of its target counts as loaded, kg; ToLiss caps the
# outer tanks a little under X-Plane's capacity and moves the rest inboard
TANK_TOLERANCE_KG = 100
# Wait after loading for the sim's tanks to come back through the
# subscription before the popup reads them again, s
FUEL_SETTLE_S = 1.5
# ToLiss's loading page limits: passengers, and forward and aft hold cargo, kg
MAX_PAX = 188
MAX_FWD_HOLD_KG = 3402
MAX_AFT_HOLD_KG = 6033


class FuelDialog:
    """Tanks, fuel plan, payload and loading popup"""

    def __init__(self, plan: Plan, panel: "FuelPanel"):
        self._plan = plan
        self._panel = panel

    async def show(self):
        """Tanks drawn on the aircraft, the fuel plan with its inputs, and
        loading or unloading to a target"""
        # target: the typed target, t, None following the block; following:
        # set while the block is copied into the target, so it isn't taken
        # as typed
        state = {
            "tanks": None,
            "contents": None,
            "drawn": None,
            "target": None,
            "following": False,
        }

        def tonnes(value: float | None, minutes: float | None = None) -> str:
            text = "-" if value is None else f"{value:.2f} t"
            if value is not None and minutes is not None:
                text += f" ({int(minutes // 60)}:{int(minutes % 60):02d})"
            return text

        def update_weights(plan: FuelPlan | None):
            """Takeoff and landing weight for the target fuel, amber over MTOW
            or MLW"""
            zfw = self._plan.loading.zfw_kg
            tow = lw = None
            if zfw is not None and target.value is not None:
                tow = zfw + (target.value - self._panel.taxi) * 1000
                if plan and plan.trip is not None:
                    lw = tow - plan.trip * 1000
            for label, name, weight, limit in (
                (tow_value, "TOW", tow, a20n.mtow),
                (lw_value, "LW", lw, a20n.mlw),
            ):
                text = "" if weight is None else f"{name} {weight / 1000:.2f} t"
                if label.text != text:
                    label.set_text(text)
                over = weight is not None and weight > limit
                label.style(f"color: {NOTE_COLOUR if over else 'inherit'}")

        def update_breakdown(plan: FuelPlan | None):
            """The fuel plan's figures, the sim's ZFW and what they're for"""
            zfw = self._plan.loading.zfw_kg
            values = {
                zfw_value: "ZFW -" if zfw is None else f"ZFW {zfw / 1000:.2f} t",
                trip_value: tonnes(plan and plan.trip, plan and plan.trip_min),
                reserve_value: tonnes(plan and plan.route_reserve),
                alternate_value: tonnes(
                    plan and plan.alternate, plan and plan.alternate_min
                )
                + (
                    f" · {self._panel.alternate().icao}"
                    if self._panel.alternate()
                    else ""
                ),
                final_value: tonnes(plan and plan.final),
                block_value: tonnes(plan and plan.block),
            }
            if plan is None:
                values[fuel_info] = "Needs a plan, a cruise level and the sim's ZFW"
            elif plan.trip is None:
                values[fuel_info] = "The route is outside 20-3,100 nm or FL100-FL390"
            else:
                wind = "tailwind" if plan.tailwind_kt >= 0 else "headwind"
                values[fuel_info] = (
                    f"FL{plan.fl} · {plan.air_nm:,.0f} nm air distance · "
                    f"{abs(plan.tailwind_kt):.0f} kt {wind}"
                )
            for label, text in values.items():
                if label.text != text:
                    label.set_text(text)

        def desired() -> dict[int, float] | None:
            """Tank index -> kg to write for the target"""
            tanks = state["tanks"]
            if not tanks:
                return None
            if target.value is None:
                return None
            return layout(tanks, target.value * 1000)

        def draw():
            """The aircraft with the tanks as they are, redrawn only when that
            changes"""
            tanks, contents = state["tanks"], state["contents"]
            if tanks is None or contents is None:
                return
            if state["drawn"] == contents:
                return
            # Inline, so an update replaces the markup without reloading an image
            diagram.set_content(tanks_svg(tanks, contents))
            diagram.set_visibility(True)
            no_tanks.set_visibility(False)
            capacity = sum(t.capacity_kg for t in tanks)
            total = sum(contents[t.index] for t in tanks if t.index < len(contents))
            tanks_total.set_text(f"{total:,.0f}/{capacity:,.0f} kg")
            state["drawn"] = contents

        def tanks_differ(wanted: dict[int, float], contents: list[float]) -> bool:
            """The total FUEL_TOLERANCE_KG or more from what the tanks hold,
            or any tank TANK_TOLERANCE_KG or more from its own"""
            held = {i: contents[i] if i < len(contents) else 0 for i in wanted}
            if abs(sum(wanted.values()) - sum(held.values())) >= FUEL_TOLERANCE_KG:
                return True
            return any(
                abs(kg - held[i]) >= TANK_TOLERANCE_KG for i, kg in wanted.items()
            )

        def update_cg(wanted: dict[int, float] | None):
            """ZFWCG and the CG, with the estimated CG after loading wanted,
            amber off the takeoff trim chart"""

            def percent(v: float | None) -> str:
                return "-" if v is None else f"{v:.1f}%"

            cg = self._plan.loading.cg_mac
            text = f"ZFWCG {percent(self._plan.loading.zfwcg_mac)}\nCG {percent(cg)}"
            after = None
            contents = state["contents"]
            if wanted and contents is not None and tanks_differ(wanted, contents):
                after = self._plan.loading.cg_preview(contents, wanted)
                text += f" → {percent(after)} est."
            off_chart = any(
                v is not None and not a20n.trim.MinCG <= v <= a20n.trim.MaxCG
                for v in (cg, after)
            )
            cg_line.set_text(text)
            cg_line.style(f"color: {NOTE_COLOUR if off_chart else 'inherit'}")

        def update_controls():
            draw()
            plan = self._panel.fuel_plan()
            update_breakdown(plan)
            update_weights(plan)
            if state["target"] is None:
                block = plan.block if plan else None
                state["following"] = True
                target.value = round(block, 1) if block is not None else None
                state["following"] = False
            notes = []
            wanted = desired()
            update_cg(wanted)
            contents = state["contents"]
            if wanted is None or contents is None:
                apply_button.set_text("Load")
                apply_button.disable()
            else:
                change = sum(wanted.values()) - sum(contents)
                if not tanks_differ(wanted, contents):
                    apply_button.set_text("Loaded")
                    apply_button.disable()
                elif abs(change) < FUEL_TOLERANCE_KG:
                    # The same fuel spread differently between the tanks
                    apply_button.set_text("Balance")
                    apply_button.enable()
                else:
                    word = "Load" if change > 0 else "Unload"
                    apply_button.set_text(f"{word} {change / 1000:+.1f} t")
                    apply_button.enable()
                capacity = sum(t.capacity_kg for t in state["tanks"])
                if target.value and target.value * 1000 > capacity:
                    notes.append(f"The tanks hold {capacity / 1000:.1f} t")
            if not self._plan.on_ground:
                apply_button.disable()
                notes.append("Fuel can only be loaded on the ground")
            note.set_text(" · ".join(notes))
            note.set_visibility(bool(notes))

        async def refresh():
            """Read the tanks"""
            result = await self._plan.loading.fuel_tanks()
            if result is None:
                if state["drawn"] != "none":
                    tanks_total.set_text("")
                    diagram.set_visibility(False)
                    no_tanks.set_visibility(True)
                    state["drawn"] = "none"
                    state["tanks"] = state["contents"] = None
                update_controls()
                return
            await read_payload()
            tanks, contents = result
            state["tanks"] = tanks
            # To 10 kg, so fuel burning off doesn't redraw every second
            state["contents"] = [round(c or 0, -1) for c in contents]
            update_controls()

        def plan_input_changed():
            self._panel.taxi = taxi.value or 0.0
            self._panel.extra = extra.value or 0.0
            update_controls()
            self._panel.update()

        def target_changed():
            if state["following"]:
                return
            state["target"] = target.value
            update_controls()

        def reset():
            state["target"] = None
            update_controls()

        def update_board():
            """Board enabled when the passengers or cargo differ from the
            sim's, on the ground"""
            current = state.get("payload")
            inputs = (pax, pax_distrib, fwd_cargo, aft_cargo)
            if current is None or any(i.value is None for i in inputs):
                board_button.disable()
                return
            wanted = (
                round(pax.value),
                round(pax_distrib.value, 2),
                round(fwd_cargo.value),
                round(aft_cargo.value),
            )
            held = (
                round(current[0]),
                round(current[1], 2),
                round(current[2]),
                round(current[3]),
            )
            if wanted != held and self._plan.on_ground:
                board_button.enable()
            else:
                board_button.disable()

        async def read_payload():
            """Fill the passengers and cargo from the sim once, when its values
            first arrive; later updates leave the inputs alone"""
            if state.get("payload") is not None:
                return
            state["payload"] = await self._plan.loading.payload()
            if state["payload"] is not None:
                count, distrib, fwd, aft = state["payload"]
                pax_distrib.value = distrib
                fwd_cargo.value = min(round(fwd), MAX_FWD_HOLD_KG)
                aft_cargo.value = min(round(aft), MAX_AFT_HOLD_KG)
                pax.value = min(round(count), MAX_PAX)
            update_board()

        async def board():
            with disable(board_button):
                boarded = (
                    round(pax.value),
                    round(pax_distrib.value, 2),
                    round(fwd_cargo.value),
                    round(aft_cargo.value),
                )
                if await self._plan.loading.set_payload(*boarded):
                    # What was boarded, so Board turns off until it changes
                    state["payload"] = boarded
                else:
                    ui.notify(
                        "Payload can only be loaded on the ground", type="warning"
                    )
                update_board()
            update_controls()
            self._panel.update()

        async def apply():
            wanted = desired()
            if wanted is None:
                return
            with disable(apply_button):
                if not await self._plan.loading.set_fuel(wanted):
                    ui.notify("Fuel can only be loaded on the ground", type="warning")
                else:
                    # The button stays off until the new fuel is read back
                    apply_button.set_text("Loading")
                    await asyncio.sleep(FUEL_SETTLE_S)
                await refresh()
            self._panel.update()

        with (
            ui.dialog() as dialog,
            ui.card().classes("text-sm").style("max-width: 820px"),
        ):
            ui.label("Fuel").classes("text-h6")
            # Passengers across the top, spread from the front (0) to the back (1)
            with ui.row().classes("w-full items-center no-wrap gap-2"):
                ui.label("Passengers")
                pax = (
                    ui.slider(min=0, max=MAX_PAX, step=1, value=0)
                    .props("label-always")
                    .classes("flex-1 min-w-0")
                )
                pax.on_value_change(lambda: update_board())
                ui.label("Fwd").classes("ml-4")
                pax_distrib = ui.slider(min=0, max=1, step=0.05, value=0.5).classes(
                    "flex-1 min-w-0"
                )
                pax_distrib.on_value_change(lambda: update_board())
                ui.label("Aft")
                board_button = ui.button("Board", on_click=board)
                board_button.tooltip("Load the passengers and cargo")
            # Cargo in each hold, kg
            with ui.row().classes("w-full items-center no-wrap gap-2 mt-4"):
                ui.label("Fwd hold")
                fwd_cargo = (
                    ui.slider(min=0, max=MAX_FWD_HOLD_KG, step=1, value=0)
                    .props("label-always")
                    .classes("flex-1 min-w-0")
                )
                fwd_cargo.on_value_change(lambda: update_board())
                ui.label("Aft hold").classes("ml-4")
                aft_cargo = (
                    ui.slider(min=0, max=MAX_AFT_HOLD_KG, step=1, value=0)
                    .props("label-always")
                    .classes("flex-1 min-w-0")
                )
                aft_cargo.on_value_change(lambda: update_board())
            # The fuel plan and its inputs beside the tanks
            with ui.row().classes("w-full no-wrap items-start gap-4"):
                with ui.column().classes("flex-1 min-w-0 gap-1"):
                    # The fuel plan: ZFW from the sim, taxi and extra typed in
                    # their rows
                    with ui.grid(columns="auto auto").classes(
                        "gap-x-6 gap-y-0 items-center"
                    ):

                        def figure(name: str, bold: bool = False):
                            weight = " font-bold" if bold else ""
                            ui.label(name).classes(weight)
                            return ui.label("-").classes("text-right" + weight)

                        def entry(name: str, value: float):
                            ui.label(name)
                            return (
                                ui.number(
                                    value=value,
                                    min=0,
                                    step=0.1,
                                    suffix="t",
                                    format="%.2f",
                                    on_change=plan_input_changed,
                                )
                                .props("dense borderless input-class=text-right")
                                .classes("w-24 justify-self-end")
                            )

                        taxi = entry("Taxi", self._panel.taxi)
                        trip_value = figure("Trip")
                        reserve_value = figure("Route reserve")
                        alternate_value = figure("Alternate")
                        final_value = figure("Final reserve")
                        extra = entry("Extra", self._panel.extra)
                        block_value = figure("Block", bold=True)
                    fuel_info = ui.label("")
                with ui.column().classes("gap-0 items-center shrink-0 relative"):
                    # The sim's ZFW, the ZFWCG and the CG now and, when loading
                    # would move it, after, over the drawing's top left corner
                    with ui.column().classes("absolute top-0 left-0 z-10 gap-0"):
                        zfw_value = ui.label("-")
                        zfw_value.tooltip("ZFW: the sim's weight less its fuel")
                        tow_value = ui.label("")
                        tow_value.tooltip(
                            f"Takeoff weight: ZFW + target fuel - taxi; MTOW {a20n.mtow:,} kg"
                        )
                        lw_value = ui.label("")
                        lw_value.tooltip(
                            f"Landing weight: takeoff weight - trip fuel; MLW {a20n.mlw:,} kg"
                        )
                        cg_line = ui.label("").style("white-space: pre-line")
                        cg_line.tooltip(
                            "ZFWCG and the estimate need the MAC length, measured the "
                            "first time fuel is loaded or unloaded"
                        )
                    # Fuel on board against the tanks' capacity, top right
                    tanks_total = (
                        ui.label("")
                        .classes("absolute top-0 right-0 z-10 text-right")
                        .style("white-space: pre-line")
                    )
                    tanks_total.tooltip("Fuel on board / the tanks' capacity")
                    # Built by tanks_svg from numbers and escaped text only
                    diagram = ui.html("", sanitize=False).style(
                        f"width: {TANKS_WIDTH}px"
                    )
                    diagram.set_visibility(False)
                    no_tanks = ui.label("The tanks need the sim")
                    note = ui.label("").style(f"color: {NOTE_COLOUR}")
                    note.set_visibility(False)
            # Loading, then Close
            with ui.row().classes("w-full items-center justify-end gap-2"):
                target = (
                    ui.number(
                        min=0,
                        step=0.1,
                        suffix="t",
                        format="%.1f",
                        on_change=target_changed,
                    )
                    .props("dense hide-bottom-space")
                    .classes("w-24")
                )
                target.tooltip("Target fuel: the block until changed")
                apply_button = ui.button("Load", on_click=apply)
                ui.button("Reset", on_click=reset).props("flat")
                ui.button("Close", on_click=dialog.close).props("flat")
            ui.timer(1, refresh)
        dialog.on("hide", dialog.delete)
        await refresh()
        await read_payload()
        dialog.open()
