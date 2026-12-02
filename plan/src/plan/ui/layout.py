from dataclasses import dataclass

from nicegui import ui

from .widgets import ToggleButton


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
