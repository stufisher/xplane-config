"""Ground services datarefs and commands"""

# ToLiss's chocks and external power, and whether a pushback tug is attached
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

# Subscribed for the ground services' state
SUBSCRIPTIONS = [CHOCKS_SUB, EXT_POWER_SUB, PUSHBACK_SUB]
