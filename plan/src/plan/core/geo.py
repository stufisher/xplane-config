"""Distances, bearings and points on the earth; positions are (lat, lon) in
degrees, distances nm and bearings degrees true."""

import math

from .types import LatLon

EARTH_RADIUS_NM = 3440.065


def nm(a: LatLon, b: LatLon) -> float:
    """Great circle distance from a to b"""
    la1, lo1, la2, lo2 = map(math.radians, (*a, *b))
    h = (
        math.sin((la2 - la1) / 2) ** 2
        + math.cos(la1) * math.cos(la2) * math.sin((lo2 - lo1) / 2) ** 2
    )
    return EARTH_RADIUS_NM * 2 * math.asin(math.sqrt(h))


def flat_nm(a: LatLon, b: LatLon) -> float:
    """Distance from a to b on a flat earth of 60 nm a degree, as charts are
    drawn, so lengths match their scale; for short distances"""
    k = math.cos(math.radians(a[0]))
    return math.hypot(b[0] - a[0], (b[1] - a[1]) * k) * 60


def true_bearing(a: LatLon, b: LatLon) -> float:
    """Initial great circle bearing from a to b"""
    la1, lo1, la2, lo2 = map(math.radians, (*a, *b))
    y = math.sin(lo2 - lo1) * math.cos(la2)
    x = math.cos(la1) * math.sin(la2) - math.sin(la1) * math.cos(la2) * math.cos(
        lo2 - lo1
    )
    return math.degrees(math.atan2(y, x)) % 360


def point_at(p: LatLon, bearing: float, distance: float) -> LatLon:
    """The point distance from p on bearing. Its longitude runs on past 180
    rather than wrapping, which keeps a chart across it in one piece."""
    d = distance / EARTH_RADIUS_NM
    b = math.radians(bearing)
    la1, lo1 = math.radians(p[0]), math.radians(p[1])
    la2 = math.asin(
        math.sin(la1) * math.cos(d) + math.cos(la1) * math.sin(d) * math.cos(b)
    )
    lo2 = lo1 + math.atan2(
        math.sin(b) * math.sin(d) * math.cos(la1),
        math.cos(d) - math.sin(la1) * math.sin(la2),
    )
    return math.degrees(la2), math.degrees(lo2)
