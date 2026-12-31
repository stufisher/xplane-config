import argparse
import asyncio
import logging
import os
import sys
import uuid
import webbrowser
from datetime import timedelta
from pathlib import Path

from nicegui import Client
from nicegui import app
from nicegui import background_tasks
from nicegui import run
from nicegui import ui

from ..alternate.panel import AlternatePanel
from ..briefing.in_use import RouteInUse
from ..briefing.lines import RouteLines
from ..briefing.weather import WeatherBoxes
from ..charts.panel import ChartPanel
from ..checklist.checks import airport_here
from ..checklist.dialog import ChecklistDialog
from ..checklist.phase import AP_PHASE_APPROACH
from ..checklist.phase import AP_PHASE_DESCENT
from ..checklist.phase import AP_PHASE_DREF
from ..core.apt import APT
from ..core.fms import LOCAL_PREFIX
from ..core.forecast import Storms
from ..core.forecast import Turbulence
from ..core.paths import DATA_DIR
from ..core.places import download_missing
from ..core.plan import Plan
from ..core.weather import metar_wind
from ..core.xplane import DEFAULT_XPLANE_DIR
from ..core.xplane import XPlanePaths
from ..fuel.panel import FuelPanel
from ..landing.dialog import LandingDialog
from ..log.dialog import FlightLogDialog
from ..log.recorder import FlightRecorder
from ..log.store import DB_FILE
from ..log.store import FlightLogError
from ..log.store import LandingRecording
from ..log.store import Touchdown
from ..log.store import copy_log
from ..log.store import create_tables
from ..log.store import migrate_tables
from ..map.metar_dots import DOTS_ROUTE
from ..map.metar_dots import MetarDots
from ..map.metar_dots import metar_reports
from ..map.metar_dots import metar_stations
from ..map.route_wind import RouteWind
from ..map.view import MapView
from ..map.weather_layer import UPDATE_S as WEATHER_LAYER_S
from ..map.weather_layer import WeatherLayer
from ..map.weather_tiles import TILE_ROUTE
from ..map.weather_tiles import WeatherTiles
from ..planner.enroute import path_waypoints
from ..planner.enroute import route_points
from ..planner.enroute import turbulence_altitudes
from ..planner.generate import Generator
from ..planner.generate import block_minutes
from ..planner.generate_view import PlannerDialog
from ..planner.generate_view import hours_minutes
from ..route.divert import Divert
from ..route.divert import speeds
from ..route.divert_view import DivertDialog
from ..route.progress import RouteProgress
from ..route.tracker import DivertTracker
from ..takeoff.airframe import a20n
from ..takeoff.dialog import TakeoffDialog
from ..touchdown.popup import LandingScore
from ..touchdown.replays import Replays
from ..touchdown.replays import landing_checks
from ..touchdown.replays import replay_frame
from .layout import Controls
from .layout import build_page
from .review import run as run_review
from .update import Updater
from .widgets import disable

# Chrome app window size that fits the whole UI
DEFAULT_WINDOW_SIZE = "956x652"
# Seconds to wait after the last window disconnects before exiting, as a
# reload disconnects briefly before the page connects again
EXIT_GRACE_S = 5
# Flight levels between those the map's wind and turbulence step through in the descent
MAP_STEP_FL = 50
# Forecast CB and turbulence for a time further from now than this are not used
# on the enroute line
FORECAST_MAX_AGE = timedelta(hours=6)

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
        self._paths = paths
        self._apt = APT(paths)
        self._plan = Plan(
            self._apt,
            self.update_time,
            lambda: self._map.update_location(),
            paths,
            on_touchdown=self._on_touchdown,
            host=host,
            on_landing_recorded=self._on_landing_recorded,
            rest_drefs=rest_drefs,
            is_offline=is_offline,
            rest_port=rest_port,
        )
        self._generator = Generator(paths)
        # Checklist popup, unticked for each new plan
        self._checklist = ChecklistDialog(
            self._plan,
            self._generator,
            lambda: self._fuel.fuel_plan(),
            lambda: self._in_use.shown(),
        )
        self._divert = Divert(self._generator)
        # The plan with any departure or arrival chosen in a popup
        self._in_use = RouteInUse(
            self._plan,
            self._generator,
            self._plan.weather.metar,
            lambda: self._tracker.target,
            lambda: self._tracker.approach,
        )
        # Departure and arrival METARs
        self._weather = WeatherBoxes(
            self._plan,
            self._generator,
            self._in_use,
            self._plan.weather.metar,
            lambda: self._tracker.target,
        )
        # DEP and ARR lines
        self._lines = RouteLines(
            self._plan,
            self._generator,
            self._in_use,
            self._plan.weather.metar,
            lambda: self._tracker.target,
            lambda: self._takeoff.show(),
            lambda: self._charts.show(choose=False),
            lambda: self._landing.show(),
            self.depart_from_here,
            lambda icao: self._charts.show_airport(icao),
            lambda which: self._charts.show_procedure(which),
        )
        # Charts popup
        self._charts = ChartPanel(
            self._plan,
            paths,
            self._generator,
            self._divert,
            self._plan.weather.metar,
            self._in_use.shown,
        )
        # The last landing, its line and score popup
        self._landing_score = LandingScore(
            self._plan,
            self._generator,
            self._plan.weather.metar,
            lambda: self._tracker.target[0] if self._tracker.target else None,
            replay=lambda: self.open_replay(self._flight_log.last_landing_flight_id),
            replay_saved=lambda: self._flight_log.last_landing_replay_saved,
        )
        # Landing popup for the arrival runway
        self._landing = LandingDialog(
            self._plan,
            self._generator,
            self._plan.weather.metar,
            self._in_use.shown,
            lambda: self._tracker.target is not None,
            self._in_use.runway_change,
            self._use_arrival,
            lambda runway, approach: self._tracker.use_runway(runway, approach),
            lambda: self._landing_score.last,
        )
        # ALTN on the fuel line and its popup
        self._alternate = AlternatePanel(
            self._plan,
            self._generator,
            self._divert,
            self._plan.weather.metar,
            self._plan.weather.winds_aloft,
            lambda: self._fuel.update(),
        )
        # FUEL line and the fuel popup
        self._fuel = FuelPanel(
            self._plan,
            lambda: self._controls.cruise_alt.value if self._controls else None,
            self._alternate.alternate,
            self._alternate.tailwind,
        )
        # Tiles of the map's weather layer, served to the browser
        self.weather_tiles = WeatherTiles()
        self.metar_dots = MetarDots(self._generator.airports)
        # Map with the route and the aircraft
        self._map = MapView(
            self._plan,
            self._in_use.arrival,
            self._charts.approach_chart,
            lambda: self._tracker.update_path(),
            WeatherLayer(
                self.weather_tiles,
                self._plan.weather,
                lambda: self._plan.zulu_now,
                self._map_level,
                self.metar_dots,
                lambda: metar_reports(self._plan.weather, self._generator),
                RouteWind(self._in_use.arrival),
            ),
        )
        # Enroute weather line and the route progress bar
        self._progress = RouteProgress(
            self._plan,
            self._fuel,
            self._plan.weather.metar,
            self.metar_stations,
            self._plan.weather.winds_aloft,
            lambda: self._storms,
            # It has no live source
            lambda: None if self._plan.live_weather else self._turbulence,
            lambda: self._tracker.target is not None,
        )
        # Forecast CB and turbulence for the enroute line, None without a current
        # forecast
        self._storms: Storms | None = None
        self._turbulence: Turbulence | None = None
        # Vectors to a diversion runway
        self._tracker = DivertTracker(
            self._plan,
            self._generator,
            self._divert,
            self._map,
            self._progress,
            self._plan.weather.metar,
            self._plan.weather.winds_aloft,
            self._route_changed,
            lambda: self._landing.show(),
        )
        self._background_running = True
        self._log_handler = None
        # Takeoff popup and its conditions
        self._takeoff = TakeoffDialog(
            self._plan,
            self._generator,
            self._plan.weather.metar,
            self._in_use.arrival,
            self._in_use.departure_change,
            self._use_departure,
            lambda busy: self._controls and self._controls.spinner.set_visibility(busy),
        )
        # Flight log, recorded with its popup closed too
        self._flight_log = FlightRecorder.create(
            is_offline,
            self._plan,
            self._generator,
            lambda: self._fuel.fuel_plan(),
            self._in_use.arrival,
            self._in_use.shown,
            lambda: self._tracker.target[0] if self._tracker.target else None,
            inputs=self._flight_inputs,
            alternate=lambda: (
                self._alternate.alternate().icao
                if self._alternate.alternate()
                else None
            ),
            planned_route=lambda: self._fuel.route,
            checklist_audit=self._checklist.audit,
            landing_checks=lambda flight, recording: landing_checks(
                flight, recording, paths, self._generator
            ),
            departed_elsewhere=self._departed_elsewhere,
            on_gate=self._landing_score.on_gate,
        )
        # Landing replays as pages, read from the flight log
        self.replays = Replays(self._flight_log.store, self._generator, paths)
        self._flight_log_dialog = FlightLogDialog(
            self._flight_log.store,
            self._generator.board,
            self._generator.runway_heading,
            self.open_replay,
            self.replays.review,
        )
        # Update button, shown when the remote main is ahead
        self.updater = Updater()
        # Widgets UI reads, set once the page is built
        self._controls: Controls | None = None

    def _on_touchdown(self, touchdown: Touchdown, track: float | None):
        # The landing score places the touchdown on a runway before it's logged
        self._landing_score.on_touchdown(touchdown, track)
        self._flight_log.on_touchdown(touchdown)

    def _on_landing_recorded(self, recording: LandingRecording):
        self._flight_log.on_landing_recorded(recording)

    def _flight_inputs(self):
        """(flight number, cost index, cruise FL) from the inputs row"""
        if not self._controls:
            return None, None, self._fuel.cruise_fl()
        return (
            self._controls.flight_no.value,
            self._controls.cost_index.value,
            self._fuel.cruise_fl(),
        )

    def open_replay(self, flight_id: int | None, at: float | None = None):
        """The flight's landing replay in a full-window popup, at a time in
        the replay when given"""
        flight = flight_id and self._flight_log.store.flight(flight_id)
        if not flight or not flight.has_replay:
            ui.notify("The replay is saved once the rollout ends")
            return
        # Made on the page, not in the popup it's opened from: the touchdown
        # popup closes itself and deletes what's inside it
        with (
            ui.context.client.layout,
            ui.dialog().props("maximized") as dialog,
            ui.card().classes("p-0 gap-0 w-full h-full no-wrap"),
        ):
            with ui.row().classes("w-full items-center px-3 py-1"):
                ui.label("Landing replay").classes("text-h6 flex-1")
                ui.button(icon="close", on_click=dialog.close).props("flat round dense")
            replay_frame(flight_id, at)
        dialog.on("hide", dialog.delete)
        dialog.open()

    def open_flight_log(self):
        self._flight_log_dialog.show()

    async def startup(self):
        background_tasks.create(run.io_bound(self._generator.load_sim_airports))
        await self._plan._init()

    def page(self):
        self._controls = build_page(self)
        self._divert_dialog = DivertDialog(
            self._divert,
            self._generator,
            location=lambda: self._plan.location,
            metar=self._plan.weather.metar,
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
            metar=self._plan.weather.metar,
            winds=self._plan.weather.winds_aloft,
            stations=self.metar_stations,
            flown=self._flight_log.store.times_flown,
            planned_routes=self._flight_log.store.planned_routes,
            on_select=self.show_plan,
            on_generated=self.plan_generated,
        )

        self.update_plans()
        ui.timer(10, lambda: self._background_task())
        ui.timer(1, self._charts.update_aircraft)
        ui.timer(5, self._fuel.update)
        ui.timer(WEATHER_LAYER_S, self._map.weather.update)
        # Checklist follows the flight phase with its popup closed too
        ui.timer(1, self._checklist.update)
        ui.timer(1, self._flight_log.update)

    def update_plans(self):
        opts = {}
        plans = sorted(self._plan.plans, key=lambda d: d.departure_board)
        for plan in plans:
            # Block time estimate, as in the plans table
            distance = self._generator.distance_nm(plan.ADEP, plan.ADES)
            time = f" · {hours_minutes(block_minutes(distance))}" if distance else ""
            opts[plan.file_path] = (
                f"{plan.departure_board} ({plan.ADEP}) -> "
                f"{plan.destination_board} ({plan.ADES}){time}"
            )

        self._controls.plan_select.set_options(opts, value=list(opts.keys())[0])

    def aircraft_position(self):
        loc = self._plan.location
        if loc.latitude is None:
            return None
        return loc.latitude, loc.longitude

    def metar_stations(self):
        return metar_stations(self._plan.weather, self._generator)

    def _map_level(self) -> int | None:
        """Flight level for the map's wind and turbulence: the cruise level, or
        in the descent the aircraft's to the nearest MAP_STEP_FL"""
        descending = self._plan.dref_value(AP_PHASE_DREF) in (
            AP_PHASE_DESCENT,
            AP_PHASE_APPROACH,
        )
        if descending and not self._plan.on_ground:
            steps = round(self._plan.location.altitude_ft / 100 / MAP_STEP_FL)
            return max(1, steps) * MAP_STEP_FL
        return self._fuel.cruise_fl()

    async def open_planner(self):
        await self._planner.open()

    def show_plan(self, path: str):
        self._controls.plan_select.value = path

    def plan_generated(self, path: str):
        self.update_plans()
        self.show_plan(path)

    async def toggle_live_weather(self):
        live = self._controls.live_weather.value
        if live:
            self._controls.live_weather.props("loading")
            try:
                ready = await run.io_bound(self._plan.refresh_live_weather, True)
            finally:
                self._controls.live_weather.props(remove="loading")
            if not ready:
                ui.notify("Could not fetch live METARs", type="warning")
                self._controls.live_weather.toggle()
                return
        self._plan.live_weather = live
        self._storms = await run.io_bound(self._current_storms)
        self._weather.update()
        self._progress.update_enroute()
        self._lines.update()
        await self._map.weather.update()

    def _current_storms(self) -> Storms | None:
        now = self._plan.zulu_now
        storms = self._plan.weather.storms(now)
        # Live ones are for the real time, whatever the sim's is
        if storms and (storms.live or abs(storms.valid - now) <= FORECAST_MAX_AGE):
            return storms
        return None

    def _current_turbulence(self) -> Turbulence | None:
        """With the levels the plan needs loaded, which is slow"""
        now, plan = self._plan.zulu_now, self._plan.current
        turbulence = self._plan.weather.turbulence(now)
        if not turbulence or abs(turbulence.valid - now) > FORECAST_MAX_AGE:
            return None
        if plan and plan.ADES:
            altitudes = turbulence_altitudes(route_points(path_waypoints(plan), step=5))
            turbulence.load(a for a in altitudes if a is not None)
        return turbulence

    async def _background_task(self):
        self._storms = await run.io_bound(self._current_storms)
        if self._plan.live_weather:
            await run.io_bound(self._plan.refresh_live_weather)
        self._weather.update()
        self._progress.update_enroute()
        await self._tracker.refresh_terrain()
        self._tracker.update()
        self._lines.update()
        await self._alternate.refresh()
        # Last as it can take seconds; the enroute line has it the next time
        self._turbulence = await run.io_bound(self._current_turbulence)

    async def open_divert(self):
        await self._divert_dialog.open()

    def _route_changed(self):
        """Weather, the enroute line and the arrival after a diversion starts
        or stops"""
        self._weather.update()
        if not self._tracker.target:
            self._progress.update_enroute()
        self._lines.update()

    async def init_mcdu(self, element: ui.button):
        if self._plan.current and self._plan.current.local:
            ui.notify(
                "A local flight has no destination for INIT; enter FROM/TO in the MCDU, "
                "then use To MCDU in the takeoff popup",
                type="warning",
            )
            return
        with disable(element):
            await self._plan.mcdu_init(
                flt_number=self._controls.flight_no.value,
                cruise_alt=self._controls.cruise_alt.value,
                cost=self._controls.cost_index.value,
                plan=self._in_use.arrival(),
                alternate=self._alternate.alternate().icao
                if self._alternate.alternate()
                else None,
            )
            await self._takeoff.update_mcdu_perf()
            await self._plan.mcdu_fpln()

    async def _use_departure(self, runway: str | None, sid: str | None):
        """Show the departure with runway and sid (NAME or NAME.TRANS, "" for
        none), on the map too; runway None resets to the plan's own"""
        planned = self._plan.current
        if runway is None:
            fields = {
                "DEPRWY": planned.DEPRWY,
                "SID": planned.SID,
                "SIDTRANS": planned.SIDTRANS,
            }
        else:
            name, _, trans = (sid or "").partition(".")
            fields = {"DEPRWY": runway, "SID": name or None, "SIDTRANS": trans or None}
        await self._in_use.set_variant(fields)
        self._lines.update()
        self._weather.update()
        self._map.draw_route()
        await self._takeoff.show()

    async def _use_arrival(
        self, runway: str | None, approach: str | None, star: str | None
    ):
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
        await self._in_use.set_variant(fields)
        self._lines.update()
        self._weather.update()
        self._map.draw_route()
        self._landing.show()

    def update_time(self):
        if not self._controls:
            return
        zulu_seconds = self._plan.time
        if zulu_seconds is None:
            self._controls.clock.set_text("--:--:--")
            return
        hours, remain = divmod(int(zulu_seconds), 3600)
        minutes, seconds = divmod(remain, 60)
        self._controls.clock.set_text(f"{hours:02d}:{minutes:02d}:{seconds:02d}")

    async def select_plan(self, value: str | None):
        # A local flight is already current and has no plan file
        if value is None or value.startswith(LOCAL_PREFIX):
            return
        self._drop_local_option(value)
        self._takeoff.reset_wet()
        self._controls.spinner.set_visibility(True)
        await self._plan.load_plan(value)
        # The landed flight takes the checklist before it's unticked
        self._flight_log.new_plan()
        self._plan.takeoff_sent = None
        self._checklist.reset()
        self._controls.spinner.set_visibility(False)
        self._weather.update()
        self._progress.update_enroute()

        if not self._plan.current:
            return

        self._lines.update()
        await self._alternate.update()

        self._controls.cruise_alt.value = self._plan.cruise

        self._map.draw_route()
        self._map.fit_route()
        # Offline the mock aircraft moves with the plan, with no sim to move it
        self._map.update_location()

        route = []
        for waypoint in self._plan.current.waypoints:
            route.append(waypoint.name)
        self._controls.route.value = " ".join(route)
        # The wind follows the plan's cruise level
        await self._map.weather.update()

    async def depart_from_here(self):
        """A local flight from the airport the aircraft is at, on the runway
        it's on, else the one the wind favours"""
        here = airport_here(self._plan, self._generator)
        if not here:
            ui.notify(
                "The aircraft needs to be on the ground at an airport", type="warning"
            )
            return
        icao, on_runway = here
        if on_runway:
            runway = f"RW{on_runway}"
        else:
            wind = metar_wind(self._plan.weather.metar(icao))
            runway = self._generator.default_runway(icao, arrival=False, wind=wind)
        await self._use_local_plan(icao, runway, new_flight=True)
        ui.notify(f"Local flight from {icao} {runway or ''}".strip())

    def _departed_elsewhere(self, icao: str, runway: str):
        """The flight log saw a takeoff roll away from the plan's departure"""
        background_tasks.create(
            self._use_local_plan(icao, f"RW{runway}", new_flight=False)
        )

    async def _use_local_plan(self, icao: str, runway: str | None, new_flight: bool):
        """Make a local flight current; new_flight starts the checklist and
        log afresh as a newly chosen plan does, else the flight goes on"""
        await self._plan.use_local_plan(icao, runway)
        if new_flight:
            self._takeoff.reset_wet()
            self._flight_log.new_plan()
            self._plan.takeoff_sent = None
            self._checklist.reset()
        self._show_local_option()
        self._controls.route.value = ""
        self._weather.update()
        self._progress.update_enroute()
        self._lines.update()
        await self._alternate.update()
        self._map.draw_route()
        self._map.update_location()

    def _show_local_option(self):
        """The plan list with the current local flight in it, selected, as
        "GVA Geneva (LSGG) - Local Flight" """
        plan = self._plan.current
        iata, city = self._generator.board(plan.ADEP)
        name = " ".join(part for part in (iata, city or plan.departure) if part)
        select = self._controls.plan_select
        current = select.options if isinstance(select.options, dict) else {}
        opts = {k: v for k, v in current.items() if not k.startswith(LOCAL_PREFIX)}
        opts[plan.file_path] = f"{name} ({plan.ADEP}) - Local Flight"
        select.set_options(opts, value=plan.file_path)

    def _drop_local_option(self, value: str):
        """The plan list without a local flight once a plan file is chosen"""
        select = self._controls.plan_select
        if isinstance(select.options, dict) and any(
            k.startswith(LOCAL_PREFIX) for k in select.options
        ):
            opts = {
                k: v
                for k, v in select.options.items()
                if not k.startswith(LOCAL_PREFIX)
            }
            select.set_options(opts, value=value)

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


def main(reload: bool = False, show: bool = True):
    try:
        _main(reload, show)
    except FlightLogError as e:
        sys.exit(f"plan-ui: {e}")


def _main(reload: bool, show: bool):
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
        help="Mock the sim: aircraft at the departure gate, or set PLAN_OFFLINE_AT=descent for 40 NM before the arrival",
    )
    parser.add_argument(
        "--keep-running",
        action="store_true",
        help="Run as a server: don't open a window, or exit when the last one closes",
    )
    parser.add_argument(
        "--review",
        action="store_true",
        help="Serve the flight log and planner to other browsers, with no sim connection",
    )
    parser.add_argument(
        "--listen",
        default="0.0.0.0",  # noqa: S104 - for other browsers
        help="Address --review listens on (default: 0.0.0.0)",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=8080,
        help="Port --review listens on (default: 8080)",
    )
    parser.add_argument(
        "--create",
        action="store_true",
        help="Create the flight log database's tables and exit",
    )
    parser.add_argument(
        "--migrate",
        action="store_true",
        help="Bring the flight log database's tables up to date, reading the X-Plane files in --xplane-dir, and exit",
    )
    for option, text in (
        (
            "--sqlite-to-mariadb",
            "a SQLite flight log database to PLAN_DB_URL's MariaDB",
        ),
        (
            "--mariadb-to-sqlite",
            "PLAN_DB_URL's MariaDB flight log database to a SQLite one",
        ),
    ):
        parser.add_argument(
            option,
            nargs="?",
            const=DATA_DIR / DB_FILE,
            type=Path,
            metavar="FILE",
            help=f"Copy {text}, which has to be empty, and exit (default: {DATA_DIR / DB_FILE})",
        )
    args = parser.parse_args()
    paths = XPlanePaths(os.path.expanduser(args.xplane_dir))
    if args.create:
        create_tables()
        return
    if args.migrate:
        migrate_tables(paths)
        return
    if path := args.sqlite_to_mariadb or args.mariadb_to_sqlite:
        copied = copy_log(paths, bool(args.sqlite_to_mariadb), path)
        print(f"{copied} flights copied")
        return
    if args.review:
        sim_options = [
            option
            for option, dest in (
                ("--host", "host"),
                ("--rest", "rest"),
                ("--rest-port", "rest_port"),
                ("--offline", "offline"),
            )
            if getattr(args, dest) != parser.get_default(dest)
        ]
        if sim_options:
            parser.error(
                f"--review has no sim connection, so {', '.join(sim_options)} can't be used with it"
            )
        run_review(paths, args.listen, args.port)
        return
    download_missing()
    ui_inst = UI(
        paths,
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
    app.get("/replay/{flight_id}")(ui_inst.replays.page)
    app.get("/replay/{flight_id}/data")(ui_inst.replays.json)
    app.get(TILE_ROUTE)(ui_inst.weather_tiles.tile)
    app.get(DOTS_ROUTE)(ui_inst.metar_dots.dots)
    app.on_startup(ui_inst.startup)
    app.on_shutdown(ui_inst.shutdown)
    # The development server restarts itself, so only exit when run normally
    if not reload and not args.keep_running:
        app.on_disconnect(exit_when_unused)
    ui_inst.updater.check()
    try:
        ui.run(ui_inst.page, reload=reload, show=show and not args.keep_running)
    except (asyncio.exceptions.CancelledError, KeyboardInterrupt):
        logger.info("Shutdown finished")


if __name__ in {"__main__", "__mp_main__"}:
    main(True, False)
