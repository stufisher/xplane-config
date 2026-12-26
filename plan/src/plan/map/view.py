import time
from typing import Awaitable
from typing import Callable

from nicegui import background_tasks
from nicegui import events
from nicegui import ui

from ..charts.chart import ApproachChart
from ..charts.chart_view import hold_paths
from ..charts.chart_view import missed_path
from ..core.fms import FMSPlan
from ..core.fms import Waypoint
from ..core.fms import latlon_to_fms
from ..core.plan import Plan
from ..core.types import ArrivalLookup
from ..ui.widgets import ToggleButton
from .route_map import ICON_PLANE
from .route_map import ROTATED_MARKER_JS
from .route_map import draw_route
from .route_map import fit_route
from .route_map import remove_layers
from .weather_layer import WeatherLayer


class MapView:
    """The map with the route, its missed approach and the aircraft"""

    def __init__(
        self,
        plan: Plan,
        arrival: ArrivalLookup,
        approach_chart: Callable[[str, str], Awaitable[ApproachChart | None]],
        on_moved: Callable[[], None],
        weather: WeatherLayer,
    ):
        self._plan = plan
        self._arrival = arrival
        self._approach_chart = approach_chart
        self._on_moved = on_moved
        self.weather = weather
        # (ICAO, approach) -> its missed approach and holds as map waypoints,
        # None while being read
        self._missed_paths: dict[
            tuple[str, str], tuple[list[Waypoint], list[list[Waypoint]]] | None
        ] = {}
        self._layers = []
        self._last_moved = 0
        self._centre = None
        self._click_to_scratchpad = None
        self._marker = None
        self.leaflet = None

    def build_click_toggle(self):
        self._click_to_scratchpad = ToggleButton(icon="add_location")
        self._click_to_scratchpad.tooltip("Enable map click to scratchpad")

    def build_centre_toggle(self):
        self._centre = ToggleButton(
            icon="my_location",
            state=True,
            on_click=lambda: self.update_location(),
        )
        self._centre.tooltip("Center map on plane location")

    def build(self):
        loc = self._plan.location

        # The weather's button, time and scale sit over the map
        with ui.element("div").classes(
            "relative flex flex-col no-wrap flex-1 min-h-0 w-full"
        ):
            self.leaflet = ui.leaflet(
                center=(
                    loc.latitude if loc.latitude is not None else 0,
                    loc.longitude if loc.longitude is not None else 0,
                ),
                additional_resources=[
                    ROTATED_MARKER_JS,
                ],
            ).classes("flex-1")
            self.weather.build(self.leaflet)

        aircraft_marker = self.leaflet.marker(
            latlng=(
                loc.latitude if loc.latitude else 0,
                loc.longitude if loc.longitude else 0,
            ),
            options={
                "rotationOrigin": "center center",
                "rotationAngle": ((loc.psi - 45) if loc.psi is not None else 0),
            },
        )
        self._marker = aircraft_marker
        self.leaflet.on("map-click", self._on_click)
        # The icon is not part of the marker's serialised state, so the map
        # re-adds it as a default pin every time it initialises
        self.leaflet.on(
            "init", lambda: aircraft_marker.run_method(":setIcon", ICON_PLANE)
        )

    def draw_route(self):
        """The route on the map, with any arrival chosen in the landing popup
        and its missed approach and holds"""
        plan = self._arrival()
        segments = list(plan.segments)
        missed = self._missed_approach(plan)
        if missed:
            path, holds = missed
            segments.append(("MISSED", path))
            segments += [("MISSED", hold) for hold in holds]
        remove_layers(self.leaflet, self._layers)
        self._layers = draw_route(self.leaflet, segments)
        if self.weather.route_wind:
            self.weather.route_wind.update()

    def _missed_approach(
        self, plan: FMSPlan
    ) -> tuple[list[Waypoint], list[list[Waypoint]]] | None:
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
        if not fit_route(self.leaflet, self._arrival().segments):
            return
        if self._centre.value:
            self._centre.toggle()

    def update_location(self):
        if not self._centre:
            return
        now = time.time()
        if now - self._last_moved < 1:
            return
        loc = self._plan.location
        if loc.latitude is None:
            return
        if self._centre.value:
            self.leaflet.set_center((loc.latitude, loc.longitude))
        self._marker.move(loc.latitude, loc.longitude)
        self._marker.run_method("setRotationAngle", loc.psi - 45)
        self._last_moved = now
        self._on_moved()

    async def _on_click(self, e: events.GenericEventArguments):
        if self._click_to_scratchpad.value:
            sp = latlon_to_fms(e.args["latlng"]["lat"], e.args["latlng"]["lng"])
            await self._plan._rest.write_scratchpad(sp)
