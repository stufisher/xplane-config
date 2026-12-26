import asyncio
import logging
from datetime import date
from datetime import datetime
from datetime import time
from datetime import timedelta
from datetime import timezone
from typing import Callable

from nicegui import background_tasks

from ..fuel import drefs as fuel_drefs
from ..fuel.loading import Loading
from ..ground import drefs as ground_drefs
from ..ground.services import GroundServices
from ..takeoff.to import CG_DREF
from ..takeoff.to import WEIGHT_DREF
from ..takeoff.to import FlexVSpeeds
from ..takeoff.to import TOCalculator
from ..touchdown import drefs as touchdown_drefs
from ..touchdown import replay_drefs
from ..touchdown.replay import LandingRecorder
from ..touchdown.replay import LandingRecording
from ..touchdown.touchdown import Touchdown
from ..touchdown.touchdown import TouchdownMonitor
from . import location
from .apt import APT
from .fms import FMS
from .fms import FMSPlan
from .fms import Waypoint
from .fms import airport_position
from .location import Location
from .rest import REST
from .udp import UDP
from .weather import WeatherSource
from .xplane import XPlanePaths

logger = logging.getLogger(__name__)

TIME_DREF = "sim/time/zulu_time_sec,0"
LOCAL_DATE_DREF = "sim/time/local_date_days,0"
LOCAL_TIME_DREF = "sim/time/local_time_sec,0"
HALF_DAY_S = 43200
# GPWS LDG FLAP 3 switch, non zero when landing in CONF 3
FLAP3_DREF = "AirbusFBW/GPWSSwitchArray[3],0"
# The aircraft's own VLS for its current config, green dot, and the flap
# lever, 0 clean to 1 FULL in quarters, as the flaps panel writes it
VLS_DREF = "toliss_airbus/pfdoutputs/general/VLS_value,0"
GREEN_DOT_DREF = "toliss_airbus/pfdoutputs/general/VGreenDot_value,0"
FLAP_LEVER_DREF = "AirbusFBW/FlapLeverRatio,2"
# Subscribed for Plan's own reads
SUBSCRIPTIONS = [
    TIME_DREF,
    LOCAL_DATE_DREF,
    LOCAL_TIME_DREF,
    WEIGHT_DREF,
    CG_DREF,
    FLAP3_DREF,
    VLS_DREF,
    GREEN_DOT_DREF,
    FLAP_LEVER_DREF,
]


class Plan:
    def __init__(
        self,
        apt: APT,
        update_time: Callable[[], None] | None = None,
        update_location: Callable[[], None] | None = None,
        paths: XPlanePaths = XPlanePaths(),
        host: str = "localhost",
        rest_drefs: bool = False,
        is_offline: bool = False,
        on_touchdown: Callable[[Touchdown, float | None], None] | None = None,
        rest_port: int = 8086,
        on_landing_recorded: Callable[[LandingRecording], None] | None = None,
    ):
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
        self.weather = WeatherSource(paths.real_weather, lambda: self.zulu_now)
        self._plan = None
        # Offline, a typical aircraft stands in for the sim
        self._is_offline = is_offline
        self.ground = GroundServices.create(is_offline, self._drefs, self._rest)
        self.loading = Loading.create(
            is_offline, self._drefs, self._rest, lambda: self.on_ground
        )
        self._to = TOCalculator(self.loading.values, apt, self.weather.sim)
        # Latest takeoff calculation, None until PERF has been calculated
        self.takeoff: FlexVSpeeds | None = None
        # Takeoff calculation last written into the MCDU, None until every key
        # press of it was accepted
        self.takeoff_sent: FlexVSpeeds | None = None

        # Subscribed for other features, e.g. the checklist's conditions
        self._extra_drefs: list[str] = []
        # Key -> the subscribed key with a rate it is read through
        self._read_as: dict[str, str] = {}
        self._update_time = update_time
        self._update_location = update_location
        self._on_touchdown = on_touchdown
        self._touchdown = TouchdownMonitor()
        # Each landing's 10 Hz samples for the replay, handed to on_landing_recorded
        self.landing_recorder = LandingRecorder()
        self._on_landing_recorded = on_landing_recorded

    def on_drefs_changed(self, drefs: dict[str, float]):
        for dref in drefs:
            if dref == TIME_DREF:
                if self._update_time:
                    self._update_time()

            if dref in location.SUBSCRIPTIONS:
                if self._update_location:
                    self._update_location()
        if touchdown_drefs.TRIGGERS.intersection(drefs):
            self._check_touchdown()
        if touchdown_drefs.TRIGGERS.intersection(
            drefs
        ) or replay_drefs.TRIGGERS.intersection(drefs):
            self._record_landing()
        self.loading.on_drefs_changed(drefs)

    def _check_touchdown(self):
        """Hand a finished landing to on_touchdown with the aircraft's track"""
        value = self._drefs.get_dref_value
        touchdown = self._touchdown.update(
            value(touchdown_drefs.ONGROUND_DREF),
            value(touchdown_drefs.ALL_DOWN_DREF),
            value(touchdown_drefs.VS_DREF),
            value(touchdown_drefs.G_DREF),
            value(touchdown_drefs.AGL_DREF),
            value(location.LAT_DREF),
            value(location.LON_DREF),
            pitch=value(touchdown_drefs.PITCH_DREF),
            bank=value(touchdown_drefs.BANK_DREF),
            groundspeed=value(location.GROUNDSPEED_DREF),
            q=value(touchdown_drefs.Q_DREF),
            qrad=value(touchdown_drefs.QRAD_DREF),
            heading=value(touchdown_drefs.HEADING_DREF),
            track=value(touchdown_drefs.TRACK_DREF),
            wind_dir=self._wind_true(),
            wind_kt=value(touchdown_drefs.WIND_KT_DREF),
        )
        if touchdown and self._on_touchdown:
            self._on_touchdown(touchdown, value(location.HEADING_DREF))

    def _record_landing(self):
        recording = self.landing_recorder.update(self.dref_value)
        if recording and self._on_landing_recorded:
            self._on_landing_recorded(recording)

    def _wind_true(self) -> float | None:
        """The wind's magnetic direction turned true by the heading's
        magnetic variation"""
        value = self._drefs.get_dref_value
        wind = value(touchdown_drefs.WIND_DIR_DREF)
        psi, mag_psi = (
            value(touchdown_drefs.HEADING_DREF),
            value(location.MAG_HEADING_DREF),
        )
        if None in (wind, psi, mag_psi):
            return None
        return (wind + psi - mag_psi) % 360

    async def _init(self):
        await self._rest._init()
        self._drefs.set_subscribed_drefs(
            self._merged(
                SUBSCRIPTIONS
                + location.SUBSCRIPTIONS
                + fuel_drefs.SUBSCRIPTIONS
                + ground_drefs.SUBSCRIPTIONS
                + touchdown_drefs.SUBSCRIPTIONS
                + replay_drefs.SUBSCRIPTIONS
                + self._extra_drefs
            )
        )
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

    async def use_local_plan(self, icao: str, runway: str | None):
        """Make a local flight from runway (RW27) at icao the current plan"""
        self._plan = await self._fms.local_plan(icao, runway)

    async def with_fields(self, base: FMSPlan, **fields: str | None) -> FMSPlan:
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
        if not self._plan or not self._plan.ADES:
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
        self,
        cost: int | str = 10,
        flt_number: str = "A123",
        cruise_alt: int | str = 350,
        plan: FMSPlan | None = None,
        alternate: str | None = None,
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
            await self._rest.press_button(f"{row_id + 1}L")
        else:
            logger.warning(f"Could not set departure runway `{dep_runway}`")

        sid = plan.SID
        if sid is None:
            sid = "NO SID"
        logger.info(f"MCDU: Setting departure SID {sid}")
        row_id = await self._rest.find_row_in_display(sid)
        if row_id is not None:
            await self._rest.press_button(f"{row_id + 1}L")
        else:
            logger.warning(f"Could not set departure SID `{sid}`")

        # The first TRANS entry, at 2R, is NO TRANS
        if not (plan.SIDTRANS and await self._select_transition(plan.SIDTRANS, "SID")):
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
                await self._rest.press_button(f"{row_id + 1}L")
            else:
                # Try dashed variant
                if (
                    app.endswith("X") or app.endswith("Y") or app.endswith("Z")
                ) and "-" not in app:
                    app = app[:-1] + "-" + app[-1]
                    logger.info(f"MCDU: Trying dashed variant of APP `{app}`")
                    row_id = await self._rest.find_row_in_display(app, direction="DOWN")
                    if row_id is not None:
                        await self._rest.press_button(f"{row_id + 1}L")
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
                    await self._rest.press_button(f"{row_id + 1}L")
                else:
                    logger.warning(f"Could not set departure STAR `{star}`")
            else:
                logger.info("No STAR")

        # No procedures but we do have a destination runway
        elif des_runway:
            logger.info(f"MCDU: No procedures, setting dest runway {des_runway}")
            if row_id is not None:
                await self._rest.press_button(f"{row_id + 1}L")
            # Set no STAR
            row_id = await self._rest.find_row_in_display("NO STAR")
            if row_id is not None:
                await self._rest.press_button(f"{row_id + 1}L")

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
                await self._rest.press_button(f"{row_id + 1}L")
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
        await self._rest.press_button(f"{row_id + 1}R")
        return True

    async def calc_takeoff(
        self,
        icao: str,
        runway: str,
        to_flaps: str = "1",
        runway_condition: int = 0,
        packs: bool = True,
        anti_ice: bool = False,
    ) -> FlexVSpeeds | None:
        """Takeoff speeds, flex and trim for runway (RW27 or 27) at icao, kept
        as self.takeoff; None, logged, without the weight, CG, weather or
        runway it needs"""
        self.takeoff = None
        if self.weight_kg is None:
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

    async def takeoff_runway(self, icao: str, runway: str) -> FlexVSpeeds | None:
        """The runway (RW27 or 27) and its wind for the takeoff drawing when
        the speeds can't be calculated"""
        return await self._to.runway_only(icao, runway.replace("RW", ""))

    async def mcdu_perf(
        self,
        to_flaps: str = "1",
        runway_condition: int = 0,
        packs: bool = True,
        anti_ice: bool = False,
        plan: FMSPlan | None = None,
    ):
        """Calculate the takeoff for plan's departure runway, the current
        plan's when not given, and write it into the MCDU PERF page"""
        plan = plan or self._plan
        logger.info("MCDU: Setting PERF")
        self.takeoff_sent = None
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
        accepted = await self._rest.press_button("PERF")
        accepted &= await self._rest.write_scratchpad(f"{to_flaps}/{trim}")
        accepted &= await self._rest.press_button("3R")
        if flex_vspeeds.flex:
            accepted &= await self._rest.write_scratchpad(str(flex_vspeeds.flex))
            accepted &= await self._rest.press_button("4R")

        # V1, VR and V2 sit on the left of the PERF TAKE OFF page
        for lsk, speed in (
            ("1L", flex_vspeeds.v1),
            ("2L", flex_vspeeds.vr),
            ("3L", flex_vspeeds.v2),
        ):
            accepted &= await self._rest.write_scratchpad(str(speed))
            accepted &= await self._rest.press_button(lsk)
        if accepted:
            self.takeoff_sent = flex_vspeeds
        else:
            logger.warning("MCDU: PERF not fully entered, check the speeds")

    async def mcdu_fpln(self):
        await self._rest.press_button("FPLN")

    @property
    def time(self):
        return self._drefs.get_dref_value(TIME_DREF)

    @property
    def zulu_date(self) -> date | None:
        """The sim's zulu date; X-Plane has no year, so this year's"""
        days = self._drefs.get_dref_value(LOCAL_DATE_DREF)
        local = self._drefs.get_dref_value(LOCAL_TIME_DREF)
        zulu = self.time
        if days is None or local is None or zulu is None:
            return None
        # Local and zulu time on either side of midnight
        offset = local - zulu
        if offset > HALF_DAY_S:
            days += 1
        elif offset < -HALF_DAY_S:
            days -= 1
        return date(date.today().year, 1, 1) + timedelta(days=int(days))

    @property
    def zulu_now(self) -> datetime:
        """The sim's zulu date and time, or the real ones without the sim"""
        now = datetime.now(timezone.utc).replace(tzinfo=None)
        day = self.zulu_date
        if day is None:
            return now
        # Real weather only goes back in time, so a later date is last year's
        if datetime.combine(day, time.min) > now + timedelta(days=1):
            day = date(day.year - 1, 1, 1) + timedelta(days=day.timetuple().tm_yday - 1)
        return datetime.combine(day, time.min) + timedelta(seconds=self.time)

    @property
    def weight_kg(self):
        """Gross weight, kg, None until the sim sends it"""
        return self.loading.weight_kg

    def add_subscriptions(self, drefs: list[str]):
        """Subscribe these "name,precision" keys too; call before the sim
        connection starts"""
        self._extra_drefs += [d for d in drefs if d not in self._extra_drefs]

    def dref_value(self, dref: str):
        """A subscribed dataref's value by its key, None until the sim sends it"""
        return self._drefs.get_dref_value(self._read_as.get(dref, dref))

    @property
    def on_ground(self) -> bool:
        """Any wheel on the ground; offline, as PLAN_OFFLINE_AT places it"""
        return location.on_ground(self._drefs.get_dref_value, self._is_offline)

    @property
    def landing_conf(self):
        """Landing config for VLS: "3" with LDG FLAP 3 on, else FULL"""
        return "3" if self._drefs.get_dref_value(FLAP3_DREF) else "FULL"

    @property
    def landing_vls(self):
        """The aircraft's VLS once the flap lever is in the landing config,
        None before then or until the sim sends it"""
        lever = self._drefs.get_dref_value(FLAP_LEVER_DREF)
        landing_lever = 3 if self.landing_conf == "3" else 4
        vls = self._drefs.get_dref_value(VLS_DREF)
        if lever is None or round(lever * 4) != landing_lever or not vls:
            return None
        return vls

    @property
    def green_dot(self):
        """The aircraft's green dot speed, None until the sim sends it"""
        return self._drefs.get_dref_value(GREEN_DOT_DREF) or None

    @property
    def location(self) -> Location:
        """The aircraft from the sim; offline, the mock on the current plan,
        placed by PLAN_OFFLINE_AT"""
        waypoints = self._plan.waypoints if self._plan else []
        if self._is_offline and self._plan and not waypoints:
            # A local flight's mock sits at its departure airport
            here = airport_position(self._plan.ADEP)
            waypoints = [Waypoint(1, self._plan.ADEP, *here)] if here else []
        return Location.current(self._drefs.get_dref_value, waypoints, self._is_offline)

    async def shutdown(self):
        logger.info("Plan: Shutdown")
        await self._rest.shutdown()
        await self.udp.shutdown()
