"""Dataref subscription table.

Array sizes marked "guess" are not known yet; --log subscribes a few spare
elements so --summarize can show which ones are real."""

from dataclasses import dataclass

# Decimals kept for values feeding synthesis, so small deviations survive
SYNTH_PRECISION = 4


@dataclass(frozen=True)
class Dref:
    name: str
    rate: int
    # Element count for arrays, None for scalars
    size: int | None = None
    precision: int = SYNTH_PRECISION

    def keys(self) -> list[str]:
        if self.size is None:
            return [f"{self.name},{self.precision},{self.rate}"]
        return [
            f"{self.name}[{i}],{self.precision},{self.rate}" for i in range(self.size)
        ]


def name_of(key: str) -> str:
    """Subscription key → "name" or "name[idx]" """
    return key.split(",", 1)[0]


def keys(drefs: list[Dref]) -> list[str]:
    return [k for d in drefs for k in d.keys()]


FMOD = "AirbusFBW/fmod"

MUTE = [
    Dref("sim/time/paused", 5, precision=0),
    Dref("sim/time/is_in_replay", 5, precision=0),
    Dref("sim/flightmodel2/misc/has_crashed", 5, precision=0),
]

# FMS phase: 2 climb, 3 cruise, 4 descent; drives quiet auto
PHASE = [
    Dref("AirbusFBW/APPhase", 5, precision=0),
]

SPEED = [
    Dref("sim/flightmodel2/position/groundspeed", 20),
    Dref("sim/flightmodel/position/indicated_airspeed", 10),
]

GROUND = [
    Dref(f"{FMOD}/env/mlgroll", 20),
    Dref(f"{FMOD}/env/nlgroll", 20),
    # 0.2 pulses per gear, [0] nose
    Dref(f"{FMOD}/env/lgthumping", 30, 3),
    Dref(f"{FMOD}/env/lgcompress", 30, 5),  # size guess
    # m; 1 left main, 2 right main, 0 nose reads 0
    Dref("AirbusFBW/GearStrutCompressDist_m", 30, 3),
    # First wheel down = mains, all down = nose too
    Dref("sim/flightmodel/failures/onground_any", 30, precision=0),
    Dref("sim/flightmodel/failures/onground_all", 30, precision=0),
    Dref("sim/flightmodel2/gear/on_ground", 30, 3, precision=0),
    Dref("sim/flightmodel2/gear/tire_vertical_force_n_mtr", 30, 3, precision=0),
    Dref("sim/flightmodel/position/vh_ind_fpm", 20, precision=0),
]

ENGINES = [
    Dref(f"{FMOD}/eng/N1Array", 20, 2),
    Dref(f"{FMOD}/eng/SpoolUpArray", 20, 2),
    # Only T3 moves on the a20n: starter, then combustion sound level
    Dref(f"{FMOD}/eng/StartT3", 10, 2),
    Dref(f"{FMOD}/eng/StartCombT3", 10, 2),
    # 0 → 1 at fuel on (~22 % N2)
    Dref(f"{FMOD}/eng/FuelCOArray", 10, 2, precision=0),
    Dref("sim/flightmodel2/engines/N1_percent", 20, 2, precision=2),
    # %, running above 60 (dref decks)
    Dref("AirbusFBW/ENGN2Speed", 10, 2, precision=1),
    Dref("AirbusFBW/ENG1MasterSwitch", 5, precision=0),
    Dref("AirbusFBW/ENG2MasterSwitch", 5, precision=0),
    # Reverse is below ToLiss's idle detent
    Dref("sim/cockpit2/engine/actuators/throttle_ratio", 10, 2, precision=3),
    Dref("AirbusFBW/EngineReverserDeloymentArray", 20, 2),
    Dref("AirbusFBW/ENGRevArray", 10, 2, precision=0),
    Dref("sim/flightmodel/forces/g_axil", 30),
    Dref("AirbusFBW/APUN", 5, precision=1),
    Dref("AirbusFBW/APUAvail", 5, precision=0),
    Dref(f"{FMOD}/sys/apusound", 5),
    Dref(f"{FMOD}/sys/apupitch", 5),
]

HYDRAULICS = [
    Dref(f"{FMOD}/sys/ptusound", 20, precision=0),
    Dref(f"{FMOD}/sys/ptuvol", 20),
    Dref("AirbusFBW/HydPTUMode", 5, precision=0),
    Dref("AirbusFBW/HydSysPressArray", 5, 3, precision=0),
    # Only element 0 moves (yellow electric pump ramp 0..1)
    Dref(f"{FMOD}/sys/hydpumps", 10, 1),
]

BRAKES = [
    Dref("AirbusFBW/TotLeftBrake", 20),
    Dref("AirbusFBW/TotRightBrake", 20),
    Dref("sim/flightmodel2/gear/tire_skid_ratio", 20, 3),
    Dref("sim/flightmodel2/gear/brake_absorbed_rat", 10, 3),
    # 0/1 park brake
    Dref("AirbusFBW/ParkBrake", 5, precision=0),
    # 1 with the park brake set, ~0.15 from button braking
    Dref("sim/flightmodel/controls/parkbrake", 20, precision=2),
    Dref(f"{FMOD}/sys/brakefanvol", 5),
]

TURBULENCE = [
    Dref("sim/flightmodel/forces/g_nrml", 30),
    Dref("sim/flightmodel/position/Prad", 30),
    Dref("sim/flightmodel/position/Qrad", 30),
    Dref("sim/flightmodel/forces/wake_turbulence_effect", 20),
    Dref(f"{FMOD}/env/spoiler", 20),
    # -0.5 armed, 0 retracted to 1 full
    Dref("sim/cockpit2/controls/speedbrake_ratio", 20, precision=2),
    Dref("sim/cockpit2/annunciators/stall_warning_ratio", 20),
    # Wind sound level: airspeed, ~1.7x with gear down, not flaps or speedbrake
    Dref(f"{FMOD}/env/windvol", 10),
]

MECHANICAL = [
    Dref(f"{FMOD}/sys/lgext", 20),
    Dref(f"{FMOD}/sys/lgret", 20),
    Dref(f"{FMOD}/sys/lgextret", 20),
    # 0 up and locked, 2 down and locked, between = unlocked
    Dref("AirbusFBW/NoseGearInd", 10, precision=0),
    Dref("AirbusFBW/LeftGearInd", 10, precision=0),
    Dref("AirbusFBW/RightGearInd", 10, precision=0),
    Dref("sim/flightmodel2/gear/deploy_ratio", 20, 3),
    Dref(f"{FMOD}/env/lgrattle", 10),
    Dref(f"{FMOD}/sys/flaprate", 20),
    Dref(f"{FMOD}/sys/slatrate", 20),
    # 0.29 CONF 1+F, 0.43 CONF 2, 0.71 CONF 3, 1 FULL (captures 3, 5)
    Dref("sim/flightmodel2/controls/flap1_deploy_ratio", 10),
    Dref("sim/flightmodel2/controls/slat1_deploy_ratio", 10),
    # Flap lever: 0 up to 1 FULL in quarter steps (flaps panel)
    Dref("AirbusFBW/FlapLeverRatio", 10, precision=2),
    Dref("AirbusFBW/SpoilerPositionArray", 20, 10),  # size guess
    # One spoiler panel per wing, ground spoilers included; 0.8 deployed
    Dref("anim/spoiler/1", 20, precision=2),
    Dref("anim/spoiler/6", 20, precision=2),
]

# Everything --log captures
ALL = (
    MUTE
    + PHASE
    + SPEED
    + GROUND
    + ENGINES
    + HYDRAULICS
    + BRAKES
    + TURBULENCE
    + MECHANICAL
)

# Read by the C++ Sim; the rest of ALL is captured to pick between candidates
USED = {
    "sim/time/paused",
    "sim/time/is_in_replay",
    "sim/flightmodel2/misc/has_crashed",
    "AirbusFBW/APPhase",
    "sim/flightmodel2/position/groundspeed",
    "sim/flightmodel/position/indicated_airspeed",
    "sim/flightmodel/failures/onground_any",
    "sim/flightmodel/position/vh_ind_fpm",
    "sim/flightmodel2/gear/on_ground[0]",
    f"{FMOD}/env/mlgroll",
    f"{FMOD}/env/lgthumping",
    f"{FMOD}/eng/N1Array",
    f"{FMOD}/eng/SpoolUpArray",
    f"{FMOD}/eng/StartT3",
    f"{FMOD}/eng/StartCombT3",
    f"{FMOD}/eng/FuelCOArray",
    "AirbusFBW/ENGN2Speed",
    "AirbusFBW/EngineReverserDeloymentArray",
    "AirbusFBW/ENGRevArray",
    "sim/flightmodel/forces/g_axil",
    "AirbusFBW/APUN",
    f"{FMOD}/sys/ptusound",
    f"{FMOD}/sys/ptuvol",
    "AirbusFBW/TotLeftBrake",
    "AirbusFBW/TotRightBrake",
    "sim/flightmodel2/gear/tire_skid_ratio",
    "sim/flightmodel/controls/parkbrake",
    "AirbusFBW/ParkBrake",
    f"{FMOD}/sys/brakefanvol",
    "sim/flightmodel/forces/g_nrml",
    "sim/flightmodel/forces/wake_turbulence_effect",
    "AirbusFBW/SpoilerPositionArray[4]",
    "sim/cockpit2/annunciators/stall_warning_ratio",
    f"{FMOD}/env/windvol",
    "sim/flightmodel2/controls/flap1_deploy_ratio",
    "AirbusFBW/FlapLeverRatio",
    "sim/flightmodel/position/Prad",
    f"{FMOD}/sys/lgextret",
    "AirbusFBW/NoseGearInd",
    "AirbusFBW/LeftGearInd",
    "AirbusFBW/RightGearInd",
    f"{FMOD}/env/lgrattle",
    f"{FMOD}/sys/flaprate",
    f"{FMOD}/sys/slatrate",
    "anim/spoiler/1",
    "anim/spoiler/6",
}

# What the running shaker subscribes to: a USED name takes every element,
# "name[i]" just that one
RUN_KEYS = [
    k for k in keys(ALL) if name_of(k) in USED or name_of(k).split("[", 1)[0] in USED
]
