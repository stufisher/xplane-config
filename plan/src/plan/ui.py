import argparse
import asyncio
import base64
from html import escape
from dataclasses import replace
from contextlib import contextmanager
import logging
import math
import os
import time
import uuid
import webbrowser

from nicegui import Client, ui, app, background_tasks, events, run
from nicegui.element import Element

from .plan import Plan
from .apt import APT
from .fms import FMSPlan, Waypoint, latlon_to_fms
from .alternate import Alternate, alternates
from .fuel import alternate_fl
from .generate import Generator, block_minutes, nm, reciprocal_runway, runway_heading
from .divert import (
    ON_PATH_FT,
    WELL_OFF_PATH_FT,
    Divert,
    glide_check,
    next_phase,
    plan_route,
    runway_ends,
    speeds,
    vectors,
)
from .divert_view import DivertDialog, ils_text
from .chart import (
    approach_label,
    approach_names,
    chart_airports,
    read_approach,
    traffic_patterns,
)
from .chart_view import chart_svg, hold_paths, missed_path
from .airport_diagram import read_diagram
from .airport_view import AIRCRAFT_ID, airport_svg, projection as airport_projection
from .vfr import read_vfr
from .vfr_view import vfr_svg
from .enroute import (
    enroute_hazards,
    enroute_text,
    enroute_wind,
    path_waypoints,
    position_along,
    route_length,
    route_points,
)
from .generate_view import (
    PlannerDialog,
    CHANGE_COLOUR,
    approach_text,
    approach_colour,
    planned_landing,
    approach_tip,
    runway_wind,
    wind_tip,
    runway_change_text,
    severity_colour,
)
from .weather import HAZARD_ICONS, challenge, icing_reason, is_wet, metar_wind, wet_reason
from .grib import WindsAloft, latest_grib
from .places import download_missing
from .route_map import (
    ICON_DIAMOND,
    ICON_PLANE,
    ROTATED_MARKER_JS,
    TOOLTIP_OPTIONS,
    draw_route,
    fit_route,
    remove_layers,
)
from .to.airframe import a20n
from .to.view import takeoff_svg
from .landing_view import landing_svg
from .touchdown import Touchdown, compare, locate, share_grade
from .fuel import TAXI_T, FuelPlan, fuel_plan, layout
from .fuel_view import WIDTH as TANKS_WIDTH, tanks_svg
from .xplane import DEFAULT_XPLANE_DIR, XPlanePaths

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

# Ground speed below which an ETA comes from the block time estimate
MIN_ETA_SPEED_KT = 50
# Chrome app window size that fits the whole UI
DEFAULT_WINDOW_SIZE = "956x652"
# Seconds to wait after the last window disconnects before exiting, as a
# reload disconnects briefly before the page connects again
EXIT_GRACE_S = 5

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)
httpx_logger = logging.getLogger("httpx")
httpx_logger.setLevel(logging.WARNING)


def weather_text(metar) -> str:
    """Format a METAR for display; temp and press are absent from some reports."""
    parts = [
        metar.temp.string("C") if metar.temp else None,
        metar.wind(),
        metar.visibility(),
        metar.press.string("mb") if metar.press else None,
        metar.present_weather(),
    ]
    return ", ".join(part for part in parts if part)


def plan_detail(plan) -> tuple[tuple[str, str, str], tuple[str, str, str, str]]:
    """Departure line split around the runway name and the arrival line split
    around the approach and runway, so each can carry a tooltip; each in the
    order it is flown, a transition as NAME.TRANS"""

    def named(name, trans):
        if not name:
            return "-"
        return f"{name}.{trans}" if trans else name

    dep = ("DEP", plan.DEPRWY or "-", f"· {named(plan.SID, plan.SIDTRANS)}")
    arr = (
        f"ARR {named(plan.STAR, plan.STARTRANS)} ·",
        named(plan.APP, plan.APPTRANS),
        plan.DESRWY or "-",
        "",
    )
    return dep, arr


@contextmanager
def disable(button: ui.button):
    button.disable()
    try:
        yield
    finally:
        button.enable()


# Zoom and pan for an SVG in the element HOST_ID by changing its viewBox:
# wheel zooms about the cursor, drag pans, double-click resets. It waits for
# the element, which arrives after the call that creates it.
PAN_ZOOM_JS = """
(() => {
  const start = () => {
    const host = document.getElementById("HOST_ID");
    const svg = host && host.querySelector("svg");
    if (!svg) return setTimeout(start, 50);
    // Fill the host, the whole chart in view
    svg.setAttribute("width", "100%");
    svg.setAttribute("height", "100%");
    const box = svg.viewBox.baseVal;
    const full = [box.x, box.y, box.width, box.height];
    let view = full.slice();
    const show = () => svg.setAttribute("viewBox", view.join(" "));
    // Screen point to chart units, through the given or current transform
    const toChart = (e, matrix) => {
      const p = svg.createSVGPoint();
      p.x = e.clientX;
      p.y = e.clientY;
      return p.matrixTransform((matrix || svg.getScreenCTM()).inverse());
    };
    svg.style.cursor = "grab";
    svg.style.touchAction = "none";
    // Dragging pans the chart rather than selecting its text
    svg.style.userSelect = "none";
    svg.style.webkitUserSelect = "none";
    svg.addEventListener("wheel", (e) => {
      e.preventDefault();
      const p = toChart(e);
      const w = Math.min(full[2], Math.max(full[2] / 20, view[2] * (e.deltaY < 0 ? 0.85 : 1 / 0.85)));
      const k = w / view[2];
      view = [p.x - (p.x - view[0]) * k, p.y - (p.y - view[1]) * k, w, view[3] * k];
      show();
    }, { passive: false });
    let drag = null;
    svg.addEventListener("pointerdown", (e) => {
      e.preventDefault();
      const matrix = svg.getScreenCTM();
      drag = { matrix, start: toChart(e, matrix), view: view.slice() };
      svg.setPointerCapture(e.pointerId);
      svg.style.cursor = "grabbing";
    });
    svg.addEventListener("pointermove", (e) => {
      if (!drag) return;
      const p = toChart(e, drag.matrix);
      view[0] = drag.view[0] - (p.x - drag.start.x);
      view[1] = drag.view[1] - (p.y - drag.start.y);
      show();
    });
    const stop = () => { drag = null; svg.style.cursor = "grab"; };
    svg.addEventListener("pointerup", stop);
    svg.addEventListener("pointercancel", stop);
    svg.addEventListener("dblclick", () => { view = full.slice(); show(); });
  };
  start();
})();
"""

# Takeoff notes: wet set from the METAR, icing conditions
NOTE_COLOUR = "#ffc107"
# Fuel on board short of the block, or expected at the destination short of
# alternate and final reserve
FUEL_SHORT_COLOUR = "#f44336"
# The alternates are found again this often, for weather changes, s
ALTERNATES_REFRESH_S = 300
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
# Diversion text, as the diversion box shows it
DIVERT_COLOUR = "orange"
# Arrival changed in the landing popup, apart from the plan file
OVERRIDE_COLOUR = "#29b6f6"


# Arrow colours against the previous landing: better and worse
BETTER_COLOUR = "#4caf50"
WORSE_COLOUR = "#f44336"


# Colours of a landing part's own grade
# Seconds the landing popup stays up after touchdown
LANDING_POPUP_S = 30
PART_COLOURS = {"good": "#4caf50", "fair": "#ffc107", "bad": "#f44336"}


def coloured(text, grade):
    return f'<span style="color: {PART_COLOURS[grade]}">{text}</span>' if grade else text


def _change_arrow(change) -> str:
    """▲/▼ for which way a value moved, green when better, red when worse"""
    if not change or not change[0]:
        return ""
    direction, quality = change
    colour = BETTER_COLOUR if quality > 0 else WORSE_COLOUR if quality < 0 else "inherit"
    return f' <span style="color: {colour}">{"▲" if direction > 0 else "▼"}</span>'


def landing_detail_html(touchdown: Touchdown, previous: Touchdown | None) -> str:
    """Score breakdown for the landing popup: each part's value and points,
    with arrows for which way the value moved since the previous landing,
    green when better and red when worse; then groundspeed against Vapp"""
    changes = compare(previous, touchdown) if previous else {}
    before = {name: points for name, points, _ in previous.parts} if previous else {}
    measured = {
        "Float": lambda t: round(t.float_s, 1),
        "Flare": lambda t: round(abs(t.flare_q), 1),
        "Nose lowering": lambda t: round(abs(t.nose_rate), 1),
    }
    keys = {"Touchdown rate": "vs", "Peak G": "g", "Touchdown point": "point", "Centreline": "centre"}
    values = {
        "Touchdown rate": f"{touchdown.vs_fpm:.0f} fpm",
        "Peak G": f"{touchdown.g:.2f} g",
        "Float": f"{touchdown.float_s:.1f} s",
        "Flare": f"{touchdown.flare[0]} ({touchdown.flare_q:+.1f}°/s)",
        "Nose lowering": f"{abs(touchdown.nose_rate):.1f}°/s",
    }
    if touchdown.runway:
        values["Touchdown point"] = f"RW{touchdown.runway} {touchdown.point_text}"
        values["Centreline"] = touchdown.centre_text
    cell = 'style="padding: 2px 8px"'
    rows = []
    for name, points, out_of in touchdown.parts:
        if name in keys:
            change = changes.get(keys[name])
        elif previous:
            # Which way the value moved; better or worse by its points
            old, new = measured[name](previous), measured[name](touchdown)
            gained = round(points) - round(before[name])
            change = ((new > old) - (new < old), (gained > 0) - (gained < 0))
        else:
            change = None
        rows.append(
            f"<tr><td {cell}>{name}</td>"
            f"<td {cell}>{escape(values[name])}{_change_arrow(change)}</td>"
            f'<td {cell} align="right">'
            f"{coloured(f'{points:.0f}/{out_of}', share_grade(points, out_of))}</td></tr>"
        )
    if touchdown.groundspeed_kt is not None:
        # Not scored: the wind moves groundspeed away from Vapp
        gs = f"{touchdown.groundspeed_kt:.0f} kt"
        if touchdown.vapp:
            gs += f" (Vapp {touchdown.vapp:.0f}, {touchdown.groundspeed_kt - touchdown.vapp:+.0f}"
            if touchdown.headwind:
                wind = "headwind" if touchdown.headwind > 0 else "tailwind"
                gs += f", {abs(touchdown.headwind):.0f} kt {wind}"
            gs += ")"
        rows.append(f"<tr><td {cell}>Groundspeed</td><td {cell}>{gs}</td><td {cell}></td></tr>")
    score_change = changes.get("score")
    head = (
        f'<div style="font-size: 1.6em; font-weight: bold">'
        f"{coloured(f'{touchdown.score}/100 {touchdown.rating}', touchdown.score_grade)}"
        f"{_change_arrow(score_change)}</div>"
    )
    extras = []
    if touchdown.pitch is not None:
        extras.append(f"Pitch {touchdown.pitch:.1f}°")
    if touchdown.bank is not None:
        extras.append(f"Bank {touchdown.bank:+.1f}°")
    if touchdown.bounces:
        extras.append(touchdown.bounces_text)
    return (
        f"{head}<table>{''.join(rows)}</table>"
        f"<div>At touchdown: {' · '.join(extras)}</div>"
    )


def landing_html(touchdown: Touchdown, previous: Touchdown | None) -> str:
    """The landing line, each part coloured by its own grade, green good to
    red bad, with an arrow for which way it moved since the previous landing,
    green when better and red when worse"""

    changes = compare(previous, touchdown) if previous else {}

    def arrow(key):
        return _change_arrow(changes.get(key))

    parts = [
        coloured(f"<b>{touchdown.score}/100</b>", touchdown.score_grade) + arrow("score"),
        coloured(f"{touchdown.vs_fpm:.0f} fpm {touchdown.grade}", touchdown.vs_grade) + arrow("vs"),
        coloured(f"{touchdown.g:.2f} g", touchdown.g_grade) + arrow("g"),
    ]
    if touchdown.bounces:
        parts.append(touchdown.bounces_text)
    if touchdown.runway:
        point = coloured(touchdown.point_text, touchdown.point_grade)
        centre = coloured(touchdown.centre_text, touchdown.centre_grade)
        parts.append(
            f"{escape(touchdown.icao)} RW{escape(touchdown.runway)} {point}{arrow('point')}, "
            f"{centre}{arrow('centre')}"
        )
    return "Landing: " + " · ".join(parts)


def _arrival_fields(plan):
    return (plan.DESRWY, plan.APP, plan.APPTRANS, plan.STAR, plan.STARTRANS)


def _route_fields(plan):
    """The departure and arrival choices a plan copy can change"""
    return (plan.DEPRWY, plan.SID, plan.SIDTRANS) + _arrival_fields(plan)


class LogElementHandler(logging.Handler):
    """A logging handler that emits messages to a log element."""

    def __init__(self, element: ui.log, level: int = logging.NOTSET) -> None:
        self.element = element
        super().__init__(level)

    def emit(self, record: logging.LogRecord) -> None:
        try:
            msg = self.format(record)
            level_styles = {
                "ERROR": "text-red",
                "WARNING": "text-orange",
                "INFO": "text-gray",
            }
            self.element.push(msg, classes=level_styles.get(record.levelname, "INFO"))
        except Exception:
            self.handleError(record)


class Row(Element):
    def __init__(self) -> None:
        super().__init__(tag="div")
        self.classes("flex flex-1 gap-(--nicegui-default-gap)")


class Col(Element):
    def __init__(self, gap=1) -> None:
        super().__init__(tag="div")
        self.classes(f"flex-col flex flex-1 gap-{gap*3}")


class Card(ui.card):
    def __init__(self, grow=False, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.style("align-items: normal")
        self.classes("items-baseline gap-1" + (" flex-1" if grow else ""))


class ToggleButton(ui.button):
    def __init__(self, *args, state=False, **kwargs) -> None:
        self._state = state
        super().__init__(*args, **kwargs)
        self.on("click", self.toggle)

    @property
    def value(self):
        return self._state

    def toggle(self) -> None:
        self._state = not self._state
        self.update()

    def update(self) -> None:
        with self.props.suspend_updates():
            self.props(f'color={"secondary" if self._state else "primary"}')
        super().update()


class UI:
    def __init__(
        self,
        paths: XPlanePaths = XPlanePaths(),
        host: str = "localhost",
        rest_drefs: bool = False,
        is_offline: bool = False,
        rest_port: int = 8086,
    ):
        self._apt = APT(paths)
        self._plan = Plan(
            self._apt,
            self.update_time,
            self.update_location,
            paths,
            on_touchdown=self.on_touchdown,
            host=host,
            rest_drefs=rest_drefs,
            is_offline=is_offline,
            rest_port=rest_port,
        )
        self._generator = Generator(paths)
        self._divert = Divert(self._generator)
        # Airport label and runway being diverted to, None when not diverting
        self._divert_target = None
        # Approach to the diversion runway, None for a visual
        self._divert_approach = None
        # Plan path -> the plan with the arrival chosen in the landing popup
        # and its procedures; shown in the UI only, the plan file keeps its own
        self._arrival_overrides: dict[str, FMSPlan] = {}
        # ICAO -> label of every airport with procedures, read on first use
        self._chart_airports: dict[str, str] | None = None
        # Airport chart element and its projection while it's shown, for
        # placing the aircraft on it
        self._chart_aircraft = None
        # The last landing, shown in the landing popup
        self._last_touchdown: Touchdown | None = None
        self._previous_touchdown: Touchdown | None = None
        # Fuel popup inputs, t
        self._fuel_taxi = TAXI_T
        self._fuel_extra = 0.0
        # Route length, nm, average tailwind, kt, and route points of the
        # current plan, for the fuel prediction
        self._fuel_route: tuple[float, float] | None = None
        self._fuel_points = []
        # Suitable alternates for a destination, nearest first, the ICAO they
        # were found for, and the one picked in the alternate popup by plan
        # file, none following the nearest
        self._alternates: list[Alternate] = []
        self._alternates_for = None
        self._alternate_picks: dict[str, Alternate] = {}
        # When the alternates were last found, monotonic s
        self._alternates_at = 0.0
        # (ICAO, approach) -> its missed approach and holds as map waypoints,
        # None while being read
        self._missed_paths: dict[tuple[str, str], tuple | None] = {}
        self._divert_layers = []
        # Route length when the diversion started, for its progress bar
        self._divert_total = None
        # Fixed points of the diversion, set from the first position, and the
        # leg being flown
        self._divert_route = None
        self._divert_phase = "direct"
        self._paths = paths
        self._winds_aloft = None
        self._background_running = True
        self._map_layers = []
        self._log_handler = None
        self._last_location_update_time = 0
        self._map_center = None
        # Takeoff conditions, set in the takeoff popup; wet follows the
        # departure METAR until set by hand, which lasts until another plan
        self._to_wet_override: bool | None = None
        self._to_flaps = 1
        self._to_packs = True
        self._to_anti_ice = False
        self._time_label = None

    async def startup(self):
        await self._plan._init()

    def page(self):
        ui.page_title("X-Plane")
        if 1:
            dark = ui.dark_mode()
            dark.enable()
            ui.add_css(
                ".leaflet-control-zoom-in, .leaflet-control-zoom-out, .leaflet-control-attribution, .leaflet-layer { filter: invert(100%) hue-rotate(180deg) brightness(90%) contrast(90%); }"
            )

        ui.add_css(
            """
            @font-face{
                font-family: "DSEG7";
                src: url('/assets/DSEG7ClassicMini-Regular.ttf') format('truetype');
                font-weight: normal;
                font-style: normal;
            }
            .nicegui-markdown p {
                margin-top: 0;
            }
            /* Narrower toolbar buttons */
            .q-btn-group > .q-btn {
                padding-left: 10px;
                padding-right: 10px;
            }
            .leaflet-tooltip.leaflet-tooltip-right {
                background: none;
                border: none;
                padding: 0 6px;
                color: pink;
                margin-left: 0;
            }

            .leaflet-tooltip-right:before {
                border: none !important;
            }
        """
        )
        ui.query(".nicegui-content").classes("flex-row")

        with Row():
            with Col():
                with Card():
                    with Row().classes("flex-nowrap items-center").style("flex: none"):
                        self._plan_select = (
                            ui.select(
                                [],
                                on_change=lambda e: self.select_plan(e.value),
                                with_input=True,
                            )
                            .classes("flex-1 w-50")
                        )
                        self._spinner = ui.spinner(size="lg")
                        self._spinner.set_visibility(False)
                        with ui.button_group():
                            plan_refresh_button = ui.button(
                                icon="refresh",
                                on_click=lambda e: self.update_plans(),
                            )
                            plan_refresh_button.tooltip("Refresh plans")
                            divert_button = ui.button(
                                icon="alt_route", on_click=self.open_divert
                            )
                            divert_button.tooltip("Divert to a nearby airport")
                            planner_button = ui.button(
                                icon="table_view", on_click=self.open_planner
                            )
                            planner_button.tooltip("Plans table and new plans")
                            help_button = ui.button(
                                icon="help_outline", on_click=lambda: self._help_dialog.open()
                            )
                            help_button.tooltip("Flying a 3° approach")
                    # The three share the row's width equally
                    with Row().classes("flex-nowrap items-center").style("flex: none"):
                        self._flight_no = ui.input(
                            "Flight No.", value="A123", placeholder="Flight No."
                        ).classes("flex-1 min-w-0")
                        self._code_code = ui.input(
                            "Cost", value="20", placeholder="Cost Code"
                        ).classes("flex-1 min-w-0")
                        self._cruise_alt = ui.input(
                            "Cruise Alt.",
                            value="",
                            placeholder="Cruise Alt",
                            prefix="FL",
                        ).classes("flex-1 min-w-0")
                with Card(grow=True):
                    # Rows keep their natural height rather than sharing the
                    # card's stretched height
                    with Row().style("flex: none"):
                        self._time_label = (
                            ui.label("--:--:--")
                            .style("font-family: DSEG7; font-size: 1.5rem")
                            .classes("flex-1")
                        )
                        with ui.button_group():
                            restore_popups_button = ui.button(
                                icon="window",
                                on_click=self.restore_popups,
                            )
                            restore_popups_button.tooltip("Restore popups")
                            self._map_click_to_scratchpad = ToggleButton(
                                icon="add_location"
                            )
                            self._map_click_to_scratchpad.tooltip(
                                "Enable map click to scratchpad"
                            )
                            clear_scratchpad = ui.button(
                                icon="backspace",
                                on_click=lambda: self._plan._rest.clear_scratchpad(),
                            )
                            clear_scratchpad.tooltip("Clear scratchpad")
                            self._map_center = ToggleButton(
                                icon="my_location",
                                state=True,
                                on_click=lambda: self.update_location(),
                            )
                            self._map_center.tooltip("Center map on plane location")
                    with Row().classes("items-start").style("flex: none"):
                        # The text wraps beside the buttons rather than pushing
                        # them onto a line of their own
                        with ui.column().classes("flex-1 min-w-0 gap-0").style(
                            "font-size: 0.85rem;"
                        ):
                            # Bold marks the labels with a hover tooltip
                            with ui.row().classes("w-full gap-x-1 gap-y-0"):
                                self._plan_dep = ui.label("")
                                # Red when the wind favours another runway; a
                                # click shows the takeoff and lets another
                                # runway and SID be chosen
                                self._plan_dep_rwy = (
                                    ui.label("")
                                    .classes("cursor-pointer underline")
                                    .on("click", self.show_takeoff)
                                )
                                with self._plan_dep_rwy:
                                    # Every runway's wind
                                    self._plan_dep_tip = ui.tooltip("").style(
                                        "white-space: pre-line; font-size: 0.85rem"
                                    )
                                self._plan_dep_end = ui.label("")
                                # Marks a departure changed in the takeoff popup
                                self._plan_dep_changed = ui.label("↻").style(
                                    f"color: {OVERRIDE_COLOUR}"
                                )
                                with self._plan_dep_changed:
                                    self._plan_dep_changed_tip = ui.tooltip("").style(
                                        "white-space: pre-line; font-size: 0.85rem"
                                    )
                                self._plan_dep_changed.set_visibility(False)
                            with ui.row().classes("w-full gap-x-1 gap-y-0"):
                                self._plan_arr = ui.label("")
                                # A click opens the approach chart
                                self._plan_app = (
                                    ui.label("")
                                    .classes("font-bold cursor-pointer underline")
                                    .on("click", lambda: self.show_chart(choose=False))
                                )
                                with self._plan_app:
                                    # Every runway's wind and approaches
                                    self._plan_app_tip = ui.tooltip("").style(
                                        "white-space: pre-line; font-size: 0.85rem"
                                    )
                                ui.label("·")
                                # Red when the wind favours another runway; a
                                # click shows the landing and lets another
                                # runway and approach be chosen
                                self._plan_des_rwy = (
                                    ui.label("")
                                    .classes("cursor-pointer underline")
                                    .on("click", self.show_landing)
                                )
                                self._plan_arr_end = ui.label("")
                                # Marks an arrival changed in the landing popup
                                self._plan_arr_changed = ui.label("↻").style(
                                    f"color: {OVERRIDE_COLOUR}"
                                )
                                with self._plan_arr_changed:
                                    self._plan_arr_changed_tip = ui.tooltip("").style(
                                        "white-space: pre-line; font-size: 0.85rem"
                                    )
                                self._plan_arr_changed.set_visibility(False)
                        with ui.button_group().classes("shrink-0"):
                            mcdu_init_button = ui.button(
                                icon="computer",
                                on_click=lambda e: self.init_mcdu(e.sender),
                            )
                            mcdu_init_button.tooltip("Init MCDU")
                            spawn_aircaft_button = ui.button(
                                icon="add_road",
                                on_click=self.move_aircraft_to_runway,
                            )
                            spawn_aircaft_button.tooltip(
                                "Spawn aircraft at departure airport runway"
                            )
                            spawn_aircaft_gate_button = ui.button(
                                icon="luggage",
                                on_click=self.move_aircraft_to_gate,
                            )
                            spawn_aircaft_gate_button.tooltip(
                                "Spawn aircraft at departure airport gate"
                            )
                            ground_button = ui.button(
                                icon="local_shipping", on_click=self.show_ground
                            )
                            ground_button.tooltip(
                                "Ground services: chocks, power, doors, jetway, pushback"
                            )
                    # Fuel and the alternate across the full width, under the buttons
                    with ui.row().classes("w-full gap-x-1 gap-y-0").style(
                        "font-size: 0.85rem; flex: none"
                    ):
                        ui.label("FUEL")
                        # Fuel on board, red when short of the block
                        self._fuel_fob = ui.label("FOB -")
                        ui.label("·")
                        # Block, or in flight the fuel expected at the
                        # destination, red when short; a click shows
                        # the tanks, the fuel plan and loading
                        self._fuel_line = (
                            ui.label("BLOCK -")
                            .classes("cursor-pointer underline")
                            .on("click", self.show_fuel)
                        )
                        # The alternate on the fuel line, as it feeds the block
                        ui.label("·")
                        ui.label("ALTN")
                        # A click picks another alternate
                        self._altn_line = (
                            ui.label("-")
                            .classes("cursor-pointer underline")
                            .on("click", self.show_alternate)
                        )
                        with self._altn_line:
                            self._altn_tip = ui.tooltip("").style(
                                "white-space: pre-line; font-size: 0.85rem"
                            )
                    with Row().classes("flex-nowrap items-center").style("flex: none"):
                        self._route = ui.input("Route", value="").classes("flex-1")
                        with ui.button_group().classes("shrink-0"):
                            copy_route_button = ui.button(
                                icon="content_paste",
                                on_click=lambda: ui.clipboard.write(self._route.value),
                            )
                            copy_route_button.tooltip("Copy route to clipboard")
                            self._live_weather = ToggleButton(icon="public")
                            self._live_weather.tooltip(
                                "Live METARs from aviationweather.gov and winds "
                                "from NOAA instead of X-Plane's real weather"
                            )
                            # After ToggleButton's own handler, so value is the new state
                            self._live_weather.on("click", self.toggle_live_weather)
                            charts_button = ui.button(
                                icon="map", on_click=lambda: self.show_chart(choose=True)
                            )
                            charts_button.tooltip("Charts: any airport's approach, VFR or airport chart")
                    # Top aligned so a wrapping METAR doesn't push the other side down
                    with Row().classes("items-start"):
                        with Col(gap=0).classes("justify-start"):
                            with Row().classes("items-center").style("flex: none"):
                                ui.icon("flight_takeoff").classes("text-2xl")
                                self.dep_time = ui.label("--:--")
                                self.dep_icons = ui.label("").classes("ml-auto")
                            self.dep_weather = ui.markdown("-4c mist 1016mb")

                        with Col(gap=0).classes("justify-start"):
                            with Row().classes("items-center").style("flex: none"):
                                ui.icon("flight_land").classes("text-2xl")
                                self.des_time = ui.label("--:--")
                                self.des_icons = ui.label("").classes("ml-auto")
                            self.des_weather = ui.markdown("6c hail 999mb")
                    self._enroute_weather = ui.label("").classes("text-sm")
                    with ui.row().classes("w-full items-center no-wrap gap-2"):
                        self._progress_dep = ui.label("").classes("text-xs")
                        # Track of the whole route: flown part filled, hazards and
                        # the strongest wind marked where they are
                        self._progress_bar = (
                            ui.element("div")
                            .classes("flex-1 relative")
                            .style(
                                "height: 8px; background: #555; border-radius: 4px"
                            )
                        )
                        self._progress_arr = ui.label("").classes("text-xs")
                        self._progress_text = ui.label("").classes("text-xs")
                    self._progress_key = None
                    # Rate, g and touchdown point of the last landing, with
                    # arrows against the one before; the X hides it
                    with ui.row().classes("w-full items-center no-wrap gap-1") as self._landing_row:
                        # Built by landing_html from escaped values
                        self._landing = (
                            ui.html("", sanitize=False)
                            .classes("text-xs cursor-pointer")
                            .on("click", lambda: self.show_landing_score())
                        )
                        self._landing.tooltip("Score breakdown")
                        ui.button(icon="close", on_click=self.hide_landing).props(
                            "flat round dense size=xs"
                        ).tooltip("Hide; the landing stays in the runway popup")
                    self._landing_row.set_visibility(False)
                    # Vectors to a diversion runway, shown while diverting
                    with ui.row().classes("w-full items-start no-wrap") as self._divert_box:
                        with ui.column().classes("flex-1 min-w-0 gap-0").style(
                            f"font-size: 0.85rem; color: {DIVERT_COLOUR}"
                        ):
                            self._divert_title = ui.label("")
                            # Legs in their own colour, apart from the orange
                            # title
                            # One bullet per leg still to fly
                            self._divert_legs = ui.label("").style(
                                "white-space: pre-line; color: #ffc107"
                            )
                            # Height against the glide path, shown on final
                            self._divert_path = ui.label("")
                        ui.button(icon="close", on_click=self.clear_divert).props(
                            "flat round dense"
                        ).tooltip("Stop diverting")
                    self._divert_box.set_visibility(False)

                with Card(grow=True):
                    log = ui.log(max_lines=5).style("height: 80px")
                    log_handler = LogElementHandler(log)
                    logging.getLogger().addHandler(log_handler)
                    ui.context.client.on_disconnect(
                        lambda: logging.getLogger().removeHandler(log_handler)
                    )

            with Card(grow=True):
                loc = self._plan.location

                self._map = ui.leaflet(
                    center=(
                        loc.latitude if loc.latitude is not None else 0,
                        loc.longitude if loc.longitude is not None else 0,
                    ),
                    additional_resources=[
                        ROTATED_MARKER_JS,
                    ],
                ).classes("flex-1")

                aircraft_marker = self._map.marker(
                    latlng=(
                        loc.latitude if loc.latitude else 0,
                        loc.longitude if loc.longitude else 0,
                    ),
                    options={
                        "rotationOrigin": "center center",
                        "rotationAngle": (
                            (loc.psi - 45) if loc.psi is not None else 0
                        ),
                    },
                )
                self._aircraft_marker = aircraft_marker
                self._map.on("map-click", self.on_map_click)
                # The icon is not part of the marker's serialised state, so the map
                # re-adds it as a default pin every time it initialises
                self._map.on(
                    "init", lambda: aircraft_marker.run_method(":setIcon", ICON_PLANE)
                )
        with ui.dialog() as self._help_dialog, ui.card():
            ui.markdown(APPROACH_HELP)
        with ui.dialog() as self._takeoff_dialog:
            # Scrolls rather than clipping when the app window is short
            self._takeoff_card = (
                ui.card()
                .classes("gap-1 no-wrap")
                .style("max-height: calc(100vh - 48px); overflow-y: auto")
            )
        with ui.dialog() as self._chart_dialog:
            # The chart fits the window and zooms itself, so the card never scrolls
            self._chart_card = (
                ui.card()
                .classes("gap-1 no-wrap")
                .style("max-width: 95vw; max-height: calc(100vh - 48px); overflow: hidden")
            )
        with ui.dialog() as self._landing_dialog:
            # Scrolls rather than clipping when the app window is short
            self._landing_card = (
                ui.card()
                .classes("gap-1 no-wrap")
                .style("max-height: calc(100vh - 48px); overflow-y: auto")
            )
        self._divert_dialog = DivertDialog(
            self._divert,
            self._generator,
            location=lambda: self._plan.location,
            metar=self.metar,
            speeds=lambda wind, runway: speeds(
                a20n,
                self._plan.weight_kg or a20n.mlw,
                wind,
                runway,
                self._plan.landing_conf,
            ),
            on_divert=self.start_divert,
        )
        self._planner = PlannerDialog(
            self._generator,
            plans=lambda: self._plan.plans,
            load_plan=self._plan.get_plan,
            preview_plan=self._plan.plan_from_text,
            location=self.aircraft_position,
            metar=self.metar,
            winds=self.winds_aloft,
            stations=self.metar_stations,
            on_select=self.show_plan,
            on_generated=self.plan_generated,
        )

        self.update_plans()
        ui.timer(10, lambda: self._background_task())
        ui.timer(1, self.update_chart_aircraft)
        ui.timer(5, self.update_fuel)

    def update_plans(self):
        opts = {}
        plans = sorted(self._plan.plans, key=lambda d: d.departure_board)
        for plan in plans:
            opts[plan.file_path] = (
                f"{plan.departure_board} ({plan.ADEP}) -> "
                f"{plan.destination_board} ({plan.ADES})"
            )

        self._plan_select.set_options(opts, value=list(opts.keys())[0])

    def aircraft_position(self):
        loc = self._plan.location
        if loc.latitude is None:
            return None
        return loc.latitude, loc.longitude

    def metar(self, icao: str):
        """Latest METAR, live or from the sim's real weather, None without one"""
        try:
            return self._plan.forecast(icao)
        except Exception:
            logger.debug(f"No weather for {icao}")
            return None

    def winds_aloft(self):
        """Live GFS winds while live weather is on, else those from the newest
        real weather GRIB, reloaded when it changes"""
        if self._plan.live_winds:
            return self._plan.live_winds
        path = latest_grib(self._paths.real_weather)
        if path is None:
            return None
        if self._winds_aloft is None or self._winds_aloft.path != path:
            try:
                self._winds_aloft = WindsAloft(path)
            except (OSError, ValueError, IndexError):
                logger.warning(f"Could not read winds from {path}")
                return None
        return self._winds_aloft

    def metar_stations(self):
        """ICAO -> (lat, lon) of every airport with a METAR"""
        try:
            codes = self._plan.metar_stations()
        except Exception:
            logger.debug("No METAR stations")
            return {}
        return self._generator.positions(codes)

    async def open_planner(self):
        await self._planner.open()

    def show_plan(self, path: str):
        self._plan_select.value = path

    def plan_generated(self, path: str):
        self.update_plans()
        self.show_plan(path)

    async def toggle_live_weather(self):
        live = self._live_weather.value
        if live:
            self._live_weather.props("loading")
            try:
                ready = await run.io_bound(self._plan.refresh_live_weather, True)
            finally:
                self._live_weather.props(remove="loading")
            if not ready:
                ui.notify("Could not fetch live METARs", type="warning")
                self._live_weather.toggle()
                return
        self._plan.live_weather = live
        self.update_weather()
        self.update_enroute()
        self.update_arrival()

    async def _background_task(self):
        if self._plan.live_weather:
            await run.io_bound(self._plan.refresh_live_weather)
        self.update_weather()
        self.update_enroute()
        self.update_divert()
        self.update_arrival()
        # The weather decides which alternates are suitable
        stale = time.monotonic() - self._alternates_at > ALTERNATES_REFRESH_S
        await self.update_alternates(force=stale)

    async def open_divert(self):
        await self._divert_dialog.open()

    def start_divert(self, icao, label, runway, approach=...):
        """Divert to runway at icao; approach defaults to the runway's
        preferred one"""
        self._divert_target = (icao, label, runway)
        if approach is ...:
            apps = self._generator.runway_approaches(icao).get(runway.name, [])
            approach = next((name for name, _ in apps if name), None)
        self._divert_approach = approach
        self._divert_total = None
        self._divert_route = None
        self._divert_phase = "direct"
        self._divert_box.set_visibility(True)
        self.update_divert()
        self.update_weather()
        self.update_arrival()

    def clear_divert(self):
        self._divert_target = None
        self._divert_approach = None
        self._divert_total = None
        self._divert_box.set_visibility(False)
        self._draw_divert(None)
        self.update_weather()
        self.update_enroute()
        self.update_arrival()

    def update_divert(self):
        """Vectors from the aircraft to the diversion runway, kept up to date"""
        if not self._divert_target:
            return
        icao, label, runway = self._divert_target
        loc = self._plan.location
        if loc.latitude is None:
            self._divert_legs.set_text("Waiting for the aircraft position")
            return
        ground_speed = loc.groundspeed * 1.943844 if loc.groundspeed else None
        # Landing weight taken as the current weight; the MLW until the sim
        # sends it
        weight = self._plan.weight_kg or a20n.mlw
        wind = metar_wind(self.metar(icao))
        if self._divert_route is None:
            self._divert_route = plan_route(loc.latitude, loc.longitude, runway)
        self._divert_phase = next_phase(
            self._divert_route, loc.latitude, loc.longitude, self._divert_phase
        )
        # Landed: on the ground after final, within the runway's length
        if (
            self._divert_phase == "final"
            and loc.on_ground
            and nm((loc.latitude, loc.longitude), (runway.lat, runway.lon)) * 6076
            <= runway.length_ft
        ):
            ui.notify(f"Landed at {label}, divert cleared")
            self.clear_divert()
            return
        v = vectors(
            loc.latitude,
            loc.longitude,
            loc.altitude_ft,
            ground_speed,
            loc.variation,
            runway,
            speeds(
                a20n,
                weight,
                wind,
                runway,
                self._plan.landing_conf,
                self._plan.landing_vls,
                self._plan.green_dot,
            ),
            self._divert_route,
            self._divert_phase,
        )
        ils = ils_text(runway)
        direct, intercept, final = v.legs
        eta = self._eta_text(v.eta_min) if v.eta_min else ""
        descent = f" ({v.descent})" if v.descent else ""
        s = v.speeds
        decel = ""
        if v.decel_nm >= 1:
            decel = f", {direct.speed_kt:.0f}kt in last {v.decel_nm:.0f}nm"
        mlw = "" if self._plan.weight_kg else " MLW"
        # Tracks come from the geometry; the headings for them allow for the
        # wind aloft here, and on final for the airport's wind
        aloft = self.winds_aloft()
        wind_here = (
            aloft.wind(loc.latitude, loc.longitude, loc.altitude_ft) if aloft else None
        )
        speed = ground_speed or 0

        def trk(track, at_airport=False):
            if at_airport:
                return track_text(track, wind, loc.variation, s.vapp)
            return track_text(track, wind_here, loc.variation, speed)

        # Only the legs still to fly
        parts = []
        if not direct.done:
            parts.append(
                f"{trk(direct.heading_mag)} {direct.distance:.0f}nm, to "
                f"{v.intercept_alt_ft}ft{descent}{decel}"
            )
        if not intercept.done:
            parts.append(
                f"JOIN {trk(intercept.heading_mag)} {intercept.distance:.0f}nm at "
                f"{v.intercept_alt_ft}ft"
                + (descent if direct.done else "")
                + f",  {intercept.speed_kt:.0f}kt"
            )
        steer = ""
        if v.steer_mag is not None:
            side = "right" if v.off_centreline_nm > 0 else "left"
            steer = (
                f" · steer {trk(v.steer_mag, at_airport=True)}, "
                f"{abs(v.off_centreline_nm):.1f}nm {side} of centreline"
            )
        parts.append(
            f"FINAL {trk(final.heading_mag, at_airport=True)} {final.distance:.0f}nm "
            f"({v.glide_angle:.1f}°) VAPP {s.vapp:.0f} "
            f"(VLS {s.vls:.0f}{'' if s.vls_from_aircraft else '*'} "
            f"CONF {'F' if s.conf == 'FULL' else s.conf}, "
            f"{s.weight_kg / 1000:.1f}t{mlw})"
            + steer
        )
        self._divert_title.set_text(
            f"{label} {runway.name} · {runway.length_ft}ft"
            + (f" · {ils}" if ils else "")
            + f" · {v.total_nm:.0f}nm"
        )
        self._divert_legs.set_text("\n".join(f"• {part}" for part in parts))
        self._draw_divert(v)
        self._show_divert_progress(v, eta)
        self.update_divert_path(log=True)

    def _draw_divert(self, v):
        """Dashed route and its turn points on the map, None to remove them"""
        for layer in self._divert_layers:
            try:
                self._map.remove_layer(layer)
            except Exception:
                logger.debug("Could not remove divert layer")
        self._divert_layers = []
        if v is None:
            return
        self._divert_layers.append(
            self._map.generic_layer(
                name="polyline",
                args=[
                    v.points,
                    {"color": "orange", "weight": 3, "dashArray": "8 6"},
                ],
            )
        )
        for point, name in zip(v.points[1:], v.point_labels):
            marker = self._map.marker(latlng=point)
            marker.run_method(":setIcon", ICON_DIAMOND("orange"))
            marker.run_method("bindTooltip", name, TOOLTIP_OPTIONS)
            self._divert_layers.append(marker)

    def update_enroute(self):
        """Winds aloft and cruise hazards along the current plan: one line of
        text and a progress bar with the aircraft's position"""
        plan = self._plan.current
        if not plan:
            self._enroute_weather.set_text("")
            self._fuel_route = None
            self._fuel_points = []
            if not self._divert_target:
                self._show_progress(None, None, 0, None, [])
            return
        path = path_waypoints(plan)
        points = route_points(path, step=5)
        winds = self.winds_aloft()
        wind = enroute_wind(points, winds) if winds else None
        self._fuel_route = (route_length(path), wind.component if wind else 0.0)
        self._fuel_points = points
        self.update_fuel()
        hazards = enroute_hazards(points, self.metar_stations(), self.metar)
        hazard = max(hazards, key=lambda h: h.challenge.score, default=None)
        text = enroute_text(wind, hazard) or "N/A"
        self._enroute_weather.set_text(f"Enroute: {text}")
        self._enroute_weather.style(
            f"color: {severity_colour(hazard.challenge.score if hazard else 0)}"
        )
        loc = self._plan.location
        position = position_along(points, loc.latitude, loc.longitude)
        if not self._divert_target:
            self._show_progress(plan, position, route_length(path), wind, hazards)

    def _eta_text(self, minutes, estimate=False):
        """e.g. "ETA 42 min (14:35Z)", the time from the sim's zulu clock"""
        text = f"ETA {'~' if estimate else ''}{minutes:.0f} min"
        if self._plan.time is not None:
            arrival = (self._plan.time + minutes * 60) % 86400
            text += f" ({int(arrival // 3600):02d}:{int(arrival % 3600 // 60):02d}Z)"
        return text + (", block estimate" if estimate else "")

    def _plan_eta(self, remaining_nm, on_route, failed=()):
        """ETA at the current ground speed once the aircraft is on the route
        and above MIN_ETA_SPEED_KT; otherwise, as on the ground or before
        joining, the planner's block time for the distance left. With failed
        procedures the distance misses their legs, so it is marked with a *."""
        speed = self._plan.location.groundspeed
        speed_kt = speed * 1.943844 if speed else 0
        if on_route and speed_kt >= MIN_ETA_SPEED_KT:
            text = self._eta_text(remaining_nm / speed_kt * 60)
        else:
            text = self._eta_text(block_minutes(remaining_nm), estimate=True)
        if failed:
            text = f"{text}*\n* without {', '.join(failed)}, which could not be loaded"
        return text

    def _show_progress(self, plan, position, total, wind, hazards):
        """Redraw the route progress bar when anything on it has changed"""

        def where(along):
            if position is None:
                return f"at {along:.0f}nm"
            ahead = along - position
            return f"{abs(ahead):.0f}nm {'ahead' if ahead >= 0 else 'behind'}"

        def percent(along):
            return 0 if not total else max(0, min(100, 100 * along / total))

        markers = [
            (
                percent(h.along),
                h.challenge.icon,
                severity_colour(h.challenge.score),
                f"{h.challenge.notes} {h.station}, {where(h.along)}",
            )
            for h in hazards
        ]
        if wind and wind.max_speed:
            markers.append(
                (
                    percent(wind.max_along),
                    "▼",
                    "white",
                    f"max wind {wind.max_direction:03.0f}/{wind.max_speed:.0f}, "
                    f"{where(wind.max_along)}",
                )
            )
        filled = percent(position) if position is not None else 0
        self._draw_progress(
            plan and plan.file_path,
            plan.ADEP if plan else "",
            plan.ADES if plan else "",
            filled,
            f"{position:.0f} / {total:.0f} nm"
            if plan and position is not None
            else f"{total:.0f} nm" if plan else "",
            markers,
            tip=(
                self._plan_eta(
                    max(0, total - (position or 0)),
                    position is not None,
                    plan.failed_procedures,
                )
                if plan
                else ""
            ),
        )

    def _show_divert_progress(self, v, eta):
        """The bar as progress from where the diversion started to the runway,
        with the intercept and final marked"""
        icao, _, runway = self._divert_target
        if self._divert_total is None or v.total_nm > self._divert_total:
            self._divert_total = v.total_nm
        total = self._divert_total
        flown = total - v.total_nm

        def percent(along):
            return 0 if not total else max(0, min(100, 100 * along / total))

        direct, intercept, final = v.legs
        # Points still ahead, each with the distance to it on hover
        markers = []
        slow_in = direct.distance - v.decel_nm
        if v.phase == "direct" and v.decel_nm >= 1 and slow_in > 0:
            markers.append(
                (
                    percent(flown + slow_in),
                    "▼",
                    "white",
                    f"SLOW {slow_in:.0f}nm: slow to {direct.speed_kt:.0f}kt "
                    f"from here, {v.decel_nm:.0f}nm before the JOIN point",
                )
            )
        if v.phase == "direct":
            markers.append(
                (
                    percent(flown + direct.distance),
                    "◆",
                    "orange",
                    f"JOIN {direct.distance:.0f}nm: turn to "
                    f"{intercept.heading_mag:03.0f}°",
                )
            )
        if v.phase != "final":
            to_final = direct.distance + intercept.distance
            markers.append(
                (
                    percent(flown + to_final),
                    "◆",
                    "orange",
                    f"FINAL {to_final:.0f}nm: {final.heading_mag:03.0f}° at "
                    f"{v.intercept_alt_ft}ft",
                )
            )
        self._draw_progress(
            ("divert", icao, runway.name),
            "DIV",
            icao,
            percent(flown),
            f"{flown:.0f} / {total:.0f} nm",
            markers,
            tip=eta,
        )

    def _draw_progress(self, owner, left, right, filled, text, markers, tip=""):
        """Redraw the progress bar when anything on it has changed; tip is
        hover text for the distance, which is bold when it has one"""
        key = (owner, round(filled), tuple(markers), tip)
        if key == self._progress_key:
            return
        self._progress_key = key

        self._progress_dep.set_text(left)
        self._progress_arr.set_text(right)
        self._progress_text.set_text(text)
        self._progress_text.clear()
        if tip:
            self._progress_text.classes(add="font-bold")
            with self._progress_text:
                ui.tooltip(tip).style("font-size: 0.85rem; white-space: pre-line")
        else:
            self._progress_text.classes(remove="font-bold")
        self._progress_bar.clear()
        with self._progress_bar:
            ui.element("div").style(
                "position: absolute; left: 0; top: 0; bottom: 0; "
                f"width: {filled:.1f}%; background: #2196f3; border-radius: 4px"
            )
            for left, icon, colour, tip in markers:
                with ui.label(icon).style(
                    f"position: absolute; left: {left:.1f}%; top: -9px; "
                    f"transform: translateX(-50%); color: {colour}; "
                    "font-size: 13px; line-height: 1; cursor: default"
                ):
                    ui.tooltip(tip).style("font-size: 0.85rem")

    async def init_mcdu(self, element):
        with disable(element):
            await self._plan.mcdu_init(
                flt_number=self._flight_no.value,
                cruise_alt=self._cruise_alt.value,
                cost=self._code_code.value,
                plan=self.arrival(),
                alternate=self.alternate().icao if self.alternate() else None,
            )
            await self.update_mcdu_perf()
            await self._plan.mcdu_fpln()

    def _to_wet(self, icao) -> bool:
        """Wet as set in the takeoff popup, else as the METAR reports"""
        if self._to_wet_override is not None:
            return self._to_wet_override
        return is_wet(self.metar(icao))

    async def update_mcdu_perf(self):
        self._spinner.set_visibility(True)
        await self._plan.mcdu_perf(
            to_flaps=self._to_flaps,
            runway_condition=1 if self._to_wet(self.arrival().ADEP) else 0,
            packs=self._to_packs,
            anti_ice=self._to_anti_ice,
            plan=self.arrival(),
        )
        self._spinner.set_visibility(False)

    async def show_takeoff(self):
        """Takeoff on the departure runway in use, calculated from the sim's
        weight and CG and the METAR, with the runway, SID and conditions to
        choose; Use makes the runway and SID the departure in use"""
        plan = self.arrival()
        if not plan or not plan.DEPRWY:
            ui.notify("No departure runway in the plan", type="warning")
            return
        planned = self._plan.current
        change = self._departure_change(plan)
        runways = sorted(self._generator.runway_approaches(plan.ADEP)) or [plan.DEPRWY]

        def sid_key(name, trans):
            return f"{name}.{trans}" if name and trans else name or ""

        def sid_options(rwy):
            keys = [sid_key(n, t) for n, t in self._generator.sid_choices(plan.ADEP, rwy)]
            current = sid_key(plan.SID, plan.SIDTRANS)
            if rwy == plan.DEPRWY and current and current not in keys:
                keys.insert(0, current)
            return {"": "No SID", **{k: k for k in keys}}

        self._takeoff_card.clear()
        with self._takeoff_card:
            title = ui.label("").classes("text-base")
            if change:
                wind = metar_wind(self.metar(plan.ADEP))
                sid = sid_key(change.sid, change.sid_trans) or "no SID"
                on_runway = runway_wind(change.runway, wind)
                ui.label(
                    f"Tailwind {change.tailwind:.0f}kt on {plan.DEPRWY}\n"
                    f"Proposed: {change.runway} · {sid}"
                    + (f"\n{change.runway} · {on_runway}" if on_runway else "")
                ).classes("text-xs").style(f"white-space: pre-line; color: {CHANGE_COLOUR}")
            # Wet set from the METAR, and icing conditions anti-ice may need
            notes = ui.label("").classes("text-xs").style(
                f"white-space: pre-line; color: {NOTE_COLOUR}"
            )
            with ui.row().classes("w-full items-center no-wrap"):
                runway_select = ui.select(
                    {r: r for r in runways}, value=plan.DEPRWY, label="Runway"
                ).props("dense")
                options = sid_options(plan.DEPRWY)
                current_sid = sid_key(plan.SID, plan.SIDTRANS)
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
                    ui.select({1: "1+F", 2: "2", 3: "3"}, value=self._to_flaps, label="Flaps")
                    .props("dense")
                    .style("min-width: 70px")
                )
                with ui.button_group():
                    wet = ToggleButton(icon="umbrella", state=self._to_wet(plan.ADEP))
                    wet.tooltip("Runway wet, from the METAR until set")
                    packs = ToggleButton(icon="hvac", state=self._to_packs)
                    packs.tooltip("Packs")
                    anti_ice = ToggleButton(icon="ac_unit", state=self._to_anti_ice)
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
                metar = self.metar(plan.ADEP)
                lines = []
                wet_from = wet_reason(metar)
                if self._to_wet_override is None and wet.value and wet_from:
                    lines.append(f"Wet set from the METAR ({wet_from})")
                icing = icing_reason(metar)
                if icing and not anti_ice.value:
                    lines.append(f"Icing conditions possible ({icing}): consider engine anti-ice")
                notes.set_text("\n".join(lines))
                notes.set_visibility(bool(lines))

            async def calculate():
                show_notes()
                self._to_flaps = flaps.value
                self._to_packs, self._to_anti_ice = packs.value, anti_ice.value
                drawing["latest"] += 1
                mine = drawing["latest"]
                runway = runway_select.value
                title.set_text(f"{plan.ADEP} {runway} takeoff")
                takeoff = await self._plan.calc_takeoff(
                    plan.ADEP,
                    runway,
                    self._to_flaps,
                    1 if wet.value else 0,
                    self._to_packs,
                    self._to_anti_ice,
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
                sid, trans = self._generator.sid_for(plan.ADEP, rwy, plan.SID, plan.SIDTRANS)
                wanted = sid_key(sid, trans)
                sid_select.set_options(options, value=wanted if wanted in options else "")
                await calculate()

            def take_proposal():
                runway_select.value = change.runway

            def wet_set():
                self._to_wet_override = wet.value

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
                    on_click=lambda: self._use_departure(runway_select.value, sid_select.value),
                ).props("dense")
                reset = ui.button(
                    "Reset to plan", on_click=lambda: self._use_departure(None, None)
                ).props("flat dense")
                reset.set_enabled(
                    (plan.DEPRWY, plan.SID, plan.SIDTRANS)
                    != (planned.DEPRWY, planned.SID, planned.SIDTRANS)
                )
                ui.button("To MCDU", on_click=self.update_mcdu_perf).props("flat dense").tooltip(
                    "Write this takeoff to the MCDU PERF page"
                )
                ui.button("Close", on_click=self._takeoff_dialog.close).props("flat dense")
        self._takeoff_dialog.open()
        await calculate()

    def update_chart_aircraft(self):
        """Place the aircraft on the airport chart at its position and
        heading, hidden when the sim gives no position"""
        if not self._chart_aircraft or not self._chart_dialog.value:
            return
        host, project = self._chart_aircraft
        if project is None or host.is_deleted:
            self._chart_aircraft = None
            return
        loc = self._plan.location
        if loc.latitude is None or loc.longitude is None:
            script = f'document.querySelector("#{host.html_id} #{AIRCRAFT_ID}")?.setAttribute("visibility", "hidden")'
        else:
            x, y = project((loc.latitude, loc.longitude))
            script = (
                f'(() => {{ const g = document.querySelector("#{host.html_id} #{AIRCRAFT_ID}");'
                f' if (!g) return;'
                f' g.setAttribute("transform", "translate({x:.1f} {y:.1f}) rotate({loc.psi or 0:.0f})");'
                f' g.setAttribute("visibility", "visible"); }})()'
            )
        with host:
            ui.run_javascript(script)

    async def show_chart(self, choose=True):
        """Approach, VFR or airport chart drawn from the sim's navdata,
        starting on the arrival in use, the diversion's while diverting; with
        choose any airport and approach can be picked at the top, else they
        stay the arrival's"""
        plan = self.shown_arrival()
        if not choose and (not plan or not plan.APP):
            ui.notify("No approach in the plan", type="warning")
            return
        start_airport = plan.ADES if plan else None
        start_approach = plan.APP if plan else None
        if self._chart_airports is None:
            self._chart_airports = await run.io_bound(
                chart_airports, self._paths, self._generator.airports
            )
        self._chart_card.clear()
        with self._chart_card:
            with ui.row().classes("w-full items-center no-wrap justify-between"):
                airport_select = (
                    ui.select(
                        self._chart_airports, value=start_airport, with_input=True, label="Airport"
                    )
                    .props("dense")
                    .style("min-width: 260px")
                )
                kind = ui.toggle(["Approach", "VFR", "Airport"], value="Approach").props("dense")
                # Shaded relief from online elevation tiles, cached once drawn
                relief = ui.checkbox("Relief", value=True)
                approach_select = (
                    ui.select({}, label="Approach").props("dense").style("min-width: 220px")
                )
                # The runway whose circuit the VFR chart shows
                runway_select = (
                    ui.select({}, label="Runway").props("dense").style("min-width: 110px")
                )
                runway_select.set_visibility(False)
            # The arrival's own charts keep its airport and approach, with its
            # airport diagram the other choice
            if not choose:
                airport_select.set_visibility(False)
                kind.set_options(["Approach", "Airport"], value="Approach")
            image = ui.column().classes("shrink-0 gap-0")
            ui.button("Close", on_click=self._chart_dialog.close).props("flat dense")

        # Draws can overlap while a chart builds; only the latest is shown
        drawing = {"latest": 0}

        async def draw():
            drawing["latest"] += 1
            mine = drawing["latest"]
            icao, approach = airport_select.value, approach_select.value
            vfr = kind.value == "VFR"
            diagram = kind.value == "Airport"
            approach_select.set_visibility(choose and kind.value == "Approach")
            runway_select.set_visibility(choose and vfr)
            # The airport diagram has no relief
            relief.set_visibility(not diagram)
            # A spinner while the chart is read and drawn, which can take a
            # few seconds with new relief tiles or the airspace file to read
            if icao:
                image.clear()
                with image:
                    with ui.row().classes("items-center").style("width: 760px; height: 200px"):
                        ui.spinner(size="lg")
                        what = "VFR" if vfr else "airport" if diagram else approach or ""
                        ui.label(f"Drawing {icao} {what} chart...")
            if diagram:
                chart = await run.io_bound(self._airport_diagram, icao) if icao else None
            elif vfr:
                chart = (
                    await run.io_bound(
                        read_vfr, self._paths, self._generator, icao, runway_select.value
                    )
                    if icao
                    else None
                )
            else:
                chart = await self._approach_chart(icao, approach) if icao and approach else None
            # Airspace, reporting points and relief tiles are read or
            # downloaded, so off the UI thread
            if chart is None:
                svg = None
            elif diagram:
                svg = await run.io_bound(airport_svg, chart)
            elif vfr:
                svg = await run.io_bound(vfr_svg, chart, relief.value)
            else:
                # The chart's own ICAO and title line shows when the selectors don't
                svg = await run.io_bound(chart_svg, chart, not choose, relief.value)
            if mine != drawing["latest"]:
                return
            image.clear()
            with image:
                if not icao:
                    ui.label("Choose an airport")
                    return
                if chart is None:
                    missing = f"{icao}" if vfr or diagram else f"{approach} at {icao}"
                    ui.label(f"No {missing} in the sim's navdata")
                    return
                # Live SVG, drawn by plan itself, so it zooms and pans sharp by
                # its viewBox; fitted to the window so the card needn't scroll
                # and the wheel zooms rather than scrolls
                host = ui.html(svg, sanitize=False).classes("shrink-0").style(
                    "width: min(760px, 92vw); height: min(760px, calc(100vh - 150px)); "
                    "overflow: hidden"
                )
                host.tooltip("Scroll to zoom, drag to pan, double-click to reset")
                ui.run_javascript(PAN_ZOOM_JS.replace("HOST_ID", host.html_id))
                # The airport chart shows the aircraft, moved once a second
                self._chart_aircraft = (
                    (host, airport_projection(chart)) if diagram else None
                )
                self.update_chart_aircraft()

        def runways_for(icao):
            """The airport's runway ends, starting on one apt.dat gives a
            traffic pattern for, else the one the wind favours"""
            names = sorted(self._generator.runway_ends(icao)) if icao else []
            patterns = traffic_patterns(self._paths.apt, icao) if icao else {}
            start = next((name for name in patterns if name in names), None)
            if start is None and names:
                # From the CIFP alone, without loading the whole navdata
                favoured, _, _ = self._generator.planned_approach(
                    icao, metar_wind(self.metar(icao))
                )
                start = favoured.removeprefix("RW") if favoured else names[0]
                start = start if start in names else names[0]
            return {name: name for name in names}, start

        async def airport_picked(wanted=None):
            icao = airport_select.value
            runways, start = await run.io_bound(runways_for, icao)
            runway_select.set_options(runways, value=start)
            names = await run.io_bound(approach_names, self._paths, icao) if icao else []
            options = {name: approach_label(name) for name in names}
            value = wanted if wanted in options else next(iter(options), None)
            changed = value != approach_select.value
            approach_select.set_options(options, value=value)
            # A new value redraws through the select's own change handler
            if not changed:
                await draw()

        airport_select.on_value_change(lambda: airport_picked())
        approach_select.on_value_change(draw)
        relief.on_value_change(draw)
        kind.on_value_change(draw)
        runway_select.on_value_change(draw)
        self._chart_dialog.open()
        await airport_picked(start_approach)

    def _airport_diagram(self, icao):
        """icao's airport diagram from apt.dat, named from airports-py"""
        found = read_diagram(self._paths, icao)
        if found is not None:
            found.name = self._generator.airports.get(icao, {}).get("airport", "")
        return found

    async def _approach_chart(self, icao, approach):
        """ApproachChart for icao's approach, None when the navdata lacks it"""
        ends = {end.name: (end.lat, end.lon) for end in runway_ends(self._generator, icao)}

        def build():
            # File scans for every fix, so off the UI thread
            return read_approach(
                self._paths,
                icao,
                approach,
                self._divert.ils(icao),
                {name: ends.get(reciprocal_runway(name)) for name in ends},
                self._generator.field_elevation(icao),
            )

        return await run.io_bound(build)

    def show_landing(self):
        """Landing at the current weight, in the landing config the LDG FLAP 3
        switch selects, on the runway chosen at the top; it starts on the
        arrival in use and Use makes the choice that arrival"""
        plan = self.shown_arrival()
        if not plan or not plan.DESRWY:
            return
        diverting = self._divert_target is not None
        change = self._runway_change(plan)
        runways = self._generator.runway_approaches(plan.ADES)

        def approach_options(rwy):
            return {
                name: approach_text(name, cls) for name, cls in runways.get(rwy, []) if name
            } or {None: "Visual"}

        def star_key(name, trans):
            return f"{name}.{trans}" if name and trans else name or ""

        def star_options(rwy):
            """STARs to rwy, with the planned one kept and "" for none"""
            keys = [star_key(n, t) for n, t in self._generator.star_choices(plan.ADES, rwy)]
            current = star_key(plan.STAR, plan.STARTRANS)
            if rwy == plan.DESRWY and current and current not in keys:
                keys.insert(0, current)
            return {"": "No STAR", **{k: k for k in keys}}

        def default_star(rwy):
            """The STAR joining the planned route to rwy"""
            planned = self._plan.current
            if rwy == plan.DESRWY:
                return star_key(plan.STAR, plan.STARTRANS)
            return star_key(
                *self._generator.star_for(
                    planned.ADES,
                    planned.DESRWY,
                    rwy,
                    planned.STAR,
                    planned.STARTRANS,
                    [w.name for w in planned.waypoints],
                )
            )

        self._landing_card.clear()
        with self._landing_card:
            title = ui.label("").classes("text-base")
            if change:
                ui.label(
                    runway_change_text(plan, change, metar_wind(self.metar(plan.ADES)))
                ).classes("text-xs").style(f"white-space: pre-line; color: {CHANGE_COLOUR}")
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
                ui.select(stars, value=star_key(plan.STAR, plan.STARTRANS), label="STAR")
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
                    self.metar(plan.ADES),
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
                ldg_svg.set_content(landing_svg(planned, ldg_flap_3, self._last_touchdown))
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
                    value=change.approach if change.approach in options else next(iter(options)),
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
                            runway_select.value, approach_select.value, star_select.value
                        ),
                    ).props("dense")
                    reset = ui.button(
                        "Reset to plan", on_click=lambda: self._use_arrival(None, None, None)
                    )
                    reset.props("flat dense")
                    reset.set_enabled(_arrival_fields(plan) != _arrival_fields(self._plan.current))
                ui.button("Close", on_click=self._landing_dialog.close).props("flat dense")
            draw()
        self._landing_dialog.open()

    def _use_divert_runway(self, runway, approach):
        """Divert to another runway at the same airport, its vectors planned
        afresh"""
        icao, label, _ = self._divert_target
        end = next((r for r in self._divert.runways(icao) if r.name == runway), None)
        if end is None:
            ui.notify(f"{icao} {runway} is not in the sim's apt.dat", type="warning")
            return
        self.start_divert(icao, label, end, approach)
        self.show_landing()

    async def _use_departure(self, runway, sid):
        """Show the departure with runway and sid (NAME or NAME.TRANS, "" for
        none), on the map too; runway None resets to the plan's own"""
        planned = self._plan.current
        if runway is None:
            fields = {"DEPRWY": planned.DEPRWY, "SID": planned.SID, "SIDTRANS": planned.SIDTRANS}
        else:
            name, _, trans = (sid or "").partition(".")
            fields = {"DEPRWY": runway, "SID": name or None, "SIDTRANS": trans or None}
        await self._set_variant(fields)
        self.update_arrival()
        self.update_weather()
        self.draw_route()
        await self.show_takeoff()

    async def _set_variant(self, fields):
        """Apply fields to the departure and arrival in use, kept for the
        session; back to the plan itself once nothing differs from it"""
        planned = self._plan.current
        base = self.arrival()
        if all(getattr(base, k) == v for k, v in fields.items()):
            return
        variant = await self._plan.with_fields(base, **fields)
        if _route_fields(variant) == _route_fields(planned):
            self._arrival_overrides.pop(planned.file_path, None)
        else:
            self._arrival_overrides[planned.file_path] = variant

    async def _use_arrival(self, runway, approach, star):
        """Show the arrival with runway, approach and star (NAME or
        NAME.TRANS, "" for none), on the map too; runway None resets to the
        plan's own arrival"""
        planned = self._plan.current
        name, _, trans = (star or "").partition(".")
        if runway is None:
            fields = {
                "DESRWY": planned.DESRWY,
                "APP": planned.APP,
                "APPTRANS": planned.APPTRANS,
                "STAR": planned.STAR,
                "STARTRANS": planned.STARTRANS,
            }
        else:
            fields = {
                "DESRWY": runway,
                "APP": approach,
                "APPTRANS": None,
                "STAR": name or None,
                "STARTRANS": trans or None,
            }
        await self._set_variant(fields)
        self.update_arrival()
        self.update_weather()
        self.draw_route()
        self.show_landing()

    def draw_route(self):
        """The route on the map, with any arrival chosen in the landing popup
        and its missed approach and holds"""
        plan = self.arrival()
        segments = list(plan.segments)
        missed = self._missed_approach(plan)
        if missed:
            path, holds = missed
            segments.append(("MISSED", path))
            segments += [("MISSED", hold) for hold in holds]
        remove_layers(self._map, self._map_layers)
        self._map_layers = draw_route(self._map, segments)

    def _missed_approach(self, plan):
        """(missed approach, holds) as map waypoints for the approach, read
        from the navdata once in the background and the route drawn again
        when they arrive; None until then or without an approach"""
        if not plan.APP:
            return None
        key = (plan.ADES, plan.APP)
        if key not in self._missed_paths:
            self._missed_paths[key] = None

            async def fetch():
                chart = await self._approach_chart(*key)
                self._missed_paths[key] = (
                    (missed_path(chart), hold_paths(chart)) if chart else ([], [])
                )
                self.draw_route()

            background_tasks.create(fetch())
        return self._missed_paths[key]

    def fit_route(self):
        """Zoom the map to the whole route and stop following the aircraft,
        which the centre button turns back on"""
        if not fit_route(self._map, self.arrival().segments):
            return
        if self._map_center.value:
            self._map_center.toggle()

    def update_location(self):
        if not self._map_center:
            return
        now = time.time()
        if now - self._last_location_update_time < 1:
            return
        loc = self._plan.location
        if loc.latitude is None:
            return
        if self._map_center.value:
            self._map.set_center((loc.latitude, loc.longitude))
        self._aircraft_marker.move(loc.latitude, loc.longitude)
        self._aircraft_marker.run_method("setRotationAngle", loc.psi - 45)
        self._last_location_update_time = now
        self.update_divert_path()

    def on_touchdown(self, touchdown: Touchdown, track_true):
        """Show the landing, placed on a runway of the destination, diversion
        or nearest airport"""
        icaos = [
            self._divert_target[0] if self._divert_target else None,
            self._plan.current.ADES if self._plan.current else None,
            self._generator.nearest_airport(
                touchdown.lat, touchdown.lon, scheduled_only=False
            ),
        ]
        if track_true is not None:
            for icao in dict.fromkeys(i for i in icaos if i):
                if locate(touchdown, icao, self._generator.runway_ends(icao), track_true):
                    break
        if touchdown.runway:
            planned = planned_landing(
                self._generator,
                touchdown.icao,
                touchdown.runway,
                self.metar(touchdown.icao),
                self._plan.weight_kg or a20n.mlw,
                self._plan.landing_conf,
                self._plan.landing_vls,
            )
            if planned:
                touchdown.vapp = planned.speeds.vapp
                touchdown.headwind = planned.speeds.headwind
        self._previous_touchdown, self._last_touchdown = self._last_touchdown, touchdown
        logger.info(f"Landing: {touchdown.text()}")
        self._landing.set_content(landing_html(touchdown, self._previous_touchdown))
        self._landing_row.set_visibility(True)
        self.show_landing_score(close_after=LANDING_POPUP_S)

    def show_landing_score(self, close_after=None):
        """Score breakdown of the last landing; close_after closes it on its
        own after that many seconds"""
        touchdown = self._last_touchdown
        if touchdown is None:
            return
        # Called from the dataref callback too, outside any UI context
        with self._landing_row:
            with ui.dialog() as dialog, ui.card().classes("text-sm"):
                ui.label("Landing").classes("text-h6")
                # Built by landing_detail_html from escaped values
                ui.html(
                    landing_detail_html(touchdown, self._previous_touchdown), sanitize=False
                )
                with ui.row().classes("w-full justify-end"):
                    ui.button("Close", on_click=dialog.close).props("flat")
                if close_after:
                    ui.timer(close_after, dialog.close, once=True)
            dialog.on("hide", dialog.delete)
            dialog.open()

    def hide_landing(self):
        """Hide the landing line; the landing is kept for the runway popup
        and the next landing's comparison"""
        self._landing_row.set_visibility(False)

    def _cruise_fl(self) -> int | None:
        try:
            return int(self._cruise_alt.value)
        except (TypeError, ValueError):
            return self._plan.cruise

    def fuel_plan(self, remaining_nm=None) -> FuelPlan | None:
        """Fuel for the current plan, or for remaining_nm of it, at the sim's
        ZFW; None without a ZFW, cruise level or route"""
        zfw = self._plan.zfw_kg
        fl = self._cruise_fl()
        if not self._fuel_route or not zfw or not fl:
            return None
        distance, tailwind = self._fuel_route
        altn = self.alternate()
        return fuel_plan(
            zfw,
            distance if remaining_nm is None else remaining_nm,
            fl,
            tailwind,
            alternate_nm=altn.distance_nm if altn else None,
            alternate_tailwind_kt=self._alternate_tailwind(altn) if altn else 0.0,
            taxi=self._fuel_taxi,
            extra=self._fuel_extra,
        )

    def alternate(self) -> Alternate | None:
        """The alternate picked for the current plan, else the nearest
        suitable one"""
        plan = self._plan.current
        if not plan:
            return None
        picked = self._alternate_picks.get(plan.file_path)
        if picked:
            return picked
        return self._alternates[0] if self._alternates else None

    def _alternate_tailwind(self, altn: Alternate) -> float:
        """Average tailwind, kt, from the destination to altn at its cruise
        level from winds aloft; 0 without them"""
        winds = self.winds_aloft()
        dest = self._generator.airports.get(self._plan.current.ADES)
        there = self._generator.airports.get(altn.icao)
        if not winds or not dest or not there:
            return 0.0
        altitude = alternate_fl(altn.distance_nm) * 100
        path = [
            Waypoint(1, self._plan.current.ADES, dest["latitude"], dest["longitude"], altitude=altitude),
            Waypoint(1, altn.icao, there["latitude"], there["longitude"], altitude=altitude),
        ]
        wind = enroute_wind(route_points(path, step=5), winds)
        return wind.component if wind else 0.0

    async def update_alternates(self, force=False):
        """Suitable alternates for the destination, found again when it
        changes or force is set, as when the weather changes"""
        plan = self._plan.current
        if not plan:
            return
        if not force and self._alternates_for == plan.ADES:
            return
        self._alternates_for = plan.ADES
        self._alternates_at = time.monotonic()
        found = await run.io_bound(
            alternates, self._divert, self._generator, plan.ADES, self.metar
        )
        if self._alternates_for == plan.ADES:
            self._alternates = found
        self.update_alternate_line()
        self.update_fuel()

    def update_alternate_line(self):
        """ALTN line: the alternate, marked when picked by hand; the tooltip
        gives its runway and autobrake at MLW"""
        altn = self.alternate()
        if altn is None:
            self._altn_line.set_text("-")
            self._altn_tip.set_text("No suitable alternate found")
            return
        picked = self._plan.current.file_path in self._alternate_picks
        self._altn_line.set_text(altn.label)
        # Picked by hand, in the colour of other changes made in plan
        self._altn_line.style(f"color: {OVERRIDE_COLOUR if picked else 'inherit'}")
        self._altn_tip.set_text(
            f"{altn.full_label}\n{altn.runway} with {altn.brake} autobrake at MLW"
            + ("\nPicked by hand" if picked else "")
        )

    def show_alternate(self):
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
            self.update_alternate_line()
            self.update_fuel()

        def use():
            picked = next(a for a in self._alternates if a.icao == choice.value)
            if picked is self._alternates[0]:
                self._alternate_picks.pop(plan.file_path, None)
            else:
                self._alternate_picks[plan.file_path] = picked
            dialog.close()
            changed()

        def nearest():
            self._alternate_picks.pop(plan.file_path, None)
            dialog.close()
            changed()

        with ui.dialog() as dialog, ui.card().classes("text-sm").style("min-width: 420px"):
            ui.label(f"Alternate for {plan.ADES}").classes("text-h6")
            choice = ui.select(options, value=current.icao if current else None).classes(
                "w-full"
            )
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

    def update_fuel(self):
        """FUEL line: on the ground fuel on board against the block, fuel on
        board red when short of it less taxi; in flight the fuel expected at
        the destination, red when short of alternate and final reserve"""
        fob = self._plan.fuel_kg
        plan = self.fuel_plan()
        block = f"BLOCK {plan.block:.1f}t" if plan and plan.block is not None else "BLOCK -"
        if fob is None:
            self._fuel_fob.set_text("FOB -")
            self._fuel_fob.style("color: inherit")
            self._fuel_line.set_text(block)
            self._fuel_line.style("color: inherit")
            return
        fob_t = fob / 1000
        loc = self._plan.location
        along = None
        if not self._plan.on_ground and loc:
            along = position_along(self._fuel_points, loc.latitude, loc.longitude)
        fob_short = efob_short = False
        text = block
        if plan is None or plan.block is None:
            pass
        elif along is None:
            fob_short = fob_t < plan.block - plan.taxi - FUEL_TOLERANCE_KG / 1000
        else:
            remaining = self.fuel_plan(max(self._fuel_route[0] - along, 0))
            trip = remaining.trip if remaining and remaining.trip is not None else 0.0
            efob = fob_t - trip
            text = f"EFOB {efob:.1f}t"
            efob_short = efob < plan.min_destination
        self._fuel_fob.set_text(f"FOB {fob_t:.1f}t")
        self._fuel_fob.style(f"color: {FUEL_SHORT_COLOUR if fob_short else 'inherit'}")
        self._fuel_line.set_text(text)
        self._fuel_line.style(f"color: {FUEL_SHORT_COLOUR if efob_short else 'inherit'}")

    def show_ground(self):
        """Chocks and external power as switches following the sim, and
        buttons for the doors, jetway, service trucks, pushback, de-icing and
        the ISCS"""
        # Set while a switch is moved to follow the sim, so it isn't taken as
        # a request
        following = {"on": False}

        def run(name):
            async def handler():
                await self._plan.ground_command(name)

            return handler

        async def chocks_changed():
            if not following["on"] and chocks.value is not None:
                await self._plan.set_chocks(chocks.value)

        async def power_changed():
            state = self._plan.ground_state["ext_power"]
            if not following["on"] and state is not None and power.value != state:
                await self._plan.toggle_ext_power()

        def refresh():
            """Switches and the tug status from the sim"""
            state = self._plan.ground_state
            following["on"] = True
            for switch, key in ((chocks, "chocks"), (power, "ext_power")):
                if state[key] is not None and switch.value != state[key]:
                    switch.value = state[key]
            following["on"] = False
            tug = state["pushback"]
            text = "Tug -" if tug is None else ("Tug attached" if tug else "No tug")
            if tug_label.text != text:
                tug_label.set_text(text)

        def buttons(title, rows):
            with ui.row().classes("w-full items-center gap-2"):
                ui.label(title).classes("w-24 font-bold")
                for text, name, tip in rows:
                    ui.button(text, on_click=run(name)).props("dense").tooltip(tip)

        with ui.dialog() as dialog, ui.card().classes("text-sm").style("min-width: 460px"):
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
                    ("Auto", "pushback_auto", "ToLiss automatic pushback, as set in the ISCS"),
                    ("Straight", "pushback_straight", "X-Plane pushback, straight back"),
                    ("Nose left", "pushback_left", "X-Plane pushback, nose 90° left"),
                    ("Nose right", "pushback_right", "X-Plane pushback, nose 90° right"),
                    ("Stop", "pushback_stop", "Stop the pushback and release the tug"),
                ):
                    ui.button(text, on_click=run(name)).props("dense").tooltip(tip)
                tug_label = ui.label("")
            buttons(
                "De-icing",
                [
                    ("Quick", "deice_quick", "Apply de-icing fluid at once"),
                    ("Animated", "deice_animated", "Apply de-icing fluid with the truck"),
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

    async def show_fuel(self):
        """Tanks drawn on the aircraft, the fuel plan with its inputs, and
        loading or unloading to a target"""
        # target: the typed target, t, None following the block; following:
        # set while the block is copied into the target, so it isn't taken
        # as typed
        state = {
            "tanks": None, "contents": None, "drawn": None, "target": None, "following": False
        }
        def tonnes(value, minutes=None) -> str:
            text = "-" if value is None else f"{value:.2f} t"
            if value is not None and minutes is not None:
                text += f" ({int(minutes // 60)}:{int(minutes % 60):02d})"
            return text

        def update_weights(plan: FuelPlan | None):
            """Takeoff and landing weight for the target fuel, amber over MTOW
            or MLW"""
            zfw = self._plan.zfw_kg
            tow = lw = None
            if zfw is not None and target.value is not None:
                tow = zfw + (target.value - self._fuel_taxi) * 1000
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
            zfw = self._plan.zfw_kg
            values = {
                zfw_value: "ZFW -" if zfw is None else f"ZFW {zfw / 1000:.2f} t",
                trip_value: tonnes(plan and plan.trip, plan and plan.trip_min),
                reserve_value: tonnes(plan and plan.route_reserve),
                alternate_value: tonnes(plan and plan.alternate, plan and plan.alternate_min)
                + (f" · {self.alternate().icao}" if self.alternate() else ""),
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

        def tanks_differ(wanted, contents) -> bool:
            """The total FUEL_TOLERANCE_KG or more from what the tanks hold,
            or any tank TANK_TOLERANCE_KG or more from its own"""
            held = {i: contents[i] if i < len(contents) else 0 for i in wanted}
            if abs(sum(wanted.values()) - sum(held.values())) >= FUEL_TOLERANCE_KG:
                return True
            return any(abs(kg - held[i]) >= TANK_TOLERANCE_KG for i, kg in wanted.items())

        def update_cg(wanted):
            """ZFWCG and the CG, with the estimated CG after loading wanted,
            amber off the takeoff trim chart"""
            percent = lambda v: "-" if v is None else f"{v:.1f}%"
            cg = self._plan.cg_mac
            text = f"ZFWCG {percent(self._plan.zfwcg_mac)}\nCG {percent(cg)}"
            after = None
            contents = state["contents"]
            if wanted and contents is not None and tanks_differ(wanted, contents):
                after = self._plan.cg_preview(contents, wanted)
                text += f" → {percent(after)} est."
            off_chart = any(
                v is not None and not a20n.trim.MinCG <= v <= a20n.trim.MaxCG
                for v in (cg, after)
            )
            cg_line.set_text(text)
            cg_line.style(f"color: {NOTE_COLOUR if off_chart else 'inherit'}")

        def update_controls():
            draw()
            plan = self.fuel_plan()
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
            result = await self._plan.fuel_tanks()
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
            self._fuel_taxi = taxi.value or 0.0
            self._fuel_extra = extra.value or 0.0
            update_controls()
            self.update_fuel()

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
            held = (round(current[0]), round(current[1], 2), round(current[2]), round(current[3]))
            if wanted != held and self._plan.on_ground:
                board_button.enable()
            else:
                board_button.disable()

        async def read_payload():
            """Fill the passengers and cargo from the sim once, when its values
            first arrive; later updates leave the inputs alone"""
            if state.get("payload") is not None:
                return
            state["payload"] = await self._plan.payload()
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
                if await self._plan.set_payload(*boarded):
                    # What was boarded, so Board turns off until it changes
                    state["payload"] = boarded
                else:
                    ui.notify("Payload can only be loaded on the ground", type="warning")
                update_board()
            update_controls()
            self.update_fuel()

        async def apply():
            wanted = desired()
            if wanted is None:
                return
            with disable(apply_button):
                if not await self._plan.set_fuel(wanted):
                    ui.notify("Fuel can only be loaded on the ground", type="warning")
                else:
                    # The button stays off until the new fuel is read back
                    apply_button.set_text("Loading")
                    await asyncio.sleep(FUEL_SETTLE_S)
                await refresh()
            self.update_fuel()

        with ui.dialog() as dialog, ui.card().classes("text-sm").style("max-width: 820px"):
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

                        def figure(name, bold=False):
                            weight = " font-bold" if bold else ""
                            ui.label(name).classes(weight)
                            return ui.label("-").classes("text-right" + weight)

                        def entry(name, value):
                            ui.label(name)
                            return (
                                ui.number(
                                    value=value, min=0, step=0.1, suffix="t", format="%.2f",
                                    on_change=plan_input_changed,
                                )
                                .props("dense borderless input-class=text-right")
                                .classes("w-24 justify-self-end")
                            )

                        taxi = entry("Taxi", self._fuel_taxi)
                        trip_value = figure("Trip")
                        reserve_value = figure("Route reserve")
                        alternate_value = figure("Alternate")
                        final_value = figure("Final reserve")
                        extra = entry("Extra", self._fuel_extra)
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
                    diagram = ui.html("", sanitize=False).style(f"width: {TANKS_WIDTH}px")
                    diagram.set_visibility(False)
                    no_tanks = ui.label("The tanks need the sim")
                    note = ui.label("").style(f"color: {NOTE_COLOUR}")
                    note.set_visibility(False)
            # Loading, then Close
            with ui.row().classes("w-full items-center justify-end gap-2"):
                target = ui.number(
                    min=0, step=0.1, suffix="t", format="%.1f",
                    on_change=target_changed,
                ).props("dense hide-bottom-space").classes("w-24")
                target.tooltip("Target fuel: the block until changed")
                apply_button = ui.button("Load", on_click=apply)
                ui.button("Reset", on_click=reset).props("flat")
                ui.button("Close", on_click=dialog.close).props("flat")
            ui.timer(1, refresh)
        dialog.on("hide", dialog.delete)
        await refresh()
        await read_payload()
        dialog.open()

    def update_divert_path(self, log=False):
        """Height against the glide path under the legs once on final,
        coloured by how far off it is; log writes its inputs to the log"""
        if not self._divert_target:
            return
        loc = self._plan.location
        if loc.latitude is None or self._divert_phase != "final":
            self._divert_path.set_text("")
            return
        runway = self._divert_target[2]
        check = glide_check(
            loc.latitude,
            loc.longitude,
            loc.altitude_ft,
            loc.groundspeed * 1.943844 if loc.groundspeed else None,
            runway,
        )
        self._divert_path.set_text(f"{runway.name} {check.text}")
        if abs(check.off) < ON_PATH_FT * 3:
            colour = "#4caf50"
        elif abs(check.off) < WELL_OFF_PATH_FT:
            colour = "#ffc107"
        else:
            colour = "#f44336"
        self._divert_path.style(f"color: {colour}")
        if log:
            true_ft = (loc.elevation or 0) * 3.28084
            logger.info(
                f"Divert path {runway.name}: altimeter "
                f"{loc.indicated_ft if loc.indicated_ft is not None else '-'}ft, "
                f"above sea level {true_ft:.0f}ft, runway {runway.elevation_ft}ft, "
                f"{check.distance:.1f}nm, path {check.path:.0f}ft above, "
                f"{check.where}"
            )

    def update_weather(self):
        # While diverting the arrival side shows the diversion airport
        if self._divert_target:
            icao, _, runway = self._divert_target
            self._show_arrival_weather(icao, self.metar(icao), runway.name)
        if not self._plan.current:
            return
        if self._plan.weather_dep:
            self.dep_time.set_text(
                f"{self._plan.current.ADEP} {self._plan.weather_dep.time:%H:%M}"
            )
            self._show_weather(
                self.dep_weather,
                self.dep_icons,
                self._plan.weather_dep,
                self._plan.current.DEPRWY,
            )
        else:
            self.dep_time.set_text(f"{self._plan.current.ADEP} --:--")
            self.dep_weather.content = "N/A"
            self.dep_icons.set_text("")
        if not self._divert_target:
            self._show_arrival_weather(
                self._plan.current.ADES,
                self._plan.weather_des,
                self.arrival().DESRWY,
            )

    def _show_arrival_weather(self, icao, metar, runway):
        if metar:
            self.des_time.set_text(f"{icao} {metar.time:%H:%M}")
            self._show_weather(self.des_weather, self.des_icons, metar, runway)
        else:
            self.des_time.set_text(f"{icao} --:--")
            self.des_weather.content = "N/A"
            self.des_icons.set_text("")
            self.des_weather.style("color: inherit")

    def _show_weather(self, element, icons, metar, runway):
        """METAR text led by the hazard notes, coloured by how hard it is; the
        hazard icons sit on the airport/time line"""
        wx = challenge(metar, [runway_heading(runway)] if runway else [])
        icon = wx.icon
        # Wet runway, unless the rain icon already shows it
        if is_wet(metar) and wx.icon != HAZARD_ICONS["rain"]:
            icon = f"💧{icon}"
        colour = f"color: {severity_colour(wx.score)}"
        icons.set_text(icon)
        icons.style(colour)
        element.content = " · ".join(filter(None, [wx.notes, weather_text(metar)]))
        element.style(colour)

    def update_time(self):
        if not self._time_label:
            return
        zulu_seconds = self._plan.time
        if zulu_seconds is None:
            self._time_label.set_text("--:--:--")
            return
        hours, remain = divmod(int(zulu_seconds), 3600)
        minutes, seconds = divmod(remain, 60)
        self._time_label.set_text(f"{hours:02d}:{minutes:02d}:{seconds:02d}")

    def arrival(self):
        """The current plan, or its copy with the arrival chosen in the
        landing popup"""
        plan = self._plan.current
        return self._arrival_overrides.get(plan.file_path, plan) if plan else None

    def shown_arrival(self):
        """The arrival the arrival line, landing popup and charts show: the
        diversion's while diverting, which has no STAR, else arrival()"""
        plan = self.arrival()
        if not plan or not self._divert_target:
            return plan
        icao, label, runway = self._divert_target
        return replace(
            plan,
            ADES=icao,
            destination_board=label,
            DESRWY=runway.name,
            DESRWY_LENGTH=runway.length_ft,
            STAR=None,
            STARTRANS=None,
            APP=self._divert_approach,
            APPTRANS=None,
            star_proc=None,
            app_proc=None,
            visual_threshold=None,
            waypoints=[],
        )

    def _runway_change(self, plan):
        """RunwayChange the destination wind now favours, None when the
        arrival runway suits it"""
        return self._generator.runway_change(
            plan.ADES,
            plan.DESRWY,
            plan.STAR,
            plan.STARTRANS,
            metar_wind(self.metar(plan.ADES)),
            [w.name for w in plan.waypoints],
        )

    def _departure_change(self, plan):
        """DepartureChange the departure wind now favours, None when the
        departure runway suits it"""
        return self._generator.departure_change(
            plan.ADEP, plan.DEPRWY, plan.SID, plan.SIDTRANS, metar_wind(self.metar(plan.ADEP))
        )

    def update_departure(self):
        """Departure line: the runway red when the wind favours another, and
        a mark when the departure was changed in the takeoff popup"""
        plan = self.arrival()
        if not plan:
            return
        (dep_start, dep_rwy, dep_end), _ = plan_detail(plan)
        self._plan_dep.set_text(dep_start)
        self._plan_dep_rwy.set_text(dep_rwy)
        self._plan_dep_end.set_text(dep_end)
        self._plan_dep_tip.set_text(
            wind_tip(
                self._generator.runway_approaches(plan.ADEP), metar_wind(self.metar(plan.ADEP))
            )
        )
        if self._departure_change(plan):
            self._plan_dep_rwy.style(f"color: {CHANGE_COLOUR}").classes("font-bold")
        else:
            self._plan_dep_rwy.style("color: inherit").classes(remove="font-bold")
        planned = self._plan.current
        changed = (plan.DEPRWY, plan.SID, plan.SIDTRANS) != (
            planned.DEPRWY,
            planned.SID,
            planned.SIDTRANS,
        )
        self._plan_dep_changed.set_visibility(changed)
        if changed:
            (start, rwy, end), _ = plan_detail(planned)
            self._plan_dep_changed_tip.set_text(
                f"Changed for the weather, in plan only\nPlanned: {start} {rwy} {end}"
            )

    def update_arrival(self):
        """Arrival line: approach coloured by its type, from ILS (green) to
        manual (red), the runway red when the wind now favours another, and a
        mark when the arrival was changed in the landing popup"""
        if not self._plan.current:
            return
        self.update_departure()
        plan = self.shown_arrival()
        _, (arr_start, app, des_rwy, arr_end) = plan_detail(plan)
        # Diverting, the line names the diversion airport in the divert colour
        if self._divert_target:
            arr_start = f"DIVERT {plan.ADES} ·"
            self._plan_arr.style(f"color: {DIVERT_COLOUR}")
        else:
            self._plan_arr.style("color: inherit")
        wind = metar_wind(self.metar(plan.ADES))
        approach = self._generator.approach_class(plan.ADES, plan.APP)
        self._plan_arr.set_text(arr_start)
        self._plan_app.set_text(f"{app} {approach.kind}" if plan.APP else approach.kind)
        self._plan_app.style(f"color: {approach_colour(approach.tier)}")
        self._plan_app_tip.set_text(
            approach_tip(self._generator.runway_approaches(plan.ADES), wind)
        )
        self._plan_des_rwy.set_text(des_rwy)
        self._plan_arr_end.set_text(arr_end)
        if self._runway_change(plan):
            self._plan_des_rwy.style(f"color: {CHANGE_COLOUR}").classes("font-bold")
        else:
            self._plan_des_rwy.style("color: inherit").classes(remove="font-bold")
        planned = self._plan.current
        changed = not self._divert_target and _arrival_fields(plan) != _arrival_fields(planned)
        self._plan_arr_changed.set_visibility(changed)
        if changed:
            _, (start, app, rwy, _) = plan_detail(planned)
            self._plan_arr_changed_tip.set_text(
                f"Changed for the weather, in plan only\nPlanned: {start} {app} · {rwy}"
            )

    async def select_plan(self, value):
        # Wet follows the new departure's METAR until set by hand again
        self._to_wet_override = None
        self._spinner.set_visibility(True)
        await self._plan.load_plan(value)
        self._spinner.set_visibility(False)
        self.update_weather()
        self.update_enroute()

        if not self._plan.current:
            return

        self.update_arrival()
        await self.update_alternates()

        self._cruise_alt.value = self._plan.cruise

        self.draw_route()
        self.fit_route()

        route = []
        for waypoint in self._plan.current.waypoints:
            route.append(waypoint.name)
        self._route.value = " ".join(route)

    async def move_aircraft_to_runway(self):
        runway = self._plan.current.DEPRWY
        icao_code = self._plan.current.ADEP
        if runway and icao_code:
            await self._plan.udp.move_aircraft_to_runway(icao_code, runway)

    async def move_aircraft_to_gate(self):
        icao_code = self._plan.current.ADEP
        if icao_code:
            await self._plan.udp.move_aircraft_to_gate(icao_code)

    async def restore_popups(self):
        await self._plan._rest.execute_command("toliss_airbus/reinstatePopups")

    async def on_map_click(self, e: events.GenericEventArguments):
        if self._map_click_to_scratchpad.value:
            sp = latlon_to_fms(e.args["latlng"]["lat"], e.args["latlng"]["lng"])
            await self._plan._rest.write_scratchpad(sp)

    async def shutdown(self):
        if self._log_handler:
            logger.removeHandler(self._log_handler)
        await self._plan.shutdown()


def wind_heading(track_mag, wind, variation, airspeed_kt):
    """Heading to hold a magnetic track in a (direction true, speed kt) wind,
    None without a wind or speed"""
    if not wind or wind[0] is None or not airspeed_kt or airspeed_kt < 50:
        return None
    wind_mag = wind[0] + variation
    ratio = wind[1] * math.sin(math.radians(wind_mag - track_mag)) / airspeed_kt
    return (track_mag + math.degrees(math.asin(max(-1.0, min(1.0, ratio))))) % 360


def track_text(track_mag, wind, variation, airspeed_kt):
    """e.g. "TRK 136° (H 129°)": the track to fly in TRK mode, and the
    heading for it in HDG mode"""
    heading = wind_heading(track_mag, wind, variation, airspeed_kt)
    hdg = f" (H{heading:03.0f}°)" if heading is not None else ""
    return f"{track_mag:03.0f}°{hdg}"


def window_size(value: str) -> str:
    """WIDTHxHEIGHT as Chrome's --window-size wants it, WIDTH,HEIGHT"""
    try:
        width, height = (int(part) for part in value.lower().split("x"))
    except ValueError:
        raise argparse.ArgumentTypeError(f"expected WIDTHxHEIGHT, got {value!r}")
    return f"{width},{height}"


# Pending checks, kept so the event loop does not drop them
_exit_checks = set()


async def _exit_if_unused():
    await asyncio.sleep(EXIT_GRACE_S)
    if not any(client.has_socket_connection for client in Client.instances.values()):
        logger.info("Last window closed, shutting down")
        app.shutdown()


def exit_when_unused():
    """Shut the server down once no window has been connected for a while.

    The check runs as its own task rather than one tied to the client that
    left, which NiceGUI deletes after its reconnect timeout (3 s).
    """
    task = asyncio.get_running_loop().create_task(_exit_if_unused())
    _exit_checks.add(task)
    task.add_done_callback(_exit_checks.discard)


def main(reload=False, show=True):
    parser = argparse.ArgumentParser(description="X-Plane flight plan UI")
    parser.add_argument(
        "--xplane-dir",
        default=DEFAULT_XPLANE_DIR,
        help=f"X-Plane install directory (default: {DEFAULT_XPLANE_DIR})",
    )
    parser.add_argument(
        "--window-size",
        type=window_size,
        default=DEFAULT_WINDOW_SIZE,
        help=f"Size of the app window as WIDTHxHEIGHT (default: {DEFAULT_WINDOW_SIZE})",
    )
    parser.add_argument(
        "--host",
        default="127.0.0.1",
        help="Host running X-Plane (default: 127.0.0.1)",
    )
    parser.add_argument(
        "--rest-port",
        type=int,
        default=8086,
        help="Port of X-Plane's REST API, or a proxy in front of it (default: 8086)",
    )
    parser.add_argument(
        "--rest",
        action="store_true",
        help="Subscribe to datarefs over the REST websocket instead of UDP",
    )
    parser.add_argument(
        "--offline",
        action="store_true",
        help="Running offline, mock location, alt, and speed",
    )
    args = parser.parse_args()
    download_missing()
    ui_inst = UI(
        XPlanePaths(os.path.expanduser(args.xplane_dir)),
        host=args.host,
        rest_drefs=args.rest,
        is_offline=args.offline,
        rest_port=args.rest_port,
    )
    cmd = [
        "open",
        "-na",
        "Google Chrome",
        "--args",
        "--app=%s",
        # A fresh profile has no saved window bounds, so Chrome honours --window-size
        f"--user-data-dir=/tmp/chrome-kiosk-{uuid.uuid4()}",
        "--no-first-run",
        "--no-default-browser-check",
        f"--window-size={args.window_size}",
    ]
    webbrowser.register(
        "kiosk", None, webbrowser.BackgroundBrowser(cmd), preferred=True
    )
    app.add_static_files("/assets", os.path.dirname(__file__) + "/../../assets")
    app.on_startup(ui_inst.startup)
    app.on_shutdown(ui_inst.shutdown)
    # The development server restarts itself, so only exit when run normally
    if not reload:
        app.on_disconnect(exit_when_unused)
    try:
        ui.run(ui_inst.page, reload=reload, show=show)
    except (asyncio.exceptions.CancelledError, KeyboardInterrupt):
        logger.info("Shutdown finished")


if __name__ in {"__main__", "__mp_main__"}:
    main(True, False)
