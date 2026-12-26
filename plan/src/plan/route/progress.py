from typing import TYPE_CHECKING
from typing import Callable
from typing import Sequence

from nicegui import ui

from ..core.fms import FMSPlan
from ..core.forecast import Storms
from ..core.forecast import Turbulence
from ..core.grib import Winds
from ..core.plan import Plan
from ..core.types import LatLon
from ..core.types import MetarLookup
from ..core.units import MS_TO_KT
from ..planner.enroute import TURB_ICON
from ..planner.enroute import EnrouteHazard
from ..planner.enroute import EnrouteStorm
from ..planner.enroute import EnrouteTurbulence
from ..planner.enroute import EnrouteWind
from ..planner.enroute import enroute_hazards
from ..planner.enroute import enroute_storms
from ..planner.enroute import enroute_text
from ..planner.enroute import enroute_turbulence
from ..planner.enroute import enroute_wind
from ..planner.enroute import path_waypoints
from ..planner.enroute import position_along
from ..planner.enroute import route_length
from ..planner.enroute import route_points
from ..planner.generate import block_minutes
from ..planner.generate_view import severity_colour

if TYPE_CHECKING:
    from ..fuel.panel import FuelPanel

# Ground speed below which an ETA comes from the block time estimate
MIN_ETA_SPEED_KT = 50
# (% along the bar, symbol, its colour, hover text)
ProgressMarker = tuple[float, str, str, str]


class RouteProgress:
    """Enroute weather line and the route progress bar"""

    def __init__(
        self,
        plan: Plan,
        fuel: "FuelPanel",
        metar: MetarLookup,
        metar_stations: Callable[[], dict[str, LatLon]],
        winds_aloft: Callable[[], Winds | None],
        storms: Callable[[], Storms | None],
        turbulence: Callable[[], Turbulence | None],
        diverting: Callable[[], bool],
    ):
        self._plan = plan
        self._fuel = fuel
        self._metar = metar
        self._metar_stations = metar_stations
        self._winds_aloft = winds_aloft
        self._storms = storms
        self._turbulence = turbulence
        self._diverting = diverting
        self._weather = None
        self._dep = None
        self._bar = None
        self._arr = None
        self._text = None
        self._key = None

    def build(self):
        self._weather = ui.label("").classes("text-sm")
        with ui.row().classes("w-full items-center no-wrap gap-2"):
            self._dep = ui.label("").classes("text-xs")
            # Track of the whole route: flown part filled, hazards and
            # the strongest wind marked where they are
            self._bar = (
                ui.element("div")
                .classes("flex-1 relative")
                .style("height: 8px; background: #555; border-radius: 4px")
            )
            self._arr = ui.label("").classes("text-xs")
            self._text = ui.label("").classes("text-xs")

    def update_enroute(self):
        """Winds aloft and cruise hazards along the current plan: one line of
        text and a progress bar with the aircraft's position"""
        plan = self._plan.current
        # A local flight has no route to follow
        if not plan or not plan.ADES:
            self._weather.set_text("")
            self._fuel.set_route(None, [])
            if not self._diverting():
                self.show(None, None, 0, None, [], [], [])
            return
        path = path_waypoints(plan)
        points = route_points(path, step=5)
        winds = self._winds_aloft()
        wind = enroute_wind(points, winds) if winds else None
        self._fuel.set_route(
            (route_length(path), wind.component if wind else 0.0), points
        )
        self._fuel.update()
        hazards = enroute_hazards(points, self._metar_stations(), self._metar)
        hazard = max(hazards, key=lambda h: h.challenge.score, default=None)
        storms = enroute_storms(points, self._storms())
        # One the route goes through before any it passes above
        storm = max(storms, key=lambda s: (s.score, s.level), default=None)
        turbulence = enroute_turbulence(points, self._turbulence())
        # Severe before moderate, then the longest
        rough = max(turbulence, key=lambda t: (t.severe, t.length), default=None)
        text = enroute_text(wind, hazard, storm, rough) or "N/A"
        self._weather.set_text(f"Enroute: {text}")
        score = max(
            hazard.challenge.score if hazard else 0,
            storm.score if storm else 0,
            rough.score if rough else 0,
        )
        self._weather.style(f"color: {severity_colour(score)}")
        loc = self._plan.location
        position = position_along(points, loc.latitude, loc.longitude)
        if not self._diverting():
            self.show(
                plan, position, route_length(path), wind, hazards, storms, turbulence
            )

    def eta_text(self, minutes: float, estimate: bool = False) -> str:
        """e.g. "ETA 42 min (14:35Z)", the time from the sim's zulu clock"""
        text = f"ETA {'~' if estimate else ''}{minutes:.0f} min"
        if self._plan.time is not None:
            arrival = (self._plan.time + minutes * 60) % 86400
            text += f" ({int(arrival // 3600):02d}:{int(arrival % 3600 // 60):02d}Z)"
        return text + (", block estimate" if estimate else "")

    def _plan_eta(
        self, remaining_nm: float, on_route: bool, failed: Sequence[str] = ()
    ) -> str:
        """ETA at the current ground speed once the aircraft is on the route
        and above MIN_ETA_SPEED_KT; otherwise, as on the ground or before
        joining, the planner's block time for the distance left. With failed
        procedures the distance misses their legs, so it is marked with a *."""
        speed = self._plan.location.groundspeed
        speed_kt = speed * MS_TO_KT if speed else 0
        if on_route and speed_kt >= MIN_ETA_SPEED_KT:
            text = self.eta_text(remaining_nm / speed_kt * 60)
        else:
            text = self.eta_text(block_minutes(remaining_nm), estimate=True)
        if failed:
            text = f"{text}*\n* without {', '.join(failed)}, which could not be loaded"
        return text

    def show(
        self,
        plan: FMSPlan | None,
        position: float | None,
        total: float,
        wind: EnrouteWind | None,
        hazards: list[EnrouteHazard],
        storms: list[EnrouteStorm],
        turbulence: list[EnrouteTurbulence],
    ):
        """Redraw the route progress bar when anything on it has changed"""

        def where(along: float) -> str:
            if position is None:
                return f"at {along:.0f}nm"
            ahead = along - position
            return f"{abs(ahead):.0f}nm {'ahead' if ahead >= 0 else 'behind'}"

        def percent(along: float) -> float:
            return 0 if not total else max(0, min(100, 100 * along / total))

        markers = [
            (
                percent(h.along),
                h.challenge.icon,
                severity_colour(h.challenge.score),
                f"{h.challenge.notes} {h.station}, {where(h.along)}",
            )
            for h in hazards
        ]
        markers += [
            (
                percent(s.along),
                "⛈",
                severity_colour(s.score) if s.reached else "#999",
                f"{s.text} forecast, {where(s.along)}"
                + (f" for {s.length:.0f}nm" if s.length else ""),
            )
            for s in storms
        ]
        markers += [
            (
                percent(t.along),
                TURB_ICON,
                severity_colour(t.score),
                f"{t.text} forecast, {where(t.along)}"
                + (f" for {t.length:.0f}nm" if t.length else ""),
            )
            for t in turbulence
        ]
        if wind and wind.max_speed:
            markers.append(
                (
                    percent(wind.max_along),
                    "▼",
                    "white",
                    f"max wind {wind.max_direction:03.0f}/{wind.max_speed:.0f}, "
                    f"{where(wind.max_along)}",
                )
            )
        filled = percent(position) if position is not None else 0
        self.draw(
            plan and plan.file_path,
            plan.ADEP if plan else "",
            plan.ADES if plan else "",
            filled,
            f"{position:.0f} / {total:.0f} nm"
            if plan and position is not None
            else f"{total:.0f} nm"
            if plan
            else "",
            markers,
            tip=(
                self._plan_eta(
                    max(0, total - (position or 0)),
                    position is not None,
                    plan.failed_procedures,
                )
                if plan
                else ""
            ),
        )

    def draw(
        self,
        owner: str | tuple[str, str, str] | None,
        left: str,
        right: str,
        filled: float,
        text: str,
        markers: list[ProgressMarker],
        tip: str = "",
    ):
        """Redraw the progress bar when anything on it has changed; tip is
        hover text for the distance, which is bold when it has one"""
        key = (owner, round(filled), tuple(markers), tip)
        if key == self._key:
            return
        self._key = key

        self._dep.set_text(left)
        self._arr.set_text(right)
        self._text.set_text(text)
        self._text.clear()
        if tip:
            self._text.classes(add="font-bold")
            with self._text:
                ui.tooltip(tip).style("font-size: 0.85rem; white-space: pre-line")
        else:
            self._text.classes(remove="font-bold")
        self._bar.clear()
        with self._bar:
            ui.element("div").style(
                "position: absolute; left: 0; top: 0; bottom: 0; "
                f"width: {filled:.1f}%; background: #2196f3; border-radius: 4px"
            )
            for left, icon, colour, tip in markers:
                with ui.label(icon).style(
                    f"position: absolute; left: {left:.1f}%; top: -9px; "
                    f"transform: translateX(-50%); color: {colour}; "
                    "font-size: 13px; line-height: 1; cursor: default"
                ):
                    ui.tooltip(tip).style("font-size: 0.85rem")
