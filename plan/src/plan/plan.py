import asyncio
from dataclasses import dataclass
import logging

from nicegui import background_tasks, run as ng_run

from .apt import APT
from .fms import FMS
from .rest import REST
from .udp import UDP
from .grib import LiveWinds
from .weather import LiveWeather, Weather
from .xplane import XPlanePaths
from .to.to import CG_DREF, WEIGHT_DREF, FlexVSpeeds, TOCalculator
from .touchdown import Touchdown, TouchdownMonitor

logger = logging.getLogger(__name__)

# Sampled at 20 Hz for the landing rate and g; "name,precision,hz"
ONGROUND_DREF = "sim/flightmodel/failures/onground_any,0,20"
VS_DREF = "sim/flightmodel/position/vh_ind_fpm,0,20"
G_DREF = "sim/flightmodel/forces/g_nrml,2,20"
AGL_DREF = "sim/flightmodel/position/y_agl,0"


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
    ):
        self._is_offline = is_offline
        self._fms = FMS(apt, paths)
        # MCDU input and display always go through REST
        self._rest = REST(host, on_drefs_changed=self.on_drefs_changed)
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
        self._weather = Weather(paths.real_weather)
        self._live_weather = LiveWeather()
        self._live_winds = LiveWinds()
        # Live METARs replace the sim's real weather for display and planning;
        # takeoff performance keeps the sim's, which is what the aircraft flies in
        self.live_weather = False
        self._plan = None
        self._to = TOCalculator(self._drefs, apt, self._weather)
        # Latest takeoff calculation, None until PERF has been calculated
        self.takeoff: FlexVSpeeds | None = None

        self._time_dref = "sim/time/zulu_time_sec,0"
        self._location_drefs = [
            "sim/flightmodel/position/latitude,5",
            "sim/flightmodel/position/longitude,5",
            "sim/flightmodel/position/elevation,1",
            "sim/flightmodel/position/theta,1",
            "sim/flightmodel/position/phi,1",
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
        # flap lever, 0 clean to 4 FULL
        self._vls_dref = "toliss_airbus/pfdoutputs/general/VLS_value,0"
        self._green_dot_dref = "toliss_airbus/pfdoutputs/general/VGreenDot_value,0"
        self._flap_lever_dref = "AirbusFBW/FlapRequestPos,0"
        self._update_time = update_time
        self._update_location = update_location
        self._on_touchdown = on_touchdown
        self._touchdown = TouchdownMonitor()
        self._touchdown_drefs = {ONGROUND_DREF, VS_DREF, G_DREF, AGL_DREF}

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

    def _check_touchdown(self):
        """Hand a finished landing to on_touchdown with the aircraft's track"""
        value = self._drefs.get_dref_value
        touchdown = self._touchdown.update(
            value(ONGROUND_DREF),
            value(VS_DREF),
            value(G_DREF),
            value(AGL_DREF) * 3.28084 if value(AGL_DREF) is not None else None,
            value("sim/flightmodel/position/latitude,5"),
            value("sim/flightmodel/position/longitude,5"),
        )
        if touchdown and self._on_touchdown:
            self._on_touchdown(touchdown, value("sim/flightmodel/position/psi,1"))

    async def _init(self):
        await self._rest._init()
        self._drefs.set_subscribed_drefs(
            self._location_drefs
            + [
                self._time_dref,
                self._weight_dref,
                self._flap3_dref,
                self._vls_dref,
                self._green_dot_dref,
                self._flap_lever_dref,
                CG_DREF,
                VS_DREF,
                G_DREF,
                AGL_DREF,
            ]
        )
        background_tasks.create(self._drefs.socket_client())

    async def load_plan(self, file_path: str):
        self._plan = await self._fms.get_plan(file_path)

    async def with_arrival(self, **arrival):
        """The current plan with other arrival fields and their procedures,
        leaving the current plan and its file as they are"""
        return await self._fms.with_arrival(self._plan, **arrival)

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
        return self._metars.get_forecast(self._plan.ADES)

    @property
    def _metars(self):
        return self._live_weather if self.live_weather else self._weather

    def refresh_live_weather(self, force: bool = False) -> bool:
        """Fetch live METARs and winds when due; False when there are no
        METARs to use"""
        self._live_weather.refresh(force)
        self._live_winds.refresh(force)
        return self._live_weather.ready

    @property
    def live_winds(self):
        """WindsAloft from NOMADS while live weather is on, else None"""
        return self._live_winds.winds if self.live_weather else None

    def forecast(self, icao: str):
        """Latest METAR for any airport, None when there is none"""
        return self._metars.get_forecast(icao)

    def metar_stations(self):
        """ICAO codes with METARs"""
        return self._metars.stations()

    @property
    def weather_dep(self):
        if not self._plan:
            return
        return self._metars.get_forecast(self._plan.ADEP)

    async def mcdu_init(self, cost=10, flt_number="A123", cruise_alt=350):
        logger.info("MCDU: Init")
        await self._rest.press_button("INIT")
        await self._rest.write_scratchpad(self._plan.ADEP + "/" + self._plan.ADES)
        await self._rest.press_button("1R")
        await self._rest.press_button("6R")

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
        dep_runway = self._plan.DEPRWY.replace("RW", "")
        logger.info(f"MCDU: Setting departure runway {dep_runway}")
        row_id = await self._rest.find_row_in_display(dep_runway)
        if row_id is not None:
            await self._rest.press_button(f"{row_id+1}L")
        else:
            logger.warning(f"Could not set departure runway `{dep_runway}`")

        sid = self._plan.SID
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
            self._plan.SIDTRANS
            and await self._select_transition(self._plan.SIDTRANS, "SID")
        ):
            await self._rest.press_button("2R")
        await self._rest.press_button("6R")

        # Setup dest
        await self._rest.press_button("6L")
        await self._rest.press_button("1R")

        # Approach
        # Plans to airports without procedures may have no arrival runway
        des_runway = self._plan.DESRWY.replace("RW", "RWY") if self._plan.DESRWY else None
        app = self._plan.APP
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
            star = self._plan.STAR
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

    async def mcdu_perf(
        self, to_flaps="1", runway_condition=0, packs=True, anti_ice=False
    ):
        logger.info("MCDU: Setting PERF")
        self.takeoff = None
        trim, cg_out_of_range = await self._to.calc_trim()
        if cg_out_of_range:
            logger.error(f"TO Invalid, CG outside the trim chart (trim {trim})")
            return
        dep_runway = self._plan.DEPRWY.replace("RW", "")
        flex_vspeeds = await self._to.calc_vspeeds_flex(
            self._plan.ADEP, dep_runway, to_flaps, runway_condition, packs, anti_ice
        )
        if flex_vspeeds is None:
            return
        flex_vspeeds.trim = trim
        self.takeoff = flex_vspeeds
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
        return self._drefs.get_dref_value(self._weight_dref)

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
        if lever is None or int(lever) != landing_lever or not vls:
            return None
        return vls

    @property
    def green_dot(self):
        """The aircraft's green dot speed, None until the sim sends it"""
        return self._drefs.get_dref_value(self._green_dot_dref) or None

    @property
    def location(self):
        if self._is_offline:
            return Location(
                latitude=46.2381, longitude=6.10895, elevation=15000, theta=0, phi=0, psi=0, groundspeed=240, indicated_ft=15000
            )

        latitude = self._drefs.get_dref_value("sim/flightmodel/position/latitude,5")
        longitude = self._drefs.get_dref_value("sim/flightmodel/position/longitude,5")
        elevation = self._drefs.get_dref_value("sim/flightmodel/position/elevation,1")

        theta = self._drefs.get_dref_value("sim/flightmodel/position/theta,1")
        phi = self._drefs.get_dref_value("sim/flightmodel/position/phi,1")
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
