"""Alternate airports for a destination: nearby airports with scheduled
service and a runway the aircraft can stop on at its maximum landing weight
in the current weather"""

from dataclasses import dataclass

from metar.Metar import Metar

from ..core.types import MetarLookup
from ..core.weather import is_wet
from ..core.weather import metar_temp
from ..core.weather import metar_wind
from ..planner.generate import Generator
from ..route.divert import Divert
from ..route.divert import landing
from ..takeoff.airframe import a20n

# Closer than this an alternate needs no alternate fuel in FlyByWire's
# prediction, so nothing nearer is offered, nm
MIN_NM = 20
# Alternates offered in the selector
CHOICES = 8
# Autobrake modes that stop the aircraft, best first
BRAKE_ORDER = ("LO", "MED")


@dataclass
class Alternate:
    icao: str
    # e.g. "Glasgow GLA"
    board: str
    # e.g. "Glasgow International Airport"
    name: str
    # Great circle distance from the destination, nm
    distance_nm: float
    # Best runway and the lowest autobrake that stops on it at MLW
    runway: str
    brake: str

    @property
    def label(self) -> str:
        """e.g. "EGPF - 36nm" """
        return f"{self.icao} - {self.distance_nm:.0f}nm"

    @property
    def full_label(self) -> str:
        """e.g. "EGPF Glasgow GLA, Glasgow International Airport · 36 nm" """
        names = ", ".join(part for part in (self.board, self.name) if part)
        return f"{self.icao} {names} · {self.distance_nm:.0f} nm"


def _best_runway(
    divert: Divert, icao: str, metar: Metar | None
) -> tuple[str, str] | None:
    """(runway, autobrake) for the runway needing the least braking at MLW
    in the METAR's wind, None when none stops the aircraft"""
    wind, wet, oat = metar_wind(metar), is_wet(metar), metar_temp(metar)
    best = None
    for runway in divert.runways(icao):
        _, brake = landing(a20n, a20n.mlw, wind, runway, wet, oat_c=oat)
        if brake.mode not in BRAKE_ORDER:
            continue
        rank = (BRAKE_ORDER.index(brake.mode), brake.needed_ft - runway.length_ft)
        if best is None or rank < best[0]:
            best = (rank, runway.name, brake.mode)
    return (best[1], best[2]) if best else None


def alternates(
    divert: Divert,
    generator: Generator,
    destination: str,
    metar: MetarLookup,
    count: int = CHOICES,
) -> list[Alternate]:
    """Suitable alternates for destination, nearest first; metar(icao) gives
    each airport's METAR"""
    info = generator.airports.get(destination)
    if info is None:
        return []
    here = (info["latitude"], info["longitude"])
    found = []
    for near in divert.nearby(*here, altitude_ft=0):
        if near is None or near.icao == destination:
            continue
        # Airline airports only, leaving out military fields
        if generator.airports[near.icao].get("scheduled_service") != "TRUE":
            continue
        distance = near.distance
        if distance < MIN_NM:
            continue
        best = _best_runway(divert, near.icao, metar(near.icao))
        if best is None:
            continue
        board = " ".join(part for part in (near.city, near.iata) if part)
        found.append(Alternate(near.icao, board, near.name, distance, *best))
        if len(found) >= count:
            break
    return found
