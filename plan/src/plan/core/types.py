"""Shapes shared across the app, named so that signatures say what they hold"""

from typing import TYPE_CHECKING
from typing import Callable
from typing import TypedDict

from metar.Metar import Metar

if TYPE_CHECKING:
    from .fms import FMSPlan

# Degrees, north and east positive
LatLon = tuple[float, float]
# (left, top, right, bottom) on a drawing, px
Box = tuple[float, float, float, float]
# ICAO -> its latest report, None without one
MetarLookup = Callable[[str], Metar | None]
# ICAO -> (IATA code, city), "" for either when unknown
Board = Callable[[str], tuple[str, str]]
# The plan with any arrival chosen in a popup, None without a plan
ArrivalLookup = Callable[[], "FMSPlan | None"]
# (ident, region, kind) of a fix in the airway graph; kind is "RWY" for a runway
GraphNode = tuple[str, str, int | str]
# A subscribed dataref's "name,precision" key -> its value, None until the sim sends it
DrefLookup = Callable[[str], float | None]


class AirportRecord(TypedDict, total=False):
    """The keys the app reads of an airports-py record"""

    icao: str
    iata: str
    # Name
    airport: str
    # e.g. "large_airport"
    type: str
    latitude: float
    longitude: float
    # "TRUE" or "FALSE"
    scheduled_service: str
    # Often wrong, so runway thresholds are used where there are any
    elevation_ft: float | str | None
