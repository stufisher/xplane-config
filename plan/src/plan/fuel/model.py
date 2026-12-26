"""A320 fuel prediction: trip, reserves and block fuel for a route, and the
fuel tanks' layout for a block. The prediction is ported from FlyByWire's
A32NX FMGC (A32NX_FuelPred.ts and runFuelPredComputation in
A32NX_FMCMainDisplay.ts, GPL-3.0):
https://github.com/flybywiresim/aircraft/tree/master/fbw-a32nx"""

from dataclasses import dataclass
from typing import Sequence

# Polynomial coefficients from FlyByWire's A32NX_FuelPred.ts; row i is the
# power of the second argument, column j the power of the first
AIR_DISTANCE = (
    (-5.64e-2, 1.0, -3.3e-7, 1.38e-10, -8.55e-15, -3.73e-18, 4.77e-22),
    (-1.06e-3, -2.22e-3, -8.92e-10, 1.31e-12, -4.3e-16, 4.02e-20, 0),
    (9.93e-5, 4.89e-6, 1.75e-11, -6.27e-15, 6.91e-19, 0, 0),
    (1.12e-7, -1.11e-8, -1.14e-13, 1.73e-17, 0, 0, 0),
    (-1.3e-8, 3.04e-11, -2.14e-16, 0, 0, 0, 0),
    (-4.07e-12, -5.5e-14, 0, 0, 0, 0, 0),
    (3.74e-13, 0, 0, 0, 0, 0, 0),
)
TRIP_FUEL = (
    (4.069435e2, 1.080068e1, 1.868617e-3, 4.469823e-6, -1.075694e-9, 1.699993e-13),
    (-1.429171e1, -8.078463e-2, -7.557951e-5, -6.795487e-9, -1.238178e-12, 0),
    (1.984013e-1, 6.804436e-4, 2.789351e-7, 2.353046e-11, 0, 0),
    (-1.330668e-3, -2.25176e-6, -3.946554e-10, 0, 0, 0),
    (3.930031e-6, 2.634909e-9, 0, 0, 0, 0),
    (-4.209321e-9, 0, 0, 0, 0, 0),
)
TRIP_TIME = (
    (-2.307264e2, 1.161741, -1.208222e-3, 1.002013e-7, -2.440974e-11, 4.213891e-15),
    (4.151808, -1.124149e-2, 9.688891e-6, -1.392537e-10, -3.745942e-14, 0),
    (-2.846925e-2, 5.22107e-5, -2.83909e-8, 5.961502e-13, 0, 0),
    (8.892639e-5, -1.087864e-7, 2.572222e-11, 0, 0, 0),
    (-1.236801e-7, 8.777364e-11, 0, 0, 0, 0),
    (5.521856e-11, 0, 0, 0, 0, 0),
)
TRIP_CORRECTION = (
    (-4.502431, -2.21216e-3, 1.379723e-5, 9.07125e-8, 3.29184e-12, 3.007572e-18),
    (-1.410121e-1, 7.319389e-4, -1.299149e-6, -5.614996e-10, -1.37133e-14, 0),
    (3.467151e-3, -1.438481e-6, 7.152032e-9, 9.475944e-13, 0, 0),
    (-2.559041e-5, -4.887061e-9, -1.067236e-11, 0, 0, 0),
    (7.616725e-8, 1.34523e-11, 0, 0, 0, 0),
    (-7.977101e-11, 0, 0, 0, 0, 0),
)
ALTN_TIME = (
    (-2.491288e1, 4.715493e-1, -8.365416e-4, -2.578474e-6, 2.125971e-8, -3.165746e-11),
    (2.537249e-1, -1.867867e-3, 1.154863e-5, -6.299859e-8, 1.098651e-10, 0),
    (1.299638e-4, 5.2211e-6, 3.780907e-8, -1.382036e-10, 0, 0),
    (-1.363711e-5, -3.246849e-8, 1.174097e-10, 0, 0, 0),
    (5.570762e-8, -3.60517e-11, 0, 0, 0, 0),
    (-5.290598e-11, 0, 0, 0, 0, 0),
)
ALTN_FUEL = (
    (-1.150449e3, 2.32835e1, -2.914237e-2, -6.834285e-5, 6.611919e-7, -1.041647e-9),
    (1.12289e1, -2.179675e-1, 3.322086e-4, -1.966203e-6, 3.776331e-9, 0),
    (3.39762e-2, 1.309511e-3, 1.089408e-6, -5.094745e-9, 0, 0),
    (-8.409842e-4, -4.082921e-6, 4.695926e-9, 0, 0, 0),
    (3.119312e-6, 1.397091e-9, 0, 0, 0, 0),
    (-3.065377e-9, 0, 0, 0, 0, 0),
)
ALTN_CORRECTION = (
    (5.7353e1, -1.087438e-1, 2.945632e-4, -1.440854e-6, 4.636839e-9, -5.967608e-12),
    (-1.495235, 1.909434e-3, -1.015931e-7, -7.0372e-9, 1.818587e-11, 0),
    (1.484228e-2, -8.755315e-6, 7.469694e-9, -2.930156e-11, 0, 0),
    (-7.065761e-5, 1.559773e-8, 2.51184e-11, 0, 0, 0),
    (1.596208e-7, -2.479681e-11, 0, 0, 0, 0),
    (-1.354973e-10, 0, 0, 0, 0, 0),
)
HOLDING_FF = (
    (
        -7.241814e1,
        1.547344e2,
        -9.771374,
        2.825355e-1,
        -4.163005e-3,
        3.112997e-5,
        -9.425687e-8,
    ),
    (-8.776689e1, 4.591613, -9.195936e-2, 9.173242e-4, -4.938582e-6, 1.249467e-8, 0),
    (8.290402e-1, -3.535182e-2, 5.086226e-4, -2.918997e-6, 5.495734e-9, 0, 0),
    (-3.263924e-3, 1.145225e-4, -1.177681e-6, 3.652267e-9, 0, 0, 0),
    (5.285811e-6, -1.484045e-7, 8.385686e-10, 0, 0, 0, 0),
    (-2.100748e-9, 5.800337e-11, 0, 0, 0, 0, 0),
    (-1.558294e-12, 0, 0, 0, 0, 0, 0),
)

# Weight the trip and alternate tables are for, t
REF_WEIGHT_T = 55
# FlyByWire's defaults: taxi, t; route reserve, % of trip; final holding, min
TAXI_T = 0.2
ROUTE_RESERVE_PCT = 5
FINAL_HOLDING_MIN = 30
# Minimum route reserve, minutes of final holding
ROUTE_RESERVE_MIN_MIN = 5
# Final holding level, FL, as FlyByWire uses
FINAL_HOLDING_FL = 120
# Ranges the trip and alternate polynomials are fitted for
TRIP_NM = (20, 3100)
TRIP_FL = (100, 390)
ALTN_NM = (20, 200)
ALTN_FL = (100, 290)


def _poly(coeffs: Sequence[Sequence[float]], first: float, second: float) -> float:
    """sum coeffs[i][j] * second**i * first**j"""
    return sum(
        c * second**i * first**j
        for i, row in enumerate(coeffs)
        for j, c in enumerate(row)
        if c
    )


def air_distance(ground_nm: float, tailwind_kt: float) -> float:
    """Air distance, nm, for a ground distance with a tailwind (negative for
    a headwind)"""
    return round(_poly(AIR_DISTANCE, ground_nm, tailwind_kt))


def holding_ff(zfw_t: float, fl: float) -> float:
    """Holding fuel flow of both engines, kg/h"""
    return 2 * round(_poly(HOLDING_FF, zfw_t, fl))


def alternate_fl(distance_nm: float) -> int:
    """FlyByWire's alternate cruise level for the distance to the alternate"""
    if distance_nm > 200:
        return 310
    return 220 if distance_nm > 100 else 100


@dataclass
class FuelPlan:
    """Fuel for a route, t; times in minutes. trip and alternate are None
    outside the ranges their polynomials cover"""

    zfw: float
    taxi: float
    trip: float | None
    trip_min: float | None
    route_reserve: float | None
    alternate: float | None
    alternate_min: float | None
    final: float
    extra: float
    air_nm: float
    tailwind_kt: float
    fl: int

    @property
    def block(self) -> float | None:
        if self.trip is None:
            return None
        return (
            self.taxi
            + self.trip
            + self.route_reserve
            + (self.alternate or 0)
            + self.final
            + self.extra
        )

    @property
    def min_destination(self) -> float:
        """Alternate and final reserve, the least fuel to land with"""
        return (self.alternate or 0) + self.final


def fuel_plan(
    zfw_kg: float,
    ground_nm: float,
    fl: int,
    tailwind_kt: float = 0.0,
    alternate_nm: float | None = None,
    alternate_tailwind_kt: float = 0.0,
    taxi: float = TAXI_T,
    extra: float = 0.0,
) -> FuelPlan:
    """Fuel for ground_nm at flight level fl, as FlyByWire's FMGC predicts it"""
    zfw = zfw_kg / 1000
    holding = holding_ff(zfw, FINAL_HOLDING_FL)
    final = FINAL_HOLDING_MIN / 60 * holding / 1000

    alternate = alternate_min = None
    if alternate_nm is not None:
        altn_fl = alternate_fl(alternate_nm)
        altn_air = air_distance(round(alternate_nm), alternate_tailwind_kt)
        if alternate_nm < 20:
            alternate = alternate_min = 0.0
        elif ALTN_NM[0] < altn_air < ALTN_NM[1] and ALTN_FL[0] <= altn_fl < ALTN_FL[1]:
            deviation = (zfw + final - REF_WEIGHT_T) * round(
                _poly(ALTN_CORRECTION, altn_air, altn_fl)
            )
            alternate = (round(_poly(ALTN_FUEL, altn_air, altn_fl)) + deviation) / 1000
            alternate_min = round(_poly(ALTN_TIME, altn_air, altn_fl))

    air = air_distance(round(ground_nm), tailwind_kt)
    trip = trip_min = route_reserve = None
    if TRIP_NM[0] <= air <= TRIP_NM[1] and TRIP_FL[0] <= fl <= TRIP_FL[1]:
        deviation = (zfw + final + (alternate or 0) - REF_WEIGHT_T) * round(
            _poly(TRIP_CORRECTION, air, fl)
        )
        trip = (round(_poly(TRIP_FUEL, air, fl)) + deviation) / 1000
        trip_min = round(_poly(TRIP_TIME, air, fl))
        route_reserve = max(
            ROUTE_RESERVE_PCT * trip / 100, ROUTE_RESERVE_MIN_MIN / 60 * holding / 1000
        )
    return FuelPlan(
        zfw=zfw,
        taxi=taxi,
        trip=trip,
        trip_min=trip_min,
        route_reserve=route_reserve,
        alternate=alternate,
        alternate_min=alternate_min,
        final=final,
        extra=extra,
        air_nm=air,
        tailwind_kt=tailwind_kt,
        fl=fl,
    )


@dataclass
class Tank:
    index: int
    # Lateral position, m, positive right
    x: float
    capacity_kg: float
    # Fore and aft position as the sim gives it, m
    z: float = 0.0

    @property
    def side(self) -> str:
        """ "L", "C" or "R" """
        if abs(self.x) < CENTRE_X_M:
            return "C"
        return "R" if self.x > 0 else "L"


# Tanks this close to the centreline are centre tanks, m
CENTRE_X_M = 1.0


def tanks_from_sim(
    capacity_total_kg: float,
    ratios: Sequence[float],
    xs: Sequence[float],
    count: int,
    zs: Sequence[float] = (),
) -> list[Tank]:
    """The sim's tanks that hold fuel, from its total capacity, each tank's
    share of it and lateral and fore and aft position"""

    def at(values: Sequence[float | None], i: int):
        return (
            values[i] if values and i < len(values) and values[i] is not None else 0.0
        )

    tanks = []
    for i in range(count):
        ratio = ratios[i] if i < len(ratios) else 0
        if ratio and ratio > 0:
            tanks.append(Tank(i, at(xs, i), capacity_total_kg * ratio, at(zs, i)))
    return tanks


def moved_cg(
    weight_kg: float,
    cg_z: float,
    tanks: list[Tank],
    contents: list[float],
    wanted: dict[int, float],
) -> tuple[float, float] | None:
    """(CG position, m, and weight, kg) once the tanks hold wanted (index ->
    kg) instead of contents; None if nothing would be left"""
    z = {t.index: t.z for t in tanks}
    changes = {
        i: kg - (contents[i] if i < len(contents) else 0) for i, kg in wanted.items()
    }
    moment = weight_kg * cg_z + sum(kg * z.get(i, 0.0) for i, kg in changes.items())
    new_weight = weight_kg + sum(changes.values())
    if new_weight <= 0:
        return None
    return moment / new_weight, new_weight


def fill_order(tanks: list[Tank]) -> list[list[Tank]]:
    """Groups of tanks filled together, in order: the wing tanks from the
    outermost pair in, each pair evenly, then the centre"""
    wings = [t for t in tanks if t.side != "C"]
    groups = {}
    for t in wings:
        groups.setdefault(round(abs(t.x), 1), []).append(t)
    ordered = [groups[k] for k in sorted(groups, reverse=True)]
    centre = [t for t in tanks if t.side == "C"]
    return ordered + ([centre] if centre else [])


def layout(tanks: list[Tank], total_kg: float) -> dict[int, float]:
    """Tank index -> kg holding total_kg, filling in fill_order; emptying to a
    smaller total takes the centre first, then the wings from the inside out.
    More than the tanks hold fills them all"""
    remaining = max(total_kg, 0)
    result = {t.index: 0.0 for t in tanks}
    for group in fill_order(tanks):
        capacity = sum(t.capacity_kg for t in group)
        take = min(remaining, capacity)
        for t in group:
            result[t.index] = take * t.capacity_kg / capacity if capacity else 0.0
        remaining -= take
    return result


def tank_names(tanks: list[Tank]) -> dict[int, str]:
    """Tank index -> name: Left, Centre and Right, with inner and outer when
    a wing has two tanks, and numbered from the fuselage out with more"""
    names = {}
    for side, word in (("L", "Left"), ("C", "Centre"), ("R", "Right")):
        on_side = sorted((t for t in tanks if t.side == side), key=lambda t: abs(t.x))
        if len(on_side) == 1:
            names[on_side[0].index] = word
        elif len(on_side) == 2 and side != "C":
            names[on_side[0].index] = f"{word} inner"
            names[on_side[1].index] = f"{word} outer"
        else:
            for n, t in enumerate(on_side, 1):
                names[t.index] = f"{word} {n}"
    return names
