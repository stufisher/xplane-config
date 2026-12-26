from typing import Callable

from nicegui import ui

from ..alternate.model import Alternate
from ..core.plan import Plan
from ..planner.enroute import RoutePoint
from ..planner.enroute import position_along
from ..ui.style import FUEL_SHORT_COLOUR
from .dialog import FUEL_TOLERANCE_KG
from .dialog import FuelDialog
from .model import TAXI_T
from .model import FuelPlan
from .model import fuel_plan


class FuelPanel:
    """FUEL line: fuel on board and the block or EFOB, with the fuel plan
    behind it"""

    def __init__(
        self,
        plan: Plan,
        cruise_alt: Callable[[], str],
        alternate: Callable[[], Alternate | None],
        alternate_tailwind: Callable[[Alternate], float],
    ):
        self._plan = plan
        self._cruise_alt = cruise_alt
        self.alternate = alternate
        self._alternate_tailwind = alternate_tailwind
        # Fuel popup inputs, t
        self.taxi = TAXI_T
        self.extra = 0.0
        # Route length, nm, average tailwind, kt, and route points of the
        # current plan, for the fuel prediction
        self.route: tuple[float, float] | None = None
        self.points = []
        self._fob = None
        self._line = None

    def build(self):
        # Fuel on board, red when short of the block
        self._fob = ui.label("FOB -")
        ui.label("·")
        # Block, or in flight the fuel expected at the destination, red when
        # short; a click shows the tanks, the fuel plan and loading
        self._line = (
            ui.label("BLOCK -")
            .classes("cursor-pointer underline")
            .on("click", self.show)
        )

    async def show(self):
        await FuelDialog(self._plan, self).show()

    def set_route(self, route: tuple[float, float] | None, points: list[RoutePoint]):
        self.route = route
        self.points = points

    def cruise_fl(self) -> int | None:
        try:
            return int(self._cruise_alt())
        except (TypeError, ValueError):
            return self._plan.cruise

    def fuel_plan(self, remaining_nm: float | None = None) -> FuelPlan | None:
        """Fuel for the current plan, or for remaining_nm of it, at the sim's
        ZFW; None without a ZFW, cruise level or route"""
        zfw = self._plan.loading.zfw_kg
        fl = self.cruise_fl()
        if not self.route or not zfw or not fl:
            return None
        distance, tailwind = self.route
        altn = self.alternate()
        return fuel_plan(
            zfw,
            distance if remaining_nm is None else remaining_nm,
            fl,
            tailwind,
            alternate_nm=altn.distance_nm if altn else None,
            alternate_tailwind_kt=self._alternate_tailwind(altn) if altn else 0.0,
            taxi=self.taxi,
            extra=self.extra,
        )

    def update(self):
        """FUEL line: on the ground fuel on board against the block, fuel on
        board red when short of it less taxi; in flight the fuel expected at
        the destination, red when short of alternate and final reserve"""
        fob = self._plan.loading.fuel_kg
        plan = self.fuel_plan()
        block = (
            f"BLOCK {plan.block:.1f}t" if plan and plan.block is not None else "BLOCK -"
        )
        if fob is None:
            self._fob.set_text("FOB -")
            self._fob.style("color: inherit")
            self._line.set_text(block)
            self._line.style("color: inherit")
            return
        fob_t = fob / 1000
        loc = self._plan.location
        along = None
        if not self._plan.on_ground and loc:
            along = position_along(self.points, loc.latitude, loc.longitude)
        fob_short = efob_short = False
        text = block
        if plan is None or plan.block is None:
            pass
        elif along is None:
            fob_short = fob_t < plan.block - plan.taxi - FUEL_TOLERANCE_KG / 1000
        else:
            remaining = self.fuel_plan(max(self.route[0] - along, 0))
            trip = remaining.trip if remaining and remaining.trip is not None else 0.0
            efob = fob_t - trip
            text = f"EFOB {efob:.1f}t"
            efob_short = efob < plan.min_destination
        self._fob.set_text(f"FOB {fob_t:.1f}t")
        self._fob.style(f"color: {FUEL_SHORT_COLOUR if fob_short else 'inherit'}")
        self._line.set_text(text)
        self._line.style(f"color: {FUEL_SHORT_COLOUR if efob_short else 'inherit'}")
