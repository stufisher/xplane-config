"""Landing replays from the flight log, served as pages and as data. Needs
only the store and the X-Plane data, so it works with or without a sim."""

from fastapi.responses import HTMLResponse
from fastapi.responses import JSONResponse
from nicegui import ui

from ..core.xplane import XPlanePaths
from ..log.store import Flight
from ..log.store import FlightStore
from ..log.store import ListFilter
from ..planner.generate import Generator
from ..ui.style import PART_COLOURS
from . import scoring
from .replay_view import ReplayData
from .replay_view import render_page
from .replay_view import replay_data
from .review import LandingsReview
from .review import review

# Other landings on the runway offered as the ghost, at most
MAX_OTHERS = 20


def replay_frame(flight_id: int, at: float | None = None):
    """The replay page at /replay/{flight_id} filling the space it's given,
    at a time in the replay when given; it sits in an iframe so its keys and
    render loop stay its own"""
    # A loader until the page arrives: the first replay at an airport waits
    # for its terrain tiles
    with ui.element("div").classes("w-full flex-1 relative"):
        with ui.column().classes("absolute-center items-center gap-2") as loader:
            ui.spinner(size="lg")
            ui.label("Loading replay…").classes("text-grey-6")
            ui.label("The first replay at an airport fetches its terrain").classes(
                "text-caption text-grey-6"
            )
        frame = (
            ui.element("iframe")
            .props(
                f'src="/replay/{flight_id}{f"?at={at:.2f}" if at is not None else ""}"'
            )
            .classes("absolute-full")
        )
        frame.style("border: 0; width: 100%; height: 100%")
        frame.on("load", lambda: loader.set_visibility(False))


class Replays:
    def __init__(self, store: FlightStore, generator: Generator, paths: XPlanePaths):
        self._store = store
        self._generator = generator
        self._paths = paths

    def page(
        self, flight_id: int, approach: int | None = None, at: float | None = None
    ):
        """The landing replay page; the flight's last approach by default,
        starting at the time at when given"""
        data = self._data(flight_id, approach)
        if isinstance(data, str):
            return HTMLResponse(data, status_code=404)
        data["start_t"] = at
        # Other landings on the same runway the ghost can fly, newest first
        data["others"] = [
            {"id": other.id, "label": self.label(other)}
            for other in self._store.flights(
                ListFilter(runway=(data["icao"], data["runway"]["name"]), replay=True),
                MAX_OTHERS,
            )
            if other.id != flight_id
        ]
        return HTMLResponse(render_page(data))

    def json(self, flight_id: int, approach: int | None = None):
        """A landing's replay data, for flying it as another replay's ghost"""
        # Flown as a ghost, it needs no terrain of its own
        data = self._data(flight_id, approach, terrain=False)
        if isinstance(data, str):
            return JSONResponse({"error": data}, status_code=404)
        return JSONResponse(data)

    def review(self, count: int) -> LandingsReview:
        """The common faults of the last count landings with a replay"""
        landings = []
        for flight in self._store.flights(ListFilter(replay=True), count):
            data = self._data(flight.id, None, terrain=False)
            if not isinstance(data, str):
                landings.append(
                    {
                        "id": flight.id,
                        "label": self.label(flight),
                        "debrief": data["debrief"],
                    }
                )
        return review(landings)

    def label(self, flight: Flight) -> str:
        """e.g. "2026-12-13 1432Z · A123 · 338 fpm"; the runway is the replay's own"""
        # Several landings can share a date and flight number; the landing time tells them apart
        on = flight.on_z
        landed = (
            f"{int(on // 3600) % 24:02d}{int(on % 3600 // 60):02d}Z"
            if on is not None
            else None
        )
        parts = [" ".join(filter(None, [flight.date, landed])), flight.flight_no]
        touchdown = flight.touchdown
        if touchdown and touchdown.vs_fpm is not None:
            parts.append(f"{abs(touchdown.vs_fpm):.0f} fpm")
        return " · ".join(filter(None, parts))

    def _data(
        self, flight_id: int, approach: int | None, terrain: bool = True
    ) -> ReplayData | str:
        """The viewer's data for a flight's landing, or why there is none"""
        flight = self._store.flight(flight_id, load_replays=True)
        replays = [
            r
            for r in (flight.replays if flight else ())
            if approach in (None, r.approach)
        ]
        if not replays:
            return "No landing replay for this flight"
        touchdown = flight.touchdown
        icaos = [touchdown.icao if touchdown else None, flight.diverted_to, flight.arr]
        if touchdown:
            icaos.append(
                self._generator.nearest_airport(
                    touchdown.lat, touchdown.lon, scheduled_only=False
                )
            )
        wind = None
        if touchdown and touchdown.wind_head_kt is not None:
            wind = (touchdown.wind_head_kt, touchdown.wind_cross_kt)
        data = replay_data(
            self._paths,
            replays[-1],
            icaos,
            touchdown.vapp if touchdown else None,
            wind,
            terrain,
            landing_conf=flight.landing_conf,
            ils=(flight.approach or "").startswith("I"),
        )
        if data is None:
            return "This landing was on no runway the app knows"
        if touchdown:
            data["score"] = {
                "value": touchdown.score,
                "rating": scoring.rating(touchdown),
                "colour": PART_COLOURS[scoring.score_grade(touchdown)],
            }
        return data
