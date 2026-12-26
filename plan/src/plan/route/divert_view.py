import math
from types import SimpleNamespace
from typing import Any
from typing import Callable

from nicegui import events
from nicegui import run
from nicegui import ui

from ..core.location import Location
from ..core.terrain import Ground
from ..core.types import MetarLookup
from ..core.units import MS_TO_KT
from ..core.weather import Wind
from ..core.weather import challenge
from ..core.weather import is_wet
from ..core.weather import metar_temp
from ..core.weather import metar_wind
from ..map.route_map import RouteMap
from ..planner.generate import ApproachClass
from ..planner.generate import Generator
from ..planner.generate_view import BRAKE_COLOURS
from ..planner.generate_view import MAP_WIDTH
from ..planner.generate_view import approach_colour
from ..planner.generate_view import approach_text
from ..planner.generate_view import busy
from ..planner.generate_view import colour_weather_cells
from ..planner.generate_view import runway_wind
from ..planner.generate_view import severity_colour
from .divert import TERRAIN_AREA_NM
from .divert import Divert
from .divert import Nearby
from .divert import Route
from .divert import RunwayEnd
from .divert import Speeds
from .divert import autobrake
from .divert import plan_route
from .divert import published_final_nm

# Minutes added to the direct flight time for joining final and flying it
APPROACH_MINUTES = 3
# Terrain cell colours: the route is shaped by terrain, or has no safe vectors
TERRAIN_COLOURS = {"ridge": "#ffc107", "conflict": "#f44336"}


def terrain_cell(route: Route | None) -> dict[str, str]:
    """Terrain icon, colour and tooltip for a runway's planned route; no icon
    when terrain changed nothing"""
    if route is None:
        return {"terrain": "?", "terrain_colour": "", "terrain_tip": "terrain unknown"}
    if route.terrain == "ok" and not route.notes:
        return {"terrain": "", "terrain_tip": ""}
    return {
        "terrain": "⛰",
        "terrain_colour": TERRAIN_COLOURS.get(route.terrain, "#ffc107"),
        "terrain_tip": "\n".join(route.notes) or "terrain checked",
    }


def ils_text(runway: RunwayEnd) -> str:
    """e.g. "ILS ISW 108.70 CRS 224 GS 3.0" """
    ils = runway.ils
    if not ils:
        return ""
    glide = f" GS {ils.glideslope:.1f}" if ils.glideslope else ""
    kind = "ILS" if ils.glideslope else "LOC"
    return f"{kind} {ils.ident} {ils.frequency:.2f} {glide}"


class DivertDialog:
    """Airports near the aircraft, or any found by search; then a runway,
    which on_divert(icao, label, runway) turns into vectors on the main page."""

    def __init__(
        self,
        divert: Divert,
        generator: Generator,
        location: Callable[[], Location],
        metar: MetarLookup,
        speeds: Callable[[Wind | None, RunwayEnd], Speeds],
        on_divert: Callable[[str, str, RunwayEnd], None],
    ):
        """location() gives the sim Location, metar(icao) the latest METAR or
        None, speeds(wind, runway) the approach Speeds, on_divert(icao, label,
        runway) starts guidance to a runway."""
        self._divert = divert
        self._speeds = speeds
        self._generator = generator
        self._location = location
        self._metar = metar
        self._on_divert = on_divert
        self._airport = None
        self._runways = []
        # ICAO the map draws a line to from the aircraft
        self._target = None

        with (
            ui.dialog() as self._dialog,
            ui.card().style(
                "width: 1080px; max-width: 95vw; max-height: 95vh; overflow-y: auto"
            ),
        ):
            with ui.row().classes("w-full items-center no-wrap"):
                ui.label("Divert").classes("text-lg")
                self._search = (
                    ui.select(
                        divert.choices(),
                        label="Search airport",
                        with_input=True,
                        clearable=True,
                        on_change=self._search_airport,
                    )
                    .props("dense")
                    .classes("flex-1")
                )
                self._small = ui.checkbox(
                    "Small airfields", on_change=self._load_nearby
                ).props("dense")
                self._small.tooltip("Also list small airfields near the aircraft")
                self._refresh = ui.button(
                    icon="my_location", on_click=self._load_nearby
                )
                self._refresh.tooltip("Airports nearest the aircraft")
                ui.button(icon="close", on_click=self._dialog.close).props(
                    "flat round dense"
                ).tooltip("Close")

            with ui.row().classes("w-full no-wrap gap-2"):
                self._airports_table = (
                    ui.table(
                        columns=[
                            {
                                "name": "iata",
                                "label": "IATA",
                                "field": "iata",
                                "align": "left",
                                "sortable": True,
                            },
                            {
                                "name": "city",
                                "label": "City",
                                "field": "city",
                                "align": "left",
                                "sortable": True,
                            },
                            {
                                "name": "icao",
                                "label": "ICAO",
                                "field": "icao",
                                "align": "left",
                            },
                            {
                                "name": "name",
                                "label": "Name",
                                "field": "name",
                                "align": "left",
                            },
                            {
                                "name": "nm",
                                "label": "nm",
                                "field": "nm",
                                "sortable": True,
                            },
                            {"name": "brg", "label": "Brg", "field": "brg"},
                            {
                                "name": "eta",
                                "label": "ETA min",
                                "field": "eta",
                                "sortable": True,
                            },
                            {
                                "name": "rwy",
                                "label": "Rwy ft",
                                "field": "rwy",
                                "sortable": True,
                            },
                            {
                                "name": "wx",
                                "label": "Weather",
                                "field": "wx",
                                "align": "left",
                            },
                            {
                                "name": "reach",
                                "label": "Reach",
                                "field": "reach",
                                "align": "left",
                            },
                        ],
                        rows=[],
                        row_key="icao",
                        selection="single",
                        on_select=self._select_airport,
                    )
                    .props("dense virtual-scroll")
                    .classes("flex-1 min-w-0")
                    .style("height: 200px")
                )
                colour_weather_cells(self._airports_table, "wx", "reach")
                self._map = RouteMap()
                self._map.leaflet.style(f"width: {MAP_WIDTH}; height: 200px")

            # Shown while the sim's airport positions are read the first time
            with ui.row().classes("items-center gap-2") as self._loading:
                ui.spinner(size="sm")
                ui.label("Reading the sim's airport positions…").classes("text-sm")
            self._loading.set_visibility(False)
            self._airport_label = ui.label("").classes("text-sm")
            self._runways_table = (
                ui.table(
                    columns=[
                        {
                            "name": "rwy",
                            "label": "Runway",
                            "field": "rwy",
                            "align": "left",
                        },
                        {
                            "name": "length",
                            "label": "Length ft",
                            "field": "length",
                            "sortable": True,
                        },
                        {"name": "hdg", "label": "Hdg", "field": "hdg"},
                        {
                            "name": "wind",
                            "label": "Wind",
                            "field": "wind",
                            "align": "left",
                        },
                        {
                            "name": "brake",
                            "label": "Brake",
                            "field": "brake",
                            "align": "left",
                        },
                        {
                            "name": "ils",
                            "label": "ILS",
                            "field": "ils",
                            "align": "left",
                        },
                        {
                            "name": "app",
                            "label": "Approaches",
                            "field": "app",
                            "align": "left",
                        },
                        {"name": "terrain", "label": "Terrain", "field": "terrain"},
                    ],
                    rows=[],
                    row_key="rwy",
                    selection="single",
                    on_select=self._select_runway,
                )
                .props("dense")
                .classes("w-full")
            )
            colour_weather_cells(self._runways_table, "app", "brake", "terrain")

    async def open(self):
        self._dialog.open()
        # The aircraft has moved since the dialog was last open
        self._show_route(self._target)
        if not self._airports_table.rows:
            await self._load_nearby()

    def _aircraft(self):
        """(lat, lon, altitude ft, variation) or None without a position"""
        loc = self._location()
        if loc is None or loc.latitude is None:
            return None
        return loc.latitude, loc.longitude, loc.altitude_ft, loc.variation

    def _show_route(self, icao: str | None = None):
        """Aircraft joined to the airport by a straight line"""
        self._target = icao
        points = []
        loc = self._location()
        aircraft = None
        if loc is not None and loc.latitude is not None:
            aircraft = (loc.latitude, loc.longitude, loc.psi)
            # The plane icon marks this point
            points.append(
                SimpleNamespace(
                    name="Aircraft",
                    latitude=loc.latitude,
                    longitude=loc.longitude,
                    marker=False,
                )
            )
        if icao:
            position = self._divert.position(icao)
            if position:
                points.append(
                    SimpleNamespace(
                        name=icao, latitude=position[0], longitude=position[1]
                    )
                )
        self._map.show([("ENRT", points)] if points else [], aircraft)

    def _speed(self):
        """Ground speed, kt, 0 without one"""
        loc = self._location()
        return (loc.groundspeed or 0) * MS_TO_KT if loc else 0

    def _eta(self, distance: float) -> int | str:
        """Minutes to an airport at the current ground speed, "" when slow"""
        speed = self._speed()
        if speed < 50:
            return ""
        return round(distance / speed * 60 + APPROACH_MINUTES)

    def _row(self, airport: Nearby, variation: float) -> dict[str, Any]:
        metar = self._metar(airport.icao)
        wx = challenge(metar, [])
        if airport.too_high_nm:
            # Rounded up, so a small shortfall never reads +0nm
            extra = math.ceil(airport.too_high_nm)
            reach, reach_colour = f"too high, +{extra}nm", "#f44336"
        else:
            reach, reach_colour = "ok", "#4caf50"
        return {
            "icao": airport.icao,
            "iata": airport.iata,
            "city": airport.city,
            "name": airport.name,
            "nm": round(airport.distance),
            "brg": f"{(airport.bearing_true + variation) % 360:03.0f}",
            "eta": self._eta(airport.distance),
            "rwy": self._generator.longest_runway_ft(airport.icao) or "",
            "wx": wx.summary,
            "wx_colour": severity_colour(wx.score),
            "reach": reach,
            "reach_colour": reach_colour,
        }

    async def _load_nearby(self):
        aircraft = self._aircraft()
        if aircraft is None:
            ui.notify("No aircraft position from the sim", type="warning")
            return
        lat, lon, altitude, variation = aircraft
        speed = self._speed() or None

        def rows():
            return [
                self._row(a, variation)
                for a in self._divert.nearby(
                    lat, lon, altitude, speed, small=self._small.value
                )
            ]

        self._loading.set_visibility(not self._divert.positions_loaded)
        try:
            with busy(self._airports_table, self._refresh):
                self._airports_table.rows = await run.io_bound(rows)
        finally:
            self._loading.set_visibility(False)
        self._airports_table.selected = []
        self._airports_table.update()
        self._show_route()

    async def _search_airport(self, e: events.ValueChangeEventArguments[str | None]):
        if not e.value:
            return
        aircraft = self._aircraft()
        lat, lon, altitude, variation = aircraft if aircraft else (0, 0, 0, 0)
        self._loading.set_visibility(not self._divert.positions_loaded)
        try:
            airport = await run.io_bound(
                self._divert.airport, e.value, lat, lon, altitude, self._speed() or None
            )
        finally:
            self._loading.set_visibility(False)
        if airport is None:
            return
        row = await run.io_bound(self._row, airport, variation)
        self._airports_table.rows = [row]
        self._airports_table.selected = [row]
        self._airports_table.update()
        await self._select_airport(SimpleNamespace(selection=[row]))

    async def _select_airport(
        self, e: events.TableSelectionEventArguments | SimpleNamespace
    ):
        if not e.selection:
            return
        row = e.selection[0]
        self._airport = row
        icao = row["icao"]
        self._show_route(icao)
        variation = (self._aircraft() or (0, 0, 0, 0))[3]
        metar = self._metar(icao)
        wind = metar_wind(metar)
        wet = is_wet(metar)
        approaches = await run.io_bound(self._generator.runway_approaches, icao)
        self._runways = await run.io_bound(self._divert.runways, icao)
        if not self._runways:
            self._airport_label.set_text(f"{icao}: no runways in the sim's apt.dat")
        else:
            self._airport_label.set_text(
                f"{row['city']} {row['iata']} ({icao}) {row['name']}: pick a runway"
            )
        rows = []
        for runway in self._runways:
            apps = approaches.get(runway.name, [])
            best = min((cls.tier for _, cls in apps), default=5)
            s = self._speeds(wind, runway)
            brake = autobrake(
                s, runway.elevation_ft, runway.length_ft, wet, metar_temp(metar)
            )
            rows.append(
                {
                    "rwy": runway.name,
                    "length": runway.length_ft,
                    "hdg": f"{runway.heading_mag(variation):03.0f}",
                    "wind": runway_wind(runway.heading_true, wind),
                    "brake": f"{brake.mode or 'SHORT'} {brake.needed_ft:.0f}ft"
                    + (" wet" if wet else ""),
                    "brake_colour": BRAKE_COLOURS[brake.mode],
                    "brake_tip": f"VAPP {s.vapp:.0f} CONF {s.conf}, "
                    f"headwind {s.headwind:.0f}kt, with a margin",
                    "ils": ils_text(runway),
                    "app": ", ".join(approach_text(n, c) for n, c in apps) or "Visual",
                    "app_colour": approach_colour(best),
                }
            )
        self._runways_table.rows = rows
        self._runways_table.selected = []
        self._runways_table.update()
        await self._check_terrain(row, approaches)

    async def _check_terrain(
        self,
        row: dict[str, Any],
        approaches: dict[str, list[tuple[str | None, ApproachClass]]],
    ):
        """Plan each runway's vectors with the terrain and mark those it
        changes"""
        aircraft = self._aircraft()
        runways = self._runways
        if aircraft is None or not runways:
            return
        lat, lon = aircraft[:2]
        icao = row["icao"]
        cifp = self._generator.paths.cifp

        def plan():
            points = [(lat, lon)] + [(r.lat, r.lon) for r in runways]
            ground = Ground.load(points, TERRAIN_AREA_NM)
            routes = {}
            for runway in runways:
                if ground is None:
                    routes[runway.name] = None
                    continue
                apps = approaches.get(runway.name, [])
                approach = next((name for name, _ in apps if name), None)
                min_final = published_final_nm(cifp, icao, approach, runway)
                routes[runway.name] = plan_route(lat, lon, runway, ground, min_final)
            return routes

        routes = await run.io_bound(plan)
        if self._airport is not row:
            return
        for table_row in self._runways_table.rows:
            table_row.update(terrain_cell(routes.get(table_row["rwy"])))
        self._runways_table.update()

    def _select_runway(self, e: events.TableSelectionEventArguments):
        if not e.selection or not self._airport:
            return
        name = e.selection[0]["rwy"]
        runway = next(r for r in self._runways if r.name == name)
        row = self._airport
        label = f"{row['city']} {row['iata']} ({row['icao']})"
        self._dialog.close()
        self._on_divert(row["icao"], label, runway)
