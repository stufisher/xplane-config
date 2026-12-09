"""Fuel, payload and CG datarefs and commands"""

# The tanks' total capacity, kg, each tank's share of it, lateral position,
# m, and count
TANK_CAPACITY_DREF = "sim/aircraft/weight/acf_m_fuel_tot"
TANK_RATIO_DREF = "sim/aircraft/overflow/acf_tank_rat"
TANK_X_DREF = "sim/aircraft/overflow/acf_tank_X"
TANK_COUNT_DREF = "sim/aircraft/overflow/acf_num_tanks"
TANK_Z_DREF = "sim/aircraft/overflow/acf_tank_Z"
TANK_CAPACITY_SUB = TANK_CAPACITY_DREF + ",0"
TANK_COUNT_SUB = TANK_COUNT_DREF + ",0"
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

# Passengers, their spread and forward and aft cargo, as payload() reads them
PAYLOAD_SUBS = [PAX_SUB, PAX_DISTRIB_SUB, FWD_CARGO_SUB, AFT_CARGO_SUB]

# Subscribed for the fuel, payload and CG
SUBSCRIPTIONS = [
    TANK_CAPACITY_SUB,
    TANK_COUNT_SUB,
    CG_Z_DREF,
    ZFW_CG_Z_DREF,
    *PAYLOAD_SUBS,
    *TOLISS_TANK_DREFS,
]
