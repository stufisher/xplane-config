"""plan-ui --review: the flight log and a route planner as a web server for
normal browsers, with no sim connection. Every route is its own page build, so
several browsers can use it at once."""

import json
import logging
from datetime import datetime
from datetime import timezone
from pathlib import Path
from urllib.parse import urlencode

from fastapi.responses import HTMLResponse
from nicegui import app
from nicegui import events
from nicegui import run as run_off_ui
from nicegui import ui

from ..charts.panel import CHART_KINDS
from ..charts.panel import ChartPanel
from ..core.places import download_missing
from ..core.weather import WeatherSource
from ..core.xplane import XPlanePaths
from ..log.dialog import GRADES
from ..log.dialog import flight_log_page
from ..log.dialog import flight_page
from ..log.dialog import landings_page
from ..log.dialog import named_airports
from ..log.store import FlightStore
from ..log.store import ListFilter
from ..map.metar_dots import DOTS_ROUTE
from ..map.metar_dots import MetarDots
from ..map.metar_dots import planner_reports
from ..map.metar_popup import metar_popup
from ..map.weather_layer import OVER_MAP
from ..map.weather_layer import PRECIP
from ..map.weather_layer import UPDATE_S
from ..map.weather_layer import WeatherLayer
from ..map.weather_tiles import TILE_ROUTE
from ..map.weather_tiles import WeatherTiles
from ..planner.generate import Generator
from ..planner.route_picker import PANEL_STYLE
from ..planner.route_picker import RoutePicker
from ..route.divert import Divert
from ..touchdown.replays import Replays
from ..touchdown.replays import replay_frame
from .style import ECAM_CYAN
from .style import PRIMARY_COLOUR
from .update import Updater
from .update import show_about

logger = logging.getLogger(__name__)

# The header's sections: (label, icon, URL)
SECTIONS = {
    "log": ("Flight Log", "list_alt", "/"),
    "landings": ("Landings", "flight_land", "/landings"),
    "charts": ("Charts", "map", "/charts"),
    "planner": ("Planner", "route", "/planner"),
}
# The header's height in px, which full-window pages leave room for
HEADER_PX = 48
# The planner map starts on Europe
PLANNER_CENTRE, PLANNER_ZOOM = (50, 10), 5

# Shared by every browser's update button
_updater = Updater()


class Review:
    """What every browser shares"""

    def __init__(self, paths: XPlanePaths):
        self.store = FlightStore(paths)
        self.generator = Generator(paths)
        self.replays = Replays(self.store, self.generator, paths)
        # For its ILS data, read once
        self.divert = Divert(self.generator)
        self.paths = paths
        # Always live, as there is no sim to show the weather of
        self.weather = WeatherSource(paths.real_weather, _utc_now)
        self.weather.live = True
        self.weather_tiles = WeatherTiles()
        self.metar_dots = MetarDots(self.generator.airports)
        # Airports a route can be planned from or to
        self.plannable = frozenset(self.generator.plannable(small=True))

    def refresh_weather(self) -> bool:
        """Fetch the live weather when due; False without live METARs. Slow,
        so it runs off the UI thread"""
        # The METAR dots are placed at the sim's airports
        self.generator.load_sim_airports()
        return self.weather.refresh()


def _utc_now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _fill_window():
    """The page's content fills the window below the header"""
    ui.query(".nicegui-content").classes("p-0 gap-0 no-wrap").style(
        f"height: calc(100dvh - {HEADER_PX}px)"
    )


def _page_setup(title: str, section: str):
    """Styles and the header, with section, a key of SECTIONS, marked"""
    ui.page_title(f"X-Plane EFB » {title}")
    ui.dark_mode().enable()
    ui.colors(primary=PRIMARY_COLOUR, secondary=ECAM_CYAN)
    # The app's styles, which darken the map tiles
    ui.add_css(Path(__file__).parent / "style.css")
    ui.add_css(Path(__file__).parent / "review.css")
    with (
        ui.header()
        .classes("review-header justify-center py-0")
        .style(f"height: {HEADER_PX}px")
    ):
        # The same column as the pages' content, so the sections line up with it
        with ui.row().classes(
            "review-header-sections w-full max-w-5xl h-full items-center no-wrap gap-0"
        ):
            with (
                ui.element("button")
                .classes("review-logo")
                .props('aria-label="About"')
                .on("click", show_about)
            ):
                ui.icon("flight_takeoff")
            for key, (label, icon, url) in SECTIONS.items():
                # Links, so a section can open in a new tab
                ui.button(label, icon=icon).props(
                    f'flat no-caps href="{url}" color={"secondary" if key == section else "grey-5"}'
                ).classes("review-section-current" if key == section else "")
            _updater.build().props("dense").classes("review-update ml-auto")


def _query(find: ListFilter | None, **more: str | None) -> str:
    """The query string for the log's filter, its route as DEP-DEST, with
    more parameters that have a value; empty for none"""
    find = find or ListFilter()
    params = {
        "route": "-".join(find.route) if find.route else None,
        "q": find.text.strip() or None,
        **{key: "1" for key in ("replay", "unstable", "missed") if getattr(find, key)},
        "landing": find.grade,
        **more,
    }
    params = {key: value for key, value in params.items() if value}
    return f"?{urlencode(params)}" if params else ""


def _parse_find(
    review: "Review",
    route: str | None,
    q: str | None,
    replay: bool,
    unstable: bool,
    missed: bool,
    landing: str | None,
) -> ListFilter:
    """The filter in a URL, with the airports its text names by city or IATA code"""
    parts = (route or "").upper().split("-")
    return ListFilter(
        route=(parts[0], parts[1]) if len(parts) == 2 and all(parts) else None,
        text=q or "",
        icaos=named_airports(review.store, review.generator.board, q or ""),
        replay=replay,
        unstable=unstable,
        missed=missed,
        grade=landing if landing in GRADES else None,
    )


def _open_flight(
    flight_id: int, find: ListFilter | None = None, tab: str | None = None
):
    """The flight's page, on tab when given; its link back to the log and
    its earlier and later flights follow find"""
    ui.navigate.to(f"/flight/{flight_id}{_query(find, tab=tab)}")


def _open_replay(flight_id: int, at: float | None = None):
    """The replay page, starting at the time at in it when given"""
    ui.navigate.to(
        f"/flight/{flight_id}/replay" + (f"?at={at:.2f}" if at is not None else "")
    )


def _charts_url(
    icao: str | None,
    kind: str = "Approach",
    approach: str | None = None,
    runway: str | None = None,
    procedure: str | None = None,
) -> str:
    """The charts page on a chart; an approach chart's kind is left out"""
    params = {
        "icao": icao,
        "chart": kind if kind != "Approach" else None,
        "approach": approach,
        "runway": runway,
        "procedure": procedure,
    }
    params = {key: value for key, value in params.items() if value}
    return "/charts" + (f"?{urlencode(params)}" if params else "")


def _open_charts(icao: str, approach: str | None):
    ui.navigate.to(_charts_url(icao, approach=approach))


def register(review: Review):
    """The review pages and routes"""

    @ui.page("/")
    async def log_page(
        route: str | None = None,
        q: str | None = None,
        replay: bool = False,
        unstable: bool = False,
        missed: bool = False,
        landing: str | None = None,
    ):
        """The log, filtered as the URL gives, which follows each change to
        the filter so a reload or the way back from a flight keeps it"""
        _page_setup("Flight Log", "log")
        shown = {
            "find": _parse_find(review, route, q, replay, unstable, missed, landing)
        }

        def picked(new: ListFilter | None):
            shown["find"] = new
            ui.navigate.history.replace(f"/{_query(new)}")

        await flight_log_page(
            review.store,
            review.generator.board,
            review.generator.positions,
            lambda flight_id: _open_flight(flight_id, shown["find"]),
            _open_replay,
            lambda: ui.navigate.to("/landings"),
            shown["find"],
            picked,
        )

    @ui.page("/landings")
    def landings():
        _page_setup("Landings", "landings")
        landings_page(review.store, _open_flight, _open_replay, review.replays.review)

    @ui.page("/flight/{flight_id}")
    def detail_page(
        flight_id: int,
        route: str | None = None,
        q: str | None = None,
        replay: bool = False,
        unstable: bool = False,
        missed: bool = False,
        landing: str | None = None,
        tab: str | None = None,
    ):
        """A flight, on the tab in the URL, which follows the tab picked;
        its earlier and later flights are those of the log's filter"""
        flight = review.store.flight(flight_id, load_tracks=True)
        if flight is None:
            return HTMLResponse("No such flight", status_code=404)
        find = _parse_find(review, route, q, replay, unstable, missed, landing)
        shown = {"tab": tab}

        def tab_picked(name: str):
            shown["tab"] = name
            ui.navigate.history.replace(f"/flight/{flight_id}{_query(find, tab=name)}")

        _page_setup(
            " ".join(
                filter(
                    None,
                    [
                        flight.flight_no,
                        flight.dep,
                        "→",
                        flight.diverted_to or flight.arr,
                    ],
                )
            ),
            "log",
        )
        flight_page(
            review.store,
            review.generator.board,
            review.generator.runway_heading,
            flight,
            _open_replay,
            _open_charts,
            f"/{_query(find)}",
            review.store.neighbours(flight_id, find),
            lambda other: _open_flight(other, find, shown["tab"]),
            tab,
            tab_picked,
        )

    @ui.page("/flight/{flight_id}/replay")
    def replay_page(flight_id: int, at: float | None = None):
        """The replay framed in a page with a way back to its flight"""
        flight = review.store.flight(flight_id)
        if flight is None or not flight.has_replay:
            return HTMLResponse("No landing replay for this flight", status_code=404)
        label = review.replays.label(flight)
        _page_setup(f"Replay {label}", "log")
        _fill_window()
        with ui.row().classes("w-full items-center no-wrap gap-2 px-2 py-1"):
            ui.button(
                "Flight", icon="arrow_back", on_click=lambda: _open_flight(flight_id)
            ).props("flat dense no-caps")
            ui.label(f"Landing replay · {label}").classes("text-subtitle2 ellipsis")
        replay_frame(flight_id, at)

    @ui.page("/charts")
    async def charts_page(
        icao: str | None = None,
        chart: str | None = None,
        approach: str | None = None,
        runway: str | None = None,
        procedure: str | None = None,
    ):
        """Charts filling the window, on any airport and chart type, starting
        on the one in the URL, which follows each chart picked so a reload
        keeps it"""
        _page_setup(f"Charts {icao}" if icao else "Charts", "charts")
        charts = Path(__file__).parent.parent / "charts"
        ui.add_css(charts / "pan_zoom.css")
        ui.add_head_html(f"<script>{(charts / 'pan_zoom.js').read_text()}</script>")
        ui.query(".nicegui-content").classes("charts-page gap-1")
        container = ui.column().classes("w-full gap-1")
        # A first draw can take longer than a page may take to build, so the
        # chart follows once the browser is connected
        await ui.context.client.connected()
        # Each browser gets its own panel, as it keeps its widgets
        panel = ChartPanel(None, review.paths, review.generator, review.divert)
        await panel.fill(
            container,
            icao.upper() if icao else None,
            approach,
            chart if chart in CHART_KINDS else "Approach",
            runway,
            procedure,
            lambda *picked: ui.navigate.history.replace(_charts_url(*picked)),
        )

    @ui.page("/planner")
    def planner_page():
        """Routes planned between airports picked on a map of the live weather,
        which fills the window and starts on the precipitation"""
        _page_setup("Planner", "planner")
        map_dir = Path(__file__).parent.parent / "map"
        for script in ("metar_dots.js", "nm_scale.js"):
            ui.add_head_html(f"<script>{(map_dir / script).read_text()}</script>")
        _fill_window()

        def details(icao: str) -> str:
            return metar_popup(
                icao,
                review.weather.metar(icao),
                review.generator,
                _utc_now(),
                _charts_url(icao),
                pick_event if icao in review.plannable else None,
            )

        def picked(e: events.GenericEventArguments):
            end, icao = e.args
            if end in ("dep", "arr") and icao in review.plannable:
                picker.set_end(end, icao)
                leaflet.run_map_method("closePopup")

        async def open_details(icao: str):
            at = review.generator.positions([icao]).get(icao)
            if not at:
                return

            def show(html: str | None):
                args = json.dumps([leaflet.id, icao, *at, html])[1:-1]
                leaflet.client.run_javascript(f"metarPopup({args})")

            show(None)
            try:
                html = await run_off_ui.io_bound(details, icao)
            except Exception:
                logger.exception(f"Could not read the details of {icao}")
                html = "Could not read the airport's details"
            show(html)

        # Each browser gets its own layer, as it keeps its widgets and choices
        layer = WeatherLayer(
            review.weather_tiles,
            review.weather,
            _utc_now,
            None,
            review.metar_dots,
            lambda: planner_reports(review.weather, review.generator),
            None,
            PRECIP,
            open_details,
        )
        picker = RoutePicker(
            review.store,
            review.generator,
            lambda dep, arr: f"/{_query(ListFilter(route=(dep, arr)))}",
            layer.filter_dots,
        )
        with ui.element("div").classes("relative flex flex-col no-wrap flex-1 w-full"):
            leaflet = ui.leaflet(center=PLANNER_CENTRE, zoom=PLANNER_ZOOM)
            leaflet.classes("flex-1")
            layer.build(leaflet)
            picker.build(leaflet)
            pick_event = f"route_end_{leaflet.id}"
            ui.on(pick_event, picked)
            with (
                ui.column()
                .classes("planner-top items-center gap-2")
                .style(f"{OVER_MAP}; top: 10px; left: 50%; transform: translateX(-50%)")
            ):
                picker.bar()
                with (
                    ui.row()
                    .classes("items-center gap-2 px-3 py-1 rounded")
                    .style(PANEL_STYLE) as loading
                ):
                    ui.spinner()
                    ui.label("Loading live weather")

        async def update():
            ready = await run_off_ui.io_bound(review.refresh_weather)
            await layer.update()
            if loading.visible:
                loading.set_visibility(False)
                if not ready:
                    ui.notify("Could not fetch live METARs", type="warning")

        # Only runs while the page is open
        ui.timer(UPDATE_S, update)

    app.get(TILE_ROUTE)(review.weather_tiles.tile)
    app.get(DOTS_ROUTE)(review.metar_dots.dots)
    # Plain handlers, so FastAPI runs them in its thread pool and one
    # replay's file reads and terrain fetches don't hold up other browsers
    app.get("/replay/{flight_id}")(review.replays.page)
    # The viewer fetches the landings its ghost can fly from here
    app.get("/replay/{flight_id}/data")(review.replays.json)
    app.add_static_files("/assets", Path(__file__).parent.parent / "assets")


def run(paths: XPlanePaths, host: str, port: int):
    download_missing()
    register(Review(paths))
    _updater.check()
    # No root: a URL with no page gets a 404
    ui.run(
        host=host,
        port=port,
        reload=False,
        show=False,
        title="Flight Log",
        favicon=Path(__file__).parent.parent / "assets" / "icon" / "plan.png",
    )
