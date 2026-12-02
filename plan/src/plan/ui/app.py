import argparse
import asyncio
import base64
from dataclasses import replace
import logging
import os
from pathlib import Path
import uuid
import webbrowser

from nicegui import Client, ui, app, run

from ..core.plan import Plan
from ..core.apt import APT
from ..core.fms import FMSPlan
from ..alternate.panel import AlternatePanel
from ..planner.generate import Generator, runway_heading
from ..route.divert import Divert, speeds
from ..route.divert_view import DivertDialog
from ..route.progress import RouteProgress
from ..route.tracker import DivertTracker
from ..charts.panel import ChartPanel
from ..planner.generate_view import (
    PlannerDialog,
    CHANGE_COLOUR,
    approach_colour,
    approach_tip,
    wind_tip,
    severity_colour,
)
from ..core.weather import HAZARD_ICONS, challenge, is_wet, metar_wind
from ..core.grib import WindsAloft, latest_grib
from ..core.places import download_missing
from ..map.view import MapView
from ..takeoff.airframe import a20n
from ..takeoff.dialog import TakeoffDialog
from ..landing.dialog import LandingDialog
from ..touchdown.popup import LandingScore
from ..fuel.panel import FuelPanel
from ..ground.dialog import GroundDialog
from ..core.xplane import DEFAULT_XPLANE_DIR, XPlanePaths
from .style import (
    DIVERT_COLOUR,
    OVERRIDE_COLOUR,
)
from .text import arrival_fields, plan_detail, route_fields, weather_text
from .widgets import Card, Col, LogElementHandler, Row, ToggleButton, disable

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

# Chrome app window size that fits the whole UI
DEFAULT_WINDOW_SIZE = "956x652"
# Seconds to wait after the last window disconnects before exiting, as a
# reload disconnects briefly before the page connects again
EXIT_GRACE_S = 5

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)
httpx_logger = logging.getLogger("httpx")
httpx_logger.setLevel(logging.WARNING)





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
            lambda: self._map.update_location(),
            paths,
            on_touchdown=lambda touchdown, track: self._landing_score.on_touchdown(
                touchdown, track
            ),
            host=host,
            rest_drefs=rest_drefs,
            is_offline=is_offline,
            rest_port=rest_port,
        )
        self._generator = Generator(paths)
        self._divert = Divert(self._generator)
        # Plan path -> the plan with the arrival chosen in the landing popup
        # and its procedures; shown in the UI only, the plan file keeps its own
        self._arrival_overrides: dict[str, FMSPlan] = {}
        # Charts popup
        self._charts = ChartPanel(
            self._plan, paths, self._generator, self._divert, self.metar, self.shown_arrival
        )
        # The last landing, its line and score popup
        self._landing_score = LandingScore(
            self._plan,
            self._generator,
            self.metar,
            lambda: self._tracker.target[0] if self._tracker.target else None,
        )
        # Landing popup for the arrival runway
        self._landing = LandingDialog(
            self._plan,
            self._generator,
            self.metar,
            self.shown_arrival,
            lambda: self._tracker.target is not None,
            self._runway_change,
            self._use_arrival,
            lambda runway, approach: self._tracker.use_runway(runway, approach),
            lambda: self._landing_score.last,
        )
        # ALTN on the fuel line and its popup
        self._alternate = AlternatePanel(
            self._plan,
            self._generator,
            self._divert,
            self.metar,
            self.winds_aloft,
            lambda: self._fuel.update(),
        )
        # FUEL line and the fuel popup
        self._fuel = FuelPanel(
            self._plan,
            lambda: self._cruise_alt.value,
            self._alternate.alternate,
            self._alternate.tailwind,
        )
        # Map with the route and the aircraft
        self._map = MapView(
            self._plan, self.arrival, self._charts.approach_chart, lambda: self._tracker.update_path()
        )
        # Enroute weather line and the route progress bar
        self._progress = RouteProgress(
            self._plan,
            self._fuel,
            self.metar,
            self.metar_stations,
            self.winds_aloft,
            lambda: self._tracker.target is not None,
        )
        # Vectors to a diversion runway
        self._tracker = DivertTracker(
            self._plan,
            self._generator,
            self._divert,
            self._map,
            self._progress,
            self.metar,
            self.winds_aloft,
            self._route_changed,
            lambda: self._landing.show(),
        )
        self._paths = paths
        self._winds_aloft = None
        self._background_running = True
        self._log_handler = None
        # Takeoff popup and its conditions
        self._takeoff = TakeoffDialog(
            self._plan,
            self._generator,
            self.metar,
            self.arrival,
            self._departure_change,
            self._use_departure,
            lambda busy: self._spinner.set_visibility(busy),
        )
        self._time_label = None

    async def startup(self):
        await self._plan._init()

    def page(self):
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
                            self._map.build_click_toggle()
                            clear_scratchpad = ui.button(
                                icon="backspace",
                                on_click=lambda: self._plan._rest.clear_scratchpad(),
                            )
                            clear_scratchpad.tooltip("Clear scratchpad")
                            self._map.build_centre_toggle()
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
                                    .on("click", self._takeoff.show)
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
                                    .on("click", lambda: self._charts.show(choose=False))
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
                                    .on("click", self._landing.show)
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
                                icon="local_shipping", on_click=GroundDialog(self._plan).show
                            )
                            ground_button.tooltip(
                                "Ground services: chocks, power, doors, jetway, pushback"
                            )
                    # Fuel and the alternate across the full width, under the buttons
                    with ui.row().classes("w-full gap-x-1 gap-y-0").style(
                        "font-size: 0.85rem; flex: none"
                    ):
                        ui.label("FUEL")
                        self._fuel.build()
                        # The alternate on the fuel line, as it feeds the block
                        ui.label("·")
                        ui.label("ALTN")
                        self._alternate.build()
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
                                icon="map", on_click=lambda: self._charts.show(choose=True)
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
                    self._progress.build()
                    self._landing_score.build()
                    self._tracker.build()

                with Card(grow=True):
                    log = ui.log(max_lines=5).style("height: 80px")
                    log_handler = LogElementHandler(log)
                    logging.getLogger().addHandler(log_handler)
                    ui.context.client.on_disconnect(
                        lambda: logging.getLogger().removeHandler(log_handler)
                    )

            with Card(grow=True):
                self._map.build()
        with ui.dialog() as self._help_dialog, ui.card():
            ui.markdown(APPROACH_HELP)
        self._takeoff.build()
        self._charts.build()
        self._landing.build()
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
            on_divert=self._tracker.start,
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
        ui.timer(1, self._charts.update_aircraft)
        ui.timer(5, self._fuel.update)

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
        self._progress.update_enroute()
        self.update_arrival()

    async def _background_task(self):
        if self._plan.live_weather:
            await run.io_bound(self._plan.refresh_live_weather)
        self.update_weather()
        self._progress.update_enroute()
        self._tracker.update()
        self.update_arrival()
        await self._alternate.refresh()

    async def open_divert(self):
        await self._divert_dialog.open()

    def _route_changed(self):
        """Weather, the enroute line and the arrival after a diversion starts
        or stops"""
        self.update_weather()
        if not self._tracker.target:
            self._progress.update_enroute()
        self.update_arrival()

    async def init_mcdu(self, element):
        with disable(element):
            await self._plan.mcdu_init(
                flt_number=self._flight_no.value,
                cruise_alt=self._cruise_alt.value,
                cost=self._code_code.value,
                plan=self.arrival(),
                alternate=self._alternate.alternate().icao if self._alternate.alternate() else None,
            )
            await self._takeoff.update_mcdu_perf()
            await self._plan.mcdu_fpln()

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
        self._map.draw_route()
        await self._takeoff.show()

    async def _set_variant(self, fields):
        """Apply fields to the departure and arrival in use, kept for the
        session; back to the plan itself once nothing differs from it"""
        planned = self._plan.current
        base = self.arrival()
        if all(getattr(base, k) == v for k, v in fields.items()):
            return
        variant = await self._plan.with_fields(base, **fields)
        if route_fields(variant) == route_fields(planned):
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
        self._map.draw_route()
        self._landing.show()

    def update_weather(self):
        # While diverting the arrival side shows the diversion airport
        if self._tracker.target:
            icao, _, runway = self._tracker.target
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
        if not self._tracker.target:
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
        if not plan or not self._tracker.target:
            return plan
        icao, label, runway = self._tracker.target
        return replace(
            plan,
            ADES=icao,
            destination_board=label,
            DESRWY=runway.name,
            DESRWY_LENGTH=runway.length_ft,
            STAR=None,
            STARTRANS=None,
            APP=self._tracker.approach,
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
        if self._tracker.target:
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
        changed = not self._tracker.target and arrival_fields(plan) != arrival_fields(planned)
        self._plan_arr_changed.set_visibility(changed)
        if changed:
            _, (start, app, rwy, _) = plan_detail(planned)
            self._plan_arr_changed_tip.set_text(
                f"Changed for the weather, in plan only\nPlanned: {start} {app} · {rwy}"
            )

    async def select_plan(self, value):
        self._takeoff.reset_wet()
        self._spinner.set_visibility(True)
        await self._plan.load_plan(value)
        self._spinner.set_visibility(False)
        self.update_weather()
        self._progress.update_enroute()

        if not self._plan.current:
            return

        self.update_arrival()
        await self._alternate.update()

        self._cruise_alt.value = self._plan.cruise

        self._map.draw_route()
        self._map.fit_route()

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

    async def shutdown(self):
        if self._log_handler:
            logger.removeHandler(self._log_handler)
        await self._plan.shutdown()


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
    app.add_static_files("/assets", Path(__file__).parent.parent / "assets")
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
