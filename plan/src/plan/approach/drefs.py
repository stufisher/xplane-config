"""Datarefs the approach gates read, as name,precision"""

from ..checklist.model import dref_key

# NAV1 glideslope and localizer deviation, dots, and whether a glideslope is
# received; X-Plane's own, not yet checked against the ToLiss PFD scales
GS_DEV_DREF = "sim/cockpit2/radios/indicators/nav1_vdef_dots_pilot,2"
LOC_DEV_DREF = "sim/cockpit2/radios/indicators/nav1_hdef_dots_pilot,2"
GS_RECEIVED_DREF = "sim/cockpit2/radios/indicators/nav1_display_vertical,0"
# Gear indicators, 2 down and locked, and the lever, 0 up; read as the
# checklist's LANDING GEAR item subscribes them
GEAR_IND_DREFS = [
    dref_key("AirbusFBW/NoseGearInd"),
    dref_key("AirbusFBW/LeftGearInd"),
    dref_key("AirbusFBW/RightGearInd"),
]
GEAR_LEVER_DREF = dref_key("AirbusFBW/GearLever")

SUBSCRIPTIONS = [
    GS_DEV_DREF,
    LOC_DEV_DREF,
    GS_RECEIVED_DREF,
    *GEAR_IND_DREFS,
    GEAR_LEVER_DREF,
]
