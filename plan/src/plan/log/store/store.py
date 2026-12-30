"""Saves and reads the flights the log records"""

from datetime import UTC
from datetime import datetime
from pathlib import Path
from typing import Any

from sqlalchemy import Select
from sqlalchemy import and_
from sqlalchemy import delete
from sqlalchemy import func
from sqlalchemy import inspect
from sqlalchemy import select
from sqlalchemy import union
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import joinedload
from sqlalchemy.orm import raiseload
from sqlalchemy.orm import selectinload
from sqlalchemy.orm import sessionmaker
from sqlalchemy.orm.attributes import set_committed_value
from sqlalchemy.orm.interfaces import ORMOption

from ...core.xplane import XPlanePaths
from .database import mariadb_url
from .database import open_mariadb
from .database import open_sqlite
from .queries import LIST_ORDER
from .queries import Landing
from .queries import ListFilter
from .queries import LogTotals
from .queries import RouteFlown
from .queries import filter_conditions
from .queries import totals_query
from .tables.flight import Flight
from .tables.flight import fix_off_block
from .tables.landing_recording import LandingRecording
from .tables.planned_route import PlannedRoute
from .tables.touchdown import Touchdown


class FlightStore:
    """Sessions never leave the store: what it returns is fully loaded, but
    for the track and replays, which raise unless asked for"""

    def __init__(self, paths: XPlanePaths, path: str | Path | None = None):
        """path: a SQLite log; by default PLAN_DB_URL's MariaDB, or the app's
        own SQLite log without one. paths: the X-Plane files a migration of
        a SQLite log reads"""
        if path is None and mariadb_url():
            engine = open_mariadb()
        else:
            engine = open_sqlite(paths, path)
        # Objects stay readable once their session is closed
        self._session = sessionmaker(engine, expire_on_commit=False)

    def save(self, flight: Flight):
        """Saves what changed on the flight and everything it holds"""
        new = flight.id is None
        with self._session.begin() as db:
            db.add(flight)
            db.flush()
            # The values the query works out
            db.refresh(flight, inspect(Flight).column_attrs.keys())
            if new:
                # What it doesn't hold yet is empty, not left to be loaded
                for name in inspect(flight).unloaded:
                    relation = inspect(Flight).relationships[name]
                    set_committed_value(flight, name, [] if relation.uselist else None)

    def delete(self, flight_id: int):
        """The flight and everything it holds"""
        with self._session.begin() as db:
            db.execute(delete(Flight).where(Flight.id == flight_id))

    def flight(
        self, flight_id: int, *, load_tracks: bool = False, load_replays: bool = False
    ) -> Flight | None:
        """One flight; load_tracks and load_replays for its track and replays"""
        query = select(Flight).where(Flight.id == flight_id)
        found = self._flights(query, load_tracks, load_replays)
        return found[0] if found else None

    def flights(
        self,
        find: ListFilter | None = None,
        limit: int | None = None,
        offset: int = 0,
        *,
        load_tracks: bool = False,
    ) -> list[Flight]:
        """The flights find matches, or all of them, newest first;
        load_tracks for their tracks"""
        query = (
            select(Flight)
            .where(*filter_conditions(find))
            .order_by(*LIST_ORDER)
            .limit(limit)
            .offset(offset)
        )
        return self._flights(query, load_tracks)

    def _flights(
        self, query: Select, load_tracks: bool, load_replays: bool = False
    ) -> list[Flight]:
        options: list[ORMOption] = []
        if load_tracks:
            options.append(selectinload(Flight.track))
        if load_replays:
            options.append(
                selectinload(Flight.replays).joinedload(LandingRecording.gates)
            )
        with self._session() as db:
            found = db.scalars(query.options(*options)).all()
        return [fix_off_block(flight) for flight in found]

    def _scalars(self, query: Select) -> list[Any]:
        with self._session() as db:
            return list(db.scalars(query))

    def checked_landings(self, flight_ids: list[int]) -> dict[int, LandingRecording]:
        """Flight id -> its last approach's replay with its gates and checks,
        but not its samples"""
        last = (
            select(
                LandingRecording.flight_id,
                func.max(LandingRecording.approach).label("approach"),
            )
            .where(LandingRecording.flight_id.in_(flight_ids))
            .group_by(LandingRecording.flight_id)
            .subquery()
        )
        query = (
            select(LandingRecording)
            .join(
                last,
                and_(
                    LandingRecording.flight_id == last.c.flight_id,
                    LandingRecording.approach == last.c.approach,
                ),
            )
            .options(
                joinedload(LandingRecording.gates),
                selectinload(LandingRecording.checks),
                raiseload(LandingRecording.samples),
            )
        )
        with self._session() as db:
            return {r.flight_id: r for r in db.scalars(query).unique()}

    def count(self, find: ListFilter | None = None) -> int:
        """Flights, or those find matches"""
        return self._scalars(
            select(func.count(Flight.id)).where(*filter_conditions(find))
        )[0]

    def neighbours(
        self, flight_id: int, find: ListFilter | None = None
    ) -> tuple[int | None, int | None]:
        """The ids of the flights listed just before and after this one, the
        newer and the older, among those find matches; None at either end"""
        listed = (
            select(
                Flight.id,
                func.lag(Flight.id).over(order_by=LIST_ORDER).label("newer"),
                func.lead(Flight.id).over(order_by=LIST_ORDER).label("older"),
            )
            .where(*filter_conditions(find))
            .subquery()
        )
        query = select(listed.c.newer, listed.c.older).where(listed.c.id == flight_id)
        with self._session() as db:
            row = db.execute(query).first()
        return (row.newer, row.older) if row else (None, None)

    def totals(self) -> LogTotals:
        with self._session() as db:
            return LogTotals(**db.execute(totals_query()).one()._mapping)

    def airports(self) -> list[str]:
        """Every airport a flight left from, was planned to or landed at"""
        query = union(
            select(Flight.dep), select(Flight.arr), select(Flight.diverted_to)
        )
        return [icao for icao in self._scalars(query) if icao]

    def routes(self) -> list[RouteFlown]:
        """Each distinct route flown with its number of flights, without
        loading the flights"""
        dest = Flight.landed_at.label("dest")
        query = (
            select(Flight.dep, dest, func.count(Flight.id))
            .where(Flight.dep.is_not(None))
            .group_by(Flight.dep, dest)
        )
        with self._session() as db:
            return [RouteFlown(*row) for row in db.execute(query)]

    def times_flown(self) -> dict[tuple[str, str | None], int]:
        """(departure, where it landed) -> flights, for each route flown"""
        return {(r.dep, r.dest): r.flights for r in self.routes()}

    def recent_missed(self, limit: int) -> list[int]:
        """Checklist items missed on the last flights with a checklist
        record, oldest first"""
        query = (
            select(Flight.missed)
            .where(Flight.missed.is_not(None))
            .order_by(*LIST_ORDER)
            .limit(limit)
        )
        return self._scalars(query)[::-1]

    def landings(self, limit: int | None = None) -> list[Landing]:
        """Scored landings, or the last limit of them, oldest first"""
        query = (
            select(
                Flight.id,
                Flight.date,
                Flight.dep,
                Flight.landed_at,
                Touchdown.score,
                Touchdown.vs_fpm,
                Touchdown.g,
                Flight.stable,
            )
            .join(Flight.touchdown)
            .order_by(*LIST_ORDER)
            .limit(limit)
        )
        with self._session() as db:
            return [Landing(*row) for row in db.execute(query)][::-1]

    def planned_routes(
        self, limit: int | None = None, offset: int = 0
    ) -> list[tuple[PlannedRoute, int]]:
        """Each with its number of flights, newest first"""
        query = (
            select(PlannedRoute, func.count(Flight.id))
            .outerjoin(
                Flight,
                and_(
                    Flight.dep == PlannedRoute.dep,
                    Flight.landed_at == PlannedRoute.arr,
                ),
            )
            .group_by(PlannedRoute.id)
            .order_by(PlannedRoute.created.desc(), PlannedRoute.id.desc())
            .limit(limit)
            .offset(offset)
        )
        with self._session() as db:
            return [(route, flights) for route, flights in db.execute(query)]

    def planned_route_count(self) -> int:
        return self._scalars(select(func.count(PlannedRoute.id)))[0]

    def is_planned_route(self, dep: str, arr: str) -> bool:
        return bool(
            self._scalars(
                select(func.count(PlannedRoute.id)).where(
                    PlannedRoute.dep == dep, PlannedRoute.arr == arr
                )
            )[0]
        )

    def add_planned_route(self, dep: str, arr: str, block_min: int) -> bool:
        """False when the route is already planned"""
        # To the second, as MariaDB keeps it
        now = datetime.now(UTC).replace(tzinfo=None, microsecond=0)
        try:
            with self._session.begin() as db:
                db.add(PlannedRoute(dep, arr, block_min, now))
        except IntegrityError:
            return False
        return True

    def delete_planned_route(self, route_id: int):
        with self._session.begin() as db:
            db.execute(delete(PlannedRoute).where(PlannedRoute.id == route_id))
