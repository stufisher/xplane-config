from dataclasses import replace
from typing import Callable

from ..core.fms import FMSPlan
from ..core.plan import Plan
from ..core.types import MetarLookup
from ..core.weather import metar_wind
from ..planner.generate import DepartureChange
from ..planner.generate import Generator
from ..planner.generate import RunwayChange
from ..route.divert import DivertTarget
from ..ui.text import route_fields


class RouteInUse:
    """The current plan with any departure or arrival chosen in a popup, kept
    for the session; the plan file keeps its own"""

    def __init__(
        self,
        plan: Plan,
        generator: Generator,
        metar: MetarLookup,
        divert_target: Callable[[], DivertTarget | None],
        divert_approach: Callable[[], str | None],
    ):
        self._plan = plan
        self._generator = generator
        self._metar = metar
        self._divert_target = divert_target
        self._divert_approach = divert_approach
        # Plan path -> the plan with the arrival chosen in the landing popup
        # and its procedures
        self._overrides: dict[str, FMSPlan] = {}

    def arrival(self) -> FMSPlan | None:
        """The current plan, or its copy with the arrival chosen in the
        landing popup"""
        plan = self._plan.current
        return self._overrides.get(plan.file_path, plan) if plan else None

    def shown(self) -> FMSPlan | None:
        """The arrival the arrival line, landing popup and charts show: the
        diversion's while diverting, which has no STAR, else arrival()"""
        plan = self.arrival()
        if not plan or not self._divert_target():
            return plan
        icao, label, runway = self._divert_target()
        return replace(
            plan,
            ADES=icao,
            destination_board=label,
            DESRWY=runway.name,
            DESRWY_LENGTH=runway.length_ft,
            STAR=None,
            STARTRANS=None,
            APP=self._divert_approach(),
            APPTRANS=None,
            star_proc=None,
            app_proc=None,
            visual_threshold=None,
            waypoints=[],
        )

    async def set_variant(self, fields: dict[str, str | None]):
        """Apply fields to the departure and arrival in use, kept for the
        session; back to the plan itself once nothing differs from it"""
        planned = self._plan.current
        base = self.arrival()
        if all(getattr(base, k) == v for k, v in fields.items()):
            return
        variant = await self._plan.with_fields(base, **fields)
        if route_fields(variant) == route_fields(planned):
            self._overrides.pop(planned.file_path, None)
        else:
            self._overrides[planned.file_path] = variant

    def runway_change(self, plan: FMSPlan) -> RunwayChange | None:
        """RunwayChange the destination wind now favours, None when the
        arrival runway suits it"""
        return self._generator.runway_change(
            plan.ADES,
            plan.DESRWY,
            plan.STAR,
            plan.STARTRANS,
            metar_wind(self._metar(plan.ADES)),
            [w.name for w in plan.waypoints],
        )

    def departure_change(self, plan: FMSPlan) -> DepartureChange | None:
        """DepartureChange the departure wind now favours, None when the
        departure runway suits it"""
        return self._generator.departure_change(
            plan.ADEP,
            plan.DEPRWY,
            plan.SID,
            plan.SIDTRANS,
            metar_wind(self._metar(plan.ADEP)),
        )
