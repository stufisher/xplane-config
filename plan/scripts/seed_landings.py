"""Gives each flight in the flight log without a landing replay the synthetic
A320 landing on its arrival runway, for trying out the replay; run after
seed_flights.py

Usage: PYTHONPATH=src python scripts/seed_landings.py [flights.sqlite]
"""

import argparse
import os

from plan.core.apt import parse_airport_data
from plan.core.xplane import XPlanePaths
from plan.log.store import FlightStore
from plan.planner.generate import Generator
from plan.touchdown.replays import landing_checks
from plan.touchdown.synthetic import recording_on

ROOT = os.environ.get("XPLANE_ROOT", "/workspace/plans/data/X-Plane 12")
PATHS = XPlanePaths(root=ROOT)


def main(db=None):
    """db defaults to the app's own flights.sqlite"""
    store = FlightStore(PATHS, db)
    generator = Generator(PATHS)
    for listed in reversed(store.flights()):
        if listed.has_replay:
            continue
        flight_id = listed.id
        flight = store.flight(flight_id, load_replays=True)
        icao = flight.diverted_to or flight.arr
        if not icao or not flight.arr_runway:
            print(f"{flight_id}: no arrival runway, skipped")
            continue
        ends, _ = parse_airport_data(PATHS.apt, icao)
        end = ends.get(flight.arr_runway)
        other = end and next(
            (
                o
                for o in ends.values()
                if o.rwy_idx == end.rwy_idx and o.rwy_dir != end.rwy_dir
            ),
            None,
        )
        if not other:
            print(f"{flight_id}: {icao} {flight.arr_runway} not in apt.dat, skipped")
            continue
        recording = recording_on(end, other, end.elevation)
        recording.approach = 1
        recording.checks = landing_checks(flight, recording, PATHS, generator)
        flight.replays.append(recording)
        store.save(flight)
        print(
            f"{flight_id} {flight.dep}-{icao} RW{end.name}: {len(recording.samples)} samples"
        )


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("db", nargs="?")
    main(parser.parse_args().db)
