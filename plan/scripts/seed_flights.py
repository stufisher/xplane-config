"""Adds a few made-up flights to the flight log, flown along FMS plans,
for trying out the flight review

Usage: PYTHONPATH=src python scripts/seed_flights.py [flights.sqlite] [--random N]

--random N adds N flights on randomly picked plans, one every day or two up
to yesterday, instead of the fixed ones
"""

import argparse
import datetime
import json
import math
import os
import random
from pathlib import Path

from plan.core.fms import parse_procedure
from plan.core.xplane import XPlanePaths
from plan.log.store import Flight
from plan.log.store import FlightStore
from plan.log.store import TrackPoint
from plan.touchdown.touchdown import Touchdown

ROOT = os.environ.get("XPLANE_ROOT", "/workspace/plans/data/X-Plane 12")
PATHS = XPlanePaths(root=ROOT)
PLANS = Path(ROOT) / "Output" / "FMS Plans"
NM_FT = 6076.12
TRACK_S = 30


def bearing(a, b):
    la1, lo1, la2, lo2 = map(math.radians, (*a, *b))
    y = math.sin(lo2 - lo1) * math.cos(la2)
    x = math.cos(la1) * math.sin(la2) - math.sin(la1) * math.cos(la2) * math.cos(
        lo2 - lo1
    )
    return math.degrees(math.atan2(y, x)) % 360


def dist_nm(a, b):
    la1, lo1, la2, lo2 = map(math.radians, (*a, *b))
    h = (
        math.sin((la2 - la1) / 2) ** 2
        + math.cos(la1) * math.cos(la2) * math.sin((lo2 - lo1) / 2) ** 2
    )
    return 2 * 3440.065 * math.asin(math.sqrt(h))


def move(p, brg, nm):
    la, lo = map(math.radians, p)
    d, b = nm / 3440.065, math.radians(brg)
    la2 = math.asin(
        math.sin(la) * math.cos(d) + math.cos(la) * math.sin(d) * math.cos(b)
    )
    lo2 = lo + math.atan2(
        math.sin(b) * math.sin(d) * math.cos(la),
        math.cos(d) - math.sin(la) * math.sin(la2),
    )
    return math.degrees(la2), math.degrees(lo2)


def read_plan(name):
    header, wpts = {}, []
    lines = (PLANS / f"{name}.fms").read_text().splitlines()[2:]
    for line in lines:
        parts = line.split()
        if len(parts) == 6:
            wpts.append((parts[1], float(parts[3]), (float(parts[4]), float(parts[5]))))
        elif len(parts) == 2:
            header[parts[0]] = parts[1]
    return header, wpts


def runways(icao, name):
    """(threshold, far threshold) of runway RWxx"""
    _, found, _, _ = parse_procedure("", icao, PATHS.cifp)
    number, side = int(name[2:4]), name[4:]
    opposite = f"RW{(number + 18 - 1) % 36 + 1:02d}{ {'L': 'R', 'R': 'L', 'C': 'C'}.get(side, '') }"
    a, b = found[name], found[opposite]
    return (a.latitude, a.longitude), (b.latitude, b.longitude)


def fly(spec):
    header, wpts = read_plan(spec["plan"])
    rng = random.Random(spec["plan"])  # noqa: S311 - made-up flights
    dep, arr = header["ADEP"], header["ADES"]
    dep_elev, arr_elev = wpts[0][1], wpts[-1][1]
    dep_gate, arr_gate = wpts[0][2], wpts[-1][2]
    d_thr, d_end = runways(dep, header["DEPRWY"])
    a_thr, a_end = runways(arr, header["DESRWY"])
    d_hdg, a_hdg = bearing(d_thr, d_end), bearing(a_thr, a_end)
    cruise = spec["fl"] * 100

    # Path vertices: (position, on ground, altitude anchor or None)
    path = [(dep_gate, True, dep_elev), (d_thr, True, dep_elev)]
    path.append((move(d_thr, d_hdg, 0.9), False, dep_elev))
    path.append((move(d_thr, d_hdg, 6), False, None))
    path += [(p, False, None) for _, _, p in wpts[1:-1]]
    final = move(a_thr, a_hdg + 180, 12)
    if spec.get("go_around"):
        path.append((final, False, None))
        path.append((move(a_thr, a_hdg + 180, 1.5), False, arr_elev + 550))
        path.append((move(a_thr, a_hdg, 4), False, arr_elev + 3000))
        path.append(
            (move(move(a_thr, a_hdg, 4), a_hdg - 90, 4), False, arr_elev + 3000)
        )
        path.append(
            (move(move(a_thr, a_hdg + 180, 10), a_hdg - 90, 4), False, arr_elev + 3000)
        )
    path.append((final, False, None))
    td = move(
        move(a_thr, a_hdg, spec["past_ft"] / NM_FT), a_hdg + 90, spec["off_ft"] / NM_FT
    )
    path.append((td, True, arr_elev))
    path.append((move(td, a_hdg, 0.8), True, arr_elev))
    path.append((arr_gate, True, arr_elev))

    pos = [p for p, _, _ in path]
    cum = [0.0]
    for a, b in zip(pos, pos[1:]):
        cum.append(cum[-1] + dist_nm(a, b))
    anchors = [(cum[i], alt) for i, (_, _, alt) in enumerate(path) if alt is not None]
    td_s = cum[-3]
    ga_s = cum[-7] + dist_nm(pos[-7], pos[-6]) if spec.get("go_around") else None

    def altitude(s, i):
        if path[i][1] and path[i + 1][1]:
            return path[i][2]
        before = max((a for a in anchors if a[0] <= s), key=lambda a: a[0])
        after = min((a for a in anchors if a[0] > s), key=lambda a: a[0])
        cap = (
            cruise
            if before[0] < 5
            else max(before[1], after[1])
            if after[1] > before[1]
            else cruise
        )
        if before[0] >= 5 and after[0] - before[0] < 30:
            cap = max(before[1], after[1])
        return min(
            cap, before[1] + 330 * (s - before[0]), after[1] + 318 * (after[0] - s)
        )

    z = spec["out_z"]
    s, fob, track = 0.0, spec["fob_out"], []
    out_z, off_z, on_z = z, None, None
    taxi_wait = spec.get("taxi_wait_s", 240)
    max_alt = max_gs = 0
    anti_ice = False
    next_sample = z
    gs = ias = 0.0
    while True:
        i = (
            max(j for j in range(len(cum)) if cum[j] <= s)
            if s < cum[-1]
            else len(cum) - 2
        )
        alt = altitude(s, i)
        on_ground = path[i][1] and (path[i + 1][1] or i == 1)
        to_go = (td_s - s) if s < td_s else 0
        if on_ground and i == 0:
            target = 0 if z - out_z < taxi_wait else 15
        elif on_ground and i == 1:
            target = 160
        elif on_ground:
            target = 15 if s > td_s + 0.6 else 60
        elif to_go < 5 or (ga_s and ga_s - 4 < s < ga_s):
            target = 138
        elif alt - (dep_elev if s < 50 else arr_elev) < 3000:
            target = 180
        elif alt < 10000:
            target = 250
        else:
            target = 280
        if on_ground:
            gs += max(-3, min(3 if i == 1 else 1.5, target - gs))
            ias = gs
        else:
            ias += max(-1.5, min(1.5, target - ias))
            tas = min(ias * (1 + 0.02 * alt / 1000), 460)
            gs = tas + spec["wind"] * min(1, alt / 10000)
        if off_z is None and not on_ground and s > cum[2] - 0.01:
            off_z = z
        if off_z and on_z is None and s >= td_s:
            on_z = z
        climbing = not on_ground and altitude(min(s + 1, cum[-1] - 0.01), i) > alt + 50
        flow = (
            650
            if on_ground
            else (
                5200
                if alt < dep_elev + 1500 and s < 20
                else 3100
                if climbing
                else 2350
                if alt >= cruise - 100
                else 700
            )
        )
        if z >= next_sample:
            if spec.get("icing") and 9000 < alt < 22000:
                anti_ice = True
            track.append(
                TrackPoint(
                    z=float(round(z) % 86400),
                    lat=round(
                        pos[i][0]
                        + (pos[i + 1][0] - pos[i][0])
                        * (s - cum[i])
                        / max(cum[i + 1] - cum[i], 1e-9),
                        5,
                    ),
                    lon=round(
                        pos[i][1]
                        + (pos[i + 1][1] - pos[i][1])
                        * (s - cum[i])
                        / max(cum[i + 1] - cum[i], 1e-9),
                        5,
                    ),
                    alt_ft=int(alt + rng.uniform(-15, 15)),
                    gs_kt=int(gs),
                    fob_kg=int(fob),
                    ias_kt=int(ias),
                )
            )
            max_alt, max_gs = max(max_alt, alt), max(max_gs, gs)
            next_sample += TRACK_S
        if s >= cum[-1] - 0.02:
            break
        fob -= flow / 3600
        s = min(s + gs / 3600, cum[-1])
        z += 1
    in_z = z
    return dict(
        track=track,
        out_z=out_z,
        off_z=off_z,
        on_z=on_z,
        in_z=in_z,
        fob_in=fob,
        planned_nm=sum(dist_nm(a[2], b[2]) for a, b in zip(wpts, wpts[1:])),
        flown_nm=cum[-3] - cum[2],
        max_alt=max_alt,
        max_gs=max_gs,
        anti_ice=anti_ice,
        d_len=dist_nm(d_thr, d_end) * NM_FT,
        a_hdg=a_hdg,
        td=td,
        header=header,
        arr_elev=arr_elev,
        fob_off=None,
    )


CHECKLIST = [
    ("INITIALISATION", "T.O SPEEDS & FLEX"),
    ("INITIALISATION", "DEPARTURE ATIS"),
    ("INITIALISATION", "SQUAWK"),
    ("BEFORE DESCENT", "LDG RWY, STAR & APPR"),
    ("LANDING", "AUTO BRAKE"),
    ("AFTER LANDING", "STROBE"),
    ("PARKING", "FUEL PUMPS"),
]
UNCONFIRMED = [
    ("INITIALISATION", "FLIGHT PLAN"),
    ("INITIALISATION", "CLEARANCE"),
    ("TAXI", "FLIGHT CONTROLS"),
    ("AFTER LANDING", "TAXI TO GATE"),
]

SPECS = [
    dict(
        plan="LFLL-LSZH",
        date="2026-11-28",
        no="A201",
        fl=250,
        ci="25",
        alt="LFSB",
        out_z=8 * 3600 + 5 * 60,
        fob_out=4300,
        wind=-12,
        pax=142,
        fwd=1200,
        aft=1650,
        flaps=1,
        flex=58,
        trim="0.4UP",
        conf="FULL",
        ab="LO",
        autoland=False,
        ap_off=850,
        past_ft=1150,
        off_ft=4,
        vs=142,
        g=1.18,
        float_s=4.1,
        flare=-1.1,
        wind_at=(330, 8),
        crab=-1.5,
        missed=0,
        dep_metar="LFLL 280800Z 18006KT CAVOK 04/M01 Q1024 NOSIG",
        arr_metar="LSZH 280850Z 32008KT 9999 FEW035 02/M02 Q1025 NOSIG",
    ),
    dict(
        plan="EGCC-EHAM",
        date="2026-12-01",
        no="A202",
        fl=290,
        ci="30",
        alt="EHRD",
        out_z=14 * 3600 + 20 * 60,
        fob_out=5600,
        wind=25,
        pax=168,
        fwd=900,
        aft=1400,
        flaps=2,
        flex=None,
        trim="0.9UP",
        conf="FULL",
        ab="MED",
        autoland=False,
        ap_off=1400,
        past_ft=1350,
        off_ft=-11,
        go_around=True,
        vs=236,
        g=1.31,
        float_s=6.0,
        flare=-0.6,
        wind_at=(240, 22),
        crab=6.2,
        missed=3,
        dep_metar="EGCC 011410Z 23018G28KT 9999 SCT018 BKN030 09/05 Q1002",
        arr_metar="EHAM 011540Z 24022G34KT 9999 -RA BKN012 10/07 Q1004 TEMPO 25028G40KT",
    ),
    dict(
        plan="EDDH-LOWW",
        date="2026-12-03",
        no="A203",
        fl=360,
        ci="35",
        alt="LOWL",
        out_z=6 * 3600 + 40 * 60,
        fob_out=7900,
        wind=-30,
        pax=174,
        fwd=1800,
        aft=2600,
        flaps=1,
        flex=55,
        trim="0.2DN",
        conf="FULL",
        ab="MED",
        autoland=True,
        ap_off=None,
        past_ft=1300,
        off_ft=2,
        vs=118,
        g=1.12,
        float_s=3.2,
        flare=-0.9,
        wind_at=(120, 6),
        crab=0.5,
        missed=0,
        icing=True,
        dep_metar="EDDH 030630Z 26012KT 7000 -SN BKN008 OVC015 M01/M02 Q1011",
        arr_metar="LOWW 030830Z 13006KT 2500 BR OVC004 M02/M03 Q1019 BECMG 4000",
    ),
]


def build(spec):
    r = fly(spec)
    h, track = r["header"], r["track"]
    fob_out = spec["fob_out"]
    fob_off = next(p.fob_kg for p in track if p.z >= r["off_z"] % 86400)
    fob_on = next(p.fob_kg for p in track if p.z >= r["on_z"] % 86400)
    trip = fob_off - fob_on
    zfw = 42600 + spec["pax"] * 84 + spec["fwd"] + spec["aft"]
    tow = zfw + fob_off
    v2 = round(122 + (tow - 55000) / 1000 * 1.4)
    found = [
        {"list": name, "item": item, "status": "missed"}
        for name, item in CHECKLIST[: spec["missed"]]
    ]
    found += [
        {"list": name, "item": item, "status": "unconfirmed"}
        for name, item in UNCONFIRMED[: 2 if spec["missed"] else 0]
    ]
    d_len = r["d_len"]
    flight = Flight(
        date=spec["date"],
        dep=h["ADEP"],
        dep_runway=h["DEPRWY"][2:],
        sid=h.get("SID"),
        arr=h["ADES"],
        arr_runway=h["DESRWY"][2:],
        star=h.get("STAR"),
        approach=h.get("APP"),
        out_z=float(r["out_z"]),
        off_z=float(r["off_z"]),
        on_z=float(r["on_z"]),
        in_z=float(r["in_z"]),
        block_planned_kg=fob_out + 40.0,
        trip_planned_kg=round(trip * spec.get("trip_factor", 0.97)),
        taxi_planned_kg=200.0,
        fob_out_kg=float(fob_out),
        fob_off_kg=float(fob_off),
        fob_on_kg=float(fob_on),
        fob_in_kg=float(round(r["fob_in"])),
        landing_weight_kg=float(zfw + fob_on),
        flight_no=spec["no"],
        cost_index=spec["ci"],
        cruise_fl=spec["fl"],
        alternate=spec["alt"],
        zfw_kg=float(zfw),
        zfwcg_mac=27.0,
        tow_kg=float(tow),
        tocg_mac=27.6,
        pax=spec["pax"],
        cargo_fwd_kg=float(spec["fwd"]),
        cargo_aft_kg=float(spec["aft"]),
        to_flaps=spec["flaps"],
        v1=v2 - 6,
        vr=v2 - 4,
        v2=v2,
        flex=spec["flex"],
        trim=spec["trim"],
        to_required_ft=round(d_len * 0.72),
        to_available_ft=round(d_len),
        dep_metar=spec["dep_metar"],
        arr_metar=spec["arr_metar"],
        landing_conf=spec["conf"],
        vls=round(v2 - 4 + (zfw + fob_on - tow) / 1000 * 1.2),
        autobrake=spec["ab"],
        autoland=spec["autoland"],
        ap_off_ft=spec["ap_off"],
        planned_nm=r["planned_nm"],
        planned_tailwind_kt=float(spec["wind"]),
        flown_nm=r["flown_nm"],
        go_arounds=1 if spec.get("go_around") else 0,
        max_alt_ft=float(round(r["max_alt"])),
        max_gs_kt=float(round(r["max_gs"])),
        anti_ice=bool(r["anti_ice"]),
        checklist_json=json.dumps(found),
    )
    wind_dir, wind_kt = spec["wind_at"]
    rel = math.radians(wind_dir - r["a_hdg"])
    touchdown = Touchdown(
        vs_fpm=spec["vs"],
        g=spec["g"],
        bounces=0,
        lat=round(r["td"][0], 5),
        lon=round(r["td"][1], 5),
        icao=h["ADES"],
        runway=h["DESRWY"][2:],
        past_threshold_ft=spec["past_ft"],
        off_centre_ft=spec["off_ft"],
        float_s=spec["float_s"],
        flare_q=spec["flare"],
        flare_qrad=round(math.radians(spec["flare"]), 3),
        nose_rate=1.1,
        pitch=3.2 if spec["vs"] < 300 else 1.4,
        bank=0.4,
        groundspeed_kt=138 - wind_kt * math.cos(rel),
        crab=spec["crab"],
        wind_dir=float(wind_dir),
        wind_kt=float(wind_kt),
        wind_head_kt=wind_kt * math.cos(rel),
        wind_cross_kt=wind_kt * math.sin(rel),
    )
    return flight, touchdown, track


def _metar(icao, day, z, wind_dir, wind_kt, rng):
    weather = rng.choice(
        [
            "CAVOK",
            "9999 FEW035",
            "9999 SCT025 BKN040",
            "6000 -RA BKN012",
            "3000 BR OVC006",
            "9999 -SHRA SCT020CB",
        ]
    )
    temp = rng.randint(-3, 22)
    return (
        (
            f"{icao} {day:02d}{int(z % 86400 // 3600):02d}{int(z % 3600 // 60) // 30 * 30:02d}Z "
            f"{round(wind_dir, -1) % 360:03.0f}{wind_kt:02d}KT {weather} {temp:02d}/{temp - rng.randint(2, 8):02d} "
            f"Q{rng.randint(1002, 1032)}"
        )
        .replace("/-", "/M")
        .replace(" -0", " M0")
    )


def random_spec(plan, date, number, rng):
    """A flight on plan with made-up weather, load and landing"""
    header, wpts = read_plan(plan)
    top = max(alt for _, alt, _ in wpts)
    fl = max(100, min(390, round(top / 1000) * 10))
    planned = sum(dist_nm(a[2], b[2]) for a, b in zip(wpts, wpts[1:]))
    # Now and then a hard one, so scores spread
    vs = rng.uniform(380, 650) if rng.random() < 0.15 else max(60, rng.gauss(190, 90))
    wind_dir, wind_kt = rng.randrange(0, 360, 10), rng.randint(2, 24)
    out_z = rng.randint(6 * 60, 20 * 60) * 60
    day = int(date[8:])
    autoland = rng.random() < 0.2
    return dict(
        plan=plan,
        date=date,
        no=f"A{number:03d}",
        fl=fl,
        ci=str(rng.choice([15, 20, 25, 30, 35])),
        alt=header["ADES"],
        out_z=out_z,
        fob_out=round(2600 + planned * 6.2, -1),
        wind=rng.randint(-35, 35),
        pax=rng.randint(80, 180),
        fwd=rng.randint(400, 2000),
        aft=rng.randint(600, 2800),
        flaps=rng.choice([1, 2, 3]),
        flex=rng.choice([None, 45, 52, 58, 63, 68]),
        trim=f"{rng.uniform(0, 1):.1f}UP",
        conf=rng.choice(["FULL", "FULL", "3"]),
        ab=rng.choice(["LO", "LO", "MED"]),
        autoland=autoland,
        ap_off=None if autoland else rng.choice([0, 600, 900, 1500, 2500, 4000]),
        past_ft=round(rng.uniform(800, 2600)),
        off_ft=round(rng.gauss(0, 12)),
        go_around=rng.random() < 0.1,
        vs=round(vs),
        g=round(1.05 + vs / 900 + rng.uniform(-0.05, 0.1), 2),
        float_s=round(rng.uniform(2, 9), 1),
        flare=round(-rng.uniform(0.1, 1.6), 2),
        wind_at=(wind_dir, wind_kt),
        crab=round(rng.gauss(0, 3), 1),
        missed=rng.choice([0, 0, 0, 1, 2, 3, 5]),
        icing=rng.random() < 0.3,
        trip_factor=rng.uniform(0.92, 1.06),
        dep_metar=_metar(header["ADEP"], day, out_z, wind_dir, wind_kt, rng),
        arr_metar=_metar(
            header["ADES"], day, out_z + planned / 6, wind_dir, wind_kt, rng
        ),
    )


def random_specs(count, seed=1):
    """count flights on distinct-route plans, dated back from yesterday"""
    rng = random.Random(seed)  # noqa: S311 - made-up flights
    plans = sorted(p.stem for p in PLANS.glob("*.fms") if p.stem[:4] != p.stem[5:9])
    rng.shuffle(plans)
    date = datetime.date.today()
    specs = []
    for plan in plans:
        if len(specs) == count:
            break
        date -= datetime.timedelta(days=rng.randint(1, 2))
        spec = random_spec(plan, date.isoformat(), 300 + len(specs), rng)
        try:
            build(spec)
        except Exception as e:
            print(f"skipping {plan}: {e!r}")
            date += datetime.timedelta(days=1)
            continue
        specs.append(spec)
    return specs


def main(db=None, specs=SPECS):
    """db defaults to the app's own flights.sqlite"""
    store = FlightStore(db)
    for spec in specs:
        flight, touchdown, track = build(spec)
        store.save(flight)
        store.save_touchdown(flight.id, touchdown)
        store.add_points(flight.id, track)
        print(
            f"{flight.id} {flight.date} {flight.dep}-{flight.arr} {len(track)} pts "
            f"block {(flight.in_z - flight.out_z) / 60:.0f} min, FL{flight.cruise_fl}, "
            f"max {flight.max_alt_ft:.0f} ft, trip {flight.trip_used_kg:.0f}/{flight.trip_planned_kg:.0f} kg, "
            f"score {touchdown.score}"
        )


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("db", nargs="?")
    parser.add_argument("--random", type=int, metavar="N")
    args = parser.parse_args()
    main(args.db, random_specs(args.random) if args.random else SPECS)
