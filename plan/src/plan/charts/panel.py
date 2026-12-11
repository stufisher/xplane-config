import os
from typing import Callable

from nicegui import run, ui

from ..core import paths
from ..core.weather import metar_wind
from ..core.xplane import XPlanePaths
from ..planner.generate import Generator, reciprocal_runway
from ..route.divert import Divert, runway_ends
from .airport_diagram import read_diagram
from .airport_view import AIRCRAFT_ID, airport_svg, projection as airport_projection
from .chart import approach_label, approach_names, chart_airports, read_approach, traffic_patterns
from .chart_view import (
    briefing_html,
    chart_svg,
    key_html,
    plan_svg,
    profile_svg,
    profile_tables_html,
)
from .vfr import read_vfr
from .vfr_view import vfr_svg

# Most airports offered while typing in the chart's airport search
AIRPORT_MATCHES = 50

# Drawn charts, kept so each is only built once; delete to redraw
CACHE_DIR = os.path.join(paths.CACHE_DIR, "charts")


def _cache_path(*key) -> str:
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
    with open(path, "w", encoding="utf-8") as f:
        f.write(svg)
    return svg, False


class ChartPanel:
    """Approach, VFR and airport charts popup"""

    def __init__(
        self,
        plan,
        paths: XPlanePaths,
        generator: Generator,
        divert: Divert,
        metar: Callable,
        shown_arrival: Callable,
    ):
        self._plan = plan
        self._paths = paths
        self._generator = generator
        self._divert = divert
        self._metar = metar
        self._shown_arrival = shown_arrival
        # ICAO -> label of every airport with procedures, read on first use
        self._airports: dict[str, str] | None = None
        # Airport chart element and its projection while it's shown, for
        # placing the aircraft on it
        self._aircraft = None
        self._dialog = None
        self._card = None
        # Approach chart layout, kept between showings
        self._layout = "Classic"

    def build(self):
        with ui.dialog() as self._dialog:
            # The chart fits the window and zooms itself, so the card never scrolls
            self._card = (
                ui.card()
                .classes("gap-1 no-wrap")
                .style("max-width: 95vw; max-height: calc(100vh - 48px); overflow: hidden")
            )

    def update_aircraft(self):
        """Place the aircraft on the airport chart at its position and
        heading, hidden when the sim gives no position"""
        if not self._aircraft or not self._dialog.value:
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
                f' if (!g) return;'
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
                (icao for icao, label in self._airports.items() if needle in label.upper()),
                key=lambda icao: not icao.startswith(needle),
            )
            matches = {icao: self._airports[icao] for icao in icao_first[:AIRPORT_MATCHES]}
        if current in self._airports:
            matches.setdefault(current, self._airports[current])
        return matches

    async def show(self, choose=True):
        """Approach, VFR or airport chart drawn from the sim's navdata,
        starting on the arrival in use, the diversion's while diverting; with
        choose any airport and approach can be picked at the top, else they
        stay the arrival's"""
        plan = self._shown_arrival()
        if not choose and (not plan or not plan.APP):
            ui.notify("No approach in the plan", type="warning")
            return
        start_airport = plan.ADES if plan else None
        start_approach = plan.APP if plan else None
        if self._airports is None:
            self._airports = await run.io_bound(
                chart_airports, self._paths, self._generator.airports
            )
        self._card.clear()
        with self._card:
            with ui.row().classes("w-full items-center no-wrap justify-between"):
                # Holds only the airports matching what's typed, as the full
                # list is too big to send to the browser
                airport_select = (
                    ui.select(
                        self._airport_options(start_airport),
                        value=start_airport,
                        with_input=True,
                        label="Airport",
                    )
                    .props("dense")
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
                kind = ui.toggle(["Approach", "VFR", "Airport"], value="Approach").props("dense")
                # Split gives the approach chart's text as HTML around its
                # plan and profile images, readable on small screens
                layout = ui.toggle(["Classic", "Split"], value=self._layout).props("dense")
                # Shaded relief from online elevation tiles, cached once drawn
                relief = ui.checkbox("Relief", value=True)
                approach_select = (
                    ui.select({}, label="Approach").props("dense").style("min-width: 220px")
                )
                # The runway whose circuit the VFR chart shows
                runway_select = (
                    ui.select({}, label="Runway").props("dense").style("min-width: 110px")
                )
                runway_select.set_visibility(False)
            # The arrival's own charts keep its airport and approach, with its
            # airport diagram the other choice
            if not choose:
                airport_select.set_visibility(False)
                here_button.set_visibility(False)
                kind.set_options(["Approach", "Airport"], value="Approach")
            image = ui.column().classes("w-full shrink-0 gap-0")
            with ui.row().classes("gap-1 items-center"):
                # Shown while the chart is the saved drawing
                cached_icon = ui.icon("cached", size="xs").classes("text-grey")
                cached_icon.tooltip("Saved drawing")
                cached_icon.set_visibility(False)
                redraw_button = ui.button("Redraw").props("flat dense")
                redraw_button.tooltip("Clear this chart's saved drawing and draw it again")
                ui.button("Close", on_click=self._dialog.close).props("flat dense")

        # Draws can overlap while a chart builds; only the latest is shown.
        # paths are the shown chart's saved SVGs, cleared by Redraw
        drawing = {"latest": 0, "paths": []}

        async def draw():
            drawing["latest"] += 1
            mine = drawing["latest"]
            icao, approach = airport_select.value, approach_select.value
            vfr = kind.value == "VFR"
            diagram = kind.value == "Airport"
            approach_select.set_visibility(choose and kind.value == "Approach")
            layout.set_visibility(kind.value == "Approach")
            self._layout = layout.value
            split = kind.value == "Approach" and layout.value == "Split"
            runway_select.set_visibility(choose and vfr)
            # The airport diagram has no relief
            relief.set_visibility(not diagram)
            # A spinner while the chart is read and drawn, which can take a
            # few seconds with new relief tiles or the airspace file to read
            if icao:
                image.clear()
                with image:
                    with ui.row().classes("items-center").style("width: 760px; height: 200px"):
                        ui.spinner(size="lg")
                        what = "VFR" if vfr else "airport" if diagram else approach or ""
                        ui.label(f"Drawing {icao} {what} chart...")
            if diagram:
                chart = await run.io_bound(self._airport_diagram, icao) if icao else None
            elif vfr:
                chart = (
                    await run.io_bound(
                        read_vfr, self._paths, self._generator, icao, runway_select.value
                    )
                    if icao
                    else None
                )
            else:
                chart = await self.approach_chart(icao, approach) if icao and approach else None
            # Airspace, reporting points and relief tiles are read or
            # downloaded, so off the UI thread
            paths = []
            if chart is None:
                svg = None
                cached = False
            elif diagram:
                paths = [_cache_path("airport", icao)]
                svg, cached = await run.io_bound(_cached_svg, paths[0], lambda: airport_svg(chart))
            elif vfr:
                runway, shaded = runway_select.value, relief.value
                paths = [_cache_path("vfr", icao, runway, shaded)]
                svg, cached = await run.io_bound(
                    _cached_svg, paths[0], lambda: vfr_svg(chart, shaded)
                )
            elif split:
                shaded = relief.value
                paths = [
                    _cache_path("approach-plan", icao, approach, shaded),
                    _cache_path("approach-profile", icao, approach),
                ]
                plan_image, plan_cached = await run.io_bound(
                    _cached_svg, paths[0], lambda: plan_svg(chart, shaded)
                )
                profile_image, profile_cached = await run.io_bound(
                    _cached_svg, paths[1], lambda: profile_svg(chart)
                )
                svg, cached = plan_image, plan_cached and profile_cached
            else:
                # The chart's own ICAO and title line shows when the selectors don't
                shaded = relief.value
                paths = [_cache_path("approach", icao, approach, not choose, shaded)]
                svg, cached = await run.io_bound(
                    _cached_svg, paths[0], lambda: chart_svg(chart, not choose, shaded)
                )
            if mine != drawing["latest"]:
                return
            drawing["paths"] = paths
            redraw_button.set_visibility(svg is not None)
            cached_icon.set_visibility(cached)
            image.clear()
            with image:
                if not icao:
                    ui.label("Choose an airport")
                    return
                if chart is None:
                    missing = f"{icao}" if vfr or diagram else f"{approach} at {icao}"
                    ui.label(f"No {missing} in the sim's navdata")
                    return
                if split:
                    # Images scale to the width and the column scrolls, so
                    # they aren't pan-zoomed
                    self._aircraft = None
                    with ui.element("div").classes("chart-split"):
                        ui.html(briefing_html(chart, not choose), sanitize=False)
                        ui.html(plan_image, sanitize=False).classes("chart-split-image")
                        ui.html(profile_image, sanitize=False).classes("chart-split-image")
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
                self._aircraft = (
                    (host, airport_projection(chart)) if diagram else None
                )
                self.update_aircraft()

        def runways_for(icao):
            """The airport's runway ends, starting on one apt.dat gives a
            traffic pattern for, else the one the wind favours"""
            names = sorted(self._generator.runway_ends(icao)) if icao else []
            patterns = traffic_patterns(self._paths.apt, icao) if icao else {}
            start = next((name for name in patterns if name in names), None)
            if start is None and names:
                # From the CIFP alone, without loading the whole navdata
                favoured, _, _ = self._generator.planned_approach(
                    icao, metar_wind(self._metar(icao))
                )
                start = favoured.removeprefix("RW") if favoured else names[0]
                start = start if start in names else names[0]
            return {name: name for name in names}, start

        async def airport_picked(wanted=None):
            icao = airport_select.value
            runways, start = await run.io_bound(runways_for, icao)
            runway_select.set_options(runways, value=start)
            names = await run.io_bound(approach_names, self._paths, icao) if icao else []
            options = {name: approach_label(name) for name in names}
            value = wanted if wanted in options else next(iter(options), None)
            changed = value != approach_select.value
            approach_select.set_options(options, value=value)
            # A new value redraws through the select's own change handler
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
        relief.on_value_change(draw)
        kind.on_value_change(draw)
        layout.on_value_change(draw)
        runway_select.on_value_change(draw)
        self._dialog.open()
        await airport_picked(start_approach)

    def _airport_diagram(self, icao):
        """icao's airport diagram from apt.dat, named from airports-py"""
        found = read_diagram(self._paths, icao)
        if found is not None:
            found.name = self._generator.airports.get(icao, {}).get("airport", "")
        return found

    async def approach_chart(self, icao, approach):
        """ApproachChart for icao's approach, None when the navdata lacks it"""
        ends = {end.name: (end.lat, end.lon) for end in runway_ends(self._generator, icao)}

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
