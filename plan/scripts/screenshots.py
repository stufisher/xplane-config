"""Capture README screenshots from plan-ui running with the sim mocked (--offline).

    pip install playwright && playwright install chromium
    python scripts/screenshots.py [--xplane-dir DIR] [--out docs/screenshots]
        [--flight-log flights.sqlite] [--shot NAME ...] [--list]

The review shot shows REVIEW_FLIGHTS made-up flights unless --flight-log
names a log to show
"""

import argparse
import io
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
from contextlib import contextmanager
from pathlib import Path

import httpx
from PIL import Image
from playwright.sync_api import sync_playwright

from plan.core.paths import CACHE_DIR
from plan.core.xplane import DEFAULT_XPLANE_DIR
from plan.log.store import DB_FILE

URL = "http://127.0.0.1:8080"
# The app's default Chrome window size, 20 px wider
VIEWPORT = {"width": 976, "height": 652}
# The review server's pages are for any browser, so a larger window
REVIEW_VIEWPORT = {"width": 800, "height": 1100}

# Data rows; a virtual-scroll table also has spacer bodies with a row each
DATA_ROWS = "tbody:not(.q-virtual-scroll__padding) > tr"

# DEP and ARR lines: the arrival row holds the bold approach label, the
# departure row is just above it. Each row starts with its airport chart link;
# the departure runway follows the depart-here button, the arrival runway the
# approach
APP_LABEL = ".font-bold.cursor-pointer.underline"
RUNWAY_LABEL = ".cursor-pointer.underline:not(.font-bold)"
DEP_RUNWAY = f".nicegui-row:has(+ .nicegui-row > {APP_LABEL}) > button + {RUNWAY_LABEL}"
ARR_RUNWAY = f".nicegui-row > {APP_LABEL} ~ {RUNWAY_LABEL}"

# The flight log's Landings card, which opens the landings chart
LANDINGS_CARD = '.q-dialog .q-card.cursor-pointer:has-text("Landings")'

# Mock aircraft position (PLAN_OFFLINE_AT), then each shot there: name,
# what opens it (a toolbar icon, a CSS selector, the underlined label whose
# text starts with it, or None for the main screen) and what to wait for
SHOTS = {
    "gate": [
        ("main", None, None),
        # Plans are read in the background once the popup opens
        ("planner", "icon:table_view", "plans"),
        # Charts start on the arrival's approach; "chart:Airport" picks the
        # popup's chart type
        ("charts", "icon:map", "chart"),
        ("airport_chart", "icon:map", "chart:Airport"),
        ("ground", "icon:local_shipping", ".q-dialog"),
        ("checklist", "icon:checklist", ".q-dialog .ecam"),
        # The FUEL line's BLOCK label; the tanks are drawn before it opens
        ("fuel", "label:BLOCK", ".q-dialog svg"),
        ("flight_log", "icon:menu_book", "log"),
        # Several openers are clicked in turn: the flight log, then its
        # Landings card or the first flight's replay button
        (
            "landings",
            ("icon:menu_book", f"css:{LANDINGS_CARD}"),
            ".q-dialog .nicegui-echart canvas",
        ),
        ("replay", ("icon:menu_book", "icon:3d_rotation"), "replay"),
        # Last, as live weather stays on in the server for any shot after it
        ("weather", None, "weather"),
    ],
    "descent": [
        # The takeoff and landing popups side by side
        ("runways", None, "runways"),
        # Nearby airports are worked out in the background once it opens
        ("divert", "icon:alt_route", "divert"),
    ],
    # plan-ui --review, the read-only flight log server, on its home page
    "review": [
        ("review", None, "review"),
    ],
}
# Seconds to wait for a popup's contents, and for the plans table, which
# reads and judges every plan
READY_TIMEOUT_S = 60
PLANS_TIMEOUT_S = 900
# Seconds for the nearby airports, which first need the sim's airport
# positions read from apt.dat when they aren't cached
DIVERT_TIMEOUT_S = 300
# The nearby airport the divert shots pick, counted from 0
DIVERT_ROW = 1
# Seconds for a landing replay, whose first showing at an airport fetches
# its terrain
REPLAY_TIMEOUT_S = 300
# Seconds for live weather, which downloads METARs, winds and the forecast
WEATHER_TIMEOUT_S = 180
# The plan shot, by its place in the plan list; the first, LYS to LYS, has
# no alternate
PLAN_INDEX = 12
# The plans table row whose route the planner shot previews on its map,
# counted from 0 in the table's order
PLANNER_ROW = 12
# App settings for the shots: the checklist in its popup, not docked
SETTINGS = {"checklist_docked": False}
# The divert vectors' dash pattern, which tells them from the route's
# dashed segments, and the margin in pixels around them on the main map
DIVERT_DASH = "8 6"
DIVERT_PADDING = 40
# Pixels per CSS pixel in the shots
DEVICE_SCALE = 2
# Pixels between the joined popups, at the device scale
RUNWAYS_GAP = 32
# A card's bottom padding, 16 px at the device scale, which holds no content
CARD_PADDING = 32
# Made-up flights in the review shot's log, each with a landing replay
REVIEW_FLIGHTS = 10
# Seconds the app gets to exit before it and its workers are killed
STOP_TIMEOUT_S = 5
# Seconds between "still waiting" lines during a step
HEARTBEAT_S = 10

# The shot being taken, e.g. "[3/11 charts]", put before each log line
progress = {"shot": ""}


def log(text):
    shot = progress["shot"]
    print(f"screenshots: {shot + ' ' if shot else ''}{text}", flush=True)


@contextmanager
def step(what):
    """Log a step as it starts, every HEARTBEAT_S while it runs, and how
    long it took or that it failed"""
    log(f"{what}...")
    start = time.monotonic()
    done = threading.Event()

    def heartbeat():
        while not done.wait(HEARTBEAT_S):
            log(f"  still {what} ({time.monotonic() - start:.0f} s)")

    threading.Thread(target=heartbeat, daemon=True).start()
    try:
        yield
    except BaseException:
        log(f"  {what}: failed after {time.monotonic() - start:.0f} s")
        raise
    finally:
        done.set()
    log(f"  {what}: done in {time.monotonic() - start:.0f} s")


def is_up():
    try:
        httpx.get(URL, timeout=1)
        return True
    except httpx.HTTPError:
        return False


def start_server(xplane_dir, at, storage):
    if is_up():
        raise RuntimeError(f"something is already serving {URL}")
    started = time.monotonic()
    args = ["--xplane-dir", xplane_dir] if xplane_dir else []
    # Its own settings, so the app's saved ones are neither used nor changed
    env = dict(os.environ, NICEGUI_STORAGE_PATH=storage)
    if at == "review":
        log("starting plan-ui --review")
        args += ["--review", "--listen", "127.0.0.1", "--port", URL.rsplit(":", 1)[1]]
    else:
        log(f"starting plan-ui with the aircraft at {at}")
        args.append("--offline")
        env["PLAN_OFFLINE_AT"] = at
    code = "from plan.ui.app import main; main(show=False)"
    # Own process group, so its worker processes are stopped with it
    server = subprocess.Popen(  # noqa: S603 - this script's own code
        [sys.executable, "-c", code, *args], env=env, start_new_session=True
    )
    for _ in range(120):
        if is_up():
            log(f"plan-ui up in {time.monotonic() - started:.0f} s")
            return server
        time.sleep(0.5)
    stop_server(server)
    raise RuntimeError("plan-ui did not start")


def stop_server(server):
    log("stopping plan-ui")
    os.killpg(server.pid, signal.SIGTERM)
    try:
        server.wait(timeout=STOP_TIMEOUT_S)
    except subprocess.TimeoutExpired:
        os.killpg(server.pid, signal.SIGKILL)
        server.wait()
    # The port is free once nothing answers
    while is_up():
        time.sleep(0.5)


def icon_button(page, icon):
    """Quasar renders a button's icon as its ligature text"""
    return (
        page.locator("button")
        .filter(has=page.locator("i.q-icon", has_text=re.compile(f"^{icon}$")))
        .first
    )


def select_plan(page, run):
    with step(f"selecting plan {PLAN_INDEX + 1} in the list"):
        page.locator(".q-select").first.click()
        item = page.locator(".q-menu .q-item").nth(PLAN_INDEX)
        text = item.inner_text()
        log(f"plan: {text}")
        item.click()
        page.keyboard.press("Escape")
    with step("waiting for the plan to load"):
        wait_for_plan(page, *re.findall(r"\(([A-Z0-9]{3,4})\)", text)[:2])
    wait_for_main_map(page)
    if run.get("alternate") is False:
        log("alternate: none for this plan, not waiting")
        return
    with step("waiting for the alternate"):
        wait_for_alternate(page, run)


def wait_for_plan(page, adep, ades):
    """The app fills the Route field last as it loads a plan, from ADEP to
    ADES; the select shows the new plan before then"""
    page.wait_for_function(
        """([adep, ades]) => {
            const field = [...document.querySelectorAll(".q-field")].find(
                (f) => f.querySelector(".q-field__label")?.textContent.trim() === "Route"
            );
            const words = (field?.querySelector("input")?.value ?? "").trim().split(/\\s+/);
            return words[0] === adep && words[words.length - 1] === ades;
        }""",
        arg=[adep, ades],
        timeout=READY_TIMEOUT_S * 1000,
    )


def wait_for_alternate(page, run):
    """The fuel line's ALTN shows "-" until the alternate is picked, then e.g.
    "EGPF - 36nm"; a plan with no suitable alternate keeps "-". The server
    finds it once, so later shots of the run only wait when one was found"""
    altn = page.locator(".cursor-pointer.underline").filter(
        has_text=re.compile(r"^\S+ - \d+nm$")
    )
    try:
        altn.first.wait_for(timeout=READY_TIMEOUT_S * 1000)
        log(f"alternate: {altn.first.inner_text()}")
        run["alternate"] = True
    except Exception:
        log("alternate: none picked, going on without it")
        run["alternate"] = False
    # The block fuel follows the alternate
    time.sleep(1)


def wait_for_line(page, map):
    """Wait for any drawn line on a map; Leaflet leaves a line with nothing
    in view as an empty, hidden path"""
    page.wait_for_function(
        """(paths) => [...document.querySelectorAll(paths)].some((p) => {
            const r = p.getBoundingClientRect();
            return r.width > 0 || r.height > 0;
        })""",
        arg=f"{map} .leaflet-overlay-pane path",
        timeout=READY_TIMEOUT_S * 1000,
    )


def wait_for_main_map(page):
    """Wait for the main map's route line and every tile; Leaflet marks a
    tile leaflet-tile-loaded once it loads or fails"""
    main = ".leaflet-container:not(.q-dialog .leaflet-container)"
    with step("waiting for the route on the main map"):
        wait_for_line(page, main)
    loading = page.locator(f"{main} .leaflet-tile:not(.leaflet-tile-loaded)")
    deadline = time.monotonic() + READY_TIMEOUT_S
    with step("waiting for the main map tiles"):
        while loading.count():
            if time.monotonic() > deadline:
                raise TimeoutError(
                    f"main map tiles not loaded after {READY_TIMEOUT_S} s, "
                    f"{loading.count()} still loading"
                )
            time.sleep(0.5)
    # Tiles fade in once loaded
    time.sleep(1)


def wait_for_plans(page):
    """Wait for the plans popup's progress bar to appear and then hide, which
    happens once every plan is judged, logging its count meanwhile"""
    progress = page.locator(".q-dialog .q-linear-progress").first
    label = page.locator(".q-dialog .q-linear-progress + .nicegui-label").first
    rows = page.locator(f".q-dialog .q-table {DATA_ROWS}")
    progress.wait_for(state="visible", timeout=READY_TIMEOUT_S * 1000)
    last = None
    deadline = time.monotonic() + PLANS_TIMEOUT_S
    while progress.is_visible():
        if time.monotonic() > deadline:
            raise TimeoutError(f"plans table not filled after {PLANS_TIMEOUT_S} s")
        text = label.inner_text() if label.is_visible() else ""
        if text and text != last:
            log(f"planner: {text}")
            last = text
        time.sleep(1)
    # Rows are sent just after the bar hides
    time.sleep(2)
    log(f"planner: {rows.count()} rows")
    if not rows.count():
        return
    # A row click previews its route on the map; the checkbox cell would
    # load the plan and close the popup
    row = rows.nth(min(PLANNER_ROW, rows.count() - 1))
    cells = row.locator("td")
    route = f"{cells.nth(1).inner_text()} to {cells.nth(2).inner_text()}".replace(
        "\n", " "
    )
    log(f"planner: previewing {route}")
    cells.nth(2).click()
    wait_for_line(page, ".q-dialog .leaflet-container")
    # Tiles under the route
    time.sleep(2)
    log("planner: route shown on the map")


def wait_for_divert(page):
    """Wait for the nearby airports; the table has rows only once loaded, and
    Quasar marks a table still loading with q-table--loading"""
    rows = page.locator(".q-dialog .q-table").first.locator(DATA_ROWS)
    loading = page.locator(".q-dialog .q-table--loading")
    positions = page.locator(".q-dialog").get_by_text(
        "Reading the sim's airport positions"
    )
    deadline = time.monotonic() + DIVERT_TIMEOUT_S
    logged = False
    while not rows.count() or loading.count():
        if time.monotonic() > deadline:
            raise TimeoutError(f"divert airports not shown after {DIVERT_TIMEOUT_S} s")
        if not logged and positions.is_visible():
            log("divert: reading the sim's airport positions")
            logged = True
        time.sleep(1)
    log(f"divert: {rows.count()} airports")
    # Ticking an airport lists its runways in the second table; the second
    # suggestion when there is one
    rows.nth(min(DIVERT_ROW, rows.count() - 1)).locator(".q-checkbox").click()
    page.locator(".q-dialog .q-table").nth(1).locator(DATA_ROWS).first.wait_for(
        timeout=READY_TIMEOUT_S * 1000
    )
    # Map line to the airport and its tiles
    time.sleep(2)
    log("divert: runways shown")


def wait_for_chart_drawn(page):
    """The popup shows a spinner while a chart is read and drawn; it may come
    and go before it's seen"""
    spinner = page.locator(".q-dialog .q-spinner")
    try:
        spinner.first.wait_for(state="visible", timeout=5000)
    except Exception:  # noqa: S110 - it may never show
        pass
    spinner.first.wait_for(state="hidden", timeout=READY_TIMEOUT_S * 1000)


def wait_for_chart(page, kind):
    """Wait for the charts popup's first chart, then switch to kind if given"""
    page.locator(".q-dialog").first.wait_for(timeout=READY_TIMEOUT_S * 1000)
    wait_for_chart_drawn(page)
    if kind:
        # The chart type select, not the airport one beside it
        page.locator(".q-dialog .q-select").filter(
            has=page.locator(".q-field__label", has_text=re.compile("^Chart$"))
        ).first.click()
        page.locator(".q-menu .q-item").filter(
            has_text=re.compile(f"^{kind}$")
        ).first.click()
        wait_for_chart_drawn(page)
    log(f"charts: {kind or 'approach'} chart drawn")


def wait_for_log(page):
    """The flight log is drawn when it opens: its flights, or a note when
    there are none"""
    dialog = page.locator(".q-dialog")
    dialog.get_by_text("Flight log").first.wait_for(timeout=READY_TIMEOUT_S * 1000)
    log(
        f"flight_log: {dialog.locator('.q-list .q-item:not(.q-item--header)').count()} flights shown"
    )


def wait_for_review(page):
    """The review home page: the overview map of the flights, then the list;
    a log with no flights has neither"""
    if page.get_by_text("No flights yet").count():
        log("review: no flights in the log")
        return
    with step("waiting for the flights"):
        page.locator(".q-list .q-item").first.wait_for(timeout=READY_TIMEOUT_S * 1000)
    with step("waiting for the overview map"):
        wait_for_line(page, ".leaflet-container")
        loading = page.locator(".leaflet-tile:not(.leaflet-tile-loaded)")
        deadline = time.monotonic() + READY_TIMEOUT_S
        while loading.count():
            if time.monotonic() > deadline:
                raise TimeoutError(
                    f"overview map tiles not loaded after {READY_TIMEOUT_S} s"
                )
            time.sleep(0.5)
        # Tiles fade in once loaded
        time.sleep(1)


def wait_for_replay(page):
    """The replay is its own page in an iframe, served once its terrain is
    ready; its HUD fills on the first frame drawn"""
    frame = page.frame_locator(".q-dialog iframe")
    frame.locator("#hud .k").first.wait_for(timeout=REPLAY_TIMEOUT_S * 1000)
    log("replay: drawn")


def zoom_to_vectors(page):
    """Fit the main map to the divert vectors, the join and final legs, with
    the map no longer kept centred on the aircraft"""
    main = ".leaflet-container:not(.q-dialog .leaflet-container)"
    vectors = f'{main} .leaflet-overlay-pane path[stroke-dasharray="{DIVERT_DASH}"]'
    # Drawn, though maybe out of view until the map is fitted
    page.locator(vectors).first.wait_for(
        state="attached", timeout=READY_TIMEOUT_S * 1000
    )
    # The centre toggle starts on and recentres the map as the aircraft moves
    icon_button(page, "my_location").click()
    fitted = page.evaluate(
        """([map, dash, padding]) => {
            const leaflet = getElement(document.querySelector(map)).map;
            let bounds = null;
            leaflet.eachLayer((layer) => {
                if (layer instanceof L.Polyline && layer.options.dashArray === dash) {
                    bounds = bounds ? bounds.extend(layer.getBounds()) : layer.getBounds();
                }
            });
            if (!bounds) return false;
            leaflet.fitBounds(bounds, {padding: [padding, padding], animate: false});
            return true;
        }""",
        [main, DIVERT_DASH, DIVERT_PADDING],
    )
    if not fitted:
        raise RuntimeError("divert vectors not found on the main map")
    # Paths are redrawn and tiles loaded for the new view
    time.sleep(1)
    wait_for_main_map(page)
    log("divert_map: fitted to the vectors")


def show_weather(page):
    """Turn on the map's Precip + CB layer with live weather, which has a
    current forecast whatever X-Plane last downloaded, and leave the layers
    menu open"""
    layers = icon_button(page, "layers")
    menu = page.locator(".q-menu")
    with step("choosing the Precip + CB layer"):
        layers.click()
        menu.locator(".q-radio", has_text="Precip + CB").click()
        # Choosing a layer closes the menu
        menu.wait_for(state="hidden", timeout=READY_TIMEOUT_S * 1000)
    with step("waiting for the live forecast"):
        icon_button(page, "public").click()
        # The map key says this only of the live forecast
        page.get_by_text("CB estimated").wait_for(timeout=WEATHER_TIMEOUT_S * 1000)
        page.locator(".weather-tiles .leaflet-tile").first.wait_for(
            state="attached", timeout=READY_TIMEOUT_S * 1000
        )
        # The live tiles take the place of any from X-Plane's forecast
        time.sleep(1)
    wait_for_main_map(page)
    with step("opening the layers menu"):
        layers.click()
        menu.wait_for(timeout=READY_TIMEOUT_S * 1000)
        # Off the button, so its tooltip doesn't cover the menu
        page.mouse.move(0, 0)
        time.sleep(1)


def execute_divert(page, out):
    """Tick the first runway, which closes the popup and draws the vectors
    on the main map"""
    runways = page.locator(".q-dialog .q-table").nth(1).locator(DATA_ROWS)
    with step("diverting to the first runway"):
        runways.first.locator(".q-checkbox").click()
        page.locator(".q-dialog").first.wait_for(
            state="hidden", timeout=READY_TIMEOUT_S * 1000
        )
        time.sleep(1)
    wait_for_main_map(page)
    with step("fitting the map to the divert vectors"):
        zoom_to_vectors(page)
    page.screenshot(path=out / "divert_map.png")
    log("divert_map: saved")


def shoot_runways(page, out):
    """Takeoff and landing popups, each cropped to its card, joined side by
    side on the page background; the shorter card's bottom padding is
    stretched so both are the same height"""
    cards, colours = [], []
    for which, selector in (("takeoff", DEP_RUNWAY), ("landing", ARR_RUNWAY)):
        card = page.locator(".q-dialog .q-card").first
        with step(f"opening the {which} popup"):
            page.locator(selector).first.click()
            card.wait_for(timeout=READY_TIMEOUT_S * 1000)
            # Let the popup's transition and drawing finish
            time.sleep(2)
        cards.append(Image.open(io.BytesIO(card.screenshot())).convert("RGB"))
        colours.append(
            _rgb(card.evaluate("(c) => getComputedStyle(c).backgroundColor"))
        )
        with step(f"closing the {which} popup"):
            page.keyboard.press("Escape")
            card.wait_for(state="hidden", timeout=READY_TIMEOUT_S * 1000)
    background = _rgb(page.evaluate("getComputedStyle(document.body).backgroundColor"))
    tallest = max(c.height for c in cards)
    width = sum(c.width for c in cards) + RUNWAYS_GAP * (len(cards) + 1)
    joined = Image.new("RGB", (width, tallest + RUNWAYS_GAP * 2), background)
    x = RUNWAYS_GAP
    for card, colour in zip(cards, colours):
        # The bottom edge, with its rounded corners, moves down and the gap
        # above it takes the card's colour
        edge = card.height - CARD_PADDING
        joined.paste(card.crop((0, 0, card.width, edge)), (x, RUNWAYS_GAP))
        joined.paste(
            colour,
            (
                x,
                RUNWAYS_GAP + edge,
                x + card.width,
                RUNWAYS_GAP + tallest - CARD_PADDING,
            ),
        )
        joined.paste(
            card.crop((0, edge, card.width, card.height)),
            (x, RUNWAYS_GAP + tallest - CARD_PADDING),
        )
        x += card.width + RUNWAYS_GAP
    # Fitted into a shot the size of the others, centred on the background
    size = (VIEWPORT["width"] * DEVICE_SCALE, VIEWPORT["height"] * DEVICE_SCALE)
    scale = min(size[0] / joined.width, size[1] / joined.height)
    joined = joined.resize(
        (round(joined.width * scale), round(joined.height * scale)), Image.LANCZOS
    )
    shot = Image.new("RGB", size, background)
    shot.paste(joined, ((size[0] - joined.width) // 2, (size[1] - joined.height) // 2))
    shot.save(out / "runways.png")
    log("runways: saved")


def _rgb(css):
    """(r, g, b) from a CSS rgb() or rgba() colour"""
    return tuple(int(v) for v in re.findall(r"\d+", css)[:3])


def opener(page, how):
    kind, value = how.split(":", 1)
    if kind == "icon":
        return icon_button(page, value)
    if kind == "label":
        return (
            page.locator(".cursor-pointer.underline")
            .filter(has_text=re.compile(f"^{value}"))
            .first
        )
    return page.locator(value).first


def shoot(browser, out, run, name, how, ready):
    """One shot on a fresh page, so no popup is left open over the next"""
    viewport = REVIEW_VIEWPORT if ready == "review" else VIEWPORT
    page = browser.new_page(viewport=viewport, device_scale_factor=DEVICE_SCALE)
    try:
        take(page, out, run, name, how, ready)
    except Exception as e:
        # What was on screen, to see where it got stuck
        page.screenshot(path=out / f"{name}-failed.png")
        log(f"{name}: FAILED, screen saved as {name}-failed.png: {e}")
        return False
    finally:
        page.close()
    return True


def take(page, out, run, name, how, ready):
    with step("loading the page"):
        page.goto(URL)
        page.wait_for_load_state("networkidle")
    if ready == "review":
        wait_for_review(page)
        page.screenshot(path=out / f"{name}.png")
        log(f"{name}: saved")
        return
    select_plan(page, run)
    if ready == "runways":
        shoot_runways(page, out)
        return
    if ready == "weather":
        show_weather(page)
    if how:
        for one in how if isinstance(how, tuple) else (how,):
            with step(f"opening ({one})"):
                opener(page, one).click()
        with step("waiting for the popup's contents"):
            wait_for_popup(page, ready)
    page.screenshot(path=out / f"{name}.png")
    log(f"{name}: saved")
    if ready == "divert":
        execute_divert(page, out)


def wait_for_popup(page, ready):
    if ready == "plans":
        wait_for_plans(page)
    elif ready == "divert":
        wait_for_divert(page)
    elif ready == "log":
        wait_for_log(page)
    elif ready == "replay":
        wait_for_replay(page)
    elif ready.startswith("chart"):
        wait_for_chart(page, ready.partition(":")[2])
    else:
        page.locator(ready).first.wait_for(timeout=READY_TIMEOUT_S * 1000)
    # Let the popup's transition and any charts finish drawing
    time.sleep(2)


def prepare_storage(storage, flight_log, xplane_dir, review):
    """Settings for the shots, the app's own cache so downloads and the sim's
    airport positions aren't redone, and the review server's flight log: a
    copy of flight_log so the app never changes the original, else made-up
    flights when the review shot is wanted. --offline keeps its own flights
    in memory"""
    with open(os.path.join(storage, "storage-general.json"), "w") as f:
        json.dump(SETTINGS, f)
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    os.symlink(CACHE_DIR, os.path.join(storage, "cache"))
    db = os.path.join(storage, DB_FILE)
    if flight_log is not None:
        if not flight_log.exists():
            raise FileNotFoundError(f"flight log {flight_log} not found")
        log(f"flight log: {flight_log}")
        shutil.copyfile(flight_log, db)
    elif review:
        with step(f"seeding {REVIEW_FLIGHTS} made-up flights"):
            seed_review_log(db, xplane_dir)


def seed_review_log(db, xplane_dir):
    """REVIEW_FLIGHTS flights flown along random FMS plans, with landing
    replays, by the seed scripts beside this one"""
    # The seed scripts read the X-Plane folder as they're imported
    os.environ["XPLANE_ROOT"] = os.path.expanduser(xplane_dir or DEFAULT_XPLANE_DIR)
    import seed_flights
    import seed_landings

    seed_flights.main(db, seed_flights.random_specs(REVIEW_FLIGHTS))
    seed_landings.main(db)


def capture(out, xplane_dir, flight_log, names):
    """Take the named shots, every one when names is empty; the names that
    failed"""
    failed = []
    out.mkdir(parents=True, exist_ok=True)
    wanted = {
        at: [shot for shot in shots if not names or shot[0] in names]
        for at, shots in SHOTS.items()
    }
    storage = tempfile.mkdtemp(prefix="plan-screenshots-")
    prepare_storage(storage, flight_log, xplane_dir, bool(wanted["review"]))
    total = sum(len(shots) for shots in wanted.values())
    number = 0
    began = time.monotonic()
    try:
        with sync_playwright() as p:
            browser = p.chromium.launch()
            for at, shots in wanted.items():
                if not shots:
                    continue
                server = start_server(xplane_dir, at, storage)
                # What the server has worked out, shared by its shots
                run = {}
                try:
                    for shot in shots:
                        number += 1
                        progress["shot"] = f"[{number}/{total} {shot[0]}]"
                        log(f"--- {at}, {time.monotonic() - began:.0f} s in")
                        if not shoot(browser, out, run, *shot):
                            failed.append(shot[0])
                    progress["shot"] = ""
                finally:
                    stop_server(server)
            browser.close()
        log(
            f"{total - len(failed)} of {total} shots taken in {time.monotonic() - began:.0f} s"
        )
    finally:
        shutil.rmtree(storage)
    return failed


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--xplane-dir", help="X-Plane install directory")
    parser.add_argument(
        "--out",
        type=Path,
        default=Path(__file__).parent.parent / "docs" / "screenshots",
    )
    parser.add_argument(
        "--flight-log",
        type=Path,
        help=f"Flight log the review shot shows, copied first (default: {REVIEW_FLIGHTS} made-up flights)",
    )
    names = [name for shots in SHOTS.values() for name, _, _ in shots]
    parser.add_argument(
        "--shot",
        nargs="+",
        choices=names,
        default=[],
        metavar="NAME",
        help="Only these shots (divert also saves divert_map); see --list",
    )
    parser.add_argument("--list", action="store_true", help="List the shots and exit")
    args = parser.parse_args()
    if args.list:
        for at, shots in SHOTS.items():
            for name, _, _ in shots:
                print(f"{name} ({at})")
        return
    failed = capture(args.out, args.xplane_dir, args.flight_log, args.shot)
    if failed:
        log(f"failed: {', '.join(failed)}")
        sys.exit(1)


if __name__ == "__main__":
    main()
