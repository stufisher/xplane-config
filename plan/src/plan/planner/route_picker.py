"""Picks a departure and arrival on the review server's map, and keeps the
routes planned with them."""

import math
from collections.abc import Callable
from typing import Literal

from nicegui import ui

from ..core.geo import nm
from ..log.overview import great_circle
from ..log.store import FlightStore
from ..log.store import PlannedRoute
from ..map.route_map import remove_layers
from ..map.weather_layer import OVER_MAP
from ..ui.style import ECAM_CYAN
from .generate import Generator
from .generate import block_minutes
from .generate_view import hours_minutes

End = Literal["dep", "arr"]

PANEL_STYLE = "background: #1d1d1dd9; color: #eee"
FIT_PADDING_PX = 80
# airports-py type -> its filter for the airports on the map
DOT_SIZES = {
    "large_airport": "Large",
    "medium_airport": "Medium",
    "small_airport": "Small",
}
# Planned routes on a page of the list
PAGE_ROUTES = 10
# Leaves room for the page header, the list's button, filters and pages, and the
# map's credits
LIST_MAX_HEIGHT = "calc(100dvh - 230px)"


class RoutePicker:
    """One browser's route over its map, and the list of planned routes"""

    def __init__(
        self,
        store: FlightStore,
        generator: Generator,
        log_url: Callable[[str, str], str],
        filter_dots: Callable[[list[str], bool], None],
    ):
        """log_url gives the flight log's URL for a departure and arrival;
        filter_dots shows only the map's airports of these types, any when
        empty, and only those with scheduled services when True"""
        self._store = store
        self._generator = generator
        self._log_url = log_url
        self._filter_dots = filter_dots
        self._dep = None
        self._arr = None
        self._layers = []
        self._leaflet = None
        self._list_panel = None
        # The panel's routes, below its filters
        self._list = None
        self._page = 1
        # (departure, arrival) -> its row on the list's page
        self._rows = {}

    def build(self, leaflet: ui.leaflet):
        """The list's button and panel over the map's top right corner"""
        self._leaflet = leaflet
        with (
            ui.column()
            .classes("planner-list items-end gap-2")
            .style(f"{OVER_MAP}; top: 10px; right: 10px; max-width: calc(100% - 64px)")
        ):
            ui.button("Planned", icon="list", on_click=self._toggle_list).props(
                "no-caps dense"
            ).classes("px-2")
            self._list_panel = (
                ui.column()
                .classes("gap-1 rounded p-2 no-wrap items-center")
                .style(f"{PANEL_STYLE}; width: 340px; max-width: 100%")
            )
            with self._list_panel:
                self._build_filters()
                ui.separator()
                self._list = ui.column().classes("w-full gap-1 no-wrap items-center")
            self._list_panel.set_visibility(False)

    def _build_filters(self):
        """Which airports have a dot on the map; all of them with none ticked"""

        def changed():
            sizes = [size for size, box in boxes.items() if box.value]
            self._filter_dots(sizes, scheduled.value)

        with ui.row().classes("w-full items-center gap-2 px-1"):
            boxes = {
                size: ui.checkbox(label, on_change=changed).props("dense")
                for size, label in DOT_SIZES.items()
            }
        ui.separator().classes("opacity-40")
        with ui.row().classes("w-full items-center px-1"):
            scheduled = ui.checkbox("Scheduled", on_change=changed).props("dense")
            scheduled.tooltip("Only airports with scheduled airline service")

    @ui.refreshable_method
    def bar(self):
        """The route being picked; nothing until an end is set"""
        if not self._dep and not self._arr:
            return
        with (
            ui.row()
            .classes("planner-route items-center gap-3 px-3 py-1 rounded")
            .style(PANEL_STYLE)
        ):
            ui.label(f"{self._dep or '----'} → {self._arr or '----'}").classes(
                "font-bold"
            )
            distance = self._distance(self._dep, self._arr)
            if distance is not None:
                ui.label(f"{distance:.0f} nm")
                ui.label(hours_minutes(block_minutes(distance))).tooltip(
                    "Estimated block time"
                )
                if not self._store.is_planned_route(self._dep, self._arr):
                    ui.button("Save", icon="save", on_click=self._save).props(
                        "flat dense no-caps color=secondary"
                    )
            ui.button(icon="close", on_click=self._clear).props(
                "flat dense round size=sm color=grey-4"
            ).tooltip("Clear")

    def set_end(self, end: End, icao: str):
        """Sets one end of the route; the other is cleared if it is the same
        airport"""
        if end == "dep":
            self._dep = icao
            self._arr = None if self._arr == icao else self._arr
        else:
            self._arr = icao
            self._dep = None if self._dep == icao else self._dep
        self._show()

    def _distance(self, dep: str | None, arr: str | None) -> float | None:
        """nm, None unless both ends are set and known"""
        ends = self._generator.positions(filter(None, (dep, arr)))
        if len(ends) < 2:
            return None
        return nm(ends[dep], ends[arr])

    def _show(self):
        self.bar.refresh()
        self._mark_selected()
        remove_layers(self._leaflet, self._layers)
        self._layers = []
        ends = self._generator.positions(filter(None, (self._dep, self._arr)))
        if len(ends) == 2:
            self._layers.append(
                self._leaflet.generic_layer(
                    name="polyline",
                    args=[
                        great_circle(ends[self._dep], ends[self._arr]),
                        {"color": ECAM_CYAN, "weight": 3, "interactive": False},
                    ],
                )
            )
        for at in ends.values():
            self._layers.append(
                self._leaflet.generic_layer(
                    name="circleMarker",
                    args=[
                        at,
                        {
                            "radius": 9,
                            "color": ECAM_CYAN,
                            "weight": 3,
                            "fill": False,
                            "interactive": False,
                        },
                    ],
                )
            )

    def _clear(self):
        self._dep = self._arr = None
        self._show()

    def _save(self):
        distance = self._distance(self._dep, self._arr)
        if distance is None:
            return
        route = f"{self._dep} → {self._arr}"
        if self._store.add_planned_route(
            self._dep, self._arr, round(block_minutes(distance))
        ):
            ui.notify(f"Planned {route}", type="positive")
            self._clear()
            # Where the new route is
            self._page = 1
        else:
            ui.notify(f"{route} is already planned", type="warning")
        self._fill_list()

    def _toggle_list(self):
        self._list_panel.set_visibility(not self._list_panel.visible)
        self._page = 1
        # Another browser may have changed the routes
        self._fill_list()

    def _fill_list(self):
        self._list.clear()
        self._rows = {}
        pages = max(1, math.ceil(self._store.planned_route_count() / PAGE_ROUTES))
        # Deleting the last page's only route leaves it empty
        self._page = min(self._page, pages)
        routes = self._store.planned_routes(PAGE_ROUTES, (self._page - 1) * PAGE_ROUTES)
        with self._list:
            if not routes:
                ui.label("No planned routes").classes("text-grey-5")
            with (
                ui.element("div")
                .classes("w-full overflow-y-auto")
                .style(f"max-height: {LIST_MAX_HEIGHT}")
            ):
                for route, flown in routes:
                    self._list_row(route, flown)
            if pages > 1:
                ui.pagination(
                    1,
                    pages,
                    value=self._page,
                    direction_links=True,
                    on_change=lambda e: self._show_page(e.value),
                ).props("dense max-pages=5")
        self._mark_selected()

    def _mark_selected(self):
        """Highlights the row of the route on the map"""
        for ends, row in self._rows.items():
            if ends == (self._dep, self._arr):
                row.classes(add="bg-primary")
            else:
                row.classes(remove="bg-primary")

    def _show_page(self, page: int):
        self._page = page
        self._fill_list()

    def _list_row(self, route: PlannedRoute, flown: int):
        cities = " → ".join(
            self._generator.board(icao)[1] or icao for icao in (route.dep, route.arr)
        )
        distance = self._distance(route.dep, route.arr)
        estimate = hours_minutes(route.block_min)
        if distance is not None:
            estimate = f"{distance:.0f} nm · {estimate}"
        row = ui.row().classes("w-full items-center no-wrap gap-2 px-2 py-1 rounded")
        self._rows[route.dep, route.arr] = row
        with row:
            with (
                ui.column()
                .classes("flex-1 min-w-0 gap-0 cursor-pointer")
                .on("click", lambda: self._show_planned(route))
            ):
                ui.label(f"{route.dep} → {route.arr} · {estimate}")
                ui.label(f"{cities} · {route.created:%d %b %Y}").classes(
                    "text-xs text-grey-5 ellipsis w-full"
                )
            if flown:
                # A link, so the log can open in a new tab
                ui.button(f"{flown}×", icon="flight").props(
                    "flat dense rounded no-caps size=sm color=positive"
                    f' href="{self._log_url(route.dep, route.arr)}"'
                ).tooltip("Times flown, show in the flight log")
            ui.button(icon="delete", on_click=lambda: self._delete(route)).props(
                "flat dense round size=sm color=grey-5"
            ).tooltip("Delete")

    def _show_planned(self, route: PlannedRoute):
        self._dep, self._arr = route.dep, route.arr
        self._show()
        ends = self._generator.positions((route.dep, route.arr))
        if len(ends) == 2:
            path = great_circle(ends[route.dep], ends[route.arr])
            lats, lons = zip(*path)
            self._leaflet.run_map_method(
                "fitBounds",
                [[min(lats), min(lons)], [max(lats), max(lons)]],
                {"padding": [FIT_PADDING_PX, FIT_PADDING_PX]},
            )

    def _delete(self, route: PlannedRoute):
        self._store.delete_planned_route(route.id)
        # The deleted route can be saved again
        self.bar.refresh()
        self._fill_list()
