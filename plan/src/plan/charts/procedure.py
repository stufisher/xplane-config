"""SID and STAR chart data from the sim's CIFP and apt.dat: every
transition's legs with their fix positions, the holds at their holding
fixes, the runways and the airport's frequencies."""

from dataclasses import dataclass
from dataclasses import field
from dataclasses import replace

from ..core.cifp import Leg
from ..core.cifp import hold_legs
from ..core.cifp import procedure_legs
from ..core.cifp import procedure_names
from ..core.fms import runway_matches
from ..core.geo import nm
from ..core.geo import true_bearing
from ..core.types import LatLon
from ..core.xplane import XPlanePaths
from ..planner.generate import reciprocal_runway
from .chart import Navaid
from .chart import airport_details
from .chart import locate_legs
from .chart import navaid
from .chart import runway_rows
from .chart import vor_dmes_near
from .vfr import magnetic_variation

HOLD_PATHS = ("HF", "HA", "HM")
# A fix without a coded navaid reference is given one from the nearest
# VOR/DMEs this close to it, nm
REFERENCE_NM = 60
REFERENCES_PER_FIX = 2


@dataclass
class ProcedureChart:
    icao: str
    # "SID" or "STAR"
    kind: str
    name: str
    # Runway transition (RW27, RW04B) -> legs
    runway_transitions: dict[str, list[Leg]]
    # Legs every runway and transition shares
    common: list[Leg]
    # En-route transition name -> legs
    enroute: dict[str, list[Leg]]
    # Runway (RW27) -> (threshold, far end), each (lat, lon); far end None
    # when the CIFP lacks the opposite end
    runways: dict[str, tuple[tuple[float, float], tuple[float, float] | None]]
    # Airport reference point, (lat, lon): the runways' middle
    centre: tuple[float, float]
    airport_elevation: int | None = None
    # (service, MHz, name) from apt.dat
    frequencies: list[tuple[str, float, str]] = field(default_factory=list)
    navaids: dict[str, Navaid] = field(default_factory=dict)
    # Transition altitude and level, ft: the procedure's own rows first, then apt.dat
    transition_alt: int | None = None
    transition_level: int | None = None
    # Holding fix -> its hold leg, coded or borrowed, or None when no hold is
    # coded at the fix anywhere in the airport's CIFP
    holds: dict[str, Leg | None] = field(default_factory=dict)
    # Holding fix -> the procedure a borrowed hold comes from, e.g. "R27 missed"
    hold_sources: dict[str, str] = field(default_factory=dict)
    # True minus magnetic at the airport, degrees
    variation: float = 0.0
    # Fix -> its radial and DME from nearby VOR/DMEs, e.g. "JSY R124 D16.7",
    # worked out from positions for fixes the CIFP gives no navaid for
    references: dict[str, list[str]] = field(default_factory=dict)
    # Runway (RW27) and en-route transition to highlight, None for none
    runway: str | None = None
    transition: str | None = None

    @property
    def legs(self) -> list[Leg]:
        """Every leg of the procedure"""
        out = [leg for legs in self.runway_transitions.values() for leg in legs]
        out += self.common
        out += [leg for legs in self.enroute.values() for leg in legs]
        return out

    def runway_legs(self, runway: str | None) -> list[Leg]:
        """Legs of the runway transition serving runway (RW27 or 27), empty
        without one"""
        name = self.runway_transition(runway)
        return self.runway_transitions.get(name, []) if name else []

    def runway_transition(self, runway: str | None) -> str | None:
        """The runway transition serving runway (RW27 or 27)"""
        if not runway:
            return None
        return next(
            (t for t in self.runway_transitions if runway_matches(t, runway)), None
        )

    def flown(self) -> list[Leg]:
        """Legs of the highlighted runway and transition joined in the order
        flown"""
        rw = self.runway_legs(self.runway)
        trans = self.enroute.get(self.transition or "", [])
        if self.kind == "SID":
            return join_legs(rw, self.common, trans)
        return join_legs(trans, self.common, rw)


def join_legs(*parts: list[Leg]) -> list[Leg]:
    """Parts of a procedure joined in the order flown, a fix shared where
    one part ends and the next starts kept once"""
    out: list[Leg] = []
    for legs in parts:
        for leg in legs:
            if out and leg.fix and leg.fix == out[-1].fix and leg.path in ("IF", "TF"):
                continue
            out.append(leg)
    return out


def _is_runway(transition: str) -> bool:
    return transition.startswith("RW")


def procedures_for(paths: XPlanePaths, icao: str, kind: str, runway: str | None):
    """Names of icao's kind (SID or STAR) procedures serving runway (27 or
    RW27), every one when runway is None"""
    names = procedure_names(paths.cifp, icao, kind)
    if not runway:
        return list(names)
    return [
        name
        for name, transitions in names.items()
        if not any(_is_runway(t) for t in transitions)
        or any(runway_matches(t, runway) for t in transitions if _is_runway(t))
    ]


def read_procedure(
    paths: XPlanePaths,
    icao: str,
    kind: str,
    name: str,
    runway: str | None = None,
    transition: str | None = None,
    airport_elevation: int | None = None,
) -> ProcedureChart | None:
    """The SID or STAR's legs grouped into runway, common and en-route
    transitions with their fix positions; runway (RW27) and transition are
    highlighted. None when the CIFP lacks it."""
    runways = runway_rows(paths, icao)
    if not runways:
        return None
    legs = procedure_legs(paths.cifp, icao, kind, name)
    if not legs:
        return None
    locate_legs(paths, icao, legs, runways)

    runway_transitions: dict[str, list[Leg]] = {}
    common: list[Leg] = []
    enroute: dict[str, list[Leg]] = {}
    for leg in legs:
        if _is_runway(leg.transition):
            runway_transitions.setdefault(leg.transition, []).append(leg)
        elif leg.transition in ("", "ALL"):
            common.append(leg)
        else:
            enroute.setdefault(leg.transition, []).append(leg)

    ends = {
        rw: (threshold, runways.get(reciprocal_runway(rw), (None,))[0])
        for rw, (threshold, _) in runways.items()
    }
    lats = [p[0] for p, _ in runways.values()]
    lons = [p[1] for p, _ in runways.values()]
    centre = ((min(lats) + max(lats)) / 2, (min(lons) + max(lons)) / 2)

    frequencies, apt_alt, apt_level = airport_details(paths.apt, icao)
    used = {leg.fix for leg in legs if leg.fix_kind in ("VOR", "NDB")}
    used |= {leg.navaid for leg in legs if leg.navaid}
    navaids = {}
    for ident in sorted(used):
        found = navaid(paths, ident, centre)
        if found:
            navaids[ident] = found

    chart = ProcedureChart(
        icao=icao,
        kind=kind,
        name=name,
        runway_transitions=runway_transitions,
        common=common,
        enroute=enroute,
        runways=ends,
        centre=centre,
        airport_elevation=airport_elevation,
        frequencies=frequencies,
        navaids=navaids,
        transition_alt=next(
            (leg.transition_alt for leg in legs if leg.transition_alt), apt_alt
        ),
        transition_level=apt_level,
        runway=runway,
        transition=transition if transition in enroute else None,
        variation=magnetic_variation(paths, *centre) or 0.0,
    )
    chart.holds, chart.hold_sources = _holds(paths, icao, legs, runway)
    chart.references = _references(paths, legs, centre, navaids)
    return chart


def _references(
    paths: XPlanePaths, legs: list[Leg], centre: LatLon, navaids: dict[str, Navaid]
) -> dict[str, list[str]]:
    """Fix -> radial and DME texts from the nearest VOR/DMEs, for each fix
    without a coded navaid reference; VOR/DMEs the route flies to are left
    out, as its legs name them. Those used are added to navaids."""
    wanted = {
        leg.fix: (leg.lat, leg.lon)
        for leg in legs
        if leg.fix
        and leg.lat is not None
        and leg.fix_kind == "FIX"
        and not fix_position(leg)
    }
    if not wanted:
        return {}
    on_route = {leg.fix for leg in legs if leg.fix_kind == "VOR"}
    reach = max(nm(centre, p) for p in wanted.values()) + REFERENCE_NM
    vors = [
        (nav, var)
        for nav, var in vor_dmes_near(paths, centre, reach)
        if nav.ident not in on_route
    ]
    references = {}
    for fix, position in wanted.items():
        near = sorted(
            (v for v in vors if nm((v[0].lat, v[0].lon), position) <= REFERENCE_NM),
            key=lambda v: nm((v[0].lat, v[0].lon), position),
        )[:REFERENCES_PER_FIX]
        texts = []
        for nav, var in near:
            radial = (true_bearing((nav.lat, nav.lon), position) - var) % 360
            texts.append(
                f"{nav.ident} R{round(radial) % 360:03d} D{nm((nav.lat, nav.lon), position):.1f}"
            )
            navaids.setdefault(nav.ident, nav)
        if texts:
            references[fix] = texts
    return references


def _holds(paths: XPlanePaths, icao: str, legs: list[Leg], runway: str | None):
    """(fix -> hold leg or None, fix -> source of a borrowed hold) for every
    hold leg and holding fix of legs. A holding fix without a hold leg
    borrows one coded at the same fix: the runway's missed approach first,
    then any procedure."""
    holds: dict[str, Leg | None] = {}
    sources: dict[str, str] = {}
    for leg in legs:
        if leg.path in HOLD_PATHS and leg.fix and leg.lat is not None:
            holds.setdefault(leg.fix, leg)
    wanted = [
        leg for leg in legs if leg.holding_fix and leg.fix and leg.fix not in holds
    ]
    if not wanted:
        return holds, sources
    coded = hold_legs(paths.cifp, icao)
    number = (runway or "").removeprefix("RW")

    def rank(found: tuple[str, str, Leg]):
        kind, name, hold = found
        missed_here = (
            kind == "APPCH" and hold.missed and number and name[1:].startswith(number)
        )
        return 0 if missed_here else 1

    for leg in wanted:
        if leg.fix in holds:
            continue
        found = sorted((c for c in coded if c[2].fix == leg.fix), key=rank)
        if not found or leg.lat is None:
            holds[leg.fix] = None
            continue
        kind, name, hold = found[0]
        holds[leg.fix] = replace(hold, lat=leg.lat, lon=leg.lon)
        sources[leg.fix] = f"{name} missed" if kind == "APPCH" and hold.missed else name
    return holds, sources


def _feet(alt: int, transition_alt: int | None) -> str:
    """e.g. "3000 ft", or "FL070" above the transition altitude"""
    return (
        f"FL{alt // 100:03d}"
        if transition_alt and alt > transition_alt
        else f"{alt} ft"
    )


def altitude_words(leg: Leg, transition_alt: int | None = None) -> str:
    """e.g. "at or above 1840 ft", "" without an altitude constraint"""
    if leg.alt1 is None:
        return ""
    alt = _feet(leg.alt1, transition_alt)
    if leg.alt_kind == "+":
        return f"at or above {alt}"
    if leg.alt_kind == "-":
        return f"at or below {alt}"
    if leg.alt_kind == "B" and leg.alt2 is not None:
        return f"between {_feet(leg.alt2, transition_alt)} and {alt}"
    return alt


def speed_words(leg: Leg) -> str:
    """e.g. "max 210 kt", "" without a speed constraint"""
    if not leg.speed:
        return ""
    return {"-": "max ", "+": "min "}.get(leg.speed_kind, "") + f"{leg.speed} kt"


def fix_position(leg: Leg) -> str:
    """The fix as a radial and DME from its navaid, e.g. "GUR R172 D20.5";
    "" when not given"""
    if leg.radial is None or not leg.dme or not leg.navaid or leg.navaid == leg.fix:
        return ""
    return f"{leg.navaid} R{leg.radial:03.0f} D{leg.dme:.1f}"


def position_texts(chart: ProcedureChart, leg: Leg) -> list[str]:
    """The fix's radial and DME, coded or else worked out from nearby
    VOR/DMEs; empty without either"""
    coded = fix_position(leg)
    return [coded] if coded else chart.references.get(leg.fix, [])


def route_text(legs: list[Leg], kind: str, transition_alt: int | None = None) -> str:
    """The legs in words, one phrase per leg, e.g. "Climb on course 268° to
    D3.0 GUR, at or above 1840 ft, then to DIN." """
    verb = "climb" if kind == "SID" else "fly"
    phrases = []
    i = 0
    while i < len(legs):
        leg = legs[i]
        following = legs[i + 1] if i + 1 < len(legs) else None
        turn = {"L": "turn LEFT", "R": "turn RIGHT"}.get(leg.turn, "")
        course = f"{leg.course:03.0f}°" if leg.course is not None else ""
        way = f"{'heading' if leg.path.startswith('V') else 'course'} {course}"
        lead = f"{turn} onto {way}" if turn else f"{verb} on {way}"
        constraints = [altitude_words(leg, transition_alt), speed_words(leg)]
        at = f" ({fix_position(leg)})" if fix_position(leg) else ""
        path = leg.path
        if path in ("CA", "VA", "FA") and leg.alt1 is not None:
            start = f"from {leg.fix}, " if path == "FA" and leg.fix else ""
            text = f"{start}{lead} to {_feet(leg.alt1, transition_alt)}"
            constraints = [speed_words(leg)]
        elif path in ("CD", "FD", "VD") and leg.distance:
            text = f"{lead} to D{leg.distance:.1f} {leg.navaid}".rstrip()
        elif path in ("CI", "VI"):
            text = f"{lead} to intercept"
            if following and following.path == "CF" and following.course is not None:
                more = (
                    f" ({fix_position(following)})" if fix_position(following) else ""
                )
                text += (
                    f" the {following.course:03.0f}° course to {following.fix}{more}"
                )
                constraints += [
                    altitude_words(following, transition_alt),
                    speed_words(following),
                ]
                i += 1
            else:
                text += " the next leg"
        elif path in ("CR", "VR") and leg.radial is not None:
            text = f"{lead} to intercept {leg.navaid} R{leg.radial:03.0f}"
        elif path in ("VM", "FM"):
            start = f"from {leg.fix}, " if path == "FM" and leg.fix else ""
            text = f"{start}{lead}, then radar vectors"
        elif path == "CF":
            how = f"{turn} onto" if turn else "on" if phrases else f"{verb} on"
            text = f"{how} course {course} to {leg.fix}{at}"
        elif path == "FC" and leg.distance:
            text = f"from {leg.fix} on course {course} for {leg.distance:.1f} NM"
        elif path == "AF":
            arc = (
                f"the {leg.dme:.1f} NM {leg.navaid} arc"
                if leg.dme
                else f"the {leg.navaid} arc"
            )
            text = f"{(turn + ' ') if turn else ''}via {arc} to {leg.fix}"
        elif path in HOLD_PATHS:
            side = "LEFT" if leg.turn == "L" else "RIGHT"
            text = f"hold at {leg.fix}, {course} inbound, {side} turns"
        elif path == "IF" and not phrases:
            text = f"from {leg.fix}{at}"
        elif path == "DF":
            text = f"{(turn + ' ') if turn else ''}direct to {leg.fix}{at}"
        elif leg.fix:
            text = f"{(turn + ' ') if turn else ''}to {leg.fix}{at}"
        else:
            text = f"{lead}" if course else ""
        phrases.append(", ".join(p for p in [text] + constraints if p))
        i += 1
    phrases = [p for p in phrases if p]
    if not phrases:
        return "Not in navdata"
    if len(phrases) > 1:
        phrases[-1] = "then " + phrases[-1]
    text = ", ".join(phrases)
    return text[:1].upper() + text[1:] + "."


def route_texts(chart: ProcedureChart) -> list[tuple[str, str]]:
    """(label, route in words) for each runway and en-route transition; a
    runway's takes in the common route"""
    out = []
    ta = chart.transition_alt
    runway_parts = [
        (f"RWY {name.removeprefix('RW')}", legs)
        for name, legs in chart.runway_transitions.items()
    ] or ([("All runways", [])] if chart.common else [])
    for label, legs in runway_parts:
        joined = (
            join_legs(legs, chart.common)
            if chart.kind == "SID"
            else join_legs(chart.common, legs)
        )
        out.append((label, route_text(joined, chart.kind, ta)))
    for name, legs in chart.enroute.items():
        out.append((f"{name} trans", route_text(legs, chart.kind, ta)))
    return out
