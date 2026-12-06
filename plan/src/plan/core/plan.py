import asyncio
from dataclasses import dataclass
import logging

from nicegui import background_tasks, run as ng_run

from .apt import APT
from .fms import FMS
from . import offline
from .rest import REST
from .udp import UDP
from .weather import WeatherSource
from .xplane import XPlanePaths
from ..takeoff.to import CG_DREF, WEIGHT_DREF, FlexVSpeeds, TOCalculator
from ..touchdown.touchdown import Touchdown, TouchdownMonitor
from ..fuel.model import Tank, layout, tanks_from_sim

logger = logging.getLogger(__name__)

# Offline stand-ins: a typical A320neo takeoff weight, kg (MTOW 79,000),
# CG, % MAC, mid trim chart, and fuel on board, kg
OFFLINE_WEIGHT_KG = 65000
OFFLINE_CG_MAC = 28.0
OFFLINE_FUEL_KG = 5000
# Offline stand-in tanks: (lateral position m, capacity kg, fore and aft
# position m from the CG, negative forward) for the left outer and inner,
# centre, and right inner and outer tanks. Capacities are approximately the
# A320's; the positions are rough
OFFLINE_TANKS = (
    (-14.0, 691.0, 1.5),
    (-7.0, 5436.0, -0.3),
    (0.0, 6476.0, -1.0),
    (7.0, 5436.0, -0.3),
    (14.0, 691.0, 1.5),
)
# Offline stand-in metres per % MAC, not the A320's measured MAC
OFFLINE_M_PER_PCT = 0.042

# The tanks' total capacity, kg, each tank's share of it, lateral position,
# m, and count
TANK_CAPACITY_DREF = "sim/aircraft/weight/acf_m_fuel_tot"
TANK_RATIO_DREF = "sim/aircraft/overflow/acf_tank_rat"
TANK_X_DREF = "sim/aircraft/overflow/acf_tank_X"
TANK_COUNT_DREF = "sim/aircraft/overflow/acf_num_tanks"
TANK_Z_DREF = "sim/aircraft/overflow/acf_tank_Z"
# CG and zero fuel CG, m from the sim's reference
CG_Z_DREF = "sim/flightmodel2/misc/cg_offset_z,3"
ZFW_CG_Z_DREF = "sim/flightmodel2/misc/zfw_cg_offset_z,3"
# X-Plane's most fuel tanks; each tank's contents is subscribed as an array
# element
MAX_TANKS = 9
# ToLiss's own tank contents, kg, in the same tank order as m_fuel. Loading
# writes these: ToLiss keeps m_fuel in step with them and only takes part
# of a write to m_fuel itself, so they also give the fuel on board
TOLISS_TANKS_DREF = "toliss_airbus/fuelTankContent_kgs"
TOLISS_TANK_DREFS = [f"{TOLISS_TANKS_DREF}[{i}],0" for i in range(MAX_TANKS)]
TANK_CAPACITY_SUB = TANK_CAPACITY_DREF + ",0"
TANK_COUNT_SUB = TANK_COUNT_DREF + ",0"
# ToLiss passenger count and their spread front to back; written, they take
# effect with the SetWeightAndCG command
PAX_DREF = "AirbusFBW/NoPax"
PAX_DISTRIB_DREF = "AirbusFBW/PaxDistrib"
SET_WEIGHT_CG_CMD = "AirbusFBW/SetWeightAndCG"
PAX_SUB = PAX_DREF + ",0"
PAX_DISTRIB_SUB = PAX_DISTRIB_DREF + ",2"
# ToLiss hold cargo, kg, applied with SetWeightAndCG like the passengers
FWD_CARGO_DREF = "AirbusFBW/FwdCargo"
AFT_CARGO_DREF = "AirbusFBW/AftCargo"
FWD_CARGO_SUB = FWD_CARGO_DREF + ",0"
AFT_CARGO_SUB = AFT_CARGO_DREF + ",0"
# Ground services: ToLiss's chocks and external power, and whether a
# pushback tug is attached
CHOCKS_DREF = "AirbusFBW/Chocks"
CHOCKS_SUB = CHOCKS_DREF + ",2"
EXT_POWER_SUB = "AirbusFBW/EnableExternalPower,2"
PUSHBACK_SUB = "sim/aircraft/overflow/pushback_attached,0"
EXT_POWER_TOGGLE_CMD = "toliss_airbus/elec_ground_power/toggle"
# Ground service commands by name
GROUND_COMMANDS = {
    "jetway": "sim/ground_ops/jetway",
    "service": "sim/ground_ops/service_plane",
    "doors_open": "toliss_airbus/door_commands/all_to_mode_open",
    "doors_auto": "toliss_airbus/door_commands/all_to_mode_auto",
    "doors_close": "toliss_airbus/door_commands/all_to_mode_close",
    "pushback_auto": "toliss_airbus/iscsinterface/startPushBack",
    "pushback_straight": "sim/ground_ops/pushback_straight",
    "pushback_left": "sim/ground_ops/pushback_left",
    "pushback_right": "sim/ground_ops/pushback_right",
    "pushback_stop": "sim/ground_ops/pushback_stop",
    "deice_quick": "toliss_airbus/iscsinterface/quickDeice",
    "deice_animated": "toliss_airbus/iscsinterface/animatedDeice",
    "iscs": "toliss_airbus/iscs_open",
}
# Offline stand-in passengers, spread and hold cargo, kg
OFFLINE_PAX = 150
OFFLINE_PAX_DISTRIB = 0.5
OFFLINE_FWD_CARGO = 1000
OFFLINE_AFT_CARGO = 1500
# Offline stand-in ZFWCG, % MAC
OFFLINE_ZFWCG_MAC = 27.0
# The CG has to move this far, % MAC, to measure the MAC length from it
MAC_SAMPLE_PCT = 0.2
# MAC lengths outside this are taken as a bad measurement, m
MAC_RANGE_M = (1.0, 10.0)


class OfflineValues:
    """The sim's datarefs with the weight and CG mocked, for --offline"""

    def __init__(self, drefs):
        self._drefs = drefs

    def get_dref_value(self, dref):
        if isinstance(dref, list):
            return [self.get_dref_value(d) for d in dref]
        if dref == WEIGHT_DREF:
            return OFFLINE_WEIGHT_KG
        if dref == CG_DREF:
            return OFFLINE_CG_MAC
        return self._drefs.get_dref_value(dref)

# Sampled at 20 Hz for the landing measures; "name,precision,hz"
ONGROUND_DREF = "sim/flightmodel/failures/onground_any,2,20"
ALL_DOWN_DREF = "sim/flightmodel/failures/onground_all,0,20"
VS_DREF = "sim/flightmodel/position/vh_ind_fpm,0,20"
G_DREF = "sim/flightmodel2/misc/gforce_normal,2,20"
# Height above ground, m
AGL_DREF = "sim/flightmodel/position/y_agl,2,20"
# Pitch rate, deg/s and rad/s
Q_DREF = "sim/flightmodel/position/Q,2,20"
QRAD_DREF = "sim/flightmodel/position/Qrad,3,20"
PITCH_DREF = "sim/flightmodel/position/theta,1,20"
BANK_DREF = "sim/flightmodel/position/phi,1,20"


@dataclass
class Location:
    latitude: float
    longitude: float
    elevation: float
    theta: float
    phi: float
    psi: float
    # m/s
    groundspeed: float | None = None
    mag_psi: float | None = None
    # Captain's altimeter, ft, with its baro setting
    indicated_ft: float | None = None
    # Any wheel on the ground
    on_ground: bool = False

    @property
    def altitude_ft(self):
        """The altitude the pilot flies: the altimeter, or above sea level
        until the sim sends it"""
        if self.indicated_ft is not None:
            return self.indicated_ft
        return (self.elevation or 0) * 3.28084

    @property
    def variation(self):
        """Magnetic minus true heading, degrees; 0 until both are known"""
        if self.mag_psi is None or self.psi is None:
            return 0.0
        return (self.mag_psi - self.psi + 180) % 360 - 180


class Plan:
    def __init__(
        self,
        apt: APT,
        update_time: callable = None,
        update_location: callable = None,
        paths: XPlanePaths = XPlanePaths(),
        host: str = "localhost",
        rest_drefs: bool = False,
        is_offline: bool = False,
        on_touchdown: callable = None,
        rest_port: int = 8086,
    ):
        self._is_offline = is_offline
        self._fms = FMS(apt, paths)
        # MCDU input and display always go through REST
        self._rest = REST(host, on_drefs_changed=self.on_drefs_changed, port=rest_port)
        # X-Plane going silent on UDP means its REST IDs will change, so they
        # are fetched again before the next MCDU request
        self.udp = UDP(
            apt,
            host,
            on_drefs_changed=self.on_drefs_changed,
            on_offline=self._rest.invalidate,
        )
        # Subscribed datarefs come over UDP, or the REST websocket
        self._drefs = self._rest if rest_drefs else self.udp
        self.weather = WeatherSource(paths.real_weather)
        self._plan = None
        # Offline, a typical aircraft's weight and CG stand in for the sim's
        self._values = OfflineValues(self._drefs) if is_offline else self._drefs
        self._to = TOCalculator(self._values, apt, self.weather.sim)
        # Latest takeoff calculation, None until PERF has been calculated
        self.takeoff: FlexVSpeeds | None = None

        self._time_dref = "sim/time/zulu_time_sec,0"
        # Subscribed for other features, e.g. the checklist's conditions
        self._extra_drefs: list[str] = []
        # Key -> the subscribed key with a rate it is read through
        self._read_as: dict[str, str] = {}
        self._location_drefs = [
            "sim/flightmodel/position/latitude,5",
            "sim/flightmodel/position/longitude,5",
            "sim/flightmodel/position/elevation,1",
            PITCH_DREF,
            BANK_DREF,
            "sim/flightmodel/position/psi,1",
            "sim/flightmodel/position/groundspeed,1",
            "sim/flightmodel/position/mag_psi,1",
            "sim/cockpit2/gauges/indicators/altitude_ft_pilot,0",
            ONGROUND_DREF,
        ]
        # Gross weight, kg, for approach speeds
        self._weight_dref = WEIGHT_DREF
        # GPWS LDG FLAP 3 switch, non zero when landing in CONF 3
        self._flap3_dref = "AirbusFBW/GPWSSwitchArray[3],0"
        # The aircraft's own VLS for its current config, green dot, and the
        # flap lever, 0 clean to 1 FULL in quarters, as the flaps panel writes it
        self._vls_dref = "toliss_airbus/pfdoutputs/general/VLS_value,0"
        self._green_dot_dref = "toliss_airbus/pfdoutputs/general/VGreenDot_value,0"
        self._flap_lever_dref = "AirbusFBW/FlapLeverRatio,2"
        self._update_time = update_time
        self._update_location = update_location
        self._on_touchdown = on_touchdown
        self._touchdown = TouchdownMonitor()
        # The sim's fuel tanks, read once when first needed
        self._tanks: list[Tank] | None = None
        self._tanks_key = None
        # Offline stand-in chocks, external power and pushback
        self._offline_ground = {"chocks": True, "ext_power": True, "pushback": False}
        self._offline_payload = (
            OFFLINE_PAX, OFFLINE_PAX_DISTRIB, OFFLINE_FWD_CARGO, OFFLINE_AFT_CARGO
        )
        # Metres per % MAC once measured, and the CG it is measured from
        self._m_per_pct: float | None = None
        self._mac_sample: tuple[float, float] | None = None
        if is_offline:
            self._tanks = [
                Tank(i, x, capacity, z) for i, (x, capacity, z) in enumerate(OFFLINE_TANKS)
            ]
            fill = layout(self._tanks, OFFLINE_FUEL_KG)
            self._offline_fuel = [fill[t.index] for t in self._tanks]
        self._touchdown_drefs = {
            ONGROUND_DREF, ALL_DOWN_DREF, VS_DREF, G_DREF, AGL_DREF, Q_DREF, QRAD_DREF
        }

    def on_drefs_changed(self, drefs: dict[str, any]):
        for dref in drefs:
            if dref == self._time_dref:
                if self._update_time:
                    self._update_time()

            if dref in self._location_drefs:
                if self._update_location:
                    self._update_location()
        if self._touchdown_drefs.intersection(drefs):
            self._check_touchdown()
        if CG_DREF in drefs or CG_Z_DREF in drefs:
            self._measure_mac()

    def _measure_mac(self):
        """Metres per % MAC, from the CG moving in both m and % MAC as fuel
        changes; kept once measured"""
        mac = self._drefs.get_dref_value(CG_DREF)
        z = self._drefs.get_dref_value(CG_Z_DREF)
        if mac is None or z is None:
            return
        if self._mac_sample is None:
            self._mac_sample = (z, mac)
            return
        z0, mac0 = self._mac_sample
        if abs(mac - mac0) < MAC_SAMPLE_PCT:
            return
        m_per_pct = (z - z0) / (mac - mac0)
        self._mac_sample = (z, mac)
        if MAC_RANGE_M[0] <= abs(m_per_pct * 100) <= MAC_RANGE_M[1]:
            self._m_per_pct = m_per_pct
            logger.info(f"MAC length measured as {abs(m_per_pct * 100):.2f} m")
        else:
            logger.info(
                f"MAC: rejected {abs(m_per_pct * 100):.2f} m, CG {mac0}% -> {mac}% "
                f"MAC, {z0} -> {z} m"
            )

    def _check_touchdown(self):
        """Hand a finished landing to on_touchdown with the aircraft's track"""
        value = self._drefs.get_dref_value
        touchdown = self._touchdown.update(
            value(ONGROUND_DREF),
            value(ALL_DOWN_DREF),
            value(VS_DREF),
            value(G_DREF),
            value(AGL_DREF),
            value("sim/flightmodel/position/latitude,5"),
            value("sim/flightmodel/position/longitude,5"),
            pitch=value(PITCH_DREF),
            bank=value(BANK_DREF),
            groundspeed=value("sim/flightmodel/position/groundspeed,1"),
            q=value(Q_DREF),
            qrad=value(QRAD_DREF),
        )
        if touchdown and self._on_touchdown:
            self._on_touchdown(touchdown, value("sim/flightmodel/position/psi,1"))

    async def _init(self):
        await self._rest._init()
        self._drefs.set_subscribed_drefs(self._merged(
            self._location_drefs
            + [
                self._time_dref,
                self._weight_dref,
                self._flap3_dref,
                self._vls_dref,
                self._green_dot_dref,
                self._flap_lever_dref,
                CG_DREF,
                CG_Z_DREF,
                *self._extra_drefs,
                ZFW_CG_Z_DREF,
                TANK_CAPACITY_SUB,
                TANK_COUNT_SUB,
                PAX_SUB,
                PAX_DISTRIB_SUB,
                FWD_CARGO_SUB,
                AFT_CARGO_SUB,
                CHOCKS_SUB,
                EXT_POWER_SUB,
                PUSHBACK_SUB,
                VS_DREF,
                G_DREF,
                AGL_DREF,
                ALL_DOWN_DREF,
                Q_DREF,
                QRAD_DREF,
            ]
            + TOLISS_TANK_DREFS
        ))
        background_tasks.create(self._drefs.socket_client())

    def _merged(self, keys: list[str]) -> list[str]:
        """keys once each; a key also asked for with a rate, as
        "name,precision,hz", is subscribed only with it and read through it"""
        keys = list(dict.fromkeys(keys))
        with_rate = {k.rsplit(",", 1)[0]: k for k in keys if k.count(",") == 2}
        self._read_as = {k: with_rate[k] for k in keys if k in with_rate}
        return [k for k in keys if k not in with_rate]

    async def load_plan(self, file_path: str):
        self._plan = await self._fms.get_plan(file_path)

    async def with_fields(self, base, **fields):
        """A copy of base, the current plan or a copy of it, with other
        departure or arrival fields and their procedures; the current plan and
        its file stay as they are"""
        return await self._fms.with_fields(base, **fields)

    async def get_plan(self, file_path: str):
        """A plan with its procedures, without making it the current one"""
        return await self._fms.get_plan(file_path)

    async def plan_from_text(self, text: str):
        """An unsaved plan from .fms text, with its procedures"""
        return await self._fms.plan_from_text(text)

    @property
    def current(self):
        return self._plan

    @property
    def cruise(self):
        if not self._plan:
            return

        max_alt = 0
        for waypoint in self._plan.waypoints:
            wpt_alt = float(waypoint.altitude)
            if wpt_alt > max_alt:
                max_alt = wpt_alt

        return int(max_alt / 100)

    @property
    def plans(self):
        return self._fms.plans

    @property
    def weather_des(self):
        if not self._plan:
            return
        return self.weather.forecast(self._plan.ADES)

    @property
    def live_weather(self) -> bool:
        return self.weather.live

    @live_weather.setter
    def live_weather(self, live: bool):
        self.weather.live = live

    def refresh_live_weather(self, force: bool = False) -> bool:
        return self.weather.refresh(force)

    def forecast(self, icao: str):
        return self.weather.forecast(icao)

    def metar_stations(self):
        return self.weather.stations()

    @property
    def weather_dep(self):
        if not self._plan:
            return
        return self.weather.forecast(self._plan.ADEP)

    async def mcdu_init(
        self, cost=10, flt_number="A123", cruise_alt=350, plan=None, alternate=None
    ):
        """Fill INIT and the flight plan's procedures; plan, when given, is a
        copy of the current plan with another departure or arrival, and
        alternate the ICAO entered as ALTN"""
        plan = plan or self._plan
        logger.info("MCDU: Init")
        await self._rest.press_button("INIT")
        await self._rest.write_scratchpad(plan.ADEP + "/" + plan.ADES)
        await self._rest.press_button("1R")
        await self._rest.press_button("6R")
        if alternate:
            logger.info(f"MCDU: Alternate {alternate}")
            await self._rest.write_scratchpad(alternate)
            await self._rest.press_button("2L")

        # Misc
        await self._rest.write_scratchpad(flt_number)
        await self._rest.press_button("3L")
        await self._rest.write_scratchpad(str(cost))
        await self._rest.press_button("5L")
        await self._rest.write_scratchpad(str(cruise_alt))
        await self._rest.press_button("6L")

        # IRS Init
        logger.info("MCDU: IRS Init")
        await self._rest.press_button("3R")
        await self._rest.press_button("6L")

        # Wind Req
        logger.info("MCDU: Wind request")
        await self._rest.press_button("4R")
        await self._rest.press_button("3R")
        await self._rest.press_button("6L")

        # Setup dep
        await self._rest.press_button("FPLN")
        await self._rest.press_button("1L")
        await asyncio.sleep(0.2)
        await self._rest.press_button("1L")
        dep_runway = plan.DEPRWY.replace("RW", "")
        logger.info(f"MCDU: Setting departure runway {dep_runway}")
        row_id = await self._rest.find_row_in_display(dep_runway)
        if row_id is not None:
            await self._rest.press_button(f"{row_id+1}L")
        else:
            logger.warning(f"Could not set departure runway `{dep_runway}`")

        sid = plan.SID
        if sid is None:
            sid = "NO SID"
        logger.info(f"MCDU: Setting departure SID {sid}")
        row_id = await self._rest.find_row_in_display(sid)
        if row_id is not None:
            await self._rest.press_button(f"{row_id+1}L")
        else:
            logger.warning(f"Could not set departure SID `{sid}`")

        # The first TRANS entry, at 2R, is NO TRANS
        if not (
            plan.SIDTRANS
            and await self._select_transition(plan.SIDTRANS, "SID")
        ):
            await self._rest.press_button("2R")
        await self._rest.press_button("6R")

        # Setup dest
        await self._rest.press_button("6L")
        await self._rest.press_button("1R")

        # Approach
        # Plans to airports without procedures may have no arrival runway
        des_runway = plan.DESRWY.replace("RW", "RWY") if plan.DESRWY else None
        app = plan.APP
        if app:
            logger.info(f"MCDU: Setting arrival approach {app}")
            # Only a type letter in front of a runway is spelt out, e.g.
            # R24RY -> RNV24RY; circling names such as LOCA stay as they are
            prefixes = {"L": "LOC", "I": "ILS", "G": "IGS", "R": "RNV"}
            if app[:1] in prefixes and app[1:2].isdigit():
                app = prefixes[app[0]] + app[1:]
            row_id = await self._rest.find_row_in_display(app)
            if row_id is not None:
                await self._rest.press_button(f"{row_id+1}L")
            else:
                # Try dashed variant
                if (
                    app.endswith("X") or app.endswith("Y") or app.endswith("Z")
                ) and "-" not in app:
                    app = app[:-1] + "-" + app[-1]
                    logger.info(f"MCDU: Trying dashed variant of APP `{app}`")
                    row_id = await self._rest.find_row_in_display(app, direction="DOWN")
                    if row_id is not None:
                        await self._rest.press_button(f"{row_id+1}L")
                    else:
                        logger.warning(f"Could not set departure APP `{app}`")
                else:
                    logger.warning(f"Could not set departure APP `{app}`")

            # Star
            star = plan.STAR
            if star:
                logger.info(f"MCDU: Setting arrival STAR {star}")
                row_id = await self._rest.find_row_in_display(star)
                if row_id is not None:
                    await self._rest.press_button(f"{row_id+1}L")
                else:
                    logger.warning(f"Could not set departure STAR `{star}`")
            else:
                logger.info("No STAR")

        # No procedures but we do have a destination runway
        elif des_runway:
            logger.info(f"MCDU: No procedures, setting dest runway {des_runway}")
            if row_id is not None:
                await self._rest.press_button(f"{row_id+1}L")
            # Set no STAR
            row_id = await self._rest.find_row_in_display("NO STAR")
            if row_id is not None:
                await self._rest.press_button(f"{row_id+1}L")

        else:
            logger.warning("MCDU: No Desintation")

        await asyncio.sleep(0.2)
        await self._rest.press_button("6R")

        # Tidy default discontinuity
        row_id = await self._rest.find_row_in_display(
            "DISCON", color="w", secondary="g"
        )
        if row_id is not None:
            manual_id = await self._rest.find_row_in_display(
                "MANUAL", color="g", iterate=False
            )
            if manual_id is None:
                logger.info("MCDU: Removing discontinuity")
                await self._rest.press_button("CLR")
                await self._rest.press_button(f"{row_id+1}L")
                await self._rest.press_button("6R")
            else:
                logger.info("Not removing discontinuity, part of manual")

    async def _select_transition(self, transition: str, kind: str) -> bool:
        """Pick a SID enroute transition from the TRANS column on the right"""
        logger.info(f"MCDU: Setting {kind} transition {transition}")
        row_id = await self._rest.find_row_in_display(transition, side="R")
        if row_id is None:
            logger.warning(f"Could not set {kind} transition `{transition}`")
            return False
        await self._rest.press_button(f"{row_id+1}R")
        return True

    async def calc_takeoff(
        self, icao, runway, to_flaps="1", runway_condition=0, packs=True, anti_ice=False
    ) -> FlexVSpeeds | None:
        """Takeoff speeds, flex and trim for runway (RW27 or 27) at icao, kept
        as self.takeoff; None, logged, without the weight, CG, weather or
        runway it needs"""
        self.takeoff = None
        if self._values.get_dref_value(WEIGHT_DREF) is None:
            logger.error("TO Invalid, no weight from the sim")
            return None
        trim, cg_out_of_range = await self._to.calc_trim()
        if cg_out_of_range:
            logger.error(f"TO Invalid, CG outside the trim chart (trim {trim})")
            return None
        flex_vspeeds = await self._to.calc_vspeeds_flex(
            icao, runway.replace("RW", ""), to_flaps, runway_condition, packs, anti_ice
        )
        if flex_vspeeds is None:
            return None
        flex_vspeeds.trim = trim
        flex_vspeeds.flaps = int(to_flaps)
        self.takeoff = flex_vspeeds
        return flex_vspeeds

    async def takeoff_runway(self, icao, runway) -> FlexVSpeeds | None:
        """The runway (RW27 or 27) and its wind for the takeoff drawing when
        the speeds can't be calculated"""
        return await self._to.runway_only(icao, runway.replace("RW", ""))

    async def mcdu_perf(
        self, to_flaps="1", runway_condition=0, packs=True, anti_ice=False, plan=None
    ):
        """Calculate the takeoff for plan's departure runway, the current
        plan's when not given, and write it into the MCDU PERF page"""
        plan = plan or self._plan
        logger.info("MCDU: Setting PERF")
        flex_vspeeds = await self.calc_takeoff(
            plan.ADEP, plan.DEPRWY, to_flaps, runway_condition, packs, anti_ice
        )
        if flex_vspeeds is None:
            return
        trim = flex_vspeeds.trim
        if flex_vspeeds.invalid:
            if flex_vspeeds.v1 == -1:
                logger.error(
                    "TO Invalid, no V1 of 100kts or more allows a stop on the runway even with TOGA"
                )
            else:
                logger.error(
                    f"TO Invalid, required runway {flex_vspeeds.requiredRunway}ft > {flex_vspeeds.availRunway}ft"
                )
            return
        log_type = logger.info if flex_vspeeds.flex else logger.warning
        log_type(
            f"TO Params: V1 {flex_vspeeds.v1} VR {flex_vspeeds.vr} V2 {flex_vspeeds.v2} Flex Temp: {flex_vspeeds.flex} Trim {trim}"
        )
        if not flex_vspeeds.flex:
            logger.info(
                f"TO Params: Required runway {flex_vspeeds.requiredRunway}ft (available {flex_vspeeds.availRunway}ft)"
            )
        await self._rest.press_button("PERF")
        await self._rest.write_scratchpad(f"{to_flaps}/{trim}")
        await self._rest.press_button("3R")
        if flex_vspeeds.flex:
            await self._rest.write_scratchpad(str(flex_vspeeds.flex))
            await self._rest.press_button("4R")

        # V1, VR and V2 sit on the left of the PERF TAKE OFF page
        for lsk, speed in (
            ("1L", flex_vspeeds.v1),
            ("2L", flex_vspeeds.vr),
            ("3L", flex_vspeeds.v2),
        ):
            await self._rest.write_scratchpad(str(speed))
            await self._rest.press_button(lsk)

    async def mcdu_fpln(self):
        await self._rest.press_button("FPLN")

    @property
    def time(self):
        seconds = self._drefs.get_dref_value("sim/time/zulu_time_sec,0")
        return seconds

    @property
    def weight_kg(self):
        """Gross weight, kg, None until the sim sends it"""
        return self._values.get_dref_value(self._weight_dref)

    @property
    def fuel_kg(self):
        """Fuel on board, kg, the ToLiss tanks' total; None until the sim
        sends them"""
        if self._is_offline:
            return sum(self._offline_fuel)
        contents = self._drefs.get_dref_value(TOLISS_TANK_DREFS)
        if all(c is None for c in contents):
            return None
        return sum(c or 0 for c in contents)

    @property
    def zfw_kg(self):
        """Zero fuel weight, kg: gross weight less fuel, None until the sim
        sends both; offline, the stand-in weight less the stand-in fuel"""
        if self._is_offline:
            return OFFLINE_WEIGHT_KG - OFFLINE_FUEL_KG
        weight, fuel = self.weight_kg, self.fuel_kg
        if weight is None or fuel is None:
            return None
        return weight - fuel

    def add_subscriptions(self, drefs: list[str]):
        """Subscribe these "name,precision" keys too; call before the sim
        connection starts"""
        self._extra_drefs += [d for d in drefs if d not in self._extra_drefs]

    def dref_value(self, dref: str):
        """A subscribed dataref's value by its key, None until the sim sends it"""
        return self._drefs.get_dref_value(self._read_as.get(dref, dref))

    @property
    def cg_mac(self):
        """The aircraft's CG with its fuel, % MAC, None until the sim sends it"""
        return self._values.get_dref_value(CG_DREF)

    def _to_mac(self, z):
        """% MAC of a position z, m, from the CG's; None until the MAC length
        is measured"""
        mac = self._drefs.get_dref_value(CG_DREF)
        cg_z = self._drefs.get_dref_value(CG_Z_DREF)
        if None in (mac, cg_z, z) or not self._m_per_pct:
            return None
        return mac + (z - cg_z) / self._m_per_pct

    @property
    def zfwcg_mac(self):
        """Zero fuel CG, % MAC; None until the MAC length is measured, as
        loading or unloading fuel does. Offline a stand-in"""
        if self._is_offline:
            return OFFLINE_ZFWCG_MAC
        return self._to_mac(self._drefs.get_dref_value(ZFW_CG_Z_DREF))

    def cg_preview(self, contents: list[float], wanted: dict[int, float]):
        """Estimated CG, % MAC, once the tanks hold wanted (index -> kg)
        instead of contents; None until the MAC length is measured. Offline
        from the stand-in tanks, the CG at 0 m and OFFLINE_M_PER_PCT"""
        weight = self.weight_kg
        cg_z = 0.0 if self._is_offline else self._drefs.get_dref_value(CG_Z_DREF)
        if weight is None or cg_z is None or not self._tanks:
            return None
        z = {t.index: t.z for t in self._tanks}
        changes = {
            i: kg - (contents[i] if i < len(contents) else 0) for i, kg in wanted.items()
        }
        moment = weight * cg_z + sum(kg * z.get(i, 0.0) for i, kg in changes.items())
        new_weight = weight + sum(changes.values())
        if new_weight <= 0:
            return None
        if self._is_offline:
            return self.cg_mac + moment / new_weight / OFFLINE_M_PER_PCT
        return self._to_mac(moment / new_weight)

    @property
    def on_ground(self) -> bool:
        """Any wheel on the ground; offline, as PLAN_OFFLINE_AT places it"""
        if self._is_offline:
            return offline.mode() == offline.GATE
        return bool(self._drefs.get_dref_value(ONGROUND_DREF))

    async def fuel_tanks(self) -> tuple[list[Tank], list[float]] | None:
        """The tanks that hold fuel and every tank's fuel, kg, or offline
        stand-ins; None until the sim sends them. The layout is the
        aircraft's, so it is read over REST, again only when the subscribed
        capacity or tank count changes"""
        if self._is_offline:
            return self._tanks, list(self._offline_fuel)
        value = self._drefs.get_dref_value
        capacity, count = value(TANK_CAPACITY_SUB), value(TANK_COUNT_SUB)
        if capacity is None or count is None:
            return None
        layout_key = (capacity, count)
        if self._tanks is None or layout_key != self._tanks_key:
            ratios = await self._rest.get_dataref(TANK_RATIO_DREF)
            if not ratios:
                return None
            xs = await self._rest.get_dataref(TANK_X_DREF)
            zs = await self._rest.get_dataref(TANK_Z_DREF)
            self._tanks = tanks_from_sim(capacity, ratios, xs or [], int(count), zs or [])
            self._tanks_key = layout_key
        contents = [c or 0 for c in value(TOLISS_TANK_DREFS)]
        return self._tanks, contents

    async def payload(self) -> tuple[float, float, float, float] | None:
        """(passengers, their spread front to back, forward and aft hold
        cargo) from ToLiss, offline stand-ins; None until the sim sends them"""
        if self._is_offline:
            return self._offline_payload
        values = self._drefs.get_dref_value(
            [PAX_SUB, PAX_DISTRIB_SUB, FWD_CARGO_SUB, AFT_CARGO_SUB]
        )
        if None in values:
            return None
        # Logged to check the units and limits against ToLiss's loading page
        logger.info(
            "Payload: passengers {}, distribution {}, forward cargo {}, aft cargo {}".format(
                *values
            )
        )
        return tuple(values)

    async def set_payload(self, count: int, distrib: float, fwd: float, aft: float) -> bool:
        """Board count passengers spread by distrib and load fwd and aft
        cargo, then have ToLiss apply them to its weight and CG; only on the
        ground"""
        if not self.on_ground:
            logger.warning("Payload not changed in the air")
            return False
        if self._is_offline:
            self._offline_payload = (count, distrib, fwd, aft)
            return True
        for dref, value in (
            (PAX_DREF, count),
            (PAX_DISTRIB_DREF, distrib),
            (FWD_CARGO_DREF, fwd),
            (AFT_CARGO_DREF, aft),
        ):
            await self._rest.set_dataref(dref, float(value))
        await self._rest.execute_command(SET_WEIGHT_CG_CMD)
        logger.info(
            f"Payload set to passengers {count}, distribution {distrib}, "
            f"forward cargo {fwd}, aft cargo {aft}"
        )
        return True

    @property
    def ground_state(self) -> dict[str, bool | None]:
        """Chocks in, external power on and a pushback tug attached; None
        until the sim sends each"""
        if self._is_offline:
            return dict(self._offline_ground)
        value = self._drefs.get_dref_value
        return {
            name: None if v is None else bool(v)
            for name, v in (
                ("chocks", value(CHOCKS_SUB)),
                ("ext_power", value(EXT_POWER_SUB)),
                ("pushback", value(PUSHBACK_SUB)),
            )
        }

    async def set_chocks(self, on: bool):
        if self._is_offline:
            self._offline_ground["chocks"] = on
            return
        await self._rest.set_dataref(CHOCKS_DREF, int(on))
        logger.info(f"Chocks {'in' if on else 'removed'}")

    async def toggle_ext_power(self):
        if self._is_offline:
            self._offline_ground["ext_power"] = not self._offline_ground["ext_power"]
            return
        await self._rest.execute_command(EXT_POWER_TOGGLE_CMD)
        logger.info("External power toggled")

    async def ground_command(self, name: str):
        """Run one of GROUND_COMMANDS; offline only logged"""
        command = GROUND_COMMANDS[name]
        logger.info(f"Ground services: {command}")
        if self._is_offline:
            if name.startswith("pushback"):
                self._offline_ground["pushback"] = name != "pushback_stop"
            return
        await self._rest.execute_command(command)

    async def set_fuel(self, contents: dict[int, float]) -> bool:
        """Write each tank's fuel, kg, by index; only on the ground"""
        if not self.on_ground:
            logger.warning("Fuel not changed in the air")
            return False
        if self._is_offline:
            for index, kg in contents.items():
                self._offline_fuel[index] = kg
            return True
        for index, kg in contents.items():
            await self._rest.set_dataref(f"{TOLISS_TANKS_DREF}[{index}]", round(kg, 1))
        logger.info(f"Fuel set to {sum(contents.values()):.0f} kg")
        return True

    @property
    def landing_conf(self):
        """Landing config for VLS: "3" with LDG FLAP 3 on, else FULL"""
        return "3" if self._drefs.get_dref_value(self._flap3_dref) else "FULL"

    @property
    def landing_vls(self):
        """The aircraft's VLS once the flap lever is in the landing config,
        None before then or until the sim sends it"""
        lever = self._drefs.get_dref_value(self._flap_lever_dref)
        landing_lever = 3 if self.landing_conf == "3" else 4
        vls = self._drefs.get_dref_value(self._vls_dref)
        if lever is None or round(lever * 4) != landing_lever or not vls:
            return None
        return vls

    @property
    def green_dot(self):
        """The aircraft's green dot speed, None until the sim sends it"""
        return self._drefs.get_dref_value(self._green_dot_dref) or None

    def _offline_location(self):
        """The mock aircraft on the current plan, placed by PLAN_OFFLINE_AT"""
        waypoints = self._plan.waypoints if self._plan else []
        points = [(w.latitude, w.longitude) for w in waypoints]
        elevations = [w.altitude or 0 for w in waypoints[:1] + waypoints[-1:]]
        pos = offline.position(points, *elevations)
        return Location(
            latitude=pos.latitude,
            longitude=pos.longitude,
            elevation=pos.altitude_ft / 3.28084,
            theta=0,
            phi=0,
            psi=pos.track,
            groundspeed=pos.groundspeed_kt / 1.943844,
            mag_psi=pos.track,
            indicated_ft=pos.altitude_ft,
            on_ground=pos.on_ground,
        )

    @property
    def location(self):
        if self._is_offline:
            return self._offline_location()

        latitude = self._drefs.get_dref_value("sim/flightmodel/position/latitude,5")
        longitude = self._drefs.get_dref_value("sim/flightmodel/position/longitude,5")
        elevation = self._drefs.get_dref_value("sim/flightmodel/position/elevation,1")

        theta = self._drefs.get_dref_value(PITCH_DREF)
        phi = self._drefs.get_dref_value(BANK_DREF)
        psi = self._drefs.get_dref_value("sim/flightmodel/position/psi,1")
        groundspeed = self._drefs.get_dref_value("sim/flightmodel/position/groundspeed,1")
        mag_psi = self._drefs.get_dref_value("sim/flightmodel/position/mag_psi,1")
        indicated = self._drefs.get_dref_value(
            "sim/cockpit2/gauges/indicators/altitude_ft_pilot,0"
        )

        return Location(
            latitude=latitude,
            longitude=longitude,
            elevation=elevation,
            theta=theta or 0,
            phi=phi or 0,
            psi=psi or 0,
            groundspeed=groundspeed,
            mag_psi=mag_psi,
            indicated_ft=indicated,
            on_ground=bool(
                self._drefs.get_dref_value(ONGROUND_DREF)
            ),
        )

    async def shutdown(self):
        logger.info("Plan: Shutdown")
        await self._rest.shutdown()
        await self.udp.shutdown()
