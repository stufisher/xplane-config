"""Where the A320's wheels are: gear positions from the reference point on the
fuselage axis near the CG, m, x forward and y right, and the wheels' heights
from the reference point's height, pitch and bank"""

import math
from typing import Sequence

GEAR = ["N", "L", "R"]
# The mains' places in GEAR
MAINS = (1, 2)
# Reference point above the ground, struts extended, level
REF_HEIGHT_M = 4.0
GEAR_X_M = [11.43, -1.2, -1.2]
GEAR_Y_M = [0.0, -3.8, 3.8]


def wheel_z(h_m: float, pitch: float, bank: float, k: int) -> float:
    """Height of gear k's uncompressed wheel bottom above the runway with the
    reference point at h_m, m; bank applied first, then pitch, as the viewer
    turns its model"""
    th, ph = math.radians(pitch), math.radians(bank)
    x, y, z = GEAR_X_M[k], GEAR_Y_M[k], -REF_HEIGHT_M
    return h_m + x * math.sin(th) + (z * math.cos(ph) - y * math.sin(ph)) * math.cos(th)


def lowest_main(
    h_m: float, pitch: float, bank: float, struts: Sequence[float] = (0.0, 0.0, 0.0)
) -> float:
    """Height of the lower main wheel's bottom above the runway, m, with each
    gear's strut compressed by struts"""
    return min(wheel_z(h_m, pitch, bank, k) + struts[k] for k in MAINS)
