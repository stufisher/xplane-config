import json

from nicegui import ui

from ..core.grib import Winds
from ..core.types import ArrivalLookup
from ..planner.enroute import RouteWindPiece
from ..planner.enroute import route_wind

# Colour of each tailwind, kt, from the strongest headwind: the last one whose
# start the wind reaches
WIND_BANDS = [
    (float("-inf"), "#c8102e"),
    (-40, "#f58a80"),
    (-10, "#777777"),
    (10, "#5fa8f5"),
    (40, "#0b4fc4"),
]
# What stands at the edges of the scale's blocks
SCALE_MARKS = ["head", "40", "10", "10", "40", "tail"]
SCALE_BLOCK_PX = 34
# Heights are given in feet below this, else as a flight level
FEET_BELOW = 10000


def band_colour(tailwind: float) -> str:
    return [colour for start, colour in WIND_BANDS if tailwind >= start][-1]


def route_wind_scale() -> str:
    """Colour blocks with the limits under the joins between them"""
    blocks = "".join(
        f'<div style="width: {SCALE_BLOCK_PX}px; height: 8px; background: {colour}"></div>'
        for _, colour in WIND_BANDS
    )
    last = len(SCALE_MARKS) - 1
    marks = "".join(
        f'<span style="position: absolute; left: {n * SCALE_BLOCK_PX}px; '
        f'transform: translateX({0 if n == 0 else -100 if n == last else -50}%)">{mark}</span>'
        for n, mark in enumerate(SCALE_MARKS)
    )
    return (
        f'<div>Route wind, kt<div style="display: flex">{blocks}</div>'
        f'<div style="position: relative; height: 1.3em">{marks}</div></div>'
    )


def piece_text(piece: RouteWindPiece) -> str:
    """e.g. "23 kt headwind at FL340" or "8 kt tailwind at 3,200 ft" """
    kind = "tailwind" if piece.tailwind >= 0 else "headwind"
    if piece.altitude < FEET_BELOW:
        height = f"{round(piece.altitude, -2):,.0f} ft"
    else:
        height = f"FL{piece.altitude / 100:03.0f}"
    return f"{abs(piece.tailwind):.0f} kt {kind} at {height}"


class RouteWind:
    """Colours the route on the map by its wind"""

    def __init__(self, plan: ArrivalLookup):
        # The plan drawn on the map
        self._plan = plan
        self._leaflet = None
        self._winds: Winds | None = None
        # Pieces on the map, as sent to the browser
        self._drawn = "[]"

    def build(self, leaflet: ui.leaflet):
        self._leaflet = leaflet
        self._winds = None
        self._drawn = "[]"
        # Not among the map's saved layers, so drawn again each time it initialises
        leaflet.on("init", self._send)

    def show(self, winds: Winds | None):
        """Colour the route by the winds, or give it back its own without any"""
        self._winds = winds
        self.update()

    def update(self):
        """Draw again when the route or the winds have changed"""
        plan = self._plan() if self._winds else None
        pieces = json.dumps(
            [
                [
                    [round(v, 5) for v in piece.start],
                    [round(v, 5) for v in piece.end],
                    band_colour(piece.tailwind),
                    piece_text(piece),
                ]
                for piece in (route_wind(plan, self._winds) if plan else [])
            ]
        )
        if pieces != self._drawn:
            self._drawn = pieces
            self._send()

    def _send(self):
        self._leaflet.client.run_javascript(
            f"routeWind({self._leaflet.id}, {self._drawn})"
        )
