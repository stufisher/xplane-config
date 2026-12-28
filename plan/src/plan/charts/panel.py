import os
import threading
from typing import TYPE_CHECKING
from typing import Callable

from nicegui import events
from nicegui import run
from nicegui import ui

from ..core import paths
from ..core.fms import FMSPlan
from ..core.types import ArrivalLookup
from ..core.types import MetarLookup
from ..core.weather import metar_wind
from ..core.xplane import XPlanePaths
from ..planner.generate import Generator
from ..planner.generate import reciprocal_runway
from ..route.divert import Divert
from ..route.divert import runway_ends
from .airport_diagram import read_diagram
from .airport_view import AIRCRAFT_ID
from .airport_view import airport_svg
from .airport_view import projection as airport_projection
from .chart import approach_label
from .chart import approach_names
from .chart import chart_airports
from .chart import read_approach
from .chart import traffic_patterns
from .chart_view import briefing_html
from .chart_view import chart_svg
from .chart_view import key_html
from .chart_view import plan_svg
from .chart_view import profile_svg
from .chart_view import profile_tables_html
from .procedure import procedures_for
from .procedure import read_procedure
from .procedure_view import procedure_briefing_html
from .procedure_view import procedure_plan_svg
from .procedure_view import procedure_svg
from .procedure_view import procedure_text_html
from .vfr import read_vfr
from .vfr_view import vfr_svg

if TYPE_CHECKING:
    from ..core.plan import Plan

# Called with (icao, kind, approach, runway, procedure) of the chart picked
ChartPicked = Callable[[str | None, str, str | None, str | None, str | None], None]

# Chart kinds drawn from a SID or STAR
PROCEDURE_KINDS = ("SID", "STAR")
# Chart kinds with a split layout
SPLIT_KINDS = ("Approach", *PROCEDURE_KINDS)
# Most airports offered while typing in the chart's airport search
AIRPORT_MATCHES = 50

# Drawn charts, kept so each is only built once; delete to redraw
CACHE_DIR = os.path.join(paths.CACHE_DIR, "charts")


def _cache_path(*key: str | bool | None) -> str:
    name = "_".join(str(part) for part in key).replace(os.sep, "-")
    return os.path.join(CACHE_DIR, f"{name}.svg")


def _cached_svg(path: str, build: Callable[[], str]) -> tuple[str, bool]:
    """The SVG saved at path, else built and saved there, and whether it
    came from the cache"""
    try:
        with open(path, encoding="utf-8") as f:
            return f.read(), True
    except OSError:
        pass
    svg = build()
    os.makedirs(CACHE_DIR, exist_ok=True)
    # Written aside then renamed, so a browser opening the same chart never
    # reads a part-written file
    partial = f"{path}.{os.getpid()}.{threading.get_ident()}"
    with open(partial, "w", encoding="utf-8") as f:
        f.write(svg)
    os.replace(partial, path)
    return svg, False


CHART_KINDS = ("Approach", "SID", "STAR", "VFR", "Airport")


class AirportSelect(ui.select):
    """Airport select whose pick is the ICAO starting the picked label, as
    the options change while typing and the browser's index may be stale"""

    def _event_args_to_value(self, e: events.GenericEventArguments):
        if not isinstance(e.args, dict):
            return super()._event_args_to_value(e)
        label = str(e.args.get("label") or "")
        icao = label.split(" ", 1)[0] or None
        # Kept in the options so the select still shows the pick
        if icao and icao not in self.options:
            self.options[icao] = label
        return icao


# ICAO -> label of every airport with procedures, by X-Plane root, shared by
# every panel and read on first use
_airports: dict[str, dict[str, str]] = {}


class ChartPanel:
    """Approach, SID, STAR, VFR and airport charts, in a popup or drawn
    into a page. Without plan there's no aircraft or "Here" button; without
    metar the starting runway is the traffic pattern's or the first; without
    shown_arrival the charts open on no airport."""

    def __init__(
        self,
        plan: "Plan | None",
        paths: XPlanePaths,
        generator: Generator,
        divert: Divert,
        metar: MetarLookup | None = None,
        shown_arrival: ArrivalLookup | None = None,
    ):
        self._plan = plan
        self._paths = paths
        self._generator = generator
        self._divert = divert
        self._metar = metar
        self._shown_arrival = shown_arrival
        # ICAO -> label of every airport with procedures, once read
        self._airports: dict[str, str] | None = None
        # Airport chart element and its projection while it's shown, for
        # placing the aircraft on it
        self._aircraft = None
        self._dialog = None
        self._card = None
        # Approach chart layout, kept between showings
        self._split = False

    def build(self):
        with ui.dialog() as self._dialog:
            # The chart fits the window and zooms itself, so the card never scrolls
            self._card = (
                ui.card()
                .classes("gap-1 no-wrap")
                .style(
                    "max-width: 95vw; max-height: calc(100vh - 48px); overflow: hidden"
                )
            )

    def update_aircraft(self):
        """Place the aircraft on the airport chart at its position and
        heading, hidden when the sim gives no position"""
        if (
            not self._aircraft
            or not self._plan
            or not (self._dialog and self._dialog.value)
        ):
            return
        host, project = self._aircraft
        if project is None or host.is_deleted:
            self._aircraft = None
            return
        loc = self._plan.location
        if loc.latitude is None or loc.longitude is None:
            script = f'document.querySelector("#{host.html_id} #{AIRCRAFT_ID}")?.setAttribute("visibility", "hidden")'
        else:
            x, y = project((loc.latitude, loc.longitude))
            script = (
                f'(() => {{ const g = document.querySelector("#{host.html_id} #{AIRCRAFT_ID}");'
                f" if (!g) return;"
                f' g.setAttribute("transform", "translate({x:.1f} {y:.1f}) rotate({loc.psi or 0:.0f})");'
                f' g.setAttribute("visibility", "visible"); }})()'
            )
        with host:
            ui.run_javascript(script)

    def _airport_options(self, current: str | None, typed: str | None = None):
        """Airports whose ICAO or name contains typed, ICAO matches first,
        with current kept so the select still shows it"""
        needle = (typed or "").strip().upper()
        matches = {}
        if needle:
            icao_first = sorted(
                (
                    icao
                    for icao, label in self._airports.items()
                    if needle in label.upper()
                ),
                key=lambda icao: not icao.startswith(needle),
            )
            matches = {
                icao: self._airports[icao] for icao in icao_first[:AIRPORT_MATCHES]
            }
        if current in self._airports:
            matches.setdefault(current, self._airports[current])
        return matches

    async def show(self, choose: bool = True):
        """Approach, SID, STAR, VFR or airport chart drawn from the sim's navdata,
        starting on the arrival in use, the diversion's while diverting; with
        choose any airport and approach can be picked at the top, else they
        stay the arrival's"""
        plan = self._shown_arrival() if self._shown_arrival else None
        if not choose and (not plan or not plan.APP):
            ui.notify("No approach in the plan", type="warning")
            return
        await self._load_airports()
        self._card.clear()
        start = self._fill(
            self._card,
            plan,
            plan.ADES if plan else None,
            plan.APP if plan else None,
            choose,
            self._dialog.close,
        )
        self._dialog.open()
        await start()

    async def show_airport(self, icao: str):
        """Airport chart of icao, any other chart or airport pickable"""
        await self._load_airports()
        self._card.clear()
        start = self._fill(
            self._card, None, icao, None, True, self._dialog.close, kind="Airport"
        )
        self._dialog.open()
        await start()

    async def show_procedure(self, which: str):
        """Chart of the SID or STAR (which) in use, any other chart or airport
        pickable; nothing without one"""
        plan = self._shown_arrival() if self._shown_arrival else None
        if not plan or not getattr(plan, which):
            return
        await self._load_airports()
        self._card.clear()
        icao, approach = (plan.ADEP, None) if which == "SID" else (plan.ADES, plan.APP)
        start = self._fill(
            self._card, plan, icao, approach, True, self._dialog.close, kind=which
        )
        self._dialog.open()
        await start()

    async def fill(
        self,
        container: ui.element,
        icao: str | None = None,
        approach: str | None = None,
        kind: str = "Approach",
        runway: str | None = None,
        procedure: str | None = None,
        shown: ChartPicked | None = None,
    ):
        """The charts drawn into container, filling it, starting on icao's
        approach, or its chart of another kind for runway (27) and the SID or
        STAR procedure, when given; the header wraps on narrow screens.
        shown(icao, kind, approach, runway, procedure) is called with each
        chart picked, the last three None when the kind has none"""
        await self._load_airports()
        start = self._fill(
            container,
            None,
            icao,
            approach,
            True,
            None,
            wrap=True,
            kind=kind,
            start_runway=runway,
            start_procedure=procedure,
            shown=shown,
        )
        await start()

    async def _load_airports(self):
        if self._airports is None:
            root = self._paths.root
            if root not in _airports:
                _airports[root] = await run.io_bound(
                    chart_airports, self._paths, self._generator.airports
                )
            self._airports = _airports[root]

    def _fill(
        self,
        container: ui.element,
        plan: FMSPlan | None,
        start_airport: str | None,
        start_approach: str | None,
        choose: bool,
        close: Callable[[], ui.dialog] | None = None,
        wrap: bool = False,
        kind: str = "Approach",
        start_runway: str | None = None,
        start_procedure: str | None = None,
        shown: ChartPicked | None = None,
    ):
        """Builds the header and chart area in container; returns the
        coroutine function that draws the first chart. plan is the shown
        arrival, close a button's action when given, wrap lets the header
        wrap and kind is the first chart's type, on start_runway and
        start_procedure when given; shown is told of each chart picked"""
        start_kind = kind
        options = self._airport_options(start_airport)
        if start_airport and start_airport not in options:
            # The diagram comes from apt.dat, so an airport without
            # procedures is offered too
            name = self._generator.airports.get(start_airport, {}).get("airport")
            if name is None:
                start_airport = None
            else:
                options[start_airport] = f"{start_airport} {name}".strip()
        with container:
            header = "flex-wrap gap-2" if wrap else "no-wrap justify-between"
            # chart-controls lets a page style the control rows apart from the chart
            with ui.row().classes(f"chart-controls w-full items-center {header}"):
                # Holds only the airports matching what's typed, as the full
                # list is too big to send to the browser
                airport_select = (
                    AirportSelect(
                        options,
                        value=start_airport,
                        with_input=True,
                        label="Airport",
                    )
                    .props("dense")
                    .classes("chart-airport")
                    .style("min-width: 260px")
                )
                airport_select.on(
                    "input-value",
                    lambda e: airport_select.set_options(
                        self._airport_options(airport_select.value, e.args)
                    ),
                )
                here_button = ui.button(icon="my_location").props("flat round dense")
                here_button.tooltip("Airport chart of the airport nearest the aircraft")
                kind = (
                    ui.select(list(CHART_KINDS), value=start_kind, label="Chart")
                    .props("dense")
                    .classes("chart-kind shrink-0")
                    .style("width: 110px")
                )
                # Fixed-width slots, so the header keeps its layout whichever
                # controls the chart type shows
                with (
                    ui.element("div")
                    .classes("chart-pick shrink-0")
                    .style("width: 220px")
                ):
                    approach_select = (
                        ui.select({}, label="Approach").props("dense").classes("w-full")
                    )
                    # SIDs or STARs serving the runway picked
                    procedure_select = (
                        ui.select({}, label="Procedure")
                        .props("dense")
                        .classes("w-full")
                    )
                with (
                    ui.element("div")
                    .classes("chart-runway shrink-0")
                    .style("width: 90px")
                ):
                    # The runway whose circuit the VFR chart shows, or whose
                    # SIDs or STARs are offered
                    runway_select = (
                        ui.select({}, label="Runway").props("dense").classes("w-full")
                    )
                with (
                    ui.element("div")
                    .classes("chart-layout shrink-0")
                    .style("width: 80px")
                ):
                    # Split gives the chart's text as HTML around its images,
                    # readable on small screens
                    layout = ui.switch("Split", value=self._split).props("dense")
                runway_select.set_visibility(False)
            # The arrival's own charts keep its airport and approach, with its
            # airport diagram the other choice
            if not choose:
                airport_select.set_visibility(False)
                here_button.set_visibility(False)
                kind.set_options(["Approach", "Airport"], value="Approach")
            # Nearest the aircraft, so only with a sim
            if not self._plan:
                here_button.set_visibility(False)
            image = ui.column().classes("chart-image w-full shrink-0 gap-0")
            with ui.row().classes("chart-controls gap-1 items-center"):
                # Shown while the chart is the saved drawing
                cached_icon = ui.icon("cached", size="xs").classes("text-grey")
                cached_icon.tooltip("Saved drawing")
                cached_icon.set_visibility(False)
                redraw_button = ui.button("Redraw").props("flat dense")
                redraw_button.tooltip(
                    "Clear this chart's saved drawing and draw it again"
                )
                if close:
                    ui.button("Close", on_click=close).props("flat dense")

        # Draws can overlap while a chart builds; only the latest is shown.
        # paths are the shown chart's saved SVGs, cleared by Redraw
        drawing = {"latest": 0, "paths": []}

        async def draw():
            drawing["latest"] += 1
            mine = drawing["latest"]
            icao, approach = airport_select.value, approach_select.value
            vfr = kind.value == "VFR"
            diagram = kind.value == "Airport"
            which = kind.value if kind.value in PROCEDURE_KINDS else None
            procedure = procedure_select.value
            approach_select.set_visibility(choose and kind.value == "Approach")
            layout.set_visibility(kind.value in SPLIT_KINDS)
            self._split = layout.value
            split = kind.value in SPLIT_KINDS and layout.value
            runway_select.set_visibility(choose and (vfr or which is not None))
            procedure_select.set_visibility(choose and which is not None)
            if shown:
                shown(
                    icao,
                    kind.value,
                    approach if kind.value == "Approach" else None,
                    runway_select.value if vfr or which else None,
                    procedure if which else None,
                )
            # A spinner while the chart is read and drawn, which can take a
            # few seconds with new relief tiles or the airspace file to read
            if icao:
                image.clear()
                with image:
                    with (
                        ui.row()
                        .classes("items-center")
                        .style("width: 760px; height: 200px")
                    ):
                        ui.spinner(size="lg")
                        what = (
                            "VFR"
                            if vfr
                            else "airport"
                            if diagram
                            else (procedure if which else approach) or ""
                        )
                        ui.label(f"Drawing {icao} {what} chart...")
            if diagram:
                chart = (
                    await run.io_bound(self._airport_diagram, icao) if icao else None
                )
            elif which:
                chart = (
                    await run.io_bound(
                        self._procedure_chart,
                        icao,
                        which,
                        procedure,
                        runway_select.value,
                        planned(which, icao, procedure)[2],
                    )
                    if icao and procedure
                    else None
                )
            elif vfr:
                chart = (
                    await run.io_bound(
                        read_vfr,
                        self._paths,
                        self._generator,
                        icao,
                        runway_select.value,
                    )
                    if icao
                    else None
                )
            else:
                chart = (
                    await self.approach_chart(icao, approach)
                    if icao and approach
                    else None
                )
            # Airspace, reporting points and relief tiles are read or
            # downloaded, so off the UI thread
            paths = []
            if chart is None:
                svg = None
                cached = False
            elif diagram:
                paths = [_cache_path("airport", icao)]
                svg, cached = await run.io_bound(
                    _cached_svg, paths[0], lambda: airport_svg(chart)
                )
            elif which:
                name = f"{which.lower()}-plan" if split else which.lower()
                build = procedure_plan_svg if split else procedure_svg
                paths = [
                    _cache_path(
                        name,
                        icao,
                        procedure,
                        runway_select.value,
                        chart.transition,
                        True,
                    )
                ]
                svg, cached = await run.io_bound(
                    _cached_svg, paths[0], lambda: build(chart, True)
                )
            elif vfr:
                runway = runway_select.value
                paths = [_cache_path("vfr", icao, runway, True)]
                svg, cached = await run.io_bound(
                    _cached_svg, paths[0], lambda: vfr_svg(chart, True)
                )
            elif split:
                paths = [
                    _cache_path("approach-plan", icao, approach, True),
                    _cache_path("approach-profile", icao, approach),
                ]
                plan_image, plan_cached = await run.io_bound(
                    _cached_svg, paths[0], lambda: plan_svg(chart, True)
                )
                profile_image, profile_cached = await run.io_bound(
                    _cached_svg, paths[1], lambda: profile_svg(chart)
                )
                svg, cached = plan_image, plan_cached and profile_cached
            else:
                # The chart's own ICAO and title line shows when the selectors don't
                paths = [_cache_path("approach", icao, approach, not choose, True)]
                svg, cached = await run.io_bound(
                    _cached_svg, paths[0], lambda: chart_svg(chart, not choose, True)
                )
            if mine != drawing["latest"]:
                return
            drawing["paths"] = paths
            redraw_button.set_visibility(svg is not None)
            cached_icon.set_visibility(cached)
            image.clear()
            with image:
                if not icao:
                    ui.label("Choose an airport").classes("chart-message")
                    return
                if chart is None:
                    if vfr or diagram:
                        missing = icao
                    elif which:
                        missing = (
                            f"{procedure} at {icao}"
                            if procedure
                            else f"{which} at {icao}"
                        )
                    else:
                        missing = f"{approach} at {icao}"
                    ui.label(f"No {missing} in the sim's navdata").classes(
                        "chart-message"
                    )
                    return
                if split:
                    # Images scale to the width and the column scrolls, so
                    # they aren't pan-zoomed
                    self._aircraft = None
                    with ui.element("div").classes("chart-split"):
                        if which:
                            ui.html(procedure_briefing_html(chart), sanitize=False)
                            ui.html(svg, sanitize=False).classes("chart-split-image")
                            ui.html(procedure_text_html(chart), sanitize=False).classes(
                                "flex flex-col gap-2"
                            )
                            ui.html(key_html(procedure=True), sanitize=False)
                            return
                        ui.html(briefing_html(chart, not choose), sanitize=False)
                        ui.html(plan_image, sanitize=False).classes("chart-split-image")
                        ui.html(profile_image, sanitize=False).classes(
                            "chart-split-image"
                        )
                        ui.html(profile_tables_html(chart), sanitize=False).classes(
                            "flex flex-col gap-1"
                        )
                        ui.html(key_html(), sanitize=False)
                    return
                # Live SVG, drawn by plan itself, so it zooms and pans sharp by
                # its viewBox
                host = ui.html(svg, sanitize=False).classes("shrink-0 pan-zoom")
                host.tooltip("Scroll to zoom, drag to pan, double-click to reset")
                ui.run_javascript(f"panZoom('{host.html_id}')")
                # The airport chart shows the aircraft, moved once a second
                self._aircraft = (host, airport_projection(chart)) if diagram else None
                self.update_aircraft()

        def runways_for(icao: str | None):
            """The airport's runway ends, starting on one apt.dat gives a
            traffic pattern for, else the one the wind favours"""
            names = sorted(self._generator.runway_ends(icao)) if icao else []
            patterns = traffic_patterns(self._paths.apt, icao) if icao else {}
            start = next((name for name in patterns if name in names), None)
            if start is None and names:
                # From the CIFP alone, without loading the whole navdata
                metar = self._metar(icao) if self._metar else None
                favoured, _, _ = self._generator.planned_approach(
                    icao, metar_wind(metar)
                )
                start = favoured.removeprefix("RW") if favoured else names[0]
                start = start if start in names else names[0]
            return {name: name for name in names}, start

        def planned(which: str, icao: str | None, procedure: str | None = None):
            """(runway e.g. 27, SID or STAR, transition) the plan flies at icao,
            Nones when it doesn't; the transition only for procedure"""
            if not plan or which not in PROCEDURE_KINDS:
                return None, None, None
            if which == "SID" and plan.ADEP == icao:
                found = (plan.DEPRWY, plan.SID, plan.SIDTRANS)
            elif which == "STAR" and plan.ADES == icao:
                found = (plan.DESRWY, plan.STAR, plan.STARTRANS)
            else:
                return None, None, None
            runway, name, transition = found
            runway = runway.removeprefix("RW") if runway else None
            return (
                runway,
                name,
                transition if procedure is None or procedure == name else None,
            )

        async def procedures_changed() -> bool:
            """Offer the airport's SIDs or STARs serving the runway, starting
            on the plan's; whether the one shown changed, which redraws"""
            icao, which = airport_select.value, kind.value
            if which not in PROCEDURE_KINDS or not icao:
                return False
            names = await run.io_bound(
                procedures_for, self._paths, icao, which, runway_select.value
            )
            options = {name: name for name in names}
            wanted = planned(which, icao)[1]
            if (icao, which) == (start_airport, start_kind) and start_runway in (
                None,
                runway_select.value,
            ):
                wanted = start_procedure or wanted
            value = wanted if wanted in options else next(iter(options), None)
            changed = value != procedure_select.value
            procedure_select.set_options(options, value=value)
            return changed

        async def kind_changed():
            # A SID or STAR starts on the plan's runway at this airport
            runway = planned(kind.value, airport_select.value)[0]
            if runway in runway_select.options and runway != runway_select.value:
                # Redraws through the runway's own change handler
                runway_select.value = runway
                return
            if not await procedures_changed():
                await draw()

        async def runway_changed():
            if not await procedures_changed():
                await draw()

        async def airport_picked(
            wanted: str | None = None, wanted_runway: str | None = None
        ):
            icao = airport_select.value
            runways, start = await run.io_bound(runways_for, icao)
            runway = wanted_runway or planned(kind.value, icao)[0]
            start = runway if runway in runways else start
            runway_select.set_options(runways, value=start)
            names = (
                await run.io_bound(approach_names, self._paths, icao) if icao else []
            )
            options = {name: approach_label(name) for name in names}
            value = wanted if wanted in options else next(iter(options), None)
            changed = value != approach_select.value
            approach_select.set_options(options, value=value)
            # A new value redraws through the select's own change handler
            if kind.value in PROCEDURE_KINDS:
                changed = await procedures_changed()
            if not changed:
                await draw()

        async def redraw():
            for path in drawing["paths"]:
                try:
                    os.remove(path)
                except OSError:
                    pass
            await draw()

        def show_here():
            """Airport chart of the airport nearest the aircraft"""
            loc = self._plan.location
            if loc.latitude is None or loc.longitude is None:
                ui.notify("No aircraft position from the sim", type="warning")
                return
            icao = self._generator.nearest_airport(
                loc.latitude, loc.longitude, scheduled_only=False
            )
            if icao is None:
                ui.notify("No airport near the aircraft", type="warning")
                return
            # The diagram comes from apt.dat, so airports without procedures
            # are offered too
            options = self._airport_options(icao)
            name = self._generator.airports.get(icao, {}).get("airport", "")
            options.setdefault(icao, f"{icao} {name}".strip())
            kind.value = "Airport"
            airport_select.set_options(options, value=icao)

        here_button.on_click(show_here)
        redraw_button.on_click(redraw)
        airport_select.on_value_change(lambda: airport_picked())
        approach_select.on_value_change(draw)
        kind.on_value_change(kind_changed)
        layout.on_value_change(draw)
        procedure_select.on_value_change(draw)
        runway_select.on_value_change(runway_changed)
        return lambda: airport_picked(start_approach, start_runway)

    def _airport_diagram(self, icao: str):
        """icao's airport diagram from apt.dat, named from airports-py"""
        found = read_diagram(self._paths, icao)
        if found is not None:
            found.name = self._generator.airports.get(icao, {}).get("airport", "")
        return found

    def _procedure_chart(
        self,
        icao: str,
        which: str,
        name: str,
        runway: str | None,
        transition: str | None,
    ):
        """ProcedureChart for icao's SID or STAR with runway (27) and
        transition highlighted, None when the navdata lacks it"""
        return read_procedure(
            self._paths,
            icao,
            which,
            name,
            f"RW{runway}" if runway else None,
            transition,
            self._generator.field_elevation(icao),
        )

    async def approach_chart(self, icao: str, approach: str):
        """ApproachChart for icao's approach, None when the navdata lacks it"""
        ends = {
            end.name: (end.lat, end.lon) for end in runway_ends(self._generator, icao)
        }

        def build():
            # File scans for every fix, so off the UI thread
            return read_approach(
                self._paths,
                icao,
                approach,
                self._divert.ils(icao),
                {name: ends.get(reciprocal_runway(name)) for name in ends},
                self._generator.field_elevation(icao),
            )

        return await run.io_bound(build)
