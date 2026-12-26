"""Overview map of the flight log: a line for each route flown, thicker the
more often it was flown, and a dot at each airport. Clicking a route, or an
airport's dot for its local flights, shows those flights' tracks."""

import math
from dataclasses import dataclass
from typing import Callable
from typing import Iterable

from nicegui import events
from nicegui import run
from nicegui import ui
from nicegui.elements.leaflet.leaflet_layer import Layer

from ..core.types import LatLon
from ..map.route_map import remove_layers
from ..ui.style import ECAM_CYAN
from .store import Flight
from .store import FlightStore
from .store import TrackPoint

# ICAOs -> ICAO: (lat, lon), as Generator.positions gives them
Positions = Callable[[Iterable[str]], dict[str, LatLon]]

# Routes glow like lights: a thin core over a wide faint halo, both
# brighter, and the core whiter, the more a route was flown
CORE_WEIGHT = 2
HALO_WEIGHT = (6, 12)
CORE_OPACITY = (0.45, 1.0)
HALO_OPACITY = (0.06, 0.3)
# The busiest route's core colour
HOT_COLOUR = "#e6fdff"
AIRPORT_COLOUR = "white"
# A colour per flight shown, repeating after the last
TRACK_COLOURS = [ECAM_CYAN, "#e76624", "#d28e05", "#00a888", "#338ced", "#c45ad6"]
TRACK_WEIGHT = 3
TRACK_TARGET_WEIGHT = 14
# Degrees of arc between the points of a route's great circle
ARC_STEP_DEG = 1


@dataclass
class RouteLine:
    dep: str
    dest: str
    flights: int
    start: tuple[float, float]
    end: tuple[float, float]
    # The great circle from start to end; its longitudes run on past ±180
    # so the line doesn't jump across the map
    path: list[tuple[float, float]]


def great_circle(
    start: tuple[float, float], end: tuple[float, float]
) -> list[tuple[float, float]]:
    """Points along the great circle from start to end, (lat, lon) in degrees"""
    lat1, lon1, lat2, lon2 = map(math.radians, (*start, *end))
    a = (
        math.cos(lat1) * math.cos(lon1),
        math.cos(lat1) * math.sin(lon1),
        math.sin(lat1),
    )
    b = (
        math.cos(lat2) * math.cos(lon2),
        math.cos(lat2) * math.sin(lon2),
        math.sin(lat2),
    )
    angle = math.acos(max(-1.0, min(1.0, sum(x * y for x, y in zip(a, b)))))
    steps = max(1, math.ceil(math.degrees(angle) / ARC_STEP_DEG))
    points = []
    for i in range(steps + 1):
        f = i / steps
        if angle < 1e-9:
            v = a
        else:
            wa, wb = (
                math.sin((1 - f) * angle) / math.sin(angle),
                math.sin(f * angle) / math.sin(angle),
            )
            v = tuple(wa * x + wb * y for x, y in zip(a, b))
        lat = math.degrees(math.atan2(v[2], math.hypot(v[0], v[1])))
        lon = math.degrees(math.atan2(v[1], v[0]))
        # Continues from the previous point rather than wrapping at ±180
        if points:
            lon += 360 * round((points[-1][1] - lon) / 360)
        points.append((lat, lon))
    return points


def route_lines(store: FlightStore, positions: Positions) -> list[RouteLine]:
    """The log's routes between airports positions (ICAOs -> ICAO: (lat,
    lon)) knows; the rest are left off. A flight back to where it started
    has its start and end the same."""
    routes = [r for r in store.routes() if r.dest]
    known = positions({icao for r in routes for icao in (r.dep, r.dest)})
    lines = []
    for r in routes:
        if r.dep not in known or r.dest not in known:
            continue
        start, end = known[r.dep], known[r.dest]
        lines.append(
            RouteLine(r.dep, r.dest, r.flights, start, end, great_circle(start, end))
        )
    # Busiest drawn last, on top
    return sorted(lines, key=lambda line: line.flights)


def route_tracks(
    store: FlightStore, dep: str, dest: str
) -> list[tuple[Flight, list[TrackPoint]]]:
    """Each flight on the route with its track, newest first"""
    return [
        (flight, store.track(flight.id)) for flight in store.route_flights(dep, dest)
    ]


def _mix(low: float, high: float, t: float):
    return low + (high - low) * t


def _colour(t: float) -> str:
    """ECAM cyan blended toward HOT_COLOUR by t, 0 to 1"""
    low, high = (bytes.fromhex(h[1:]) for h in (ECAM_CYAN, HOT_COLOUR))
    return "#" + "".join(f"{round(_mix(a, b, t)):02x}" for a, b in zip(low, high))


def _brightness(flights: int, busiest: int) -> float:
    """0 for a route flown once, 1 for the busiest, on a log scale so one
    busy route doesn't dim the rest"""
    return math.log(flights) / math.log(busiest) if busiest > 1 else 1.0


def _flights(n: int) -> str:
    return f"{n} flight{'s' if n > 1 else ''}"


class OverviewMap:
    """Every route flown, or the tracks of one route's flights; name(icao)
    labels an airport, and clicking a track calls open_detail with its
    flight's id. Reads run in the thread pool so other browsers aren't held
    up."""

    def __init__(
        self,
        store: FlightStore,
        positions: Positions,
        name: Callable[[str], str],
        open_detail: Callable[[int], None],
    ):
        self._store = store
        self._open_detail = open_detail
        self._positions = positions
        self._name = name
        self._lines: list[RouteLine] = []
        # (route, its flights with their tracks) while one route is shown
        self._shown: tuple[RouteLine, list[tuple[Flight, list[TrackPoint]]]] | None = (
            None
        )
        # Called with the route shown, (dep, where its flights landed), or
        # None for all of them
        self.on_route = None
        self._layers = []
        with ui.row().classes("w-full items-center no-wrap gap-2"):
            self._title = ui.label().classes("text-subtitle2 flex-1")
            self._back = ui.button(
                "All routes", icon="arrow_back", on_click=self.show_routes
            ).props("flat dense no-caps")
        self.leaflet = (
            ui.leaflet(center=(30, 0), zoom=2)
            .classes("w-full")
            .style("height: 45vh; min-height: 300px")
        )
        # Layer clicks come back as page-wide events: a route's index, or a
        # track's flight id
        self._route_event = f"overview_route_{self.leaflet.id}"
        self._flight_event = f"overview_flight_{self.leaflet.id}"
        ui.on(self._route_event, self._route_clicked)
        ui.on(self._flight_event, lambda e: self._open_detail(e.args))
        # Tooltips, click handlers and the view aren't part of the layers'
        # saved state, so they're drawn again whenever the map initialises
        self.leaflet.on("init", self._draw)

    async def load(self):
        self._lines = await run.io_bound(route_lines, self._store, self._positions)
        self.show_routes()

    def show_routes(self):
        self._shown = None
        self._draw()
        if self.on_route:
            self.on_route(None)

    async def show_route(self, dep: str, dest: str) -> bool:
        """The flights from dep that landed at dest, as a click on their
        route shows them; False when the map has no such route"""
        for i, line in enumerate(self._lines):
            if (line.dep, line.dest) == (dep, dest):
                await self._show(i)
                return True
        return False

    async def _route_clicked(self, e: events.GenericEventArguments):
        await self._show(e.args)

    async def _show(self, index: int):
        line = self._lines[index]
        tracks = await run.io_bound(route_tracks, self._store, line.dep, line.dest)
        self._shown = (line, tracks)
        self._draw()
        if self.on_route:
            self.on_route((line.dep, line.dest))

    def _draw(self):
        remove_layers(self.leaflet, self._layers)
        self._layers = []
        self._back.set_visibility(self._shown is not None)
        if self._shown:
            line, tracks = self._shown
            route = (
                f"{line.dep} local"
                if line.dep == line.dest
                else f"{line.dep} → {line.dest}"
            )
            self._title.set_text(f"{route} · {_flights(line.flights)}")
        else:
            self._title.set_text("Routes flown · click one for its flights")
        if not self.leaflet.is_initialized:
            return
        points = self._draw_tracks(*self._shown) if self._shown else self._draw_routes()
        if points:
            lats, lons = zip(*points)
            self.leaflet.run_map_method(
                "fitBounds",
                [[min(lats), min(lons)], [max(lats), max(lons)]],
                {"padding": [20, 20]},
            )

    def _on_click(self, layer: Layer, event: str, value: int):
        layer.run_method(":on", "'click'", f"() => emitEvent('{event}', {value})")

    def _draw_routes(self) -> list[LatLon]:
        """Route lines and airport dots; returns the airports' positions"""
        # Flights back to where they started, by airport, with their route's index
        local = {
            line.dep: (i, line.flights)
            for i, line in enumerate(self._lines)
            if line.dep == line.dest
        }
        busiest = max(
            (line.flights for line in self._lines if line.dep != line.dest), default=1
        )
        for i, line in enumerate(self._lines):
            if line.dep == line.dest:
                continue
            t = _brightness(line.flights, busiest)
            # The halo is the wider target, so it takes the tooltip and clicks
            halo = self.leaflet.generic_layer(
                name="polyline",
                args=[
                    line.path,
                    {
                        "color": ECAM_CYAN,
                        "weight": _mix(*HALO_WEIGHT, t),
                        "opacity": _mix(*HALO_OPACITY, t),
                        "lineCap": "round",
                    },
                ],
            )
            halo.run_method(
                "bindTooltip",
                f"{line.dep} → {line.dest} · {_flights(line.flights)}",
                {"sticky": True},
            )
            self._on_click(halo, self._route_event, i)
            core = self.leaflet.generic_layer(
                name="polyline",
                args=[
                    line.path,
                    {
                        "color": _colour(t),
                        "weight": CORE_WEIGHT,
                        "opacity": _mix(*CORE_OPACITY, t),
                        "interactive": False,
                    },
                ],
            )
            self._layers += [halo, core]
        airports = {}
        for line in self._lines:
            airports.setdefault(line.dep, line.start)
            airports.setdefault(line.dest, line.end)
        for icao, latlng in airports.items():
            dot = self.leaflet.generic_layer(
                name="circleMarker",
                args=[
                    latlng,
                    {
                        "radius": 3,
                        "color": AIRPORT_COLOUR,
                        "weight": 1,
                        "fillOpacity": 1,
                    },
                ],
            )
            label = self._name(icao)
            if icao in local:
                i, flights = local[icao]
                label += f" · {_flights(flights)} local"
                self._on_click(dot, self._route_event, i)
            dot.run_method("bindTooltip", label)
            self._layers.append(dot)
        return list(airports.values())

    def _draw_tracks(
        self, line: RouteLine, tracks: list[tuple[Flight, list[TrackPoint]]]
    ) -> list[LatLon]:
        """Each flight's track in its own colour; returns the tracks' points.
        Without any recorded track, the route line stands in."""
        points = []
        for n, (flight, track) in enumerate(t for t in tracks if len(t[1]) > 1):
            latlngs = [(p.lat, p.lon) for p in track]
            line_layer = self.leaflet.generic_layer(
                name="polyline",
                args=[
                    latlngs,
                    {
                        "color": TRACK_COLOURS[n % len(TRACK_COLOURS)],
                        "weight": TRACK_WEIGHT,
                        "interactive": False,
                    },
                ],
            )
            # An invisible wider line, easier to hover and click than the track
            target = self.leaflet.generic_layer(
                name="polyline",
                args=[latlngs, {"weight": TRACK_TARGET_WEIGHT, "opacity": 0}],
            )
            label = " · ".join(filter(None, [flight.date, flight.flight_no]))
            if flight.diverted_to and flight.diverted_to != flight.arr:
                label += f" · diverted from {flight.arr}"
            target.run_method(
                "bindTooltip",
                f"{label or f'Flight {flight.id}'} · click to open",
                {"sticky": True},
            )
            self._on_click(target, self._flight_event, flight.id)
            self._layers += [line_layer, target]
            points += latlngs
        if not points:
            self._layers.append(
                self.leaflet.generic_layer(
                    name="polyline",
                    args=[line.path, {"color": ECAM_CYAN, "dashArray": "6 6"}],
                )
            )
            points = line.path
        return points


async def overview_map(
    store: FlightStore,
    positions: Positions,
    name: Callable[[str], str],
    open_detail: Callable[[int], None],
) -> OverviewMap:
    overview = OverviewMap(store, positions, name, open_detail)
    await overview.load()
    return overview
