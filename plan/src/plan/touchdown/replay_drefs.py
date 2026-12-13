"""Datarefs the landing replay samples, as name,precision[,hz]. Keys without a
rate are cockpit states that change rarely; the rest come at 10 or 20 Hz."""

from ..approach import drefs as approach_drefs
from ..checklist.model import dref_key
from . import drefs as touchdown_drefs

# Position and speeds at 10 Hz; precisions differ from the 5 Hz keys of the
# same datarefs elsewhere, so both stay subscribed
LAT_DREF = "sim/flightmodel/position/latitude,6,10"
LON_DREF = "sim/flightmodel/position/longitude,6,10"
# Height above mean sea level, m
ELEVATION_DREF = "sim/flightmodel/position/elevation,2,10"
# m/s
GROUNDSPEED_DREF = "sim/flightmodel/position/groundspeed,2,10"
IAS_DREF = "sim/cockpit2/gauges/indicators/airspeed_kts_pilot,1,10"
# Flap lever, 0 clean to 1 FULL in quarters
FLAP_LEVER_DREF = "AirbusFBW/FlapLeverRatio,3,10"
# Speedbrake lever, -0.5 armed, 0 retracted to 1 full
SPEEDBRAKE_LEVER_DREF = "sim/cockpit2/controls/speedbrake_ratio,2,10"
# ToLiss's animation of one spoiler panel per wing, ground spoilers included;
# which wing each is and the units are unverified
SPOILER_DREFS = ["anim/spoiler/1,2,10", "anim/spoiler/6,2,10"]
# Thrust levers per engine, 0 idle to 1 TOGA, and each reverser's deployment
THROTTLE_DREFS = [
    "sim/cockpit2/engine/actuators/throttle_ratio[0],3,10",
    "sim/cockpit2/engine/actuators/throttle_ratio[1],3,10",
]
REVERSER_DREFS = [
    "sim/flightmodel2/engines/thrust_reverser_deploy_ratio[0],2,10",
    "sim/flightmodel2/engines/thrust_reverser_deploy_ratio[1],2,10",
]
# ToLiss's detent positions on the thrust lever ratio, read once per landing;
# the same keys as the checklist's thrust checks
DETENT_DREFS = {
    "idle": "toliss_airbus/joystick/throttle/idleDetentRatio,3",
    "cl": "toliss_airbus/joystick/throttle/clDetentRatio,3",
    "mct": "toliss_airbus/joystick/throttle/mctDetentRatio,3",
}
AP_DREFS = [dref_key("AirbusFBW/AP1Engage"), dref_key("AirbusFBW/AP2Engage")]
# Gear doors, non zero while open, nose then left and right main
GEAR_DOOR_DREFS = [
    "AirbusFBW/NoseGearDoorsOpen,2",
    "AirbusFBW/LeftMLGDoor,2",
    "AirbusFBW/RightMLGDoor,2",
]
# ToLiss's strut compression per gear by X-Plane's gear index, at the
# touchdown monitor's rate; which wheel each index is and the units are
# unverified. Weight on each wheel is worked out from it on playback
STRUT_DREFS = [f"AirbusFBW/GearStrutCompressDist_m[{i}],3,20" for i in range(3)]

# Any of these changing runs the recorder too, as the touchdown datarefs can
# hold still on the rollout and updates only come for values that change
TRIGGERS = {LAT_DREF, LON_DREF, GROUNDSPEED_DREF, IAS_DREF}

SUBSCRIPTIONS = [
    LAT_DREF,
    LON_DREF,
    ELEVATION_DREF,
    GROUNDSPEED_DREF,
    IAS_DREF,
    FLAP_LEVER_DREF,
    SPEEDBRAKE_LEVER_DREF,
    *SPOILER_DREFS,
    *THROTTLE_DREFS,
    *REVERSER_DREFS,
    *DETENT_DREFS.values(),
    *AP_DREFS,
    *approach_drefs.GEAR_IND_DREFS,
    approach_drefs.GEAR_LEVER_DREF,
    *GEAR_DOOR_DREFS,
    *STRUT_DREFS,
    approach_drefs.GS_DEV_DREF,
    approach_drefs.LOC_DEV_DREF,
    approach_drefs.GS_RECEIVED_DREF,
    *touchdown_drefs.SUBSCRIPTIONS,
]
