"""The aircraft's fuel, payload and CG: read from the sim's datarefs and
loaded over REST, or with --offline a typical aircraft's"""

import logging
from typing import Callable

from ..core.feature import BaseFeature
from ..core.rest import REST
from ..core.udp import UDP
from ..takeoff.to import CG_DREF
from ..takeoff.to import WEIGHT_DREF
from . import drefs as fuel_drefs
from .mac import MacLength
from .model import Tank
from .model import layout
from .model import moved_cg
from .model import tanks_from_sim

logger = logging.getLogger(__name__)

# Offline stand-ins: a typical A320neo takeoff weight, kg (MTOW 79,000), CG,
# % MAC, mid trim chart, fuel on board, kg, and ZFWCG, % MAC
OFFLINE_WEIGHT_KG = 65000
OFFLINE_CG_MAC = 28.0
OFFLINE_FUEL_KG = 5000
OFFLINE_ZFWCG_MAC = 27.0
# Offline tanks: (lateral position m, capacity kg, fore and aft position m
# from the CG, negative forward) for the left outer and inner, centre, and
# right inner and outer tanks. Capacities are approximately the A320's; the
# positions are rough
OFFLINE_TANKS = (
    (-14.0, 691.0, 1.5),
    (-7.0, 5436.0, -0.3),
    (0.0, 6476.0, -1.0),
    (7.0, 5436.0, -0.3),
    (14.0, 691.0, 1.5),
)
# Offline metres per % MAC, not the A320's measured MAC
OFFLINE_M_PER_PCT = 0.042
# Offline passengers, their spread front to back and forward and aft hold
# cargo, kg
OFFLINE_PAYLOAD = (150, 0.5, 1000, 1500)


class Loading(BaseFeature):
    """drefs gives the subscribed datarefs and on_ground whether loading is
    allowed"""

    def __init__(self, drefs: REST | UDP, rest: REST, on_ground: Callable[[], bool]):
        self._drefs = drefs
        # The datarefs with any weight and CG stand-ins, for the takeoff too
        self.values = drefs
        self._rest = rest
        self._on_ground = on_ground
        # The sim's fuel tanks, read once when first needed
        self._tanks: list[Tank] | None = None
        self._tanks_key = None
        self._mac = MacLength()

    def on_drefs_changed(self, drefs: dict[str, float]):
        """Measure the MAC length as the CG moves"""
        if CG_DREF in drefs or fuel_drefs.CG_Z_DREF in drefs:
            value = self._drefs.get_dref_value
            self._mac.update(value(CG_DREF), value(fuel_drefs.CG_Z_DREF))

    @property
    def fuel_kg(self):
        """Fuel on board, kg, the ToLiss tanks' total; None until the sim
        sends them"""
        contents = self._drefs.get_dref_value(fuel_drefs.TOLISS_TANK_DREFS)
        if all(c is None for c in contents):
            return None
        return sum(c or 0 for c in contents)

    @property
    def weight_kg(self):
        """Gross weight, kg, None until the sim sends it"""
        return self.values.get_dref_value(WEIGHT_DREF)

    @property
    def zfw_kg(self):
        """Zero fuel weight, kg: gross weight less fuel, None until the sim
        sends both"""
        weight, fuel = self.weight_kg, self.fuel_kg
        if weight is None or fuel is None:
            return None
        return weight - fuel

    @property
    def cg_mac(self):
        """The aircraft's CG with its fuel, % MAC, None until the sim sends it"""
        return self.values.get_dref_value(CG_DREF)

    def _to_mac(self, z: float | None) -> float | None:
        """% MAC of a position z, m, from the CG's; None until the MAC length
        is measured"""
        value = self._drefs.get_dref_value
        return self._mac.to_mac(z, value(CG_DREF), value(fuel_drefs.CG_Z_DREF))

    @property
    def zfwcg_mac(self):
        """Zero fuel CG, % MAC; None until the MAC length is measured, as
        loading or unloading fuel does"""
        return self._to_mac(self._drefs.get_dref_value(fuel_drefs.ZFW_CG_Z_DREF))

    def cg_preview(self, contents: list[float], wanted: dict[int, float]):
        """Estimated CG, % MAC, once the tanks hold wanted (index -> kg)
        instead of contents; None until the MAC length is measured"""
        weight = self.weight_kg
        cg_z = self._drefs.get_dref_value(fuel_drefs.CG_Z_DREF)
        if weight is None or cg_z is None or not self._tanks:
            return None
        moved = moved_cg(weight, cg_z, self._tanks, contents, wanted)
        return None if moved is None else self._to_mac(moved[0])

    async def fuel_tanks(self) -> tuple[list[Tank], list[float]] | None:
        """The tanks that hold fuel and every tank's fuel, kg; None until the
        sim sends them. The layout is the aircraft's, so it is read over
        REST, again only when the subscribed capacity or tank count changes"""
        value = self._drefs.get_dref_value
        capacity = value(fuel_drefs.TANK_CAPACITY_SUB)
        count = value(fuel_drefs.TANK_COUNT_SUB)
        if capacity is None or count is None:
            return None
        layout_key = (capacity, count)
        if self._tanks is None or layout_key != self._tanks_key:
            ratios = await self._rest.get_dataref(fuel_drefs.TANK_RATIO_DREF)
            if not ratios:
                return None
            xs = await self._rest.get_dataref(fuel_drefs.TANK_X_DREF)
            zs = await self._rest.get_dataref(fuel_drefs.TANK_Z_DREF)
            self._tanks = tanks_from_sim(
                capacity, ratios, xs or [], int(count), zs or []
            )
            self._tanks_key = layout_key
        contents = [c or 0 for c in value(fuel_drefs.TOLISS_TANK_DREFS)]
        return self._tanks, contents

    async def payload(self) -> tuple[float, float, float, float] | None:
        """(passengers, their spread front to back, forward and aft hold
        cargo) from ToLiss; None until the sim sends them"""
        values = self._drefs.get_dref_value(fuel_drefs.PAYLOAD_SUBS)
        if None in values:
            return None
        # Logged to check the units and limits against ToLiss's loading page
        logger.info(
            "Payload: passengers {}, distribution {}, forward cargo {}, aft cargo {}".format(
                *values
            )
        )
        return tuple(values)

    async def set_payload(
        self, count: int, distrib: float, fwd: float, aft: float
    ) -> bool:
        """Board count passengers spread by distrib and load fwd and aft
        cargo; only on the ground"""
        if not self._on_ground():
            logger.warning("Payload not changed in the air")
            return False
        await self._write_payload(count, distrib, fwd, aft)
        return True

    async def _write_payload(
        self, count: float, distrib: float, fwd: float, aft: float
    ):
        """Write the payload, then have ToLiss apply it to its weight and CG"""
        for dref, value in (
            (fuel_drefs.PAX_DREF, count),
            (fuel_drefs.PAX_DISTRIB_DREF, distrib),
            (fuel_drefs.FWD_CARGO_DREF, fwd),
            (fuel_drefs.AFT_CARGO_DREF, aft),
        ):
            await self._rest.set_dataref(dref, float(value))
        await self._rest.execute_command(fuel_drefs.SET_WEIGHT_CG_CMD)
        logger.info(
            f"Payload set to passengers {count}, distribution {distrib}, "
            f"forward cargo {fwd}, aft cargo {aft}"
        )

    async def set_fuel(self, contents: dict[int, float]) -> bool:
        """Set each tank's fuel, kg, by index; only on the ground"""
        if not self._on_ground():
            logger.warning("Fuel not changed in the air")
            return False
        await self._write_fuel(contents)
        return True

    async def _write_fuel(self, contents: dict[int, float]):
        for index, kg in contents.items():
            await self._rest.set_dataref(
                f"{fuel_drefs.TOLISS_TANKS_DREF}[{index}]", round(kg, 1)
            )
        logger.info(f"Fuel set to {sum(contents.values()):.0f} kg")


class OfflineValues:
    """The sim's datarefs with the weight and CG mocked"""

    def __init__(self, drefs: REST | UDP):
        self._drefs = drefs

    def get_dref_value(self, dref: str | list[str]):
        if isinstance(dref, list):
            return [self.get_dref_value(d) for d in dref]
        if dref == WEIGHT_DREF:
            return OFFLINE_WEIGHT_KG
        if dref == CG_DREF:
            return OFFLINE_CG_MAC
        return self._drefs.get_dref_value(dref)


class OfflineLoading(Loading, offline=True):
    """Stand-in fuel and payload for --offline that loading changes, with the
    CG at 0 m"""

    def __init__(self, drefs: REST | UDP, rest: REST, on_ground: Callable[[], bool]):
        super().__init__(drefs, rest, on_ground)
        self.values = OfflineValues(drefs)
        self._tanks = [
            Tank(i, x, capacity, z) for i, (x, capacity, z) in enumerate(OFFLINE_TANKS)
        ]
        fill = layout(self._tanks, OFFLINE_FUEL_KG)
        self._fuel = [fill[t.index] for t in self._tanks]
        self._payload = OFFLINE_PAYLOAD

    def on_drefs_changed(self, drefs: dict[str, float]):
        pass

    @property
    def fuel_kg(self) -> float:
        return sum(self._fuel)

    @property
    def zfw_kg(self) -> float:
        return OFFLINE_WEIGHT_KG - OFFLINE_FUEL_KG

    @property
    def zfwcg_mac(self) -> float:
        return OFFLINE_ZFWCG_MAC

    def cg_preview(
        self, contents: list[float], wanted: dict[int, float]
    ) -> float | None:
        moved = moved_cg(OFFLINE_WEIGHT_KG, 0.0, self._tanks, contents, wanted)
        return None if moved is None else OFFLINE_CG_MAC + moved[0] / OFFLINE_M_PER_PCT

    async def fuel_tanks(self) -> tuple[list[Tank], list[float]]:
        return self._tanks, list(self._fuel)

    async def payload(self) -> tuple[float, float, float, float]:
        return self._payload

    async def _write_payload(
        self, count: float, distrib: float, fwd: float, aft: float
    ):
        self._payload = (count, distrib, fwd, aft)

    async def _write_fuel(self, contents: dict[int, float]):
        for index, kg in contents.items():
            self._fuel[index] = kg
