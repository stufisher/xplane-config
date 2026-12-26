from dataclasses import dataclass
from typing import Callable
from typing import Sequence

from metar.Metar import Metar

from ..core.cifp import Leg
from ..core.cifp import with_transition
from ..core.fms import FMSPlan
from ..core.fms import Procedure
from ..core.location import ALTITUDE_DREF
from ..core.location import HEADING_DREF
from ..core.location import LAT_DREF
from ..core.location import LON_DREF
from ..core.plan import Plan
from ..core.types import ArrivalLookup
from ..core.weather import icing_reason
from ..core.weather import metar_qnh
from ..core.weather import metar_temp
from ..fuel.dialog import FUEL_TOLERANCE_KG
from ..fuel.drefs import AFT_CARGO_SUB
from ..fuel.drefs import FWD_CARGO_SUB
from ..fuel.drefs import PAX_SUB
from ..fuel.model import FuelPlan
from ..planner.generate import Generator
from ..planner.generate_view import PlannedLanding
from ..planner.generate_view import planned_landing
from ..takeoff.airframe import a20n
from ..takeoff.to import FlexVSpeeds
from ..touchdown.drefs import ONGROUND_DREF
from ..touchdown.touchdown import runway_at

# Datarefs the checks read, as "name,precision" subscription keys
# ToLiss THS position, degrees
PITCH_TRIM_DREF = "AirbusFBW/PitchTrimPosition,2"
# Flap lever, 0 up to 1 FULL in quarters, as the flaps panel writes it
FLAP_LEVER_DREF = "AirbusFBW/FlapLeverRatio,2"
# Engine anti ice switches, on when not 0
ENG_ANTI_ICE_DREFS = ["AirbusFBW/ENG1AISwitch,0", "AirbusFBW/ENG2AISwitch,0"]
# FCU selected altitude, ft, as the FCU panel reads it
FCU_ALT_DREF = "sim/cockpit2/autopilot/altitude_dial_ft,2"
# PFD S and F speeds, kt; the PFD shows S in CONF 1 and F in CONF 2 and 3
S_SPEED_DREF = "toliss_airbus/pfdoutputs/general/VS_value,0"
F_SPEED_DREF = "toliss_airbus/pfdoutputs/general/VF_value,0"
# PFD green dot speed, kt, shown in CONF 0
GREEN_DOT_DREF = "toliss_airbus/pfdoutputs/general/VGreenDot_value,0"
# Indicated airspeed, kt, the captain's PFD; groundspeed differs by the wind
IAS_DREF = "sim/cockpit2/gauges/indicators/airspeed_kts_pilot,0"
# Autobrake buttons, armed at 1 or more, as the autobrake panel reads them
AUTOBRAKE_DREFS = {
    "LO": "AirbusFBW/AutoBrkLo,2",
    "MED": "AirbusFBW/AutoBrkMed,2",
    "MAX": "AirbusFBW/AutoBrkMax,2",
}
# Captain's EFIS baro setting, inHg, and STD, not 0 when on, as the QNH OLED
# in fcu_mk2.yaml reads them
BARO_DREF = "sim/cockpit/misc/barometer_setting,2"
BARO_STD_DREF = "AirbusFBW/BaroStdCapt,2"
INHG_TO_HPA = 33.864
# Baro and METAR QNH further apart than this, hPa, don't match; the METAR
# can lag ATIS
QNH_TOLERANCE_HPA = 1
# Transponder code, as the deck's XPDR keys read it
SQUAWK_DREF = "sim/cockpit/radios/transponder_code,2"
# Seat belts and landing lights go off above this in the climb, on below it in
# the descent
LIGHTS_ALT_FT = 10_000
# Thrust lever, 0 idle to 1 TOGA, and ToLiss's own detent positions on it
THROTTLE_DREF = "sim/cockpit2/engine/actuators/throttle_ratio_all,3"
DETENT_DREFS = {
    "IDLE": "toliss_airbus/joystick/throttle/idleDetentRatio,3",
    "CL": "toliss_airbus/joystick/throttle/clDetentRatio,3",
    "FLX/MCT": "toliss_airbus/joystick/throttle/mctDetentRatio,3",
}
# A lever this close to a detent's ratio is in it
DETENT_TOLERANCE = 0.03
SUBSCRIPTIONS = [
    PITCH_TRIM_DREF,
    FLAP_LEVER_DREF,
    *ENG_ANTI_ICE_DREFS,
    FCU_ALT_DREF,
    S_SPEED_DREF,
    F_SPEED_DREF,
    GREEN_DOT_DREF,
    IAS_DREF,
    *AUTOBRAKE_DREFS.values(),
    SQUAWK_DREF,
    ALTITUDE_DREF,
    THROTTLE_DREF,
    *DETENT_DREFS.values(),
    BARO_DREF,
    BARO_STD_DREF,
]
# Autobrake modes, least braking first
AUTOBRAKE_ORDER = ["", "LO", "MED", "MAX"]
# The plan values shown from the sim alone: (label, dataref, when the PFD
# shows it, whether the IAS must be at or above it)
SIM_SPEEDS = {
    # Flaps retract at or above S
    "s_speed": ("S speed", S_SPEED_DREF, "CONF 1", True),
    "f_speed": ("F speed", F_SPEED_DREF, "CONF 2 and 3", False),
}
# FCU altitude and the SID's "at" altitude further apart than this, ft, don't match
ALT_TOLERANCE_FT = 100

# Sim trim and takeoff trim further apart than this, degrees, don't match
TRIM_TOLERANCE_DEG = 0.1
# Sign of AirbusFBW/PitchTrimPosition for nose-up trim
SIM_TRIM_UP_SIGN = 1


# Marks the sim's value in a check's text
SIM = "✈"


@dataclass(frozen=True)
class Check:
    text: str
    # True when the sim matches the plan, False when not, None when either
    # value is missing
    ok: bool | None
    # Not as planned but safe, e.g. more autobrake than needed
    warning: bool = False
    # Unsafe, e.g. less autobrake than the runway needs
    alert: bool = False


def parse_trim(trim: str) -> float:
    """Degrees from the takeoff calc's trim, nose-up positive: 0.8UP is 0.8"""
    value = float(trim[:-2])
    return value if trim.endswith("UP") else -value


def trim_text(degrees: float) -> str:
    return f"{abs(degrees):.1f}{'DN' if degrees < 0 else 'UP'}"


def check_trim(takeoff_trim: str | None, sim_trim: float | None) -> Check:
    """The takeoff calc's trim against the sim's THS position"""
    sim = None if sim_trim is None else SIM_TRIM_UP_SIGN * sim_trim
    sim_part = f"{SIM} -" if sim is None else f"{SIM} {trim_text(sim)}"
    if not takeoff_trim:
        return Check(f"T.O calc - · {sim_part}", None)
    if sim is None:
        return Check(f"T.O calc {takeoff_trim} · {sim_part}", None)
    ok = abs(parse_trim(takeoff_trim) - sim) <= TRIM_TOLERANCE_DEG + 1e-6
    return Check(f"T.O calc {takeoff_trim} · {sim_part}", ok)


def flap_detent(ratio: float | None) -> int | None:
    """Flap lever detent, 0 up to 4 FULL, from its ratio"""
    return None if ratio is None else round(ratio * 4)


def flaps_text(detent: int) -> str:
    """Flap lever detent as the takeoff calc names it; 1 is 1+F on the ground"""
    return {0: "0", 1: "1+F", 4: "FULL"}.get(detent, str(detent))


def check_flaps(takeoff_flaps: int | None, lever: float | None) -> Check:
    """The takeoff calc's flap setting against the sim's flap lever"""
    sim_part = f"{SIM} -" if lever is None else f"{SIM} {flaps_text(int(lever))}"
    if takeoff_flaps is None:
        return Check(f"T.O calc - · {sim_part}", None)
    text = f"T.O calc {flaps_text(takeoff_flaps)} · {sim_part}"
    if lever is None:
        return Check(text, None)
    return Check(text, int(lever) == takeoff_flaps)


def sid_initial_alt(legs: Sequence[Leg]) -> tuple[str, str, int] | None:
    """(kind, where, ft) of the SID's initial altitude: its first "at"
    altitude, else its highest "at or above" up to the transition altitude;
    one above it, like FL160 far out on the route, is no initial climb. None
    when it has neither"""
    at = next((leg for leg in legs if leg.alt_kind == "@"), None)
    if at:
        return "@", at.fix or at.path, at.alt1
    transition = next((leg.transition_alt for leg in legs if leg.transition_alt), None)
    above = [
        leg
        for leg in legs
        if leg.alt_kind == "+" and (transition is None or leg.alt1 <= transition)
    ]
    if above:
        leg = max(above, key=lambda leg: leg.alt1)
        return "+", leg.fix or leg.path, leg.alt1
    return None


def check_landing_flaps(conf: str, lever: float | None) -> Check:
    """The flap lever against the landing CONF: 3 with the GPWS LDG FLAP 3
    switch on, else FULL"""
    landing_lever = 3 if conf == "3" else 4
    sim_part = (
        "lever -"
        if lever is None
        else f"lever {'FULL' if int(lever) == 4 else int(lever)}"
    )
    text = f"Landing CONF {conf} (LDG FLAP 3 {'on' if conf == '3' else 'off'}) · {sim_part}"
    if lever is None:
        return Check(text, None)
    return Check(text, int(lever) == landing_lever)


def check_initial_alt(sid: Procedure | None, fcu_ft: float | None) -> Check:
    """The FCU altitude against the SID's initial altitude; a SID without one
    leaves it to ATC"""
    fcu_part = "FCU -" if fcu_ft is None else f"FCU {fcu_ft:.0f}ft"
    if sid is None:
        return Check(f"No SID · {fcu_part}", None)
    initial = sid_initial_alt(sid.legs)
    if initial is None:
        return Check(f"{sid.name} has no altitude, per ATC · {fcu_part}", None)
    kind, where, ft = initial
    if kind == "@":
        text = f"{sid.name} {where} {ft}ft · {fcu_part}"
        return Check(
            text, None if fcu_ft is None else abs(fcu_ft - ft) <= ALT_TOLERANCE_FT
        )
    text = f"{sid.name} {where} at or above {ft}ft · {fcu_part}"
    return Check(text, None if fcu_ft is None else fcu_ft >= ft)


def check_anti_ice(metar: Metar | None, eng_anti_ice: bool | None) -> Check:
    """Engine anti ice against icing conditions in the METAR: OAT at or below
    the icing limit with visible moisture"""
    if metar is None:
        return Check("No METAR", None)
    icing = icing_reason(metar)
    switch = "-" if eng_anti_ice is None else ("ON" if eng_anti_ice else "OFF")
    if icing:
        ok = None if eng_anti_ice is None else eng_anti_ice
        return Check(f"Icing conditions ({icing}) · ENG A/I {switch}", ok)
    temp = metar_temp(metar)
    oat = "" if temp is None else f" (OAT {temp:.0f}°C)"
    return Check(f"No icing conditions in the METAR{oat} · ENG A/I {switch}", True)


def show_speed(
    label: str, kt: float | None, shown_in: str, ias: float | None, minimum: bool
) -> Check:
    """A PFD speed with the current IAS; when minimum, green once the IAS is
    at or above it, else for reference only"""
    ias_part = "IAS -" if ias is None else f"IAS {ias:.0f}kt"
    if not kt:
        return Check(f"{label} - (PFD shows it in {shown_in}) · {ias_part}", None)
    ok = ias >= kt if minimum and ias is not None else None
    return Check(f"{label} {kt:.0f}kt · {ias_part}", ok)


def approach_flaps(
    lever: int | None,
    green_dot: float | None,
    s: float | None,
    f: float | None,
    ias: float | None,
) -> Check:
    """The speed for the next flap setting by the lever: green dot at 0, S at
    1, F at 2 and 3; green once the IAS is at or below it, never failing so
    the lever alone ticks the item"""
    ias_part = "IAS -" if ias is None else f"IAS {ias:.0f}kt"
    if lever is None:
        return Check(f"Flaps - · {ias_part}", None)
    label, kt = (
        ("Green dot", green_dot)
        if lever == 0
        else ("S speed", s)
        if lever == 1
        else ("F speed", f)
    )
    flaps = "FULL" if lever == 4 else str(lever)
    if not kt:
        return Check(f"Flaps {flaps} · {label} - · {ias_part}", None)
    ok = True if ias is not None and ias <= kt else None
    return Check(f"Flaps {flaps} · {label} {kt:.0f}kt · {ias_part}", ok)


def check_qnh(
    metar: Metar | None, baro_inhg: float | None, std: bool | None, std_ok: bool
) -> Check:
    """The METAR QNH against the captain's baro. STD is grey when std_ok, as
    the arrival QNH is noted in cruise"""
    qnh = metar_qnh(metar)
    if std:
        baro_part = "EFIS STD"
    else:
        baro_part = (
            "EFIS -" if baro_inhg is None else f"EFIS {baro_inhg * INHG_TO_HPA:.0f}"
        )
    if metar is None:
        return Check(f"No METAR · {baro_part}", None)
    if qnh is None:
        return Check(f"METAR has no QNH · {baro_part}", None)
    text = f"METAR Q{qnh:.0f} · {baro_part}"
    if std:
        return Check(text, None if std_ok else False)
    if baro_inhg is None or std is None:
        return Check(text, None)
    # Compared as shown, in whole hPa
    return Check(
        text, abs(round(baro_inhg * INHG_TO_HPA) - round(qnh)) <= QNH_TOLERANCE_HPA
    )


def takeoff_speeds(
    takeoff: FlexVSpeeds | None, sent: FlexVSpeeds | None, name: str
) -> Check:
    """The takeoff calc's speeds. "speeds" shows them all against the calc last
    sent to the MCDU, as what the MCDU holds isn't read back; "vr" shows only
    VR, for reference"""
    if takeoff is None:
        return Check("T.O calc -", None)
    if name == "vr":
        return Check(f"T.O calc VR {takeoff.vr}", None)
    flex = f"FLEX {takeoff.flex}" if takeoff.flex else "TOGA"
    text = f"T.O calc V1 {takeoff.v1} · VR {takeoff.vr} · V2 {takeoff.v2} · {flex}"
    if takeoff.invalid:
        return Check(f"{text} · invalid", None)
    if sent is None:
        return Check(f"{text} · not sent", None)

    def entered(t: FlexVSpeeds):
        return t.v1, t.vr, t.v2, t.flex

    if entered(sent) != entered(takeoff):
        return Check(f"{text} · resend to MCDU", False)
    return Check(f"{text} · sent to MCDU", True)


def check_departure(
    runway: str | None, sid: str | None, on_runway: str | None
) -> Check:
    """The planned departure runway and SID, against the runway the aircraft
    is lined up on; grey until it's on one"""
    if not runway:
        return Check("No departure runway", None)
    text = f"{runway} · {sid or 'no SID'}"
    if on_runway is None:
        return Check(text, None)
    lined_up = f"lined up on RW{on_runway}"
    return Check(f"{text} · {lined_up}", f"RW{on_runway}" == runway)


def arrival_text(route: FMSPlan | None) -> Check:
    """The planned STAR, approach and landing runway in the order flown, a
    transition as NAME.TRANS as in the plan header; for reference, as no
    dataref reads back what the MCDU holds"""
    if not route or not route.DESRWY:
        return Check("No arrival runway", None)

    star = with_transition(route.STAR, route.STARTRANS) or "no STAR"
    app = with_transition(route.APP, route.APPTRANS) or "visual"
    return Check(f"{star} · {app} · {route.DESRWY}", None)


def lined_up_runway(plan: Plan, generator: Generator | None) -> str | None:
    """The departure airport runway (27L) the aircraft is on and heading
    along, None in the air, elsewhere or until the sim sends its position"""
    route = plan.current
    if generator is None or not route or not plan.dref_value(ONGROUND_DREF):
        return None
    lat, lon = plan.dref_value(LAT_DREF), plan.dref_value(LON_DREF)
    heading = plan.dref_value(HEADING_DREF)
    if lat is None or lon is None or heading is None:
        return None
    found = runway_at(generator.runway_ends(route.ADEP), lat, lon, heading)
    return found[0].name if found else None


def airport_here(
    plan: Plan, generator: Generator | None
) -> tuple[str, str | None] | None:
    """(ICAO, runway 27L or None) of the airport nearest the aircraft on the
    ground and the runway there it is on and heading along; None in the air
    or until the sim sends its position"""
    # Location and on_ground give the offline mock aircraft too
    if generator is None or not plan.on_ground:
        return None
    loc = plan.location
    lat, lon, heading = loc.latitude, loc.longitude, loc.psi
    if lat is None or lon is None:
        return None
    icao = generator.nearest_airport(lat, lon, scheduled_only=False)
    if icao is None:
        return None
    found = runway_at(generator.runway_ends(icao), lat, lon, heading)
    return icao, found[0].name if found else None


def squawk_text(code: float | None) -> Check:
    """The code set, for reference; ATC gives it, so there's nothing to check
    it against"""
    return Check(f"{SIM} -" if code is None else f"{SIM} {int(code):04d}", None)


def altitude_hint(altitude_ft: float | None, above: bool) -> Check:
    """The altitude against the 10,000 ft switch point: grey until crossed,
    green after; a hint, as the switch itself ticks the item"""
    when = "Above" if above else "Below"
    alt_part = "ALT -" if altitude_ft is None else f"ALT {altitude_ft:,.0f}ft"
    text = f"{when} {LIGHTS_ALT_FT:,}ft · {alt_part}"
    if altitude_ft is None:
        return Check(text, None)
    crossed = altitude_ft >= LIGHTS_ALT_FT if above else altitude_ft <= LIGHTS_ALT_FT
    return Check(text, True if crossed else None)


def thrust_detent(lever: float | None, detents: dict[str, float | None]) -> str | None:
    """The detent the thrust lever is in, its ratio between detents, None
    until the sim sends it"""
    if lever is None:
        return None
    positions = {
        **{name: r for name, r in detents.items() if r is not None},
        "TOGA": 1.0,
    }
    name, ratio = min(positions.items(), key=lambda p: abs(p[1] - lever))
    return name if abs(ratio - lever) <= DETENT_TOLERANCE else f"{lever:.2f}"


def check_thrust(wanted: str | None, planned: str, detent: str | None) -> Check:
    """The thrust lever's detent against the one wanted"""
    text = f"{planned} · {SIM} {detent or '-'}"
    if wanted is None or detent is None:
        return Check(text, None)
    return Check(text, detent == wanted)


def takeoff_thrust(takeoff: FlexVSpeeds | None, detent: str | None) -> Check:
    """The thrust the T.O calc wants, flex or TOGA, against the lever. The calc
    picks TOGA when flex leaves no abort speed of 100kt or the flex temperature
    is below its minimum, and marks the takeoff invalid when even TOGA needs
    more runway than there is"""
    if takeoff is None:
        return check_thrust(None, "T.O calc -", detent)
    if takeoff.invalid:
        return Check("INVALID T.O: runway too short even at TOGA", False, alert=True)
    if takeoff.flex:
        return check_thrust("FLX/MCT", f"FLEX {takeoff.flex}: set FLX/MCT", detent)
    return check_thrust("TOGA", "TOGA needed: set TOGA", detent)


def sim_autobrake(plan: Plan) -> str | None:
    """The armed autobrake, "" with none, None until the sim sends it"""
    values = {mode: plan.dref_value(d) for mode, d in AUTOBRAKE_DREFS.items()}
    if any(v is None for v in values.values()):
        return None
    return next(
        (mode for mode in reversed(AUTOBRAKE_ORDER[1:]) if values[mode] >= 1), ""
    )


def check_autobrake(planned: PlannedLanding | None, sim: str | None) -> Check:
    """The landing calc's autobrake for the arrival runway against the armed
    one. More braking than planned is a warning; less, or none, may not stop
    on the runway"""
    sim_part = f"{SIM} -" if sim is None else f"{SIM} {sim or 'OFF'}"
    if planned is None:
        return Check(f"No landing calc · {sim_part}", None)
    brake, length = planned.brake, planned.runway.length_ft
    if not brake.mode:
        text = f"Planned SHORT: {brake.needed_ft:,.0f}ft needed of {length:,}ft · {sim_part}"
        return Check(text, False, alert=True)
    text = (
        f"Planned {brake.mode} ({brake.needed_ft:,.0f}ft of {length:,}ft) · {sim_part}"
    )
    if sim is None:
        return Check(text, None)
    if sim == brake.mode:
        return Check(text, True)
    higher = AUTOBRAKE_ORDER.index(sim) > AUTOBRAKE_ORDER.index(brake.mode)
    return Check(text, False, warning=higher, alert=not higher)


# FOB this far over the block is unplanned fuel, e.g. the sim's default load
FUEL_EXCESS_KG = 500


def check_fuel_payload(
    block_t: float | None,
    taxi_t: float,
    fob_kg: float | None,
    pax: float | None,
    cargo_kg: float | None,
) -> Check:
    """The fuel plan's block against the fuel on board, and a payload
    boarded. The block follows the sim's ZFW, so the payload has no planned
    value, only loaded or not. Short of the block less taxi, the FUEL line's
    rule, isn't loaded; more than the block is safe, a warning, but
    FUEL_EXCESS_KG over it, likely the sim's default load, isn't loaded"""
    if pax is None or cargo_kg is None:
        payload, loaded = f"{SIM} -", None
    else:
        payload = f"{SIM} {pax:.0f} pax, {cargo_kg / 1000:.1f}t cargo"
        loaded = pax > 0 or cargo_kg > 0
    fob = f"{SIM} -" if fob_kg is None else f"{SIM} {fob_kg / 1000:.1f}t"
    if block_t is None:
        return Check(f"Block - · {fob} · {payload}", None)
    text = f"Block {block_t:.1f}t · {fob} · {payload}"
    if fob_kg is None or loaded is None:
        return Check(text, None)
    tolerance = FUEL_TOLERANCE_KG / 1000
    fob_t = fob_kg / 1000
    if not loaded or fob_t < block_t - taxi_t - tolerance:
        return Check(text, False)
    if fob_t > block_t + FUEL_EXCESS_KG / 1000:
        return Check(text, False, warning=True)
    return Check(text, True, warning=fob_t > block_t + tolerance)


def arrival_landing(
    plan: Plan, generator: Generator | None, route: FMSPlan | None
) -> PlannedLanding | None:
    """The landing calc on the route's arrival runway in its airport's METAR,
    None without a runway, METAR or apt.dat entry"""
    if generator is None or not route or not route.DESRWY:
        return None
    metar = plan.weather.metar(route.ADES)
    if metar is None:
        return None
    return planned_landing(
        generator,
        route.ADES,
        route.DESRWY,
        metar,
        plan.weight_kg or a20n.mlw,
        plan.landing_conf,
        plan.landing_vls,
    )


def eng_anti_ice(plan: Plan) -> bool | None:
    """Whether both engines' anti ice is on, None until the sim sends it"""
    values = [plan.dref_value(d) for d in ENG_ANTI_ICE_DREFS]
    if any(v is None for v in values):
        return None
    return all(values)


def plan_needs(
    name: str, plan: Plan, arrival: ArrivalLookup | None = None
) -> bool | None:
    """Whether the plan needs an item with a "plan" when condition, None
    when unknown; arrival gives the arrival in use"""
    if name == "ls_approach":
        route = arrival() if arrival else plan.current
        if not route or not route.ADES:
            return None
        # Visual, or a localizer only approach (CIFP L, back course B)
        return bool(route.APP) and route.APP[0] not in "LB"
    return None


def plan_check(
    name: str | None,
    plan: Plan,
    generator: Generator | None = None,
    fuel_plan: Callable[[], FuelPlan | None] | None = None,
    arrival: ArrivalLookup | None = None,
) -> Check | None:
    """The item's plan value against the sim, for the plan values checked so
    far; fuel_plan gives the fuel plan for the route, arrival the route in
    use, with the departure and arrival chosen in the popups and the
    diversion's arrival while diverting"""

    def in_use():
        return arrival() if arrival else plan.current

    if name == "fuel_payload":
        fuel = fuel_plan() if fuel_plan else None
        cargo = [plan.dref_value(d) for d in (FWD_CARGO_SUB, AFT_CARGO_SUB)]
        return check_fuel_payload(
            fuel.block if fuel else None,
            fuel.taxi if fuel else 0.0,
            plan.loading.fuel_kg,
            plan.dref_value(PAX_SUB),
            None if None in cargo else sum(cargo),
        )
    if name == "trim":
        takeoff = plan.takeoff
        return check_trim(
            takeoff.trim if takeoff else None, plan.dref_value(PITCH_TRIM_DREF)
        )
    if name == "departure":
        route = in_use()
        return check_departure(
            route.DEPRWY if route else None,
            route.SID if route else None,
            lined_up_runway(plan, generator),
        )
    if name in ("takeoff_thrust", "climb_thrust"):
        detents = {n: plan.dref_value(d) for n, d in DETENT_DREFS.items()}
        detent = thrust_detent(plan.dref_value(THROTTLE_DREF), detents)
        if name == "climb_thrust":
            return check_thrust("CL", "CLB", detent)
        return takeoff_thrust(plan.takeoff, detent)
    if name in ("above_10000", "below_10000"):
        return altitude_hint(plan.dref_value(ALTITUDE_DREF), name == "above_10000")
    if name == "squawk":
        return squawk_text(plan.dref_value(SQUAWK_DREF))
    if name == "arrival":
        return arrival_text(in_use())
    if name == "landing_flaps":
        return check_landing_flaps(
            plan.landing_conf, flap_detent(plan.dref_value(FLAP_LEVER_DREF))
        )
    if name in ("speeds", "vr"):
        return takeoff_speeds(plan.takeoff, plan.takeoff_sent, name)
    if name == "flaps":
        takeoff = plan.takeoff
        return check_flaps(
            takeoff.flaps if takeoff else None,
            flap_detent(plan.dref_value(FLAP_LEVER_DREF)),
        )
    if name == "initial_alt":
        route = in_use()
        sid = route.sid_proc if route else None
        return check_initial_alt(sid, plan.dref_value(FCU_ALT_DREF))
    if name in ("departure_qnh", "arrival_qnh"):
        route = in_use() if name == "arrival_qnh" else plan.current
        icao = (
            None
            if not route
            else (route.ADEP if name == "departure_qnh" else route.ADES)
        )
        metar = plan.weather.metar(icao) if icao else None
        std = plan.dref_value(BARO_STD_DREF)
        return check_qnh(
            metar,
            plan.dref_value(BARO_DREF),
            None if std is None else bool(std),
            std_ok=name == "arrival_qnh",
        )
    if name == "autobrake":
        return check_autobrake(
            arrival_landing(plan, generator, in_use()), sim_autobrake(plan)
        )
    if name == "approach_flaps":
        return approach_flaps(
            flap_detent(plan.dref_value(FLAP_LEVER_DREF)),
            plan.dref_value(GREEN_DOT_DREF),
            plan.dref_value(S_SPEED_DREF),
            plan.dref_value(F_SPEED_DREF),
            plan.dref_value(IAS_DREF),
        )
    if name in SIM_SPEEDS:
        label, dref, shown_in, minimum = SIM_SPEEDS[name]
        return show_speed(
            label, plan.dref_value(dref), shown_in, plan.dref_value(IAS_DREF), minimum
        )
    if name in ("departure_icing", "arrival_icing"):
        route = in_use() if name == "arrival_icing" else plan.current
        icao = (
            None
            if not route
            else (route.ADEP if name == "departure_icing" else route.ADES)
        )
        metar = plan.weather.metar(icao) if icao else None
        return check_anti_ice(metar, eng_anti_ice(plan))
    return None
