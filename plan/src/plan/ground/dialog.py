from nicegui import ui

from ..core.plan import Plan


class GroundDialog:
    """Ground services popup"""

    def __init__(self, plan: Plan):
        self._plan = plan

    def show(self):
        """Chocks and external power as switches following the sim, and
        buttons for the doors, jetway, service trucks, pushback, de-icing and
        the ISCS"""
        # Set while a switch is moved to follow the sim, so it isn't taken as
        # a request
        following = {"on": False}

        def run(name: str):
            async def handler():
                await self._plan.ground.command(name)

            return handler

        async def chocks_changed():
            if not following["on"] and chocks.value is not None:
                await self._plan.ground.set_chocks(chocks.value)

        async def power_changed():
            state = self._plan.ground.state["ext_power"]
            if not following["on"] and state is not None and power.value != state:
                await self._plan.ground.toggle_ext_power()

        def refresh():
            """Switches and the tug status from the sim"""
            state = self._plan.ground.state
            following["on"] = True
            for switch, key in ((chocks, "chocks"), (power, "ext_power")):
                if state[key] is not None and switch.value != state[key]:
                    switch.value = state[key]
            following["on"] = False
            tug = state["pushback"]
            text = "Tug -" if tug is None else ("Tug attached" if tug else "No tug")
            if tug_label.text != text:
                tug_label.set_text(text)

        def buttons(title: str, rows: list[tuple[str, str, str]]):
            with ui.row().classes("w-full items-center gap-2"):
                ui.label(title).classes("w-24 font-bold")
                for text, name, tip in rows:
                    ui.button(text, on_click=run(name)).props("dense").tooltip(tip)

        with (
            ui.dialog() as dialog,
            ui.card().classes("text-sm").style("min-width: 460px"),
        ):
            ui.label("Ground services").classes("text-h6")
            with ui.row().classes("w-full items-center gap-6"):
                chocks = ui.switch("Chocks", on_change=chocks_changed)
                power = ui.switch("External power", on_change=power_changed)
            buttons(
                "Doors",
                [
                    ("Open", "doors_open", "Set every door to open"),
                    ("Auto", "doors_auto", "Set every door to automatic"),
                    ("Close", "doors_close", "Set every door to closed"),
                ],
            )
            buttons(
                "Services",
                [
                    ("Jetway", "jetway", "Attach or remove the jetways"),
                    ("Trucks", "service", "Service the aircraft with ground trucks"),
                ],
            )
            with ui.row().classes("w-full items-center gap-2"):
                ui.label("Pushback").classes("w-24 font-bold")
                for text, name, tip in (
                    (
                        "Auto",
                        "pushback_auto",
                        "ToLiss automatic pushback, as set in the ISCS",
                    ),
                    (
                        "Straight",
                        "pushback_straight",
                        "X-Plane pushback, straight back",
                    ),
                    ("Nose left", "pushback_left", "X-Plane pushback, nose 90° left"),
                    (
                        "Nose right",
                        "pushback_right",
                        "X-Plane pushback, nose 90° right",
                    ),
                    ("Stop", "pushback_stop", "Stop the pushback and release the tug"),
                ):
                    ui.button(text, on_click=run(name)).props("dense").tooltip(tip)
                tug_label = ui.label("")
            buttons(
                "De-icing",
                [
                    ("Quick", "deice_quick", "Apply de-icing fluid at once"),
                    (
                        "Animated",
                        "deice_animated",
                        "Apply de-icing fluid with the truck",
                    ),
                ],
            )
            with ui.row().classes("w-full items-center justify-end gap-2"):
                ui.button("ISCS", on_click=run("iscs")).props("flat").tooltip(
                    "Open ToLiss's ISCS window"
                )
                ui.button("Close", on_click=dialog.close).props("flat")
            ui.timer(1, refresh)
        dialog.on("hide", dialog.delete)
        refresh()
        dialog.open()
