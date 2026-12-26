from dataclasses import dataclass
from typing import Callable

from ..core.location import GROUNDSPEED_DREF
from ..core.units import M_TO_FT
from ..core.units import MS_TO_KT
from ..ground.drefs import PUSHBACK_SUB
from ..touchdown.drefs import AGL_DREF
from ..touchdown.drefs import ONGROUND_DREF

# Flight phases in order, the checklists' phase: values
PHASES = [
    "preflight",
    "before_start",
    "engine_start",
    "taxi",
    "lineup",
    "takeoff",
    "climb",
    "cruise",
    "approach",
    "landing",
    "after_landing",
    "parking",
]
# Ground phases with no clear sim signal for their end; they end when their
# checklists are done or skipped. Engine start also ends when the aircraft
# taxis, as the engines can already be running at the gate
DONE_BY_CHECKLIST = {"preflight", "before_start", "engine_start", "taxi"}
# Ground phases that turn to line-up once the aircraft is on a departure runway
LINEUP_FROM = {"engine_start", "taxi"}

AP_PHASE_DREF = "AirbusFBW/APPhase,0"
N2_DREFS = ["AirbusFBW/ENGN2Speed[0],2", "AirbusFBW/ENGN2Speed[1],2"]
ENG_MODE_DREF = "AirbusFBW/ENGModeSwitch,2"
PARK_BRAKE_DREF = "sim/flightmodel/controls/parkbrake,2"
SUBSCRIPTIONS = [AP_PHASE_DREF, *N2_DREFS, ENG_MODE_DREF, PARK_BRAKE_DREF]

# AirbusFBW/APPhase, the FMS flight phase, as seen through a flight; 0 is
# preflight, 6 go-around and 7 done
AP_PHASE_TAKEOFF = 1
AP_PHASE_CLIMB = 2
AP_PHASE_CRUISE = 3
AP_PHASE_DESCENT = 4
AP_PHASE_APPROACH = 5
# N2, %, above which an engine is running, the deck's AVAIL threshold
RUNNING_N2 = 60
# ENGModeSwitch at IGN/START
ENG_MODE_IGN = 2
# Groundspeed, kt, above which the aircraft is on its takeoff or landing roll
ROLL_KT = 40
# Groundspeed, kt, below which the aircraft is stopped
STOPPED_KT = 1
# Groundspeed, kt, above which the aircraft taxis under its own power, when
# no pushback tug is attached
TAXI_KT = 3
# Height above ground, ft, the climb starts at after takeoff
CLIMB_AGL_FT = 1500
# Height above ground, ft, the landing checklist starts at on approach
LANDING_AGL_FT = 3000


@dataclass(frozen=True)
class Sample:
    on_ground: bool
    groundspeed_kt: float
    agl_ft: float
    ap_phase: int | None
    engines_running: bool
    starting: bool
    park_brake: bool
    # A pushback tug is attached
    pushback: bool = False


def sample(value: Callable[[str], float | None]) -> Sample | None:
    """The sim's state for phase detection, None until the sim sends it"""
    on_ground = value(ONGROUND_DREF)
    groundspeed = value(GROUNDSPEED_DREF)
    agl = value(AGL_DREF)
    if on_ground is None or groundspeed is None or agl is None:
        return None
    n2 = [value(d) for d in N2_DREFS]
    eng_mode = value(ENG_MODE_DREF)
    park_brake = value(PARK_BRAKE_DREF)
    ap_phase = value(AP_PHASE_DREF)
    return Sample(
        on_ground=bool(on_ground),
        groundspeed_kt=groundspeed * MS_TO_KT,
        agl_ft=agl * M_TO_FT,
        ap_phase=None if ap_phase is None else int(ap_phase),
        engines_running=all(v is not None and v > RUNNING_N2 for v in n2),
        starting=eng_mode == ENG_MODE_IGN or bool(value(PUSHBACK_SUB)),
        park_brake=park_brake is not None and park_brake >= 0.5,
        pushback=bool(value(PUSHBACK_SUB)),
    )


def _index(phase: str) -> int:
    return PHASES.index(phase)


def sim_phase(current: str, s: Sample) -> str:
    """The phase after current from the sim's state. Phases only move on, so
    the landing rollout isn't taken for a takeoff roll"""
    now = _index(current)
    # On the ground any time after the climb is a landing, also on a flight
    # that never reached cruise
    landed_or_landing = now >= _index("climb")
    if not s.on_ground:
        ap = s.ap_phase
        if ap == AP_PHASE_APPROACH:
            target = "landing" if s.agl_ft < LANDING_AGL_FT else "approach"
        elif ap in (AP_PHASE_CRUISE, AP_PHASE_DESCENT):
            # Descent keeps the before descent checklist until approach
            target = "cruise"
        elif ap == AP_PHASE_CLIMB:
            target = "climb"
        elif ap == AP_PHASE_TAKEOFF:
            target = "takeoff"
        # Without an FMS phase, or in a go-around, by height
        elif now >= _index("cruise"):
            target = "landing" if s.agl_ft < LANDING_AGL_FT else "approach"
        elif s.agl_ft > CLIMB_AGL_FT:
            target = "climb"
        else:
            target = "takeoff"
    elif landed_or_landing:
        if s.groundspeed_kt >= ROLL_KT:
            target = "landing"
        elif (
            now >= _index("after_landing")
            and s.park_brake
            and s.groundspeed_kt < STOPPED_KT
        ):
            target = "parking"
        else:
            target = "after_landing"
    elif s.groundspeed_kt >= ROLL_KT:
        target = "takeoff"
    elif s.engines_running and s.groundspeed_kt >= TAXI_KT and not s.pushback:
        # Running engines alone aren't taxi: they can be started at the gate
        target = "taxi"
    elif s.starting:
        target = "engine_start"
    else:
        target = current
    return PHASES[max(now, _index(target))]


def next_phase(current: str) -> str:
    return PHASES[min(_index(current) + 1, len(PHASES) - 1)]
