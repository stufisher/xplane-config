"""Datarefs the touchdown measures sample at 20 Hz, as name,precision,hz"""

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
# True heading and ground track, deg, for the crab at contact
HEADING_DREF = "sim/flightmodel/position/psi,1,20"
TRACK_DREF = "sim/flightmodel/position/hpath,1,20"
# Wind at the aircraft, from deg magnetic and kt
WIND_DIR_DREF = "sim/cockpit2/gauges/indicators/wind_heading_deg_mag,0"
WIND_KT_DREF = "sim/cockpit2/gauges/indicators/wind_speed_kts,0"

SUBSCRIPTIONS = [
    ONGROUND_DREF,
    ALL_DOWN_DREF,
    VS_DREF,
    G_DREF,
    AGL_DREF,
    Q_DREF,
    QRAD_DREF,
    PITCH_DREF,
    BANK_DREF,
    HEADING_DREF,
    TRACK_DREF,
    WIND_DIR_DREF,
    WIND_KT_DREF,
]
# A change in any of these updates the touchdown monitor
TRIGGERS = {ONGROUND_DREF, ALL_DOWN_DREF, VS_DREF, G_DREF, AGL_DREF, Q_DREF, QRAD_DREF}
