import logging
from types import EllipsisType
from typing import TYPE_CHECKING
from typing import Callable

from nicegui import background_tasks
from nicegui import run
from nicegui import ui

from ..core.geo import nm
from ..core.grib import Winds
from ..core.plan import Plan
from ..core.terrain import Ground
from ..core.types import MetarLookup
from ..core.units import M_TO_FT
from ..core.units import MS_TO_KT
from ..core.units import NM_TO_FT
from ..core.weather import metar_wind
from ..map.route_map import ICON_DIAMOND
from ..map.route_map import TOOLTIP_OPTIONS
from ..planner.generate import Generator
from ..takeoff.airframe import a20n
from ..ui.style import DIVERT_COLOUR
from ..ui.text import track_text
from .divert import ON_PATH_FT
from .divert import TERRAIN_AREA_NM
from .divert import WELL_OFF_PATH_FT
from .divert import Divert
from .divert import DivertTarget
from .divert import RunwayEnd
from .divert import Vectors
from .divert import direct_floor
from .divert import glide_check
from .divert import next_phase
from .divert import plan_route
from .divert import published_final_nm
from .divert import speeds
from .divert import vectors
from .divert import via_passed
from .divert_view import ils_text

if TYPE_CHECKING:
    from ..map.view import MapView
    from .progress import RouteProgress

logger = logging.getLogger(__name__)

# The safe altitude along the direct leg is worked out again after this, nm
FLOOR_RECHECK_NM = 3


class DivertTracker:
    """Vectors to a diversion runway, kept up to date, with the route on the
    map and the progress bar"""

    def __init__(
        self,
        plan: Plan,
        generator: Generator,
        divert: Divert,
        map_view: "MapView",
        progress: "RouteProgress",
        metar: MetarLookup,
        winds_aloft: Callable[[], Winds | None],
        on_change: Callable[[], None],
        show_landing: Callable[[], None],
    ):
        self._plan = plan
        self._generator = generator
        self._divert = divert
        self._map = map_view
        self._progress = progress
        self._metar = metar
        self._winds_aloft = winds_aloft
        self._on_change = on_change
        self._show_landing = show_landing
        # Airport label and runway being diverted to, None when not diverting
        self.target: DivertTarget | None = None
        # Approach to the diversion runway, None for a visual
        self.approach: str | None = None
        self._layers = []
        # Route length when the diversion started, for its progress bar
        self._total = None
        # Fixed points of the diversion, set from the first position, and the
        # leg being flown
        self._route = None
        self._phase = "direct"
        self._box = None
        self._title = None
        self._legs = None
        self._path = None
        # Terrain round the route, the safe altitude along the direct leg,
        # and the shortest final the published approach allows
        self._ground = None
        self._floor = None
        self._min_final = None
        self._via_passed = False
        self._terrain_busy = False
        # Shown under the legs while the terrain isn't in the vectors
        self._terrain_note = ""

    def build(self):
        # Vectors to a diversion runway, shown while diverting
        with ui.row().classes("w-full items-start no-wrap") as self._box:
            with (
                ui.column()
                .classes("flex-1 min-w-0 gap-0")
                .style(f"font-size: 0.85rem; color: {DIVERT_COLOUR}")
            ):
                self._title = ui.label("")
                # Legs in their own colour, apart from the orange
                # title
                # One bullet per leg still to fly
                self._legs = ui.label("").style("white-space: pre-line; color: #ffc107")
                # Height against the glide path, shown on final
                self._path = ui.label("")
            ui.button(icon="close", on_click=self.clear).props(
                "flat round dense"
            ).tooltip("Stop diverting")
        self._box.set_visibility(False)

    def start(
        self,
        icao: str,
        label: str,
        runway: RunwayEnd,
        approach: str | None | EllipsisType = ...,
    ):
        """Divert to runway at icao; approach defaults to the runway's
        preferred one"""
        self.target = (icao, label, runway)
        if approach is ...:
            apps = self._generator.runway_approaches(icao).get(runway.name, [])
            approach = next((name for name, _ in apps if name), None)
        self.approach = approach
        self._total = None
        self._route = None
        self._phase = "direct"
        self._ground = None
        self._floor = None
        self._via_passed = False
        self._terrain_note = "checking terrain"
        self._min_final = published_final_nm(
            self._generator.paths.cifp, icao, approach, runway
        )
        self._box.set_visibility(True)
        self.update()
        self._on_change()
        background_tasks.create(self._plan_terrain(self.target))

    async def _plan_terrain(self, target: DivertTarget):
        """Plan the route again with the terrain, once its tiles are loaded"""
        loc = self._plan.location
        if loc.latitude is None:
            self._terrain_note = "terrain unknown"
            return
        runway = target[2]
        lat, lon = loc.latitude, loc.longitude
        self._terrain_busy = True
        try:
            ground = await run.io_bound(
                Ground.load, [(lat, lon), (runway.lat, runway.lon)], TERRAIN_AREA_NM
            )
            if ground is None:
                logger.warning("Divert: no terrain tiles, vectors ignore terrain")
                self._terrain_note = "terrain unknown"
                return
            route = await run.io_bound(
                plan_route, lat, lon, runway, ground, self._min_final
            )
            if self.target is not target or self._phase != "direct":
                return
            self._ground, self._route = ground, route
            self._terrain_note = ""
            self._via_passed = False
            self._floor = await run.io_bound(
                direct_floor, ground, lat, lon, route, False
            )
            logger.info(f"Divert terrain {runway.name}: {route.terrain} {route.notes}")
        finally:
            self._terrain_busy = False
        if self.target is target:
            self.update()

    async def refresh_terrain(self):
        """Safe altitude along the direct leg, again once the aircraft has
        moved FLOOR_RECHECK_NM or passed the descent leg's start"""
        if not self.target or self._terrain_busy or self._phase != "direct":
            return
        if self._ground is None or self._route is None:
            return
        loc = self._plan.location
        if loc.latitude is None:
            return
        here = (loc.latitude, loc.longitude)
        if self._floor and nm(here, self._floor.at) < FLOOR_RECHECK_NM:
            return
        target, route = self.target, self._route
        self._terrain_busy = True
        try:
            if not self._ground.covers([here, route.join]):
                ground = await run.io_bound(
                    Ground.load, [here, route.threshold], TERRAIN_AREA_NM
                )
                if ground is None:
                    self._floor = None
                    return
                self._ground = ground
            floor = await run.io_bound(
                direct_floor, self._ground, *here, route, self._via_passed
            )
        finally:
            self._terrain_busy = False
        if self.target is target and self._route is route:
            self._floor = floor

    def clear(self):
        self.target = None
        self.approach = None
        self._total = None
        self._ground = None
        self._floor = None
        self._box.set_visibility(False)
        self._draw(None)
        self._on_change()

    def update(self):
        """Vectors from the aircraft to the diversion runway, kept up to date"""
        if not self.target:
            return
        icao, label, runway = self.target
        loc = self._plan.location
        if loc.latitude is None:
            self._legs.set_text("Waiting for the aircraft position")
            return
        ground_speed = loc.groundspeed * MS_TO_KT if loc.groundspeed else None
        # Landing weight taken as the current weight; the MLW until the sim
        # sends it
        weight = self._plan.weight_kg or a20n.mlw
        wind = metar_wind(self._metar(icao))
        if self._route is None:
            self._route = plan_route(
                loc.latitude, loc.longitude, runway, min_final_nm=self._min_final
            )
        self._phase = next_phase(self._route, loc.latitude, loc.longitude, self._phase)
        if not self._via_passed and via_passed(
            self._route, loc.latitude, loc.longitude
        ):
            self._via_passed = True
            # Worked out again from here without the descent leg's start
            self._floor = None
        # Landed: on the ground after final, within the runway's length
        if (
            self._phase == "final"
            and loc.on_ground
            and nm((loc.latitude, loc.longitude), (runway.lat, runway.lon)) * NM_TO_FT
            <= runway.length_ft
        ):
            ui.notify(f"Landed at {label}, divert cleared")
            self.clear()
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
            self._route,
            self._phase,
            self._floor,
            self._via_passed,
        )
        ils = ils_text(runway)
        direct, intercept, final = v.legs
        eta = self._progress.eta_text(v.eta_min) if v.eta_min else ""
        descent = f" ({v.descent})" if v.descent else ""
        s = v.speeds
        decel = ""
        if v.decel_nm >= 1:
            decel = f", {direct.speed_kt:.0f}kt in last {v.decel_nm:.0f}nm"
        mlw = "" if self._plan.weight_kg else " MLW"
        # Tracks come from the geometry; the headings for them allow for the
        # wind aloft here, and on final for the airport's wind
        aloft = self._winds_aloft()
        wind_here = (
            aloft.wind(loc.latitude, loc.longitude, loc.altitude_ft) if aloft else None
        )
        speed = ground_speed or 0

        def trk(track: float, at_airport: bool = False) -> str:
            if at_airport:
                return track_text(track, wind, loc.variation, s.vapp)
            return track_text(track, wind_here, loc.variation, speed)

        # Only the legs still to fly
        parts = []
        if not direct.done:
            minimum = ""
            if direct.min_ft:
                minimum = f", MIN {direct.min_ft}ft next {direct.min_nm:.0f}nm"
            if v.via_nm:
                to = (
                    f"{trk(direct.heading_mag)} {v.via_nm:.0f}nm to DESC, then "
                    f"{trk(v.via_heading_mag)} {direct.distance - v.via_nm:.0f}nm"
                )
            else:
                to = f"{trk(direct.heading_mag)} {direct.distance:.0f}nm"
            parts.append(f"{to}, to {v.intercept_alt_ft}ft{descent}{decel}{minimum}")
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
            f"{s.weight_kg / 1000:.1f}t{mlw})" + steer
        )
        self._title.set_text(
            f"{label} {runway.name} · {runway.length_ft}ft"
            + (f" · {ils}" if ils else "")
            + f" · {v.total_nm:.0f}nm"
        )
        if self._route.terrain == "conflict":
            parts.extend(f"⛰ {note}" for note in self._route.notes)
        elif self._terrain_note and self._phase == "direct":
            parts.append(f"⛰ {self._terrain_note}")
        self._legs.set_text("\n".join(f"• {part}" for part in parts))
        self._draw(v)
        self._show_progress(v, eta)
        self.update_path(log=True)

    def _draw(self, v: Vectors | None):
        """Dashed route and its turn points on the map, None to remove them"""
        for layer in self._layers:
            try:
                self._map.leaflet.remove_layer(layer)
            except Exception:
                logger.debug("Could not remove divert layer")
        self._layers = []
        if v is None:
            return
        self._layers.append(
            self._map.leaflet.generic_layer(
                name="polyline",
                args=[
                    v.points,
                    {"color": "orange", "weight": 3, "dashArray": "8 6"},
                ],
            )
        )
        for point, name in zip(v.points[1:], v.point_labels):
            marker = self._map.leaflet.marker(latlng=point)
            marker.run_method(":setIcon", ICON_DIAMOND("orange"))
            marker.run_method("bindTooltip", name, TOOLTIP_OPTIONS)
            self._layers.append(marker)

    def _show_progress(self, v: Vectors, eta: str):
        """The bar as progress from where the diversion started to the runway,
        with the intercept and final marked"""
        icao, _, runway = self.target
        if self._total is None or v.total_nm > self._total:
            self._total = v.total_nm
        total = self._total
        flown = total - v.total_nm

        def percent(along: float) -> float:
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
        self._progress.draw(
            ("divert", icao, runway.name),
            "DIV",
            icao,
            percent(flown),
            f"{flown:.0f} / {total:.0f} nm",
            markers,
            tip=eta,
        )

    def update_path(self, log: bool = False):
        """Height against the glide path under the legs once on final,
        coloured by how far off it is; log writes its inputs to the log"""
        if not self.target:
            return
        loc = self._plan.location
        if loc.latitude is None or self._phase != "final":
            self._path.set_text("")
            return
        runway = self.target[2]
        check = glide_check(
            loc.latitude,
            loc.longitude,
            loc.altitude_ft,
            loc.groundspeed * MS_TO_KT if loc.groundspeed else None,
            runway,
        )
        self._path.set_text(f"{runway.name} {check.text}")
        if abs(check.off) < ON_PATH_FT * 3:
            colour = "#4caf50"
        elif abs(check.off) < WELL_OFF_PATH_FT:
            colour = "#ffc107"
        else:
            colour = "#f44336"
        self._path.style(f"color: {colour}")
        if log:
            true_ft = (loc.elevation or 0) * M_TO_FT
            logger.info(
                f"Divert path {runway.name}: altimeter "
                f"{loc.indicated_ft if loc.indicated_ft is not None else '-'}ft, "
                f"above sea level {true_ft:.0f}ft, runway {runway.elevation_ft}ft, "
                f"{check.distance:.1f}nm, path {check.path:.0f}ft above, "
                f"{check.where}"
            )

    def use_runway(self, runway: str, approach: str | None):
        """Divert to another runway at the same airport, its vectors planned
        afresh"""
        icao, label, _ = self.target
        end = next((r for r in self._divert.runways(icao) if r.name == runway), None)
        if end is None:
            ui.notify(f"{icao} {runway} is not in the sim's apt.dat", type="warning")
            return
        self.start(icao, label, end, approach)
        self._show_landing()
