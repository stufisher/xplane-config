"""Flight log popup: past flights, each opening its details"""

import json
from dataclasses import replace
from datetime import datetime
from types import SimpleNamespace as NS
from typing import Any
from typing import Awaitable
from typing import Callable
from typing import Collection
from typing import Iterable
from typing import Protocol

from metar import Metar
from nicegui import events
from nicegui import run
from nicegui import ui

from ..approach.view import approach_part
from ..approach.view import gates_html
from ..briefing.weather import metar_summary
from ..checklist.model import AuditItem
from ..core.types import Board
from ..map.route_map import RouteMap
from ..touchdown import scoring
from ..touchdown.debrief import Grade
from ..touchdown.grades import share_grade
from ..touchdown.review import LandingsReview
from ..touchdown.score import landing_detail_html
from ..ui.style import BETTER_COLOUR
from ..ui.style import ECAM_CYAN
from ..ui.style import NOTE_COLOUR
from ..ui.style import PART_COLOURS
from ..ui.style import WORSE_COLOUR
from .overview import Positions
from .overview import overview_map
from .recorder import MANUAL_APPROACH_FT
from .store import DAY_S
from .store import Flight
from .store import FlightStore
from .store import Gate
from .store import Landing
from .store import ListFilter
from .store import Touchdown
from .store import TrackPoint

# (icao, runway 27L) -> its heading, as Generator.runway_heading gives it
RunwayHeading = Callable[[str, str], int]


class OpenReplay(Protocol):
    """Opens a flight's landing replay, at a time in it when given"""

    def __call__(self, flight_id: int, at: float | None = None, /) -> None: ...


def _hm(seconds: float | None) -> str:
    if seconds is None:
        return "-"
    minutes = round(seconds / 60)
    return f"{minutes // 60}:{minutes % 60:02d}"


def _z(seconds: float | None) -> str:
    if seconds is None:
        return "-"
    minutes = int(seconds % DAY_S // 60)
    return f"{minutes // 60:02d}{minutes % 60:02d}Z"


def _t(kg: float | None) -> str:
    return "-" if kg is None else f"{kg / 1000:.1f}t"


def _times(flight: Flight) -> str:
    """Off-block to on-block, takeoff or landing standing in for a missed one"""
    start = flight.out_z if flight.out_z is not None else flight.off_z
    end = flight.in_z if flight.in_z is not None else flight.on_z
    return f"{_z(start)}-{_z(end)}"


def _place(icao: str | None, board: Board) -> str:
    """e.g. "Lyon LYS (LFLL)": city and IATA code as a departure board shows
    them, with the ICAO code; the ICAO code alone when neither is known"""
    if not icao:
        return "?"
    iata, city = board(icao)
    name = " ".join(filter(None, [city, iata]))
    return f"{name} ({icao})" if name else icao


def _route(flight: Flight, board: Board) -> str:
    text = f"{_place(flight.dep, board)} → {_place(flight.arr, board)}"
    if flight.diverted_to and flight.diverted_to != flight.arr:
        text += f", diverted to {_place(flight.diverted_to, board)}"
    return text


def _chip(text: str, colour: str | None = None):
    """A small outlined tag, tinted with colour, a #rrggbb colour, when given"""
    chip = ui.label(text).classes("log-chip")
    if colour:
        chip.style(f"color: {colour}; border-color: {colour}; background: {colour}22")
    return chip


def _list_row(
    flight: Flight,
    board: Board,
    open_detail: Callable[[], None],
    selected: Collection[int],
    on_select: Callable[[int, bool], None] | None = None,
    replay: Callable[[], None] | None = None,
):
    """A select box when on_select is given, then two lines: flight and route
    with tags for missed checklist items, whether its last approach was
    stable and the landing score, and a replay button when it has one; then
    when, how long and trip fuel"""
    touchdown = flight.touchdown
    with ui.item(on_click=open_detail).classes("w-full px-2"):
        # Ticking the box doesn't open the flight
        if on_select:
            with (
                ui.item_section().props("side").on("click.stop", js_handler="() => {}")
            ):
                ui.checkbox(
                    value=flight.id in selected,
                    on_change=lambda e, i=flight.id: on_select(i, e.value),
                ).props("dense")
        # The classes let the review pages lay the row out for phones
        with ui.item_section().classes("flight-row"):
            with ui.row().classes("w-full items-baseline no-wrap gap-2"):
                ui.label(
                    " ".join(filter(None, [flight.flight_no, _route(flight, board)]))
                ).classes("flight-row-title text-subtitle2")
                ui.space()
                if flight.missed:
                    _chip(f"{flight.missed} missed", NOTE_COLOUR)
                if flight.stable is not None:
                    _chip(
                        "Stable" if flight.stable else "Unstable",
                        PART_COLOURS["good" if flight.stable else "fair"],
                    )
                if touchdown and touchdown.score is not None:
                    _chip(
                        f"{touchdown.score}/100",
                        PART_COLOURS.get(share_grade(touchdown.score, 100)),
                    )
                if replay:
                    # Opens the replay without opening the flight
                    ui.button(icon="3d_rotation").props("flat round dense size=sm").on(
                        "click.stop", replay
                    ).tooltip("Landing replay")
            with ui.row().classes("w-full items-baseline no-wrap gap-2 text-grey-6"):
                with ui.label(
                    " · ".join(
                        [
                            flight.date or "-",
                            _times(flight),
                            f"block {_hm(flight.block_s)}",
                        ]
                    )
                ).classes("flight-row-when"):
                    ui.label(
                        f" · air {_hm(flight.air_s)}"
                        f" · trip {_t(flight.trip_used_kg)} of {_t(flight.trip_planned_kg)}"
                    ).classes("flight-row-more").style("display: inline")


def _breakdown(
    touchdown: Touchdown, gates: list[Gate], replay: Callable[[], None] | None = None
):
    """The landing's score with its last approach's gates; replay opens the
    landing's replay"""
    last = [g for g in gates if g.approach == gates[-1].approach]
    with ui.dialog() as dialog, ui.card().classes("text-sm"):
        ui.label("Landing").classes("text-h6")
        # Built by landing_detail_html from escaped values
        ui.html(landing_detail_html(touchdown, None, last), sanitize=False)
        with ui.row().classes("w-full justify-end"):
            if replay:
                ui.button("Replay", icon="3d_rotation", on_click=replay).props("flat")
            ui.button("Close", on_click=dialog.close).props("flat")
    dialog.on("hide", dialog.delete)
    dialog.open()


# Flights listed per page
PAGE_SIZE = 20
# On the review page, which groups them by month
REVIEW_PAGE_SIZE = 40


def _month(date: str | None) -> str:
    """e.g. "December 2026" for a YYYY-MM-DD date"""
    try:
        return datetime.strptime((date or "")[:7], "%Y-%m").strftime("%B %Y")
    except ValueError:
        return "Undated"


def _flight_list(
    store: FlightStore,
    board: Board,
    open_detail: Callable[[int], None],
    replay: OpenReplay | None = None,
    selected: Collection[int] = (),
    on_select: Callable[[int, bool], None] | None = None,
    height: str | None = "70vh",
    review: bool = False,
):
    """The flights a page at a time, newest first, in a scroll area height
    high, or in the page itself without one; open_detail and replay take a
    flight id. review: longer pages under a heading per month.
    Returns a function that refreshes the list: given a ListFilter, or None
    for every flight, it shows only the flights it matches from their first
    page, else it keeps the page."""
    shown = {"find": None, "page": 1}
    size = REVIEW_PAGE_SIZE if review else PAGE_SIZE

    @ui.refreshable
    def rows():
        listed = store.flights(shown["find"], size, (shown["page"] - 1) * size)
        if not listed and shown["find"]:
            ui.label("No flights match").classes("text-grey-6 q-pa-md")
            return
        with ui.list().props("separator").classes("w-full"):
            month = None
            for flight in listed:
                if review and _month(flight.date) != month:
                    month = _month(flight.date)
                    ui.item_label(month).props("header").classes("review-month")
                _list_row(
                    flight,
                    board,
                    lambda i=flight.id: open_detail(i),
                    selected,
                    on_select,
                    (lambda i=flight.id: replay(i))
                    if replay and flight.has_replay
                    else None,
                )

    @ui.refreshable
    def pager():
        pages = max(1, -(-store.count(shown["find"]) // size))
        shown["page"] = min(shown["page"], pages)
        if pages > 1:
            with ui.row().classes("w-full justify-center"):
                ui.pagination(
                    1,
                    pages,
                    value=shown["page"],
                    direction_links=True,
                    on_change=lambda e: turn(e.value),
                ).props("max-pages=7 boundary-numbers")

    def turn(page: int):
        shown["page"] = page
        rows.refresh()
        if scroll:
            scroll.scroll_to(percent=0)
        else:
            ui.run_javascript("window.scrollTo(0, 0)")

    scroll = None
    if height:
        with ui.scroll_area().style(f"height: {height}").classes("w-full") as scroll:
            rows()
    else:
        rows()
    pager()

    def refresh(*find: ListFilter | None):
        if find:
            shown["find"], shown["page"] = find[0], 1
        pager.refresh()
        rows.refresh()

    return refresh


async def flight_log_page(
    store: FlightStore,
    board: Board,
    positions: Positions,
    open_detail: Callable[[int], None],
    replay: OpenReplay | None = None,
    open_landings: Callable[[], None] | None = None,
    find: ListFilter | None = None,
    on_find: Callable[[ListFilter | None], None] | None = None,
):
    """The flight log as a read-only page: totals, the map of routes flown,
    then the flight list with a search and filters; positions gives
    airports' (lat, lon) as Generator.positions does, open_detail and replay
    take a flight id, and open_landings opens the landings from their tile.
    find is the list's filter at first, its route shown only when the map
    has it and its icaos from named_airports(); on_find is called with each
    filter after that"""
    with ui.column().classes("w-full max-w-5xl mx-auto gap-3 text-sm"):
        if not store.count():
            ui.label("No flights yet").classes("text-grey-6")
            return
        _totals(
            store,
            lambda flight_id, _chart: open_detail(flight_id),
            responsive=True,
            open_landings=open_landings,
        )
        overview = await overview_map(
            store, positions, lambda icao: _place(icao, board), open_detail
        )
        current = {"find": find or ListFilter()}

        @ui.refreshable
        def heading():
            route = current["find"].route
            with ui.row().classes("w-full items-center no-wrap gap-2"):
                ui.label("Flights").classes("text-subtitle2")
                if route:
                    dep, dest = route
                    where = (
                        f"{_place(dep, board)} local"
                        if dep == dest
                        else f"{_place(dep, board)} → {_place(dest, board)}"
                    )
                    # Removing it shows every route again, on the map too
                    ui.chip(
                        where,
                        icon="route",
                        color="grey-9",
                        removable=True,
                        on_value_change=lambda e: e.value or overview.show_routes(),
                    ).props("dense")
                ui.space()
                n = store.count(current["find"])
                ui.label(f"{n} flight{'s' if n != 1 else ''}").classes("text-grey-6")

        heading()
        with ui.row().classes("w-full items-center gap-2"):
            search = ui.input(
                value=current["find"].text,
                on_change=lambda e: change(
                    text=e.value or "",
                    icaos=named_airports(store, board, e.value or ""),
                ),
            )
            search.props("dense outlined clearable debounce=300")
            search.classes("flight-search flex-1").style("min-width: 200px")
            # The full hint doesn't fit a phone
            search.props[":placeholder"] = (
                "window.innerWidth < 768 ? 'Search flights'"
                " : 'City, IATA, ICAO, flight number or date'"
            )
            search.add_slot("prepend", '<q-icon name="search" />')
            with ui.row().classes("flight-filters items-center gap-0"):
                for label, icon, key in FILTERS:
                    ui.chip(
                        label,
                        icon=icon,
                        color="grey-9",
                        selectable=True,
                        selected=getattr(current["find"], key),
                        on_selection_change=lambda e, k=key: change(**{k: e.value}),
                    )
                # One landing grade or any, each in its grade's colour
                options = {
                    "": "Any",
                    **{
                        grade: f'<span style="color: {PART_COLOURS[grade]}">{label}</span>'
                        for grade, label in GRADES.items()
                    },
                }
                ui.select(
                    options,
                    value=current["find"].grade or "",
                    on_change=lambda e: change(grade=e.value or None),
                ).props(
                    "dense outlined options-dense options-html display-value-html"
                    # On phones and tablets too, where it would be a wide dialog
                    " behavior=menu"
                ).classes("landing-filter").add_slot(
                    "prepend", '<q-icon name="flight_land" size="xs" />'
                )
        show = _flight_list(store, board, open_detail, replay, height=None, review=True)

        def change(**changes):
            current["find"] = replace(current["find"], **changes)
            heading.refresh()
            show(current["find"])
            if on_find:
                on_find(current["find"])

        overview.on_route = lambda picked: change(route=picked)
        # Showing the route on the map applies the filter; without it, the
        # route is dropped
        route = current["find"].route
        if not (route and await overview.show_route(*route)):
            change(route=None)


def named_airports(store: FlightStore, board: Board, text: str) -> tuple[str, ...]:
    """The log's airports whose city contains text or whose IATA code
    starts with it, for ListFilter.icaos"""
    text = text.strip().casefold()
    if not text:
        return ()
    found = []
    for icao in store.airports():
        iata, city = board(icao)
        if iata.casefold().startswith(text) or text in city.casefold():
            found.append(icao)
    return tuple(found)


# Landing grades as the list's filter names them
GRADES = {"good": "Good", "fair": "Average", "bad": "Poor"}

# The review list's filters: (label, icon, ListFilter field)
FILTERS = (
    ("Replay", "3d_rotation", "replay"),
    ("Unstable", "warning", "unstable"),
    ("Missed", "checklist", "missed"),
)


def flight_page(
    store: FlightStore,
    board: Board,
    runway_heading: RunwayHeading,
    flight: Flight,
    replay: OpenReplay | None = None,
    charts: Callable[[str, str | None], None] | None = None,
    back: str = "/",
    neighbours: tuple[int | None, int | None] = (None, None),
    open_flight: Callable[[int], None] | None = None,
    tab: str | None = None,
    on_tab: Callable[[str], None] | None = None,
):
    """A flight as a read-only page: a link back to the log at URL back, the
    flight's header, tiles and tabs, then its replay and charts. replay
    takes a flight id; charts takes an ICAO code and the approach flown
    there, or None. neighbours, the (newer, older) flight ids in the log,
    get buttons and the arrow keys calling open_flight with them. tab is
    the tab shown first, and on_tab gets each tab picked. runway_heading
    gives the true heading of an ICAO code's runway."""
    has_replay = replay and flight.has_replay
    newer, older = neighbours
    with ui.column().classes("responsive w-full max-w-5xl mx-auto gap-3 text-sm"):
        with ui.row().classes("w-full items-center gap-1"):
            ui.button(
                "Flight Log", icon="arrow_back", on_click=lambda: ui.navigate.to(back)
            ).props("flat dense no-caps")
            if open_flight:
                # Left is earlier, as on a timeline
                for other, icon, tip in (
                    (older, "chevron_left", "Earlier flight (←)"),
                    (newer, "chevron_right", "Later flight (→)"),
                ):
                    button = ui.button(
                        icon=icon, on_click=lambda i=other: open_flight(i)
                    ).props("flat dense round")
                    button.tooltip(tip)
                    button.set_enabled(other is not None)

                def key(e: events.KeyEventArguments):
                    if not e.action.keydown:
                        return
                    other = (
                        older
                        if e.key.arrow_left
                        else newer
                        if e.key.arrow_right
                        else None
                    )
                    if other is not None:
                        open_flight(other)

                ui.keyboard(on_key=key, repeating=False)
            ui.space()
            if has_replay:
                ui.button(
                    "Replay", icon="3d_rotation", on_click=lambda: replay(flight.id)
                ).props("flat dense no-caps")
            if charts:
                # The approach was flown where it landed, as the landing card
                # shows; one button for a flight back to where it started
                airports = {
                    flight.dep: None,
                    flight.diverted_to or flight.arr: flight.approach,
                }
                for icao, approach in airports.items():
                    if icao:
                        ui.button(
                            f"{icao} charts",
                            icon="map",
                            on_click=lambda i=icao, a=approach: charts(i, a),
                        ).props("flat dense no-caps")
        _flight_body(
            flight,
            store,
            board,
            runway_heading,
            (lambda: replay(flight.id)) if has_replay else None,
            tab=tab,
            on_tab=on_tab,
            review=True,
        )


async def _review_dialog(review: Callable[[int], LandingsReview], replay: OpenReplay):
    """Common Faults in a popup"""
    with (
        ui.dialog() as dialog,
        ui.card().classes("text-sm gap-2").style("width: 760px; max-width: 95vw"),
    ):
        load = _faults(review, replay, dialog.close)
    dialog.on("hide", dialog.delete)
    dialog.open()
    await load()


def _faults(
    review: Callable[[int], LandingsReview],
    replay: OpenReplay,
    close: Callable[[], ui.dialog] | None = None,
):
    """The faults that came up in more than one of the last landings, with
    a choice of how many; review(count) finds them, in the thread pool,
    replay(flight id, time) opens a landing's replay and close, when given,
    gets a button. Returns the coroutine function that fills them in."""
    with ui.row().classes("w-full items-center no-wrap"):
        ui.label("Common Faults").classes("text-h6 flex-1")
        count = ui.select(
            {n: f"Last {n}" for n in REVIEW_COUNTS}, value=REVIEW_COUNTS[1]
        ).props("dense outlined options-dense")
        if close:
            ui.button(icon="close", on_click=close).props("flat round dense")
    body = ui.column().classes("w-full gap-2")
    # Only the newest request fills the body
    latest = [0]

    async def load(_: events.ValueChangeEventArguments[int] | None = None):
        latest[0] += 1
        mine = latest[0]
        body.clear()
        with body, ui.column().classes("w-full items-center py-8"):
            ui.spinner(size="lg")
            ui.label("Reading the landings…").classes("text-grey-6")
        found = await run.io_bound(review, count.value)
        if mine != latest[0] or body.is_deleted:
            return
        body.clear()
        with body:
            _common_faults(found, replay)

    count.on_value_change(load)
    return load


def landings_page(
    store: FlightStore,
    open_detail: Callable[[int], None],
    replay: OpenReplay,
    review: Callable[[int], LandingsReview],
):
    """Every scored landing on a chart, then the common faults of the last
    ones; open_detail takes a flight id, replay a flight id and a time in its
    replay, and review(count) finds the common faults"""
    with ui.column().classes("responsive w-full max-w-5xl mx-auto gap-3 text-sm"):
        landed = store.landings()
        if not landed:
            ui.label("No scored landings yet").classes("text-grey-6")
            return
        _landings_chart(landed, open_detail)
        ui.separator()
        load = _faults(review, replay)
    # The faults read every replay, which can take longer than the page may
    # take to build, so they follow once the browser is connected
    ui.timer(0, load, once=True)


class FlightLogDialog:
    def __init__(
        self,
        store: FlightStore,
        board: Board,
        runway_heading: RunwayHeading,
        replay: OpenReplay | None = None,
        review: Callable[[int], LandingsReview] | None = None,
    ):
        self._store = store
        # Opens a flight's landing replay by its id, and a time in it
        self._replay = replay
        # The common faults of the last n landings with a replay
        self._review = review
        # ICAO -> (IATA code, city), each "" when unknown
        self._board = board
        # (ICAO, runway) -> true heading
        self._runway_heading = runway_heading

    def show(self):
        count = self._store.count()
        with (
            ui.dialog() as dialog,
            ui.card().classes("text-sm").style("width: 720px; max-width: 95vw"),
        ):
            with ui.row().classes("w-full items-center"):
                ui.label("Flight log").classes("text-h6 flex-1")
                ui.button(icon="close", on_click=dialog.close).props("flat round dense")

            # Refreshed after a delete, as the dialog stays open
            @ui.refreshable
            def totals():
                if not self._store.count():
                    ui.label("No flights yet").classes("text-grey-6")
                else:
                    _totals(
                        self._store,
                        lambda flight_id, chart: self._detail(
                            self._store.flight(flight_id, load_tracks=True),
                            dialog,
                            chart,
                        ),
                        self.show_review if self._review and self._replay else None,
                    )

            totals()

            # Ticked flights, kept across pages
            selected: set[int] = set()

            def select(flight_id: int, on: bool):
                (selected.add if on else selected.discard)(flight_id)
                delete_selected.set_text(
                    f"Delete selected ({len(selected)})"
                    if selected
                    else "Delete selected"
                )
                delete_selected.set_enabled(bool(selected))

            def confirm_delete():
                with ui.dialog() as sure, ui.card():
                    n = len(selected)
                    ui.label(f"Delete {n} flight{'s' if n > 1 else ''}?").classes(
                        "text-subtitle1"
                    )
                    ui.label(
                        "Their tracks, touchdowns, gates and landing replays go too."
                    ).classes("text-grey-6")
                    with ui.row().classes("w-full justify-end"):
                        ui.button("Cancel", on_click=sure.close).props("flat")
                        ui.button("Delete", on_click=lambda: delete(sure)).props(
                            "color=negative"
                        )
                sure.on("hide", sure.delete)
                sure.open()

            def delete(sure: ui.dialog):
                for flight_id in selected:
                    self._store.delete(flight_id)
                sure.close()
                selected.clear()
                delete_selected.set_text("Delete selected")
                delete_selected.set_enabled(False)
                self._refresh_log()

            if count:
                with ui.row().classes("w-full"):
                    delete_selected = ui.button(
                        "Delete selected", icon="delete", on_click=confirm_delete
                    ).props("flat dense color=negative no-caps")
                    delete_selected.set_enabled(False)

            refresh_rows = _flight_list(
                self._store,
                self._board,
                lambda i: self._detail(self._store.flight(i, load_tracks=True), dialog),
                self._replay,
                selected,
                select,
            )
            # A delete here or from a flight's details refreshes the open log
            self._refresh_log = lambda: (totals.refresh(), refresh_rows())
        dialog.on("hide", dialog.delete)
        dialog.open()

    async def show_review(self):
        await _review_dialog(self._review, self._replay)

    def _detail(
        self,
        flight: Flight,
        log_dialog: ui.dialog,
        chart_dialog: ui.dialog | None = None,
    ):
        """chart_dialog, the landings chart it was opened from, closes with
        the log when the flight is deleted"""
        with (
            ui.dialog() as dialog,
            ui.card().classes("text-sm gap-3").style("width: 960px; max-width: 95vw"),
        ):
            replay = (
                (lambda: self._replay(flight.id))
                if self._replay and flight.has_replay
                else None
            )
            _flight_body(
                flight,
                self._store,
                self._board,
                self._runway_heading,
                replay,
                dialog,
                editable=True,
            )

            def delete():
                self._store.delete(flight.id)
                dialog.close()
                if chart_dialog:
                    chart_dialog.close()
                self._refresh_log()

            with ui.row().classes("w-full justify-between"):
                confirm = ui.button(
                    "Delete",
                    on_click=lambda: (
                        confirm.set_visibility(False),
                        sure.set_visibility(True),
                    ),
                ).props("flat color=negative")
                sure = ui.button("Delete this flight?", on_click=delete).props(
                    "color=negative"
                )
                sure.set_visibility(False)
                with ui.row().classes("gap-1"):
                    if replay:
                        ui.button("Replay", icon="3d_rotation", on_click=replay).props(
                            "flat"
                        )
                    ui.button("Close", on_click=dialog.close).props("flat")
        dialog.on("hide", dialog.delete)
        dialog.open()


# The flight's tabs by name, as a URL can give them
TABS = ("overview", "fuel", "landing", "checklist")


def _flight_body(
    flight: Flight,
    store: FlightStore,
    board: Board,
    runway_heading: RunwayHeading,
    replay: Callable[[], None] | None = None,
    dialog: ui.dialog | None = None,
    tab: str | None = None,
    on_tab: Callable[[str], None] | None = None,
    editable: bool = False,
    review: bool = False,
):
    """A flight's header, tiles and tabs; replay opens its landing replay,
    None without one, and dialog, when given, gets a close button. tab, one
    of TABS, is shown first, and on_tab gets the name of each tab picked.
    editable: the track can be cropped from its chart. review: the landing's
    score breakdown is a card in its tab, not a popup."""
    _header(flight, board, dialog)
    # Filled once the tabs the tiles turn to exist
    tiles = ui.row().classes("flight-tiles w-full no-wrap gap-2")
    missed = flight.missed
    with ui.tabs().classes("w-full").props("dense align=left no-caps") as tabs:
        overview = ui.tab("overview", "Overview")
        fuel = ui.tab("fuel", "Fuel & load")
        takeoff_landing = ui.tab("landing", "Takeoff & landing")
        checklist = ui.tab(
            "checklist", "Checklist" if not missed else f"Checklist ({missed})"
        )
    first = tab if tab in TABS else "overview"
    with ui.tab_panels(tabs, value=first).classes("w-full").style("min-height: 520px"):
        with ui.tab_panel(overview).classes("p-0 gap-2"):
            _overview(flight, store, editable)
        with ui.tab_panel(fuel).classes("p-0"):
            _fuel_and_load(flight)
        with ui.tab_panel(takeoff_landing).classes("p-0 gap-2"):
            _takeoff_and_landing(flight, board, runway_heading, replay, review)
        with ui.tab_panel(checklist).classes("p-0"):
            _checklist(flight.checklist)
    with tiles:
        tile_tabs = _tiles(
            flight,
            lambda tab: tabs.set_value(tab),
            overview,
            fuel,
            takeoff_landing,
            checklist,
        )

    def highlight(name: str):
        for card, tab in tile_tabs:
            if tab.props["name"] == name:
                card.style(add=SELECTED_TILE_STYLE)
            else:
                card.style(remove=SELECTED_TILE_STYLE)

    def picked(name: str):
        highlight(name)
        if on_tab:
            on_tab(name)

    tabs.on_value_change(lambda e: picked(e.value))
    highlight(first)


def _v(value: float | str | None, fmt: str = "{}", none: str = "-") -> str:
    return none if value is None else fmt.format(value)


def _autopilot(flight: Flight) -> str:
    """Autoland, or where the autopilot went off and what that makes the
    landing or approach"""
    if flight.autoland:
        return "autoland"
    if flight.ap_off_ft is None:
        return "-" if flight.autoland is None else "not engaged in flight"
    if flight.ap_off_ft == 0:
        return "AP1 only, engaged to touchdown"
    kind = (
        "manual approach" if flight.ap_off_ft > MANUAL_APPROACH_FT else "manual landing"
    )
    return f"off at {flight.ap_off_ft:,.0f} ft AGL, {kind}"


def _flag(value: bool | None, yes: str, no: str) -> str:
    return "-" if value is None else yes if value else no


def _join(*parts: str | None) -> str:
    return " ".join(p for p in parts if p) or "-"


def _header(flight: Flight, board: Board, dialog: ui.dialog | None = None):
    """Flight number and route, then the date, times and procedures flown;
    a close button when in a dialog"""
    with ui.row().classes("w-full items-start no-wrap"):
        with ui.column().classes("gap-0 flex-1"):
            title = " ".join(filter(None, [flight.flight_no, _route(flight, board)]))
            ui.label(title).classes("text-h6")
            departure = _join(
                flight.dep_runway and f"RW{flight.dep_runway}", flight.sid
            )
            arrival = _join(
                flight.star,
                flight.approach,
                flight.arr_runway and f"RW{flight.arr_runway}",
            )
            ui.label(
                " · ".join(
                    [flight.date or "-", _times(flight), f"{departure} → {arrival}"]
                )
            ).classes("text-grey-6")
        if dialog:
            ui.button(icon="close", on_click=dialog.close).props("flat round dense")


def _totals(
    store: FlightStore,
    open_detail: Callable[[int, ui.dialog], None],
    open_review: Callable[[], Awaitable[None]] | None = None,
    responsive: bool = False,
    open_landings: Callable[[], None] | None = None,
):
    """The whole log at a glance: flights, time, distance, fuel, landings
    and checklists; open_detail(flight id, chart dialog) opens a flight from
    the landings chart, open_review the common faults. open_landings, when
    given, opens the landings in place of the chart popup. Responsive: one
    column on phones, two on tablets, three on wider screens."""
    t = store.totals()
    diff, colour = _difference(t.trip_used_kg, t.trip_planned_kg)
    grid = (
        ui.grid().classes("grid-cols-1 md:grid-cols-2 lg:grid-cols-3")
        if responsive
        else ui.grid(columns=3)
    )
    with grid.classes("w-full gap-2"):
        _stat(
            "Flights",
            str(t.flights),
            f"{t.airports} airports · since {t.first_date}"
            if t.first_date
            else f"{t.airports} airports",
        )
        _stat(
            "Block",
            _hm(t.block_s),
            f"avg {_hm(t.avg_block_s)} · air {_hm(t.air_s)}, avg {_hm(t.avg_air_s)}",
        )
        _stat(
            "Flown",
            _v(t.flown_nm, "{:,.0f} nm"),
            " · ".join(
                filter(
                    None,
                    [
                        _v(t.avg_flown_nm, "avg {:,.0f} nm", none=""),
                        _v(t.planned_nm, "{:,.0f} nm planned", none=""),
                    ],
                )
            ),
        )
        _stat(
            "Trip fuel",
            _t(t.trip_used_kg),
            f"avg {_t(t.avg_trip_used_kg)} · {diff} on plan",
            colour,
        )
        _stat(
            "Landings",
            _v(t.mean_score, "{:.0f}/100"),
            " · ".join(
                filter(
                    None,
                    [
                        _v(t.best_score, "best {}", none=""),
                        f"{t.stable_approaches}/{t.approaches} stable"
                        if t.approaches
                        else "",
                        f"{t.go_arounds} go-around{'s' if t.go_arounds != 1 else ''}",
                    ],
                )
            ),
            on_click=(
                open_landings
                or (
                    lambda: _landings_dialog(store.landings(), open_detail, open_review)
                )
            )
            if t.landings
            else None,
            spark=_score_spark([landing.score for landing in store.landings(RECENT)])
            if responsive and t.landings > 1
            else None,
        )
        _stat(
            "Checklist",
            f"{round(t.missed / t.checked)} missed avg" if t.checked else "-",
            f"{t.clean} of {t.checked} clean" if t.checked else "",
            NOTE_COLOUR if t.missed else None,
            spark=_missed_spark(store.recent_missed(RECENT))
            if responsive and t.checked > 1
            else None,
        )


# The sparkline's size in px
SPARK_W, SPARK_H = 64, 20


def _sparkline(values: list[float], top: float, dot: str, title: str):
    """values from 0 to top, oldest first, as a small line ending in a dot
    of colour dot"""
    pad = 2
    step = (SPARK_W - 2 * pad) / (len(values) - 1)
    points = [
        (pad + i * step, pad + (top - v) / top * (SPARK_H - 2 * pad))
        for i, v in enumerate(values)
    ]
    x, y = points[-1]
    ui.html(
        f'<svg width="{SPARK_W}" height="{SPARK_H}" viewBox="0 0 {SPARK_W} {SPARK_H}">'
        f"<title>{title}</title>"
        f'<polyline points="{" ".join(f"{px:.1f},{py:.1f}" for px, py in points)}" fill="none"'
        f' stroke="{ECAM_CYAN}" stroke-width="1.5" stroke-linejoin="round" opacity="0.8"/>'
        f'<circle cx="{x:.1f}" cy="{y:.1f}" r="2.5" fill="{dot}"/></svg>',
        sanitize=False,
    ).classes("self-center leading-none")


def _score_spark(scores: list[int]):
    """The scores' sparkline, its dot in the last one's grade colour"""
    dot = PART_COLOURS.get(share_grade(scores[-1], 100), ECAM_CYAN)
    return lambda: _sparkline(scores, 100, dot, f"Last {len(scores)} landings")


def _missed_spark(missed: list[int]):
    """The missed items' sparkline, higher for more, its dot good when the
    last flight missed none"""
    dot = NOTE_COLOUR if missed[-1] else PART_COLOURS["good"]
    return lambda: _sparkline(
        missed, max(max(missed), 1), dot, f"Missed items, last {len(missed)} flights"
    )


def _stat(
    caption: str,
    value: str,
    detail: str = "",
    colour: str | None = None,
    on_click: Callable[[], None] | None = None,
    spark: Callable[[], None] | None = None,
):
    """A compact figure: caption and value on one line, a detail under it;
    spark, a function drawing a sparkline, puts it before the value"""
    card = ui.card().props("flat bordered").classes("gap-0 px-3 py-2 min-w-0")
    if on_click:
        card.classes("cursor-pointer").on("click", on_click)
    with card:
        with ui.row().classes("w-full items-baseline no-wrap gap-2"):
            ui.label(caption).classes("text-caption text-grey-6 flex-1")
            if spark:
                spark()
            label = ui.label(value).classes("text-subtitle1 text-weight-medium")
            if colour:
                label.style(f"color: {colour}")
        ui.label(detail or "\u00a0").classes("text-caption text-grey-6 ellipsis w-full")


# Landings shown at first; a slider reaches the earlier ones
LANDINGS_SHOWN = 25
# The landings chart's figures cover the last this many
RECENT = 10
# Its rolling mean covers this many landings, drawn from as many
ROLLING = 5
# Quasar's dark card, inside a hollow dot
SURFACE_COLOUR = "#1d1d1d"


def _landings_dialog(
    landed: list[Landing],
    open_detail: Callable[[int, ui.dialog], None],
    open_review: Callable[[], Awaitable[None]] | None = None,
):
    """The landings chart in a popup; open_detail(flight id, this dialog)
    opens a landing's flight, open_review the common faults"""
    with (
        ui.dialog() as dialog,
        ui.card().classes("text-sm").style("width: 720px; max-width: 95vw"),
    ):
        with ui.row().classes("w-full items-center"):
            ui.label("Landings").classes("text-h6 flex-1")
            if open_review:
                ui.button(
                    "Common Faults", icon="fact_check", on_click=open_review
                ).props("flat dense no-caps").tooltip(
                    "Faults that came up in more than one of the last landings"
                )
            ui.button(icon="close", on_click=dialog.close).props("flat round dense")
        _landings_chart(landed, lambda flight_id: open_detail(flight_id, dialog))
    dialog.on("hide", dialog.delete)
    dialog.open()


def _landings_chart(landed: list[Landing], open_detail: Callable[[int], None]):
    """Every scored landing, oldest first: the mean score and stable
    approaches of the last RECENT, then a dot per landing for its score in
    its grade's colour, hollow for an unstable approach, with a rolling mean; the last LANDINGS_SHOWN at first, with a
    slider over the rest. Clicking a landing calls open_detail with its
    flight's id."""
    recent, before = landed[-RECENT:], landed[-2 * RECENT : -RECENT]
    mean = sum(landing.score for landing in recent) / len(recent)
    trend, trend_colour = "", None
    if before:
        change = round(mean - sum(landing.score for landing in before) / len(before))
        arrow = "▲" if change > 0 else "▼" if change < 0 else "="
        trend = (
            f"{arrow} {abs(change)} on the {len(before)} before"
            if change
            else f"= the {len(before)} before"
        )
        trend_colour = (
            BETTER_COLOUR if change > 0 else WORSE_COLOUR if change < 0 else None
        )
    judged = [landing for landing in recent if landing.stable is not None]

    zoom = []
    if len(landed) > LANDINGS_SHOWN:
        window = {
            "startValue": len(landed) - LANDINGS_SHOWN,
            "endValue": len(landed) - 1,
        }
        zoom = [
            {
                "type": "slider",
                "bottom": 8,
                "height": 20,
                "minValueSpan": 1,
                "textStyle": {"color": AXIS_COLOUR},
                **window,
            },
            {"type": "inside", **window},
        ]
    series = [
        {
            "name": "Score",
            "type": "scatter",
            "data": [_landing_point(landing) for landing in landed],
            "symbolSize": 11,
            "z": 3,
        }
    ]
    if len(landed) >= ROLLING:
        rolling = []
        for k in range(len(landed)):
            window_scores = [
                landing.score for landing in landed[max(0, k - ROLLING + 1) : k + 1]
            ]
            rolling.append(round(sum(window_scores) / len(window_scores), 1))
        series.append(
            {
                "name": f"Mean of last {ROLLING}",
                "type": "line",
                "data": rolling,
                "showSymbol": False,
                "silent": True,
                "z": 2,
                "lineStyle": {"width": 2, "color": ECAM_CYAN},
            }
        )

    with ui.grid(columns=2).classes("w-full gap-2"):
        _stat(f"Score, last {len(recent)}", f"{mean:.0f}/100", trend, trend_colour)
        _stat(
            f"Stable approaches, last {len(recent)}",
            f"{sum(1 for landing in judged if landing.stable)} of {len(judged)}"
            if judged
            else "-",
        )
    ui.echart(
        {
            "backgroundColor": "transparent",
            "animation": False,
            "grid": {
                "left": 40,
                "right": 16,
                "top": 12,
                "bottom": 32 + (40 if zoom else 0),
            },
            "tooltip": {"trigger": "item", ":formatter": "p => p.data && p.data.tip"},
            "dataZoom": zoom,
            "xAxis": {
                "type": "category",
                "data": [(landing.date or "")[5:] for landing in landed],
                "axisLabel": {"color": AXIS_COLOUR},
                "axisTick": {"show": False},
                "axisLine": {"lineStyle": {"color": GRID_COLOUR}},
            },
            "yAxis": {
                "type": "value",
                "min": 0,
                "max": 100,
                "interval": 25,
                "axisLabel": {"color": AXIS_COLOUR},
                "splitLine": {"lineStyle": {"color": GRID_COLOUR}},
            },
            "series": series,
        }
    ).style("width: 100%; height: 300px; cursor: pointer").on_point_click(
        lambda e: e.series_index == 0 and open_detail(landed[e.data_index].flight_id)
    )
    dot = "display: inline-block; width: 10px; height: 10px; border-radius: 50%;"
    key = [
        (f"{dot} background: {AXIS_COLOUR}", "Stable approach"),
        (f"{dot} border: 2px solid {AXIS_COLOUR}", "Unstable approach"),
    ]
    if len(landed) >= ROLLING:
        key.append(
            (
                f"display: inline-block; width: 14px; height: 2px; background: {ECAM_CYAN}",
                f"Mean of the last {ROLLING}",
            )
        )
    with ui.row().classes("items-center gap-4 text-caption text-grey-6"):
        for style, text in key:
            with ui.row().classes("items-center gap-1 no-wrap"):
                ui.element("span").style(style)
                ui.label(text)


# Landings the common faults can cover, the second shown at first
REVIEW_COUNTS = (5, 10, 20, 50)
# A check's grade as the replay's debrief colours it
GRADE_COLOURS = {Grade.WARN: PART_COLOURS["fair"], Grade.BAD: PART_COLOURS["bad"]}


def _common_faults(found: LandingsReview, replay: OpenReplay):
    """Each fault seen in more than one landing: how often, its typical value
    and target, a tip and a chip per landing that opens its replay at the
    fault"""
    n = found["landings"]
    if not n:
        ui.label("No landing replays yet").classes("text-grey-6")
        return
    ui.label(
        f"Over the last {n} landing{'s' if n > 1 else ''} with a replay, most common first"
    ).classes("text-grey-6")
    if not found["faults"]:
        ui.label("Nothing missed more than once").classes("text-grey-6")
        return
    with ui.list().props("separator dense").classes("w-full"):
        for row in found["faults"]:
            with ui.item().classes("w-full px-1"), ui.item_section().classes("gap-1"):
                with ui.row().classes("w-full items-baseline no-wrap gap-2"):
                    ui.label(row["text"]).classes("text-subtitle2").style(
                        f"color: {GRADE_COLOURS.get(row['grade'], 'inherit')}"
                    )
                    ui.label(row["check"]).classes("text-grey-6")
                    ui.space()
                    ui.label(f"{row['count']} of {row['of']}").classes(
                        "text-weight-medium"
                    )
                detail = [
                    f"typical {row['typical']}" if row["typical"] else "",
                    f"target {row['target']}",
                ]
                ui.label(" · ".join(filter(None, detail))).classes("text-grey-6")
                if row["tip"]:
                    ui.label(row["tip"]).style(f"color: {NOTE_COLOUR}")
                with ui.row().classes("gap-1"):
                    for landing in row["landings"]:
                        # e.g. "12-13 1432Z", from "2026-12-13 1432Z · A123 · 338 fpm"
                        ui.chip(
                            landing["label"].split(" · ")[0][5:] or landing["label"],
                            icon="3d_rotation",
                            on_click=lambda landing=landing: replay(
                                landing["id"], landing["t"]
                            ),
                        ).props("dense clickable outline").tooltip(
                            f"{landing['label']}: {landing['flown']}"
                        )
    ui.label(
        "Targets are Airbus figures where known, otherwise typical values."
    ).classes("text-caption text-grey-6")


def _landing_point(landing: Landing) -> dict[str, Any]:
    """The score's dot in its grade's colour: hollow for an unstable last
    approach; its tooltip carries the touchdown"""
    colour = PART_COLOURS.get(share_grade(landing.score, 100), AXIS_COLOUR)
    parts = [
        f"{landing.score}/100",
        f"{abs(landing.vs_fpm):.0f} fpm",
        f"{landing.g:.2f} g",
    ]
    if landing.stable is not None:
        parts.append("stable" if landing.stable else "unstable")
    point = {
        "value": landing.score,
        "tip": f"{landing.date or '-'} {landing.dep or '?'}-{landing.arr or '?'}<br>{' · '.join(parts)}",
        "itemStyle": {"color": colour},
    }
    if landing.stable is False:
        point["itemStyle"] = {
            "color": SURFACE_COLOUR,
            "borderColor": colour,
            "borderWidth": 2,
        }
    return point


def _card_tile(
    caption: str,
    value: str,
    detail: str = "",
    colour: str | None = None,
    on_click: Callable[[], Any] | None = None,
):
    """A headline figure with a caption above and a detail line under it; a
    click turns to its tab"""
    card = ui.card().props("flat bordered").classes("flex-1 gap-0 p-3")
    if on_click:
        card.classes("cursor-pointer").on("click", on_click)
    with card:
        ui.label(caption).classes("text-caption text-grey-6")
        label = ui.label(value).classes("text-h6")
        if colour:
            label.style(f"color: {colour}")
        ui.label(detail or "\u00a0").classes("text-caption text-grey-6")
    return card


def _difference(
    actual: float | None, planned: float | None, kg: bool = True
) -> tuple[str, str | None]:
    """(signed difference, colour): worse when above plan"""
    if actual is None or planned is None:
        return "-", None
    diff = actual - planned
    text = f"{diff / 1000:+.1f}t" if kg else f"{diff:+.0f}"
    if abs(diff) < (100 if kg else 1):
        return text, None
    return text, WORSE_COLOUR if diff > 0 else BETTER_COLOUR


# Marks the tiles of the open tab
SELECTED_TILE_STYLE = (
    "border-color: var(--q-primary); box-shadow: inset 0 0 0 1px var(--q-primary)"
)


def _tiles(
    flight: Flight,
    go: Callable[[ui.tab], ui.tabs],
    overview: ui.tab,
    fuel: ui.tab,
    takeoff_landing: ui.tab,
    checklist: ui.tab,
):
    """Block, air, trip fuel, landing and checklist at a glance, each
    turning to its tab; returns (tile, tab) pairs"""
    tiles = []

    def _tile(*args: str | None, tab: ui.tab, **kwargs):
        tiles.append((_card_tile(*args, on_click=lambda: go(tab), **kwargs), tab))

    _tile(
        "Block",
        _hm(flight.block_s),
        f"taxi {_hm(flight.taxi_out_s)} out · {_hm(flight.taxi_in_s)} in",
        tab=overview,
    )
    _tile(
        "Air",
        _hm(flight.air_s),
        _v(flight.flown_nm, "{:.0f} nm flown", none=""),
        tab=overview,
    )
    diff, colour = _difference(flight.trip_used_kg, flight.trip_planned_kg)
    _tile(
        "Trip fuel",
        _t(flight.trip_used_kg),
        f"plan {_t(flight.trip_planned_kg)} · {diff}",
        colour,
        tab=fuel,
    )
    touchdown = flight.touchdown
    if touchdown:
        _tile(
            "Landing",
            f"{touchdown.score}/100",
            f"{touchdown.vs_fpm:.0f} fpm · {touchdown.g:.2f} g",
            PART_COLOURS.get(scoring.score_grade(touchdown)),
            tab=takeoff_landing,
        )
    else:
        _tile("Landing", "-", tab=takeoff_landing)
    missed = flight.missed
    if missed is None:
        _tile("Checklist", "-", tab=checklist)
    elif missed:
        _tile("Checklist", f"{missed} missed", "", NOTE_COLOUR, tab=checklist)
    else:
        unconfirmed = len(flight.checklist)
        _tile(
            "Checklist",
            "All done",
            f"{unconfirmed} not confirmed" if unconfirmed else "",
            tab=checklist,
        )
    return tiles


def _rows(rows: Iterable[tuple[str, str | None]]):
    """Caption and value rows; rows whose value is None are left out"""
    with ui.grid(columns="auto 1fr").classes("gap-x-4 gap-y-1 w-full"):
        for name, value in rows:
            if value is None:
                continue
            ui.label(name).classes("text-grey-6")
            ui.label(value)


def _card(title: str):
    card = ui.card().props("flat bordered").classes("flex-1 gap-2 p-3")
    with card:
        ui.label(title).classes("text-subtitle2")
    return card


def _overview(flight: Flight, store: FlightStore, editable: bool = False):
    """The track on a map beside its altitude, fuel and speed profile;
    review pages stack them, by the flight-overview class. editable: an
    Edit button lets a range picked on the chart be kept, cropping the
    track to it."""

    @ui.refreshable
    def body():
        track = flight.track
        if len(track) < 2:
            ui.label("No track recorded").classes("text-grey-6")
            return
        with ui.row().classes("flight-overview w-full no-wrap gap-2 items-stretch"):
            track_map = RouteMap()
            track_map.leaflet.classes("flex-1").style("min-height: 420px")
            track_map.show(_track_segments(flight, track))
            with ui.column().classes("flex-1 gap-0"):
                # Above the chart, filled once the chart exists
                bar = (
                    ui.row().classes("w-full items-center no-wrap gap-2")
                    if editable
                    else None
                )
                chart = _profile_chart(track, brush=editable)
        if bar:
            with bar:
                _crop_bar(flight, store, chart, body.refresh)
        _link_hover(track_map, chart, track)

    body()
    _rows(
        [
            (
                "Max altitude / GS",
                f"{_v(flight.max_alt_ft, '{:,.0f} ft')} / {_v(flight.max_gs_kt, '{:.0f} kt')}",
            ),
            ("Go-arounds", _v(flight.go_arounds)),
            ("Engine anti-ice", _flag(flight.anti_ice, "used", "not used")),
        ]
    )


def _crop_bar(
    flight: Flight,
    store: FlightStore,
    chart: ui.echart,
    cropped: Callable[[], Any],
):
    """Edit, then a range dragged across the profile chart and Save, which
    after a confirm drops the track points outside it; cropped is called
    once they are gone"""
    track = flight.track
    minutes = _minutes(track)
    picked = {"range": None}

    def kept() -> tuple[int, int] | None:
        """(first, last) indices of the points in the picked range, None when
        it holds fewer than two"""
        if not picked["range"]:
            return None
        lo, hi = picked["range"]
        inside = [i for i, m in enumerate(minutes) if lo <= m <= hi]
        return (inside[0], inside[-1]) if len(inside) >= 2 else None

    def show():
        span = kept()
        if span:
            first, last = span
            status.set_text(
                f"Keep {minutes[first]:.1f}-{minutes[last]:.1f} min, "
                f"{last - first + 1} of {len(track)} log rows"
            )
        else:
            status.set_text("Drag across the chart to pick the part to keep")
        save.set_enabled(span is not None)

    def brushed(e: events.GenericEventArguments):
        areas = (e.args or {}).get("areas") or []
        coords = areas[0].get("coordRange") if areas else None
        picked["range"] = sorted(coords) if coords and len(coords) == 2 else None
        show()

    def editing(on: bool):
        edit.set_visibility(not on)
        for element in (status, save, cancel):
            element.set_visibility(on)
        picked["range"] = None
        # The brush takes the pointer while editing; clearing it ends a pick
        chart.run_chart_method("dispatchAction", {"type": "brush", "areas": []})
        chart.run_chart_method(
            "dispatchAction",
            {
                "type": "takeGlobalCursor",
                "key": "brush",
                "brushOption": {
                    "brushType": "lineX" if on else False,
                    "brushMode": "single",
                },
            },
        )
        show()

    def confirm():
        span = kept()
        if not span:
            return
        first, last = span
        dropped = len(track) - (last - first + 1)
        with ui.dialog() as sure, ui.card():
            ui.label(
                f"Crop the log to {minutes[first]:.1f}-{minutes[last]:.1f} min?"
            ).classes("text-subtitle1")
            ui.label(
                f"{dropped} log row{'s' if dropped != 1 else ''} outside this range will be deleted."
            ).classes("text-grey-6")
            with ui.row().classes("w-full justify-end"):
                ui.button("Cancel", on_click=sure.close).props("flat")
                ui.button("Crop", on_click=lambda: crop(sure, first, last)).props(
                    "color=negative"
                )
        sure.on("hide", sure.delete)
        sure.open()

    def crop(sure: ui.dialog, first: int, last: int):
        flight.track = track[first : last + 1]
        store.save(flight)
        sure.close()
        cropped()

    ui.space()
    status = ui.label().classes("text-grey-6")
    save = ui.button("Save", icon="save", on_click=confirm).props("flat dense no-caps")
    cancel = ui.button("Cancel", on_click=lambda: editing(False)).props(
        "flat dense no-caps"
    )
    edit = ui.button("Edit", icon="content_cut", on_click=lambda: editing(True)).props(
        "flat dense no-caps"
    )
    edit.tooltip("Crop the log to a time range")
    for element in (status, save, cancel):
        element.set_visibility(False)
    chart.on("chart:brushEnd", brushed)


def _fuel_and_load(flight: Flight):
    """Plan against actual, then the weights"""
    cell = "padding: 2px 12px"
    rows = [
        (
            "Block fuel / FOB out",
            _t(flight.block_planned_kg),
            _t(flight.fob_out_kg),
            _difference(flight.fob_out_kg, flight.block_planned_kg),
        ),
        (
            "Trip fuel",
            _t(flight.trip_planned_kg),
            _t(flight.trip_used_kg),
            _difference(flight.trip_used_kg, flight.trip_planned_kg),
        ),
        ("Taxi fuel", _t(flight.taxi_planned_kg), "-", ("-", None)),
        (
            "Distance",
            _v(flight.planned_nm, "{:.0f} nm"),
            _v(flight.flown_nm, "{:.0f} nm"),
            _difference(flight.flown_nm, flight.planned_nm, kg=False),
        ),
        (
            "Cruise",
            _v(flight.cruise_fl, "FL{}"),
            _v(flight.max_alt_ft, "{:,.0f} ft"),
            ("-", None),
        ),
        (
            "Destination",
            _v(flight.arr),
            _v(flight.diverted_to or flight.arr),
            ("diverted", NOTE_COLOUR)
            if flight.diverted_to and flight.diverted_to != flight.arr
            else ("-", None),
        ),
    ]
    with ui.row().classes("w-full no-wrap gap-2 items-stretch"):
        with _card("Plan and actual"):
            with ui.grid(columns="auto auto auto auto").classes("gap-y-1 w-full"):
                for heading in ("", "Plan", "Actual", "Difference"):
                    ui.label(heading).classes("text-grey-6").style(cell)
                for name, plan, actual, (diff, colour) in rows:
                    ui.label(name).classes("text-grey-6").style(cell)
                    ui.label(plan).style(cell)
                    ui.label(actual).style(cell)
                    ui.label(diff).style(
                        cell + (f"; color: {colour}" if colour else "")
                    )
            _rows(
                [
                    (
                        "Fuel used / FOB in",
                        f"{_t(flight.used_kg)} / {_t(flight.fob_in_kg)}",
                    ),
                    ("Planned wind", _v(flight.planned_tailwind_kt, "{:+.0f} kt tail")),
                    ("Cost index", _v(flight.cost_index)),
                    ("Alternate", _v(flight.alternate)),
                ]
            )
        with _card("Load").style("max-width: 300px"):
            _rows(
                [
                    ("ZFW", f"{_t(flight.zfw_kg)} · {_v(flight.zfwcg_mac, '{:.1f}%')}"),
                    ("TOW", f"{_t(flight.tow_kg)} · {_v(flight.tocg_mac, '{:.1f}%')}"),
                    ("Landing", _t(flight.landing_weight_kg)),
                    ("Passengers", _v(flight.pax)),
                    ("Cargo fwd", _v(flight.cargo_fwd_kg, "{:,.0f} kg")),
                    ("Cargo aft", _v(flight.cargo_aft_kg, "{:,.0f} kg")),
                ]
            )


def _parsed_metar(raw: str, date: str | None):
    """The METAR, its month and year from the flight's date; None when it
    won't parse"""
    month = year = None
    if date:
        year, month = int(date[:4]), int(date[5:7])
    try:
        return Metar.Metar("METAR " + raw, month=month, year=year)
    except Metar.ParserError:
        return None


def _metar(raw: str | None, heading_true: float | None, date: str | None):
    """The METAR as the weather boxes show it: time and hazard icons, then
    the notes and decoded weather coloured by how hard it is; the raw report
    in a tooltip, or under them after a tap on the review pages, or shown as
    it is when it won't parse"""
    metar = _parsed_metar(raw, date) if raw else None
    if metar is None:
        ui.label(raw or "No METAR").classes("font-mono text-xs text-grey-6").style(
            "white-space: normal"
        )
        return
    icon, text, colour = metar_summary(metar, heading_true)
    with ui.column().classes("metar-box gap-0 w-full") as box:
        with ui.row().classes("items-center gap-2"):
            ui.icon("cloud").classes("text-grey-6")
            ui.label(f"{metar.time:%H:%M}Z" if metar.time else "METAR").classes(
                "text-grey-6"
            )
            ui.label(icon).style(f"color: {colour}")
            # The review pages show this and the raw report on touch screens
            ui.icon("expand_more").classes("metar-box-more text-grey-6").style(
                "display: none"
            )
        ui.label(text).style(f"color: {colour}; white-space: normal")
        ui.label(raw).classes("metar-box-raw font-mono text-xs text-grey-6").style(
            "display: none; white-space: normal"
        )
    box.on("click", js_handler='(e) => e.currentTarget.classList.toggle("open")')
    box.tooltip(raw)


def _takeoff_and_landing(
    flight: Flight,
    board: Board,
    runway_heading: RunwayHeading,
    replay: Callable[[], None] | None = None,
    review: bool = False,
):
    """Side by side, each with its airport's METAR; the approach gates
    under them, then for review the score breakdown, which is otherwise a
    popup. replay opens the landing's replay, None without one"""
    speeds = (
        f"{flight.v1} / {flight.vr} / {flight.v2}" if flight.v1 is not None else "-"
    )
    touchdown, gates = flight.touchdown, flight.gates
    # The breakdown card has the touchdown's figures
    in_card = None if review else touchdown
    with ui.row().classes("w-full no-wrap gap-2 items-stretch"):
        with _card(
            f"Takeoff {_join(_place(flight.dep, board), flight.dep_runway and f'RW{flight.dep_runway}')}"
        ):
            _rows(
                [
                    ("SID", _v(flight.sid)),
                    ("Flaps / trim", f"{_v(flight.to_flaps)} / {_v(flight.trim)}"),
                    ("V1 / VR / V2", speeds),
                    (
                        "Flex",
                        _v(
                            flight.flex,
                            "{}°C",
                            none="TOGA" if flight.v1 is not None else "-",
                        ),
                    ),
                    ("Runway required", _v(flight.to_required_ft, "{:,.0f} ft")),
                    ("Runway available", _v(flight.to_available_ft, "{:,.0f} ft")),
                    (
                        "TOW / CG",
                        f"{_t(flight.tow_kg)} / {_v(flight.tocg_mac, '{:.1f}%')}",
                    ),
                ]
            )
            heading = (
                runway_heading(flight.dep, flight.dep_runway)
                if flight.dep_runway
                else None
            )
            _metar(flight.dep_metar, heading, flight.date)
        landed_at = flight.diverted_to or flight.arr
        with _card(
            f"Landing {_join(_place(landed_at, board), flight.arr_runway and f'RW{flight.arr_runway}')}"
        ):
            _rows(
                [
                    ("STAR / approach", f"{_v(flight.star)} / {_v(flight.approach)}"),
                    (
                        "Config / VLS",
                        f"{_v(flight.landing_conf)} / {_v(flight.vls, '{:.0f} kt')}",
                    ),
                    ("Autobrake", _v(flight.autobrake, none="off")),
                    ("Autopilot", _autopilot(flight)),
                    ("Landing weight", _t(flight.landing_weight_kg)),
                    (
                        "Touchdown",
                        scoring.point_text(in_card)
                        if in_card and in_card.runway
                        else None,
                    ),
                    (
                        "Centreline",
                        scoring.centre_text(in_card)
                        if in_card and in_card.runway
                        else None,
                    ),
                    (
                        "Crab",
                        scoring.crab_text(in_card)
                        if in_card and in_card.crab is not None
                        else None,
                    ),
                    ("Wind", scoring.wind_text(in_card) if in_card else None),
                ]
            )
            if in_card:
                with ui.row().classes("items-baseline gap-2"):
                    ui.label("Score").classes("text-grey-6")
                    ui.label(
                        f"{touchdown.score}/100 {scoring.rating(touchdown)}"
                    ).style(
                        f"color: {PART_COLOURS.get(scoring.score_grade(touchdown), 'inherit')}"
                    )
                    ui.button(
                        "Breakdown",
                        on_click=lambda: _breakdown(touchdown, gates, replay),
                    ).props("flat dense no-caps size=sm")
            heading = (
                runway_heading(landed_at, flight.arr_runway)
                if flight.arr_runway
                else None
            )
            _metar(flight.arr_metar, heading, flight.date)
    if gates:
        last = [g for g in gates if g.approach == gates[-1].approach]
        with ui.card().props("flat bordered").classes("w-full gap-2 p-3"):
            # The last approach is on the title's line for review, else under it
            with (
                ui.row().classes("w-full items-center justify-between")
                if review
                else ui.column().classes("gap-2")
            ):
                ui.label("Approach gates").classes("text-subtitle2")
                with ui.row().classes("items-baseline gap-2"):
                    ui.label("Last approach").classes("text-grey-6")
                    # Built by approach_part from escaped values
                    ui.html(approach_part(last), sanitize=False)
            # Built by gates_html from escaped values
            ui.html(gates_html(gates), sanitize=False)
    if review and touchdown:
        with ui.card().props("flat bordered").classes("w-full gap-2 p-3"):
            with ui.row().classes("w-full items-center justify-between"):
                ui.label("Touchdown").classes("text-subtitle2")
                colour = PART_COLOURS.get(scoring.score_grade(touchdown), "inherit")
                ui.label(f"{touchdown.score}/100 {scoring.rating(touchdown)}").style(
                    f"font-size: 1.6em; font-weight: bold; color: {colour}"
                )
            # Built by landing_detail_html from escaped values
            ui.html(
                landing_detail_html(touchdown, None, headline=False), sanitize=False
            )


def _checklist(found: list[AuditItem] | None):
    """Items left unticked by checklist: missed, then greyed those only a
    click could have ticked"""
    if found is None:
        ui.label("Not recorded for this flight").classes("text-grey-6")
        return
    if not found:
        ui.label("All items done")
        return
    with ui.row().classes("w-full no-wrap gap-2 items-stretch"):
        for status, colour, title in (
            ("missed", NOTE_COLOUR, "Missed"),
            ("unconfirmed", "grey", "Unconfirmed"),
        ):
            items = [f for f in found if f["status"] == status]
            if not items:
                continue
            by_list: dict[str, list[str]] = {}
            for f in items:
                by_list.setdefault(f["list"], []).append(f["item"])
            with _card(f"{title} ({len(items)})"):
                _rows([(name, ", ".join(names)) for name, names in by_list.items()])


def _track_segments(flight: Flight, track: list[TrackPoint]):
    """The track as a route line, marked at its ends"""
    points = [
        NS(latitude=p.lat, longitude=p.lon, name=str(i), marker=False)
        for i, p in enumerate(track)
    ]
    points[0] = NS(
        latitude=track[0].lat, longitude=track[0].lon, name=flight.dep or "Start"
    )
    points[-1] = NS(
        latitude=track[-1].lat,
        longitude=track[-1].lon,
        name=flight.diverted_to or flight.arr or "End",
    )
    return [("ENRT", points)]


def _minutes(track: list[TrackPoint]) -> list[float]:
    """Minutes since the first sample, across midnight"""
    start = track[0].z
    return [round(((p.z - start) % DAY_S) / 60, 1) for p in track]


# Map pointer distance, in pixels, within which a track point is hovered
HOVER_PX = 20

# Links the map and chart in the browser, so hover follows the pointer
# without a server round trip: the chart's axis pointer marks the point on
# the map, and the track point nearest the map pointer shows its tooltip on
# the chart. Waits for both to mount, as a map in a dialog inits first.
LINK_HOVER_JS = """
(mapId, chartId, points, minutes, colour, hoverPx) => {
  const link = () => {
    const map = getElement(mapId)?.map;
    const chart = getElement(chartId)?.chart;
    if (!map || !chart) return false;
    if (map._trackHover) return true;
    map._trackHover = true;
    let marker = null;
    const mark = (i) => {
      if (i == null) {
        marker?.remove();
        marker = null;
        return;
      }
      if (!marker) {
        marker = L.circleMarker(points[i], {
          radius: 6, color: "white", weight: 2, fillColor: colour, fillOpacity: 1, interactive: false,
        }).addTo(map);
      } else {
        marker.setLatLng(points[i]);
      }
    };
    const nearestMinute = (value) => {
      let lo = 0, hi = minutes.length - 1;
      while (lo < hi) {
        const mid = (lo + hi) >> 1;
        if (minutes[mid] < value) lo = mid + 1; else hi = mid;
      }
      return lo > 0 && value - minutes[lo - 1] < minutes[lo] - value ? lo - 1 : lo;
    };
    chart.on("updateAxisPointer", (e) => {
      const x = e.axesInfo?.find((a) => a.axisDim === "x");
      mark(x ? nearestMinute(x.value) : null);
    });
    chart.on("globalout", () => mark(null));
    let pending = null;
    map.on("mousemove", (e) => {
      if (pending) { pending = e; return; }
      pending = e;
      requestAnimationFrame(() => {
        const at = pending.containerPoint;
        pending = null;
        let best = -1, bestDistance = hoverPx;
        for (let i = 0; i < points.length; i++) {
          const distance = at.distanceTo(map.latLngToContainerPoint(points[i]));
          if (distance < bestDistance) { best = i; bestDistance = distance; }
        }
        if (best < 0) {
          chart.dispatchAction({ type: "hideTip" });
          mark(null);
        } else {
          chart.dispatchAction({ type: "showTip", seriesIndex: 0, dataIndex: best });
          mark(best);
        }
      });
    });
    map.on("mouseout", () => {
      chart.dispatchAction({ type: "hideTip" });
      mark(null);
    });
    return true;
  };
  let tries = 0;
  const retry = () => { if (!link() && ++tries < 100) setTimeout(retry, 50); };
  retry();
}
"""


def _link_hover(track_map: RouteMap, chart: ui.echart, track: list[TrackPoint]):
    """Hovering the map marks the point on the chart, and hovering the chart
    marks it on the map; relinked each time the map inits"""
    args = json.dumps(
        [
            track_map.leaflet.id,
            chart.id,
            [[p.lat, p.lon] for p in track],
            _minutes(track),
            ALT_COLOUR,
            HOVER_PX,
        ]
    )[1:-1]
    track_map.leaflet.on(
        "init", lambda: ui.run_javascript(f"({LINK_HOVER_JS})({args})")
    )


# Reference palette's dark-mode slots 1 to 4, validated on a dark surface
ALT_COLOUR = "#338ced"
IAS_COLOUR = "#e76624"
GS_COLOUR = "#00a888"
FUEL_COLOUR = "#d28e05"
AXIS_COLOUR = "#9e9e9e"
GRID_COLOUR = "rgba(255, 255, 255, 0.08)"


def _profile_chart(track: list[TrackPoint], brush: bool = False):
    """Altitude, speeds and fuel on board against minutes since the first
    sample, on one chart: altitude on the left axis, speeds and fuel on the
    right, each axis in its series' colour; fuel and IAS only when the track
    has them. brush: a range of minutes can be picked once the brush takes
    the cursor."""
    minutes = _minutes(track)

    def column(name: str, scale: float = 1.0):
        values = (getattr(p, name) for p in track)
        return [
            [m, None if v is None else round(v * scale, 2)]
            for m, v in zip(minutes, values)
        ]

    def has(name: str):
        return any(getattr(p, name) is not None for p in track)

    def axis(
        name: str, colour: str, position: str, offset: int = 0, show_grid: bool = False
    ):
        return {
            "type": "value",
            "name": name,
            "position": position,
            "offset": offset,
            "scale": True,
            "splitNumber": 4,
            "nameTextStyle": {"color": colour},
            "axisLine": {"show": True, "lineStyle": {"color": colour}},
            "axisLabel": {"color": colour},
            "splitLine": {"show": show_grid, "lineStyle": {"color": GRID_COLOUR}},
        }

    def line(
        name: str, data: list[list[float | None]], colour: str, y_axis: int, **more
    ):
        return {
            "name": name,
            "type": "line",
            "yAxisIndex": y_axis,
            "data": data,
            "showSymbol": False,
            "lineStyle": {"width": 2, "color": colour, **more.pop("lineStyle", {})},
            "itemStyle": {"color": colour},
            # Direct labels, so series aren't told apart by colour alone
            "endLabel": {"show": True, "formatter": name, "color": colour},
            **more,
        }

    y_axes = [
        axis("ft", ALT_COLOUR, "left", show_grid=True),
        axis("kt", IAS_COLOUR, "right"),
    ]
    series = [
        line(
            "ALT",
            column("alt_ft"),
            ALT_COLOUR,
            0,
            areaStyle={"color": ALT_COLOUR, "opacity": 0.12},
        ),
    ]
    if has("ias_kt"):
        series.append(line("IAS", column("ias_kt"), IAS_COLOUR, 1))
    # Dashed as it shares the speed axis with IAS
    series.append(
        line("GS", column("gs_kt"), GS_COLOUR, 1, lineStyle={"type": "dashed"})
    )
    right = 56
    if has("fob_kg"):
        y_axes.append(axis("t", FUEL_COLOUR, "right", offset=48))
        series.append(line("FOB", column("fob_kg", 0.001), FUEL_COLOUR, 2))
        right += 48
    options = {
        "backgroundColor": "transparent",
        "animation": False,
        "grid": {"left": 56, "right": right, "top": 36, "bottom": 28},
        "legend": {"top": 0, "left": "center", "textStyle": {"color": AXIS_COLOUR}},
        "tooltip": {"trigger": "axis"},
        "xAxis": {
            "type": "value",
            "min": 0,
            # Room after the last sample for the series' end labels
            "max": round(minutes[-1] * 1.1),
            "name": "min",
            "nameGap": 4,
            "axisLabel": {"color": AXIS_COLOUR},
            "axisLine": {"lineStyle": {"color": GRID_COLOUR}},
            "splitLine": {"show": False},
        },
        "yAxis": y_axes,
        "series": series,
    }
    if brush:
        # Its coordRange is in minutes on the x axis
        options["brush"] = {
            "xAxisIndex": 0,
            "brushType": "lineX",
            "brushMode": "single",
            "transformable": True,
            "throttleType": "debounce",
            "outOfBrush": {"colorAlpha": 0.3},
            "brushStyle": {
                "color": "rgba(255, 255, 255, 0.08)",
                "borderColor": AXIS_COLOUR,
                "borderWidth": 1,
            },
        }
    return ui.echart(options).style("width: 100%; height: 420px")
