"""plan-ui --review: the flight log as a read-only web server for normal
browsers, with no sim connection. Every route is its own page build, so
several browsers can use it at once."""

from pathlib import Path
from urllib.parse import urlencode

from fastapi.responses import HTMLResponse
from nicegui import app, ui

from ..charts.panel import ChartPanel
from ..core.places import download_missing
from ..core.xplane import XPlanePaths
from ..log.dialog import flight_log_page, flight_page, landings_page
from ..log.store import FlightStore
from ..planner.generate import Generator
from ..route.divert import Divert
from ..touchdown.replays import Replays, replay_frame
from .style import ECAM_CYAN, PRIMARY_COLOUR

# The header's sections: (label, icon, URL)
SECTIONS = {
    "log": ("Flight log", "list_alt", "/"),
    "landings": ("Landings", "flight_land", "/landings"),
    "charts": ("Charts", "map", "/charts"),
}
# The header's height in px, which full-window pages leave room for
HEADER_PX = 48


class Review:
    """What every browser shares, all read-only"""

    def __init__(self, paths: XPlanePaths):
        self.store = FlightStore(read_only=True)
        self.generator = Generator(paths)
        self.replays = Replays(self.store, self.generator, paths)
        # For its ILS data, read once
        self.divert = Divert(self.generator)
        self.paths = paths


def _page_setup(title: str, section: str):
    """Styles and the header, with section, a key of SECTIONS, marked"""
    ui.page_title(title)
    ui.dark_mode().enable()
    ui.colors(primary=PRIMARY_COLOUR, secondary=ECAM_CYAN)
    # The app's styles, which darken the map tiles
    ui.add_css(Path(__file__).parent / "style.css")
    ui.add_css(Path(__file__).parent / "review.css")
    with ui.header().classes("review-header justify-center py-0").style(f"height: {HEADER_PX}px"):
        # The same column as the pages' content, so the sections line up with it
        with ui.row().classes("review-header-sections w-full max-w-5xl h-full items-center no-wrap gap-1"):
            for key, (label, icon, url) in SECTIONS.items():
                # Links, so a section can open in a new tab
                ui.button(label, icon=icon).props(
                    f'flat no-caps href="{url}" color={"secondary" if key == section else "grey-5"}'
                ).classes("review-section-current" if key == section else "")


def _route_param(route: tuple[str, str] | None) -> str:
    """The query string for route, (dep, where its flights landed), as
    DEP-DEST; empty for all routes"""
    return f"?{urlencode({'route': '-'.join(route)})}" if route else ""


def _parse_route(route: str | None) -> tuple[str, str] | None:
    parts = (route or "").upper().split("-")
    return (parts[0], parts[1]) if len(parts) == 2 and all(parts) else None


def _open_flight(flight_id: int, route: tuple[str, str] | None = None):
    """The flight's page; its link back to the log shows route when given"""
    ui.navigate.to(f"/flight/{flight_id}{_route_param(route)}")


def _open_replay(flight_id: int, at: float | None = None):
    """The replay page, starting at the time at in it when given"""
    ui.navigate.to(f"/flight/{flight_id}/replay" + (f"?at={at:.2f}" if at is not None else ""))


def _open_charts(icao: str, approach: str | None):
    query = {"icao": icao, **({"approach": approach} if approach else {})}
    ui.navigate.to(f"/charts?{urlencode(query)}")


def register(review: Review):
    """The review pages and routes"""

    @ui.page("/")
    async def log_page(route: str | None = None):
        """The log, on the route in the URL when given, which follows the
        route picked so a reload or the way back from a flight keeps it"""
        _page_setup("Flight log", "log")
        shown = {"route": _parse_route(route)}

        def picked(new):
            shown["route"] = new
            ui.navigate.history.replace(f"/{_route_param(new)}")

        await flight_log_page(
            review.store, review.generator.board, review.generator.positions,
            lambda flight_id: _open_flight(flight_id, shown["route"]),
            _open_replay, lambda: ui.navigate.to("/landings"), shown["route"], picked,
        )

    @ui.page("/landings")
    def landings():
        _page_setup("Landings", "landings")
        landings_page(review.store, _open_flight, _open_replay, review.replays.review)

    @ui.page("/flight/{flight_id}")
    def detail_page(flight_id: int, route: str | None = None):
        flight = review.store.flight(flight_id)
        if flight is None:
            return HTMLResponse("No such flight", status_code=404)
        _page_setup(" ".join(filter(None, [flight.flight_no, flight.dep, "→", flight.diverted_to or flight.arr])), "log")
        flight_page(
            review.store, review.generator.board, flight, _open_replay, _open_charts,
            f"/{_route_param(_parse_route(route))}",
        )

    @ui.page("/flight/{flight_id}/replay")
    def replay_page(flight_id: int, at: float | None = None):
        """The replay framed in a page with a way back to its flight"""
        if review.store.flight(flight_id) is None or not review.store.has_landing(flight_id):
            return HTMLResponse("No landing replay for this flight", status_code=404)
        label = review.replays.label(flight_id)
        _page_setup(f"Replay {label}", "log")
        # The frame fills the window below the header and the bar
        ui.query(".nicegui-content").classes("p-0 gap-0 no-wrap").style(f"height: calc(100vh - {HEADER_PX}px)")
        with ui.row().classes("w-full items-center no-wrap gap-2 px-2 py-1"):
            ui.button("Flight", icon="arrow_back", on_click=lambda: _open_flight(flight_id)).props(
                "flat dense no-caps"
            )
            ui.label(f"Landing replay · {label}").classes("text-subtitle2 ellipsis")
        replay_frame(flight_id, at)

    @ui.page("/charts")
    async def charts_page(icao: str | None = None, approach: str | None = None):
        """Charts filling the window, on any airport and chart type, starting
        on icao's approach when given"""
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
        await panel.fill(container, icao.upper() if icao else None, approach)

    # Plain handlers, so FastAPI runs them in its thread pool and one
    # replay's file reads and terrain fetches don't hold up other browsers
    app.get("/replay/{flight_id}")(review.replays.page)
    # The viewer fetches the landings its ghost can fly from here
    app.get("/replay/{flight_id}/data")(review.replays.json)
    app.add_static_files("/assets", Path(__file__).parent.parent / "assets")


def run(paths: XPlanePaths, host: str, port: int):
    download_missing()
    register(Review(paths))
    # No root: a URL with no page gets a 404
    ui.run(host=host, port=port, reload=False, show=False, title="Flight log")
