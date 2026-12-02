from dataclasses import dataclass
import logging
from pathlib import Path
from typing import TYPE_CHECKING

from nicegui import ui

from ..ground.dialog import GroundDialog
from .widgets import Card, Col, LogElementHandler, Row, ToggleButton

if TYPE_CHECKING:
    from .app import UI

APPROACH_HELP = """
**Flying a 3° approach**

- **FPA:** push TRK-FPA and set −3.0; it holds the path at any speed.
  Hand flying, keep the bird just below the 2.5° mark.
- **ILS:** on the intercept heading push APPR to capture LOC and G/S.
- **Check height against distance:** about 300ft per nm above the runway.

| Distance | Height |
|---|---|
| 10nm | 3200ft |
| 5nm | 1600ft |
| 3nm | 950ft |
| 2nm | 650ft |

High: steepen a little; low: shallow a little; then back to −3°.

- **VS:** height × ground speed ÷ (60 × distance), or ground speed × 5.3 on
  a 3° path; final ground speed is Vapp − headwind.
- **Distance:** LS on shows the ILS DME on the PFD; the ND shows the
  distance to the runway when it is in the FPLN.
"""


@dataclass
class Controls:
    """The page's widgets that UI reads or sets after building it"""

    plan_select: ui.select
    spinner: ui.spinner
    clock: ui.label
    flight_no: ui.input
    cost_index: ui.input
    cruise_alt: ui.input
    route: ui.input
    live_weather: ToggleButton


def build_page(app: "UI") -> Controls:
    """The page: plan and flight cards, the log and the map, with the help
    and popup dialogs"""
    ui.page_title("X-Plane")
    ui.dark_mode().enable()
    ui.add_css(Path(__file__).parent / "style.css")
    charts = Path(__file__).parent.parent / "charts"
    ui.add_css(charts / "pan_zoom.css")
    ui.add_head_html(f"<script>{(charts / 'pan_zoom.js').read_text()}</script>")
    ui.query(".nicegui-content").classes("flex-row")

    with Row():
        with Col():
            with Card():
                with Row().classes("flex-nowrap items-center").style("flex: none"):
                    plan_select = (
                        ui.select(
                            [],
                            on_change=lambda e: app.select_plan(e.value),
                            with_input=True,
                        )
                        .classes("flex-1 w-50")
                    )
                    spinner = ui.spinner(size="lg")
                    spinner.set_visibility(False)
                    with ui.button_group():
                        plan_refresh_button = ui.button(
                            icon="refresh",
                            on_click=lambda e: app.update_plans(),
                        )
                        plan_refresh_button.tooltip("Refresh plans")
                        divert_button = ui.button(
                            icon="alt_route", on_click=app.open_divert
                        )
                        divert_button.tooltip("Divert to a nearby airport")
                        planner_button = ui.button(
                            icon="table_view", on_click=app.open_planner
                        )
                        planner_button.tooltip("Plans table and new plans")
                        help_button = ui.button(
                            icon="help_outline", on_click=lambda: help_dialog.open()
                        )
                        help_button.tooltip("Flying a 3° approach")
                # The three share the row's width equally
                with Row().classes("flex-nowrap items-center").style("flex: none"):
                    flight_no = ui.input(
                        "Flight No.", value="A123", placeholder="Flight No."
                    ).classes("flex-1 min-w-0")
                    cost_index = ui.input(
                        "Cost", value="20", placeholder="Cost Code"
                    ).classes("flex-1 min-w-0")
                    cruise_alt = ui.input(
                        "Cruise Alt.",
                        value="",
                        placeholder="Cruise Alt",
                        prefix="FL",
                    ).classes("flex-1 min-w-0")
            with Card(grow=True):
                # Rows keep their natural height rather than sharing the
                # card's stretched height
                with Row().style("flex: none"):
                    clock = (
                        ui.label("--:--:--")
                        .style("font-family: DSEG7; font-size: 1.5rem")
                        .classes("flex-1")
                    )
                    with ui.button_group():
                        restore_popups_button = ui.button(
                            icon="window",
                            on_click=app.restore_popups,
                        )
                        restore_popups_button.tooltip("Restore popups")
                        app._map.build_click_toggle()
                        clear_scratchpad = ui.button(
                            icon="backspace",
                            on_click=lambda: app._plan._rest.clear_scratchpad(),
                        )
                        clear_scratchpad.tooltip("Clear scratchpad")
                        app._map.build_centre_toggle()
                with Row().classes("items-start").style("flex: none"):
                    # The text wraps beside the buttons rather than pushing
                    # them onto a line of their own
                    app._lines.build()
                    with ui.button_group().classes("shrink-0"):
                        mcdu_init_button = ui.button(
                            icon="computer",
                            on_click=lambda e: app.init_mcdu(e.sender),
                        )
                        mcdu_init_button.tooltip("Init MCDU")
                        spawn_aircaft_button = ui.button(
                            icon="add_road",
                            on_click=app.move_aircraft_to_runway,
                        )
                        spawn_aircaft_button.tooltip(
                            "Spawn aircraft at departure airport runway"
                        )
                        spawn_aircaft_gate_button = ui.button(
                            icon="luggage",
                            on_click=app.move_aircraft_to_gate,
                        )
                        spawn_aircaft_gate_button.tooltip(
                            "Spawn aircraft at departure airport gate"
                        )
                        ground_button = ui.button(
                            icon="local_shipping", on_click=GroundDialog(app._plan).show
                        )
                        ground_button.tooltip(
                            "Ground services: chocks, power, doors, jetway, pushback"
                        )
                # Fuel and the alternate across the full width, under the buttons
                with ui.row().classes("w-full gap-x-1 gap-y-0").style(
                    "font-size: 0.85rem; flex: none"
                ):
                    ui.label("FUEL")
                    app._fuel.build()
                    # The alternate on the fuel line, as it feeds the block
                    ui.label("·")
                    ui.label("ALTN")
                    app._alternate.build()
                with Row().classes("flex-nowrap items-center").style("flex: none"):
                    route = ui.input("Route", value="").classes("flex-1")
                    with ui.button_group().classes("shrink-0"):
                        copy_route_button = ui.button(
                            icon="content_paste",
                            on_click=lambda: ui.clipboard.write(route.value),
                        )
                        copy_route_button.tooltip("Copy route to clipboard")
                        live_weather = ToggleButton(icon="public")
                        live_weather.tooltip(
                            "Live METARs from aviationweather.gov and winds "
                            "from NOAA instead of X-Plane's real weather"
                        )
                        # After ToggleButton's own handler, so value is the new state
                        live_weather.on("click", app.toggle_live_weather)
                        charts_button = ui.button(
                            icon="map", on_click=lambda: app._charts.show(choose=True)
                        )
                        charts_button.tooltip("Charts: any airport's approach, VFR or airport chart")
                app._weather.build()
                app._progress.build()
                app._landing_score.build()
                app._tracker.build()

            with Card(grow=True):
                log = ui.log(max_lines=5).style("height: 80px")
                log_handler = LogElementHandler(log)
                logging.getLogger().addHandler(log_handler)
                ui.context.client.on_disconnect(
                    lambda: logging.getLogger().removeHandler(log_handler)
                )

        with Card(grow=True):
            app._map.build()
    controls = Controls(
        plan_select=plan_select,
        spinner=spinner,
        clock=clock,
        flight_no=flight_no,
        cost_index=cost_index,
        cruise_alt=cruise_alt,
        route=route,
        live_weather=live_weather,
    )
    with ui.dialog() as help_dialog, ui.card():
        ui.markdown(APPROACH_HELP)
    app._takeoff.build()
    app._charts.build()
    app._landing.build()
    return controls
