"""Records the stabilised approach gates as the aircraft descends through them"""

import logging

from ..checklist.checks import IAS_DREF
from ..core.geo import nm
from ..core.location import ELEVATION_DREF
from ..core.location import LAT_DREF
from ..core.location import LON_DREF
from ..core.plan import FLAP_LEVER_DREF
from ..core.plan import VLS_DREF
from ..core.plan import Plan
from ..core.types import ArrivalLookup
from ..core.units import M_TO_FT
from ..log.store import Gate
from ..planner.generate import Generator
from ..planner.generate_view import planned_landing
from ..takeoff.airframe import a20n
from ..touchdown.drefs import AGL_DREF
from ..touchdown.drefs import BANK_DREF
from ..touchdown.drefs import VS_DREF
from . import drefs
from .gate import GATES_FT
from .gate import stable

logger = logging.getLogger(__name__)

# Distance from the arrival runway, nm, within which gates are recorded, so
# descending low elsewhere isn't taken for the approach
GATE_RANGE_NM = 10
# Gear indicator when down and locked
GEAR_DOWN_LOCKED = 2


def _runway(name: str | None) -> str | None:
    return name.replace("RW", "") if name else None


class ApproachMonitor:
    """The gates of the current approach, each recorded once: the first
    sample at or below it while descending, after one above it"""

    def __init__(self, plan: Plan, generator: Generator, arrival: ArrivalLookup):
        self._plan = plan
        self._generator = generator
        # The arrival shown, the diversion's while diverting
        self._arrival = arrival
        plan.add_subscriptions(drefs.SUBSCRIPTIONS)
        self.reset()

    def reset(self):
        """A new flight, starting at its first approach"""
        self.approach = 1
        self.gates: list[Gate] = []
        # Gates seen above, so passing them down is recorded
        self._armed: set[int] = set()

    def go_around(self):
        self.approach += 1
        self.gates = []
        self._armed = set()

    def _value(self, dref: str) -> float | None:
        return self._plan.dref_value(dref)

    def _where(self):
        """(ICAO, runway, approach, elevation ft) of the arrival, None
        without one or away from it"""
        arrival = self._arrival()
        if not arrival or not arrival.ADES:
            return None
        ends = self._generator.runway_ends(arrival.ADES)
        if not ends:
            return None
        runway = _runway(arrival.DESRWY)
        end = ends.get(runway) or next(iter(ends.values()))
        lat, lon = self._value(LAT_DREF), self._value(LON_DREF)
        if (
            lat is None
            or lon is None
            or nm((lat, lon), (end.lat, end.lon)) > GATE_RANGE_NM
        ):
            return None
        return arrival.ADES, runway, arrival.APP, end.elevation

    def update(self) -> Gate | None:
        """Called every second in the air; the gate recorded, if any"""
        elevation_m = self._value(ELEVATION_DREF)
        vs = self._value(VS_DREF)
        if elevation_m is None or vs is None:
            return None
        where = self._where()
        if where is None:
            return None
        icao, runway, approach, airport_ft = where
        height = elevation_m * M_TO_FT - airport_ft
        done = {g.gate_ft for g in self.gates}
        for gate_ft in GATES_FT:
            if height > gate_ft:
                self._armed.add(gate_ft)
            elif gate_ft in self._armed and gate_ft not in done and vs < 0:
                gate = self._record(gate_ft, icao, runway, approach, height)
                self.gates.append(gate)
                logger.info(
                    f"Approach {self.approach} {gate_ft} ft gate: "
                    f"{'stable' if gate.stable else 'not stable'}"
                )
                return gate
        return None

    def _record(
        self,
        gate_ft: int,
        icao: str,
        runway: str | None,
        approach: str | None,
        height: float,
    ) -> Gate:
        value = self._value
        agl = value(AGL_DREF)
        gear = [value(d) for d in drefs.GEAR_IND_DREFS]
        lever = value(drefs.GEAR_LEVER_DREF)
        vls = value(VLS_DREF) or None
        ils = bool(approach and approach.startswith("I")) and bool(
            value(drefs.GS_RECEIVED_DREF)
        )
        gate = Gate(
            approach=self.approach,
            gate_ft=gate_ft,
            z=self._plan.time,
            airport=icao,
            runway=runway,
            landing_conf=self._plan.landing_conf,
            height_ft=round(height),
            agl_ft=round(agl * M_TO_FT) if agl is not None else None,
            ias_kt=value(IAS_DREF),
            vapp_kt=self._vapp(icao, runway),
            vls_kt=vls,
            vs_fpm=value(VS_DREF),
            flap_lever=value(FLAP_LEVER_DREF),
            gear_down=None
            if None in gear
            else all(g == GEAR_DOWN_LOCKED for g in gear),
            gear_lever_down=None if lever is None else lever != 0,
            bank_deg=value(BANK_DREF),
            gs_dev_dots=value(drefs.GS_DEV_DREF) if ils else None,
            loc_dev_dots=value(drefs.LOC_DEV_DREF) if ils else None,
        )
        gate.stable = stable(gate)
        return gate

    def _vapp(self, icao: str, runway: str | None) -> float | None:
        """The app's VAPP for the runway, as the landing score works it out"""
        if not runway:
            return None
        planned = planned_landing(
            self._generator,
            icao,
            f"RW{runway}",
            self._plan.weather.metar(icao),
            self._plan.weight_kg or a20n.mlw,
            self._plan.landing_conf,
            self._plan.landing_vls,
        )
        return planned.speeds.vapp if planned else None
