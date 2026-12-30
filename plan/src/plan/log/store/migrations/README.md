# Flight log database migrations

Changes to the flight log's tables, one Python file each, run in the order of
their numbers.

## Adding one

1. Change the table's class in `../tables/`. New logs are created from the classes.
2. Add a file here for the logs that already exist, named with the next version
   number and a rough description of the feature: `003_fuel_prices.py`.
3. Give it a docstring and a `migrate()` that makes the same change. It has to work
   on both SQLite and MariaDB:

```python
"""What the fuel cost, for each flight"""

from sqlalchemy import DDL
from sqlalchemy import Connection

from ....core.xplane import XPlanePaths


def migrate(connection: Connection, paths: XPlanePaths):
    connection.execute(DDL("ALTER TABLE flights ADD COLUMN fuel_price DOUBLE"))
```

`paths` is the X-Plane folder, for a migration that reads its files.

SQLAlchemy has no expression for `ALTER TABLE`, so that one is written with `DDL`.
Changes to rows are `insert()`, `update()` and `delete()`. SQLite can't change a
table's keys, so there that takes a rebuild; MariaDB can just alter it. `002_landing_replay_id.py`
does both.

Don't import the table classes: they change later, and the migration has to keep
working on the tables as they were. Define or reflect a `Table` in the file.
`004_landing_checks.py` is the exception: it works out each landing's checks with the
app's own code, which takes `Flight` and `LandingRecording` objects.

Don't change or renumber a migration once it has been released: logs that ran it
won't run it again.

## Running them

| | New log | Older log |
|---|---|---|
| SQLite | created when the app starts | migrated when the app starts, with a warning |
| MariaDB | `plan-ui --create` | `plan-ui --migrate` |

The app won't open a flight log database that doesn't match its own version: a MariaDB one that is
older, or any log migrated by a newer app.

## The `schema_version` table

Holds a row for each migration run on that database. The newest is its version.

| Column | |
|---|---|
| `filename` | the migration's file |
| `start_date` | when it started, UTC |
| `end_date` | when it finished, UTC; empty until then |
| `status` | `started`: logged, nothing changed yet; `running`: making its changes; `finished` |

A log made by `--create` already has the current tables, so it gets a single row, for
the latest migration.

## One that didn't finish

The app won't open a flight log database whose newest migration isn't `finished`. Restore the log
from a backup, or undo what the migration changed, then delete its row and run it
again.
