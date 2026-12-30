# plan

Flight planning companion and EFB for X-Plane 12, built with NiceGUI. It plans routes from the
X-Plane's own navdata.

![plan-ui](docs/screenshots/main.png)

## Features

- **Flight plans**: lists the `.fms` plans in X-Plane's `Output/FMS Plans`. For each one
  it shows departure and arrival weather, enroute winds and hazards, approach type and
  runway lengths. You can sort hardest first and search by city, IATA, ICAO or airport
  name.
- **New plans**: finds destinations within a block-time range, then generates a full
  route: runway, SID, airways, STAR and approach. You can pick runways, the approach
  and the cruise level. Unticking "Scheduled services" adds airports without airline
  service.
- **Map**: shows the current plan, its missed approach and holds, and the aircraft's
  position. Clicking the map can send coordinates to the MCDU scratchpad.
- **Charts**: draws approach charts (briefing strip, plan view and profile), VFR charts
  (relief, airspace, reporting points and the circuit) and airport diagrams (stands,
  taxiways and the aircraft) from the sim's navdata, for any airport with procedures.
- **MCDU init**: fills flight number, cruise altitude, cost index and the flight plan
  into the aircraft's MCDU.
- **Takeoff calculator**: works out V1, VR, V2, flex temperature and trim from the sim's
  weight, CG and runway, and the current weather. It writes them into the MCDU PERF
  page. It also draws the runway with the takeoff distance and the wind. Ported from
  [Flex-Calculator-TS](https://github.com/jbud/Flex-Calculator-TS).
- **Landing performance**: shows the lowest autobrake (LO or MED) that stops the
  aircraft on the planned arrival runway, in the plans table and in divert. Clicking the
  arrival runway on the main screen draws the runway with each autobrake's stopping
  point, a windsock and the landing figures, including whether LDG FLAP 3 is on. 
- **Landing scoring**: After landing, it marks the touchdown point and shows the landing rate and g. 
  A popup scores the landing out of 100 from the touchdown rate, peak g, float
  time, flare, nose lowering, touchdown point and centreline, and shows groundspeed
  against Vapp. The rate, g, float, flare and nose lowering scoring follows the
  [Landing Performance FlyWithLua script](https://forums.x-plane.org/files/file/101118-landing-performance-flywithlua/),
  which is based on Dan Berry's "Landing Rate for Lua". It uses the A320neo QRH in-flight landing distances from
  [FlyByWire's landing calculator](https://github.com/flybywiresim/aircraft/blob/master/fbw-a32nx/src/systems/shared/src/performance/a32nx_landing.ts)
- **Fuel**: predicts trip, route reserve, alternate, final reserve and block fuel for the
  plan from its distance, cruise level, the winds aloft and the aircraft's ZFW, using
  [FlyByWire's A32NX FMGC fuel prediction](https://github.com/flybywiresim/aircraft/blob/master/fbw-a32nx/src/systems/instruments/src/MCDU/legacy/A32NX_Core/A32NX_FuelPred.ts)
  The main screen shows fuel on board against the block, and in flight the
  fuel expected at the destination. Clicking it draws the aircraft's tanks with their
  fill and loads or unloads fuel on the ground, to the block or a target. It also
  boards passengers and cargo.
- **Alternate**: picks the nearest airport with scheduled service and a runway the
  aircraft can stop on at maximum landing weight, for the alternate fuel. You can pick
  another from a list.
- **Checklist**: checklists from initialisation to parking in an ECAM-style popup, or
  docked under the map. It follows the flight phase and items tick themselves from the
  sim. Items also check the sim against the plan: flaps, trim and thrust against the
  takeoff calc, FCU altitude against the SID, baro against the METAR QNH, autobrake and
  landing flaps against the landing calc, and fuel and payload against the fuel plan.
- **Ground services**: chocks, external power, doors, jetway, service trucks,
  pushback and de-icing.
- **Aircraft placement**: spawns the aircraft at the departure runway or a gate.
- **Weather**: uses X-Plane's real weather by default. You can switch to live METARs
  from aviationweather.gov and NOAA winds aloft.
- **Weather layers**: shows forecast rain, snow and CB with their tops, cloud, wind or
  turbulence on the map, from X-Plane's real weather or live from NOAA (turbulence is
  X-Plane's only). Each airport's METAR has a dot, coloured by its rain, snow and CB on
  the rain and CB layer and by its wind on the wind layer. Snow depth can be shown under
  any layer, and the route can be coloured by its head or tailwind.
- **Divert**: lists nearby airports and their runways and ILS. It gives vectors onto
  the final approach, approach speeds, autobrake setting and a descent check.
- **Flight log**: records each flight from the sim: block and air times, fuel, the
  approach and the landing. It shows totals for the whole log and each flight's
  overview, fuel and load, takeoff and landing, and checklist. The Landings card
  charts every landing's score, marks unstable approaches, and lists the common
  faults of the last landings.
- **Landing replay**: replays a logged landing in 3D over the airport's terrain,
  with a timeline of its events (AP off, 500 ft, flare, retard, touchdown, spoilers,
  reverse, 70 kt), a HUD and the touchdown figures. It has chase, tower, side, gear
  and free cameras, optional charts of the approach, a debrief against the targets,
  and another landing on the same runway as a ghost.
- **Updates**: a toolbar button appears when GitHub's `main` is ahead of the current branch.
  It lists the new commits, and on `main` pulls them and asks you to restart the app.
  The review server has it too.

## Screenshots

| | |
|---|---|
| ![Main screen](docs/screenshots/main.png) | ![Plans table](docs/screenshots/planner.png) |
| Main screen | Plans table and new plans |
| ![Divert](docs/screenshots/divert.png) | ![Divert active](docs/screenshots/divert_map.png) |
| Divert | Divert active: vectors to the runway |
| ![Charts](docs/screenshots/charts.png) | ![Airport chart](docs/screenshots/airport_chart.png) |
| Approach chart | Airport chart |
| ![Takeoff and landing](docs/screenshots/runways.png) | ![Ground services](docs/screenshots/ground.png) |
| Takeoff calculator and landing performance | Ground services |
| ![Checklist](docs/screenshots/checklist.png) | ![Fuel](docs/screenshots/fuel.png) |
| Checklist | Fuel and loading |
| ![Flight log](docs/screenshots/flight_log.png) | ![Landing replay](docs/screenshots/replay.png) |
| Flight log | Landing replay |
| ![Weather layer](docs/screenshots/weather.png) | |
| Precipitation and CB on the map, with the layers menu | |

Regenerate them with the sim mocked:

```sh
pip install playwright && playwright install chromium
python scripts/screenshots.py --xplane-dir "~/X-Plane 12"
```

`--list` lists the shots, `--shot NAME ...` takes only those, and
`--flight-log FILE` shows that flight log instead of the app's own; the
flight log, landings and replay shots need one with landings.

## Running

```sh
pip install -e .
plan-ui --xplane-dir "~/X-Plane 12" [--window-size WxH] [--host 127.0.0.1] [--rest-port 8086] [--rest] [--offline]
```

`--offline` mocks the sim with the aircraft at the departure gate. Set
`PLAN_OFFLINE_AT=descent` to put it in the air 40 NM before the arrival instead.

`plan-ui` talks to X-Plane over UDP by default. Use `--rest` to subscribe to datarefs
over the REST websocket instead.

### Flight log database

The flight log is a SQLite file, `~/.plan-ui/flights.sqlite`, created when the app
starts. To keep it in MariaDB instead, install the driver, give the
database's URL and create the tables:

```sh
pip install -e ".[mariadb]"
export PLAN_DB_URL="mariadb+pymysql://user:password@host/plan"
plan-ui --create
```

After an update that changes the tables, `plan-ui --migrate` brings them up to date;
see [the migrations](src/plan/log/store/migrations/README.md). Give it the app's
`--xplane-dir`, as a migration can read the X-Plane files. A SQLite log is created
and migrated when the app starts, a MariaDB one only by these two commands.
`--review` uses the same URL, and only needs a user with `SELECT` rights.

To copy the flights from one to the other, into an empty log:

```sh
plan-ui --sqlite-to-mariadb [FILE]
plan-ui --mariadb-to-sqlite [FILE]
```

### Review server

```sh
plan-ui --review --xplane-dir "~/X-Plane 12" [--listen 0.0.0.0] [--port 8080]
```

Serves a full screen flight log to any browser, with no sim connection, along with landings,
charts and a planner: a live weather map to pick a departure and arrival on, and keep a list
of routes to fly. `plan-ui` also uses
port 8080, so give the review server another `--port` to run both.

<img src="docs/screenshots/review.png" alt="Review server" width="800">

### Docker

GitHub builds an image from `main` and from each tag, with the same name:

```sh
docker pull ghcr.io/stufisher/plan:main
```

To build it yourself, from the repository root. It clones `main` from GitHub, or another
branch or tag with `--build-arg REF=name`, and `--no-cache` makes a rebuild clone again:

```sh
docker build --no-cache -t plan plan
```

Review server:

```sh
docker run -d --name plan-review -p 8080:8080 -e REVIEW=1 \
  -e PLAN_DB_URL="mariadb+pymysql://user:password@host/plan" \
  -v "$HOME/X-Plane 12:/xplane:ro" -v plan-data:/data ghcr.io/stufisher/plan:main
```

Leave out `REVIEW` to run the full app, which needs to write plans to the X-Plane folder,
so mount it without `:ro`. Open it at <http://localhost:8080>.

| Variable | |
|---|---|
| `REVIEW` | `1` runs the review server |
| `PLAN_DB_URL` | MariaDB flight log, otherwise SQLite in `/data` |
| `XPLANE_FOLDER` | X-Plane folder inside the container (default: `/xplane`) |
| `XPLANE_HOST` | machine running X-Plane (default: `host.docker.internal`) |

Arguments after the image name go to `plan-ui`, such as `--migrate`. After using the update
button, `docker restart` the container; recreating it goes back to the image's version.

### Command line generator

```sh
plan-gen --from EGCC --min 60 --max 90   # list destinations
plan-gen EGCC-EHGG                       # plan and save one route
```

Plans are saved as `ADEP-ADES.fms` in X-Plane's `Output/FMS Plans`.
