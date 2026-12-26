"""Airport diagram data from apt.dat: pavement, runways, the named taxi network,
gates and the tower, for the airport chart."""

import mmap
from dataclasses import dataclass
from dataclasses import field

from ..core.apt import find_airport_rows
from ..core.xplane import XPlanePaths

# Pavement and line node rows: a plain or Bezier node, the closing node of a
# ring, or the end node of an open line
NODE_ROWS = {"111", "112", "113", "114", "115", "116"}
BEZIER_ROWS = {"112", "114", "116"}
CLOSE_ROWS = {"113", "114"}
END_ROWS = {"115", "116"}
# Soft surfaces, drawn as grass rather than pavement
SOFT_SURFACES = {3, 4, 5, 12, 13, 14}


@dataclass
class Node:
    lat: float
    lon: float
    # Bezier control point, None for a plain node
    control: tuple[float, float] | None = None


@dataclass
class Pavement:
    surface: int
    # Outer ring first, then holes
    rings: list[list[Node]]

    @property
    def soft(self) -> bool:
        return self.surface in SOFT_SURFACES


@dataclass
class DiagramRunway:
    width_m: float
    surface: int
    # (name, lat, lon, displaced threshold m) for each end
    ends: list[tuple[str, float, float, float]]


@dataclass
class TaxiEdge:
    name: str
    start: tuple[float, float]
    end: tuple[float, float]


@dataclass
class Gate:
    name: str
    lat: float
    lon: float
    heading: float
    # gate, hangar, tie_down or misc
    kind: str


@dataclass
class AirportDiagram:
    icao: str
    name: str
    elevation: int | None
    pavements: list[Pavement] = field(default_factory=list)
    runways: list[DiagramRunway] = field(default_factory=list)
    taxiways: list[TaxiEdge] = field(default_factory=list)
    gates: list[Gate] = field(default_factory=list)
    tower: tuple[float, float] | None = None
    # (service, MHz, name)
    frequencies: list[tuple[str, float, str]] = field(default_factory=list)


def _node(parts: list[str]) -> Node:
    lat, lon = float(parts[1]), float(parts[2])
    control = (float(parts[3]), float(parts[4])) if parts[0] in BEZIER_ROWS else None
    return Node(lat, lon, control)


def read_diagram(paths: XPlanePaths, icao: str) -> AirportDiagram | None:
    """icao's diagram from apt.dat, None when apt.dat lacks the airport"""
    from .chart import airport_details

    try:
        with (
            open(paths.apt, "rb") as f,
            mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ) as apd,
        ):
            found = find_airport_rows(apd, icao.encode())
    except OSError:
        return None
    if found is None:
        return None
    elevation, rows = found
    diagram = AirportDiagram(icao=icao, name="", elevation=elevation)
    taxi_nodes: dict[str, tuple[float, float]] = {}
    edges = []
    pavement: Pavement | None = None
    ring: list[Node] = []

    for line in rows.splitlines():
        parts = line.split()
        if not parts:
            continue
        code = parts[0]
        if code in NODE_ROWS:
            # Nodes only matter to the pavement being read; lines are skipped
            if pavement is not None and len(parts) >= 3:
                ring.append(_node(parts))
                if code in CLOSE_ROWS or code in END_ROWS:
                    pavement.rings.append(ring)
                    ring = []
            continue
        # Any other row ends the pavement being read
        if pavement is not None:
            if ring:
                pavement.rings.append(ring)
            if pavement.rings:
                diagram.pavements.append(pavement)
            pavement, ring = None, []
        if code == "110" and len(parts) >= 2:
            pavement = Pavement(int(parts[1]) if parts[1].isdigit() else 1, [])
        elif code == "100" and len(parts) >= 26:
            ends = []
            for i in (8, 17):
                ends.append(
                    (
                        parts[i],
                        float(parts[i + 1]),
                        float(parts[i + 2]),
                        float(parts[i + 3]),
                    )
                )
            surface = int(parts[2]) if parts[2].isdigit() else 1
            diagram.runways.append(DiagramRunway(float(parts[1]), surface, ends))
        elif code == "1201" and len(parts) >= 5:
            taxi_nodes[parts[4]] = (float(parts[1]), float(parts[2]))
        elif code == "1202" and len(parts) >= 5:
            # start end direction type [name]; runway edges are named by the runway
            if parts[4].startswith("taxiway") and len(parts) > 5:
                edges.append((parts[1], parts[2], parts[5]))
        elif code == "1300" and len(parts) >= 6:
            name = " ".join(parts[6:]) if len(parts) > 6 else ""
            diagram.gates.append(
                Gate(name, float(parts[1]), float(parts[2]), float(parts[3]), parts[4])
            )
        elif code == "14" and len(parts) >= 3:
            diagram.tower = (float(parts[1]), float(parts[2]))
    if pavement is not None:
        if ring:
            pavement.rings.append(ring)
        if pavement.rings:
            diagram.pavements.append(pavement)

    for start, end, name in edges:
        if start in taxi_nodes and end in taxi_nodes:
            diagram.taxiways.append(TaxiEdge(name, taxi_nodes[start], taxi_nodes[end]))

    diagram.frequencies, _, _ = airport_details(paths.apt, icao)
    return diagram
