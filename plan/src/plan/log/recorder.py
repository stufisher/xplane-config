"""Records each flight's block and air times, fuel and landing from the sim"""

import logging
import time
from typing import Callable
from typing import Iterable

from nicegui import background_tasks
from nicegui import run

from ..approach.gate import stable
from ..approach.monitor import ApproachMonitor
from ..checklist import phase
from ..checklist.checks import AUTOBRAKE_DREFS
from ..checklist.checks import ENG_ANTI_ICE_DREFS
from ..checklist.checks import IAS_DREF
from ..checklist.checks import airport_here
from ..checklist.model import AuditItem
from ..checklist.model import dref_key
from ..core.apt import opposite_end
from ..core.cifp import with_transition
from ..core.feature import BaseFeature
from ..core.geo import nm
from ..core.location import ALTITUDE_DREF
from ..core.location import LAT_DREF
from ..core.location import LON_DREF
from ..core.plan import Plan
from ..core.types import ArrivalLookup
from ..core.types import LatLon
from ..fuel import drefs as fuel_drefs
from ..fuel.model import FuelPlan
from ..planner.generate import Generator
from ..takeoff.airframe import a20n
from ..touchdown.scoring import score
from ..touchdown.synthetic import recording_on
from .store import DAY_S
from .store import Flight
from .store import FlightStore
from .store import Gate
from .store import LandingCheck
from .store import LandingRecording
from .store import Touchdown
from .store import TrackPoint
from .store import fix_off_block

logger = logging.getLogger(__name__)

AP_DREFS = [dref_key("AirbusFBW/AP1Engage"), dref_key("AirbusFBW/AP2Engage")]
# AP2 is only engaged with AP1 for an autoland
AP2_DREF = AP_DREFS[1]
# Seconds since ToLiss last reinitialised the aircraft, as loading a
# situation does; the ISCS waypoint jump leaves it counting
REINIT_DREF = "AirbusFBW/TimeSinceReinit_s,0"
SUBSCRIPTIONS = [
    *phase.SUBSCRIPTIONS,
    *AP_DREFS,
    *AUTOBRAKE_DREFS.values(),
    *ENG_ANTI_ICE_DREFS,
    IAS_DREF,
    REINIT_DREF,
]
# AirbusFBW/APPhase in a go-around
AP_PHASE_GO_AROUND = 6
# Seconds between track samples
TRACK_S = 30
# Height above ground, ft, below which the autopilot going off is a manual
# landing from a coupled approach; above it, a manual approach
MANUAL_APPROACH_FT = 1500

# Where the flight is: off-block, airborne, landed and on-block
OUT, OFF, ON, IN = "out", "off", "on", "in"


def _runway(name: str | None) -> str | None:
    return name.replace("RW", "") if name else None


class FlightRecorder(BaseFeature):
    """Follows the sim through off-block, airborne, landing and on-block,
    saving the flight at each so a closed app keeps what it saw. Any of them
    can be missed, like the off-block of a flight joined in the air"""

    def __init__(
        self,
        plan: Plan,
        generator: Generator,
        fuel_plan: Callable[[], FuelPlan | None],
        route: ArrivalLookup,
        arrival: ArrivalLookup,
        divert_icao: Callable[[], str | None],
        inputs: Callable[[], tuple[str | None, str | None, int | None]],
        alternate: Callable[[], str | None],
        planned_route: Callable[[], tuple[float, float] | None],
        checklist_audit: Callable[[], list[AuditItem]],
        landing_checks: Callable[[Flight, LandingRecording], list[LandingCheck]],
        store: FlightStore | None = None,
        departed_elsewhere: Callable[[str, str], None] | None = None,
        on_gate: Callable[[int, list[Gate]], None] | None = None,
    ):
        self._plan = plan
        self._generator = generator
        self._fuel_plan = fuel_plan
        # The plan with the departure and arrival in use, and the arrival
        # shown, the diversion's while diverting
        self._route = route
        self._arrival = arrival
        self._divert_icao = divert_icao
        # (flight number, cost index, cruise FL) as entered for the MCDU
        self._inputs = inputs
        self._alternate = alternate
        # (ground distance nm, mean tailwind kt) of the planned route
        self._planned_route = planned_route
        self._checklist_audit = checklist_audit
        # The checks saved with a landing's replay
        self._landing_checks = landing_checks
        # Called with (ICAO, runway 27L) for a takeoff roll away from the
        # plan's departure, to switch to a local flight from there
        self._departed_elsewhere = departed_elsewhere
        # Called with (approach, its gates so far) as each gate is passed and
        # when a new approach starts
        self._on_gate = on_gate
        self._approach = ApproachMonitor(plan, generator, arrival)
        # Whether the flight's checklist is still being followed at the stand
        self._auditing = False
        self.store = store or FlightStore(generator.paths)
        plan.add_subscriptions(SUBSCRIPTIONS)
        self._flight: Flight | None = None
        self._stage: str | None = None
        # The diversion's arrival while diverting, kept as the divert box
        # clears itself on landing before the touchdown is reported
        self._divert_arrival = None
        # Last track sample's zulu time, position for the distance flown and
        # FMS phase for go-arounds
        self._track_z = None
        self._last_pos = None
        self._ap_phase = None
        # Whether any autopilot, and AP2, were engaged at the last sample in
        # the air, as either can go off between it and the touchdown report
        self._ap_on = None
        self._ap2_on = None
        # TimeSinceReinit_s at the last update, to see it start again
        self._reinit_s = None
        # Whether the flight was joined in the air, so has nothing of the plan
        # but its MCDU inputs
        self._joined = False
        # (flight, approach, monotonic time) of the last landing logged, and
        # a landing replay that finished before its landing was logged
        self._last_landing: tuple[Flight, int, float] | None = None
        self._pending_replay: LandingRecording | None = None
        # The _last_landing whose replay has been saved
        self._replay_saved_for: tuple[Flight, int, float] | None = None

    def _value(self, dref: str):
        return self._plan.dref_value(dref)

    def _zulu_date(self) -> str | None:
        day = self._plan.zulu_date
        return day.isoformat() if day else None

    def _fob(self):
        return self._plan.loading.fuel_kg

    def _start(self, joined: bool = False):
        """A new flight, with the departure in use; a flight joined in the air
        takes only the MCDU inputs, as the plan may not be the one it flies,
        and arrives wherever it lands"""
        self._auditing = False
        self._divert_arrival = None
        self._track_z = self._last_pos = self._ap_phase = self._ap_on = self._ap2_on = (
            None
        )
        self._joined = joined
        self._approach.reset()
        self._gates_changed()
        flight = Flight(date=self._zulu_date())
        if not joined:
            self._fill_departure(flight)
        self._fill_plan(flight, inputs_only=joined)
        self._flight = flight

    def _fill_plan(self, flight: Flight, inputs_only: bool = False):
        """What was planned: MCDU inputs, alternate and route"""
        flight_no, cost, fl = self._inputs()
        flight.flight_no = flight_no or None
        flight.cost_index = cost or None
        flight.cruise_fl = fl
        if inputs_only:
            return
        flight.alternate = self._alternate()
        route = self._planned_route()
        flight.planned_nm, flight.planned_tailwind_kt = route if route else (None, None)

    def _metar(self, icao: str | None) -> str | None:
        metar = self._plan.weather.metar(icao) if icao else None
        return metar.code.removeprefix("METAR ") if metar else None

    def _any_on(self, drefs: Iterable[str]) -> bool:
        return any((self._value(d) or 0) >= 1 for d in drefs)

    def _fill_departure(self, flight: Flight):
        route = self._route()
        if route:
            flight.dep = route.ADEP
            flight.dep_runway = _runway(route.DEPRWY)
            flight.sid = with_transition(route.SID, route.SIDTRANS) or None
            flight.arr = route.ADES

    def _save(self):
        self.store.save(self._flight)

    def new_plan(self):
        """A new plan closes a landed flight not yet on-block, and gives a
        flight not yet airborne its departure"""
        if self._stage == ON or (self._stage == IN and self._auditing):
            # The checklist is unticked for the new plan
            self._audit()
            self._auditing = False
            self._stage = IN
        elif self._stage == OUT:
            self._fill_departure(self._flight)
            self._fill_plan(self._flight)
            self._flight.dep_metar = self._metar(self._flight.dep)
            self._save()

    def update(self):
        """Follows the sim; called every second"""
        s = phase.sample(self._value)
        if s is None:
            return
        self._check_reinit()
        stage = self._stage
        if stage == IN and self._auditing:
            # The parking checklist is done at the stand, so it's followed
            # until the next flight or plan
            self._audit()
        if stage == OFF:
            self._follow_divert(s.on_ground)
            self._sample_air(s)
            self._sample_gates()
        if stage in (OUT, OFF, ON):
            self._sample(s)
        if stage in (None, IN, ON) and not s.on_ground:
            # A flight joined in the air, or a touch-and-go, starts at takeoff
            joined = stage != ON
            self._start(joined)
            self._airborne(joined)
        elif stage in (None, IN) and (s.pushback or s.groundspeed_kt > phase.TAXI_KT):
            self._start()
            fuel = self._fuel_plan()
            if fuel:
                self._flight.block_planned_kg = (
                    fuel.block * 1000 if fuel.block is not None else None
                )
                self._flight.trip_planned_kg = (
                    fuel.trip * 1000 if fuel.trip is not None else None
                )
                self._flight.taxi_planned_kg = fuel.taxi * 1000
            flight = self._flight
            flight.out_z = self._plan.time
            flight.fob_out_kg = self._fob()
            loading = self._plan.loading
            flight.zfw_kg = loading.zfw_kg
            flight.zfwcg_mac = loading.zfwcg_mac
            pax = self._value(fuel_drefs.PAX_SUB)
            flight.pax = int(pax) if pax is not None else None
            flight.cargo_fwd_kg = self._value(fuel_drefs.FWD_CARGO_SUB)
            flight.cargo_aft_kg = self._value(fuel_drefs.AFT_CARGO_SUB)
            flight.dep_metar = self._metar(flight.dep)
            self._sample(s)
            self._stage = OUT
            self._save()
            logger.info(f"Flight log: off-block at {self._flight.dep}")
        elif stage == OUT:
            if not s.on_ground:
                self._airborne()
            elif s.groundspeed_kt > phase.ROLL_KT:
                self._takeoff_roll()
        elif stage == OFF and s.on_ground and s.groundspeed_kt < phase.STOPPED_KT:
            # Stopped without a landing from the touchdown monitor
            self._landed(None)
        elif stage == ON and s.groundspeed_kt < phase.STOPPED_KT and s.park_brake:
            # The stand ends the track
            self._track_z = None
            self._sample(s)
            self._flight.in_z = self._plan.time
            self._flight.fob_in_kg = self._fob()
            self._audit()
            self._auditing = True
            self._stage = IN
            self._save()
            logger.info("Flight log: on-block")

    def _check_reinit(self):
        """A situation loaded ends the flight where it was; the next update
        starts a new one, joined in the air when it loaded airborne"""
        reinit = self._value(REINIT_DREF)
        reloaded = (
            reinit is not None
            and self._reinit_s is not None
            and reinit < self._reinit_s
        )
        self._reinit_s = reinit
        if not reloaded or self._stage is None:
            return
        if self._stage in (OUT, OFF, ON):
            self._save()
            logger.info(
                f"Flight log: aircraft reinitialised, flight ended {self._stage}"
            )
        self._auditing = False
        self._stage = None

    def _takeoff_roll(self):
        """The runway rolled on; at another airport than the plan's departure
        the flight becomes a local flight from there"""
        here = airport_here(self._plan, self._generator)
        if not here or not here[1]:
            return
        icao, runway = here
        flight = self._flight
        flight.dep_runway = runway
        if icao == flight.dep:
            return
        flight.dep = icao
        flight.sid = flight.arr = flight.alternate = None
        flight.block_planned_kg = flight.trip_planned_kg = None
        flight.planned_nm = flight.planned_tailwind_kt = None
        flight.dep_metar = self._metar(icao)
        self._save()
        logger.info(f"Flight log: departing {icao} {runway}, a local flight")
        if self._departed_elsewhere:
            self._departed_elsewhere(icao, runway)

    def _follow_divert(self, on_ground: bool):
        """Keeps the diversion while it's flown; stopping it in the air drops
        it, the divert box clearing on the ground is the landing there"""
        icao = self._divert_icao()
        if icao:
            self._divert_arrival = self._arrival()
            if self._flight.diverted_to != icao:
                self._flight.diverted_to = icao
                self._save()
                logger.info(f"Flight log: diverting to {icao}")
        elif not on_ground and self._flight.diverted_to:
            self._flight.diverted_to = None
            self._divert_arrival = None
            self._save()
            logger.info("Flight log: diversion stopped")

    def _audit(self):
        """Checklist items left unticked, saved when they change"""
        found = self._checklist_audit()
        if found != self._flight.checklist:
            self._flight.checklist = found
            self._save()

    def _sample(self, s: phase.Sample):
        """Track every TRACK_S seconds and anti-ice, off-block to on-block"""
        flight = self._flight
        if self._any_on(ENG_ANTI_ICE_DREFS):
            flight.anti_ice = True
        elif flight.anti_ice is None:
            flight.anti_ice = False
        z = self._plan.time
        lat, lon = self._value(LAT_DREF), self._value(LON_DREF)
        if z is None or lat is None or lon is None:
            return
        if self._track_z is not None and (z - self._track_z) % DAY_S < TRACK_S:
            return
        self._track_z = z
        alt = self._value(ALTITUDE_DREF)
        fob = self._fob()
        ias = self._value(IAS_DREF)
        flight.track.append(
            TrackPoint(
                z,
                round(lat, 5),
                round(lon, 5),
                round(alt or 0),
                round(s.groundspeed_kt),
                round(fob) if fob is not None else None,
                round(ias) if ias is not None else None,
            )
        )
        self._save()

    def _sample_air(self, s: phase.Sample):
        """Distance flown, highest altitude and groundspeed, and go-arounds"""
        flight = self._flight
        lat, lon = self._value(LAT_DREF), self._value(LON_DREF)
        if lat is not None and lon is not None:
            if self._last_pos:
                flight.flown_nm = (flight.flown_nm or 0) + nm(
                    self._last_pos, (lat, lon)
                )
            self._last_pos = (lat, lon)
        alt = self._value(ALTITUDE_DREF)
        if alt is not None and alt > (flight.max_alt_ft or 0):
            flight.max_alt_ft = alt
        if s.groundspeed_kt > (flight.max_gs_kt or 0):
            flight.max_gs_kt = s.groundspeed_kt
        if s.ap_phase == AP_PHASE_GO_AROUND and self._ap_phase != AP_PHASE_GO_AROUND:
            flight.go_arounds = (flight.go_arounds or 0) + 1
            self._approach.go_around()
            self._plan.landing_recorder.go_around()
            self._gates_changed()
            self._save()
            logger.info("Flight log: go-around")
        self._ap_phase = s.ap_phase
        ap_on = self._any_on(AP_DREFS)
        if ap_on:
            flight.ap_off_ft = None
        elif self._ap_on:
            flight.ap_off_ft = round(s.agl_ft)
            self._save()
            logger.info(f"Flight log: autopilot off at {flight.ap_off_ft} ft")
        self._ap_on = ap_on
        self._ap2_on = self._any_on([AP2_DREF])

    def _sample_gates(self):
        """Saves each approach gate as it's passed"""
        gate = self._approach.update()
        if gate is None:
            return
        self._flight.gates.append(gate)
        self._save()
        self._gates_changed()

    def _gates_changed(self):
        if self._on_gate:
            self._on_gate(self._approach.approach, list(self._approach.gates))

    def _airborne(self, joined: bool = False):
        """Takeoff, or for a flight joined in the air where it was joined:
        no takeoff weight or figures then, as there was no takeoff"""
        flight = self._flight
        flight.off_z = self._plan.time
        flight.fob_off_kg = self._fob()
        # An off-block stamped after takeoff counts as the takeoff
        fix_off_block(flight)
        flight.go_arounds = 0
        if joined:
            self._stage = OFF
            self._save()
            logger.info("Flight log: joined in the air")
            return
        flight.tow_kg = self._plan.weight_kg
        flight.tocg_mac = self._plan.loading.cg_mac
        takeoff = self._plan.takeoff
        if takeoff:
            flight.to_flaps = takeoff.flaps
            flight.v1, flight.vr, flight.v2 = takeoff.v1, takeoff.vr, takeoff.v2
            flight.flex = takeoff.flex or None
            flight.trim = takeoff.trim
            flight.to_required_ft = takeoff.requiredRunway
            flight.to_available_ft = takeoff.availRunway
        self._stage = OFF
        self._save()
        logger.info("Flight log: airborne")

    def on_touchdown(self, touchdown: Touchdown):
        """The landing, once the landing score has placed it on a runway"""
        if self._stage == OFF:
            self._landed(touchdown)

    def _landed(self, touchdown: Touchdown | None):
        flight = self._flight
        flight.on_z = self._plan.time
        flight.fob_on_kg = self._fob()
        flight.landing_weight_kg = self._plan.weight_kg
        flight.touchdown = touchdown
        flight.landing_conf = self._plan.landing_conf
        # The estimated table when the aircraft's VLS isn't available
        flight.vls = self._plan.landing_vls or (
            a20n.vls(flight.landing_conf, flight.landing_weight_kg)
            if flight.landing_weight_kg
            else None
        )
        flight.autobrake = next(
            (name for name, dref in AUTOBRAKE_DREFS.items() if self._any_on([dref])),
            None,
        )
        flight.autoland = bool(self._ap2_on) or self._any_on([AP2_DREF])
        if not flight.autoland and (self._ap_on or self._any_on(AP_DREFS)):
            # A single autopilot flown to the ground
            flight.ap_off_ft = 0
        self._follow_divert(on_ground=True)
        if not self._joined:
            planned = self._route()
            flight.arr = flight.arr or (planned.ADES if planned else None)
        arrival = self._divert_arrival if flight.diverted_to else self._arrival()
        landed_at = touchdown.icao if touchdown else None
        if not flight.arr:
            # A local flight arrives wherever it landed
            flight.arr = landed_at or flight.diverted_to
            if flight.arr != flight.diverted_to:
                arrival = None
            flight.diverted_to = None
        elif landed_at and landed_at not in (flight.arr, flight.diverted_to):
            # Landed somewhere else than planned without the divert box, so
            # the arrival's procedures weren't flown
            flight.diverted_to = landed_at
            arrival = None
        if self._joined and arrival and arrival.ADES != landed_at:
            # Nor the plan's procedures when the landing wasn't placed at its arrival
            arrival = None
        if arrival:
            flight.arr_runway = _runway(arrival.DESRWY)
            flight.star = with_transition(arrival.STAR, arrival.STARTRANS) or None
            flight.approach = with_transition(arrival.APP, arrival.APPTRANS) or None
        else:
            flight.arr_runway = flight.star = flight.approach = None
        if touchdown and touchdown.runway:
            flight.arr_runway = touchdown.runway
        flight.arr_metar = self._metar(flight.diverted_to or flight.arr)
        self._stage = ON
        self._save()
        logger.info(f"Flight log: landed at {flight.diverted_to or flight.arr}")
        self._last_landing = (flight, self._approach.approach, time.monotonic())
        if self._pending_replay:
            replay, self._pending_replay = self._pending_replay, None
            self.on_landing_recorded(replay)

    @property
    def last_landing_flight_id(self) -> int | None:
        """The flight the last landing was logged for"""
        return self._last_landing[0].id if self._last_landing else None

    @property
    def last_landing_replay_saved(self) -> bool:
        """Whether the last landing's replay is saved; not until its rollout ends"""
        return (
            self._last_landing is not None
            and self._replay_saved_for is self._last_landing
        )

    def on_landing_recorded(self, recording: LandingRecording):
        """Saves a landing's replay with the landing logged after its first
        contact, or keeps it until that landing is logged"""
        last = self._last_landing
        if last and (recording.contact_at is None or last[2] >= recording.contact_at):
            flight, recording.approach, _ = last
            # Set, as once saved an unset one can't be filled in
            recording.checks = []
            flight.replays.append(recording)
            self.store.save(flight)
            self._replay_saved_for = last
            logger.info(
                f"Flight log: landing replay saved, {len(recording.samples)} samples"
            )
            background_tasks.create(self._save_checks(flight, recording))
        else:
            self._pending_replay = recording

    async def _save_checks(self, flight: Flight, recording: LandingRecording):
        """Works out the landing's checks off the UI thread, and saves them"""
        recording.checks = await run.io_bound(self._landing_checks, flight, recording)
        self.store.save(flight)
        logger.info(f"Flight log: {len(recording.checks)} landing checks saved")


class OfflineFlightRecorder(FlightRecorder, offline=True):
    """Four made-up flights in memory, so --offline neither shows nor
    changes the real log"""

    def __init__(
        self,
        plan: Plan,
        generator: Generator,
        *args,
        store: FlightStore | None = None,
        **kwargs,
    ):
        store = store or FlightStore(generator.paths, ":memory:")
        super().__init__(plan, generator, *args, store=store, **kwargs)
        for flight in _offline_flights():
            self._add_replay(flight)
            self.store.save(flight)

    def _add_replay(self, flight: Flight):
        """The synthetic landing as the flight's replay, on its arrival runway"""
        ends = self._generator.runway_ends(flight.arr)
        end = ends.get(flight.arr_runway)
        other = end and opposite_end(ends, end)
        if other:
            replay = recording_on(end, other, end.elevation)
            replay.approach = 1
            replay.checks = self._landing_checks(flight, replay)
            flight.replays.append(replay)


def _offline_track(
    start: LatLon,
    end: LatLon,
    off_z: int,
    air_min: int,
    cruise_ft: int,
    fob_kg: int,
    trip_kg: int,
):
    """A straight track climbing and descending at a steady rate, burning
    the trip evenly, a sample a minute"""
    track = []
    for minute in range(air_min + 1):
        f = minute / air_min
        alt = min(cruise_ft, minute * 2000, (air_min - minute) * 1500)
        lat = start[0] + (end[0] - start[0]) * f
        lon = start[1] + (end[1] - start[1]) * f
        gs = 250 if alt < 10000 else 440
        ias = 250 if alt < 10000 else 290 if alt < cruise_ft else 270
        fob = round(fob_kg - trip_kg * f)
        track.append(
            TrackPoint(
                (off_z + minute * 60) % DAY_S,
                round(lat, 5),
                round(lon, 5),
                alt,
                gs,
                fob,
                ias,
            )
        )
    return track


def _offline_gate(gate_ft: int, z: int, airport: str, runway: str, **more) -> Gate:
    """A gate on a FULL ILS approach, stable unless more says otherwise"""
    gate = Gate(
        approach=1,
        gate_ft=gate_ft,
        z=z,
        airport=airport,
        runway=runway,
        landing_conf="FULL",
        height_ft=gate_ft - 6,
        agl_ft=gate_ft - 4,
        ias_kt=133,
        vapp_kt=130,
        vls_kt=125,
        vs_fpm=-760,
        flap_lever=1.0,
        gear_down=True,
        gear_lever_down=True,
        bank_deg=1.5,
        gs_dev_dots=-0.2,
        loc_dev_dots=0.05,
    )
    for name, value in more.items():
        setattr(gate, name, value)
    gate.stable = stable(gate)
    return gate


def _offline_flight(
    date: str,
    dep: str,
    arr: str,
    out_z: int,
    block_min: int,
    air_min: int,
    fob_out: int,
    trip: int,
    used: int,
    touchdown: Touchdown,
    track: list[TrackPoint],
    gates: list[Gate],
    **more,
) -> Flight:
    off_z = out_z + 12 * 60
    touchdown.score = score(touchdown)
    return Flight(
        date=date,
        dep=dep,
        arr=arr,
        out_z=out_z,
        off_z=off_z,
        on_z=(off_z + air_min * 60) % DAY_S,
        in_z=(out_z + block_min * 60) % DAY_S,
        block_planned_kg=fob_out,
        trip_planned_kg=trip,
        taxi_planned_kg=200,
        fob_out_kg=fob_out,
        fob_off_kg=fob_out - 180,
        fob_on_kg=fob_out - 180 - used,
        fob_in_kg=fob_out - 250 - used,
        landing_weight_kg=58000,
        cost_index="20",
        zfw_kg=54000,
        zfwcg_mac=27.5,
        tow_kg=54000 + fob_out - 180,
        tocg_mac=28.1,
        pax=150,
        cargo_fwd_kg=1200,
        cargo_aft_kg=1800,
        to_flaps=1,
        v1=135,
        vr=138,
        v2=142,
        flex=55,
        trim="UP0.5",
        to_required_ft=6900,
        to_available_ft=13100,
        landing_conf="FULL",
        vls=124,
        autobrake="LO",
        autoland=False,
        go_arounds=0,
        anti_ice=False,
        max_gs_kt=440,
        touchdown=touchdown,
        track=track,
        gates=gates,
        **more,
    )


def _offline_flights() -> list[Flight]:
    return [
        _offline_flight(
            "2026-12-05",
            "LFLL",
            "LFPG",
            8 * 3600,
            85,
            62,
            6900,
            3200,
            3350,
            Touchdown(
                vs_fpm=140,
                g=1.18,
                bounces=0,
                lat=49.0,
                lon=2.5,
                icao="LFPG",
                runway="27R",
                past_threshold_ft=1250,
                off_centre_ft=4,
                float_s=4.2,
                crab=1.2,
                wind_dir=260,
                wind_kt=12,
                wind_head_kt=11.3,
                wind_cross_kt=-4.1,
            ),
            dep_runway="35R",
            sid="MOU3D",
            arr_runway="27R",
            star="MOPAR5W",
            approach="I27R",
            ap_off_ft=650,
            checklist=[
                {"list": "LINE-UP", "item": "T.O RWY", "status": "missed"},
                {"list": "TAXI", "item": "FLIGHT CONTROLS", "status": "unconfirmed"},
            ],
            flight_no="A123",
            cruise_fl=350,
            max_alt_ft=35000,
            alternate="LFOB",
            planned_nm=241,
            planned_tailwind_kt=12,
            flown_nm=255,
            dep_metar="LFLL 050730Z 34008KT CAVOK 04/M01 Q1024",
            arr_metar="LFPG 050930Z 26012KT 9999 BKN030 07/03 Q1019",
            track=_offline_track(
                (45.73, 5.08), (49.01, 2.55), 8 * 3600 + 12 * 60, 62, 35000, 6720, 3350
            ),
            gates=[
                _offline_gate(1000, 9 * 3600 + 13 * 60, "LFPG", "27R"),
                _offline_gate(
                    500, 9 * 3600 + 13 * 60 + 40, "LFPG", "27R", ias_kt=131, vs_fpm=-720
                ),
            ],
        ),
        _offline_flight(
            "2026-12-06",
            "LFPG",
            "EGLL",
            23 * 3600 + 30 * 60,
            75,
            50,
            5600,
            2700,
            2600,
            Touchdown(
                vs_fpm=310,
                g=1.42,
                bounces=1,
                lat=51.5,
                lon=-0.4,
                icao="EGLL",
                runway="27L",
                past_threshold_ft=1900,
                off_centre_ft=-14,
                float_s=7.5,
                crab=-4.5,
                wind_dir=220,
                wind_kt=18,
                wind_head_kt=11.6,
                wind_cross_kt=-13.8,
            ),
            dep_runway="09L",
            sid="OPALE5A",
            arr_runway="27L",
            star="BIG1E",
            approach="I27L",
            ap_off_ft=4200,
            checklist=[],
            flight_no="A124",
            cruise_fl=330,
            max_alt_ft=33000,
            alternate="EGKK",
            planned_nm=210,
            planned_tailwind_kt=-18,
            flown_nm=226,
            track=_offline_track(
                (49.01, 2.55),
                (51.47, -0.45),
                23 * 3600 + 42 * 60,
                50,
                33000,
                5420,
                2600,
            ),
            gates=[
                _offline_gate(1000, 31 * 60, "EGLL", "27L", ias_kt=138, vapp_kt=134),
                _offline_gate(
                    500,
                    31 * 60 + 38,
                    "EGLL",
                    "27L",
                    ias_kt=146,
                    vapp_kt=134,
                    bank_deg=-4,
                ),
            ],
        ),
        # Geneva 22, its approach along the lake, for the replay's terrain and water
        _offline_flight(
            "2026-12-07",
            "EGLL",
            "LSGG",
            9 * 3600,
            95,
            80,
            7400,
            3600,
            3700,
            Touchdown(
                vs_fpm=180,
                g=1.24,
                bounces=0,
                lat=46.24,
                lon=6.11,
                icao="LSGG",
                runway="22",
                past_threshold_ft=1450,
                off_centre_ft=-6,
                float_s=5.1,
                crab=2.0,
                wind_dir=230,
                wind_kt=9,
                wind_head_kt=8.9,
                wind_cross_kt=1.6,
            ),
            dep_runway="27R",
            sid="DET2J",
            arr_runway="22",
            star="BELUS2N",
            approach="I22",
            ap_off_ft=1200,
            checklist=[],
            flight_no="A125",
            cruise_fl=370,
            max_alt_ft=37000,
            alternate="LFLL",
            planned_nm=430,
            planned_tailwind_kt=8,
            flown_nm=448,
            dep_metar="EGLL 070830Z 24010KT 9999 SCT025 09/05 Q1015",
            arr_metar="LSGG 071030Z 23009KT CAVOK 06/M02 Q1021",
            track=_offline_track(
                (51.47, -0.45), (46.24, 6.11), 9 * 3600 + 14 * 60, 80, 37000, 7200, 3700
            ),
            gates=[
                _offline_gate(
                    1000, 10 * 3600 + 34 * 60, "LSGG", "22", ias_kt=139, vapp_kt=137
                ),
                _offline_gate(
                    500, 10 * 3600 + 34 * 60 + 40, "LSGG", "22", ias_kt=140, vapp_kt=137
                ),
            ],
        ),
        # Wick 13 on the coast, with a tailwind
        _offline_flight(
            "2026-12-08",
            "EGPH",
            "EGPC",
            14 * 3600,
            55,
            40,
            5200,
            1900,
            1950,
            Touchdown(
                vs_fpm=260,
                g=1.33,
                bounces=0,
                lat=58.455,
                lon=-3.085,
                icao="EGPC",
                runway="13",
                past_threshold_ft=2100,
                off_centre_ft=10,
                float_s=7.8,
                crab=2.5,
                wind_dir=280,
                wind_kt=14,
                wind_head_kt=-12.8,
                wind_cross_kt=5.7,
            ),
            dep_runway="24",
            sid="GOSA1C",
            arr_runway="13",
            star="",
            approach="R13",
            ap_off_ft=900,
            checklist=[],
            flight_no="A126",
            cruise_fl=210,
            max_alt_ft=21000,
            alternate="EGPE",
            planned_nm=185,
            planned_tailwind_kt=10,
            flown_nm=192,
            dep_metar="EGPH 081330Z 27012KT 9999 FEW030 06/01 Q1009",
            arr_metar="EGPC 081430Z 28014KT 9999 SCT028 05/00 Q1010",
            track=_offline_track(
                (55.95, -3.37),
                (58.455, -3.085),
                14 * 3600 + 10 * 60,
                40,
                21000,
                5000,
                1950,
            ),
            gates=[
                _offline_gate(
                    1000, 14 * 3600 + 49 * 60, "EGPC", "13", ias_kt=144, vapp_kt=142
                ),
                _offline_gate(
                    500, 14 * 3600 + 49 * 60 + 35, "EGPC", "13", ias_kt=145, vapp_kt=142
                ),
            ],
        ),
    ]
