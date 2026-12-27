"""SQL expressions the flight table is worked out with"""

from sqlalchemy import ColumnElement
from sqlalchemy import Integer
from sqlalchemy import case
from sqlalchemy import func
from sqlalchemy import null
from sqlalchemy import select
from sqlalchemy.ext.compiler import compiles
from sqlalchemy.sql.compiler import SQLCompiler
from sqlalchemy.sql.functions import FunctionElement

DAY_S = 86400
# A taxi-out longer than this means the off-block time came after takeoff,
# as when a situation loaded in the air is read as leaving the stand; the
# off-block then counts as the takeoff. Times are seconds of the day, so a
# real taxi across midnight still has a short taxi-out.
LATE_OFF_BLOCK_S = DAY_S // 2


class missed_count(FunctionElement):
    """The missed items in a checklist column; each database unpacks JSON
    its own way"""

    type = Integer()
    inherit_cache = True


@compiles(missed_count, "sqlite")
def _missed_sqlite(element: missed_count, compiler: SQLCompiler, **kwargs) -> str:
    (checklist,) = element.clauses
    item = func.json_each(checklist).table_valued("value")
    query = (
        select(func.count())
        .select_from(item)
        .where(func.json_extract(item.c.value, "$.status") == "missed")
        .correlate_except(item)
    )
    return compiler.process(query.scalar_subquery(), **kwargs)


@compiles(missed_count, "mysql", "mariadb")
def _missed_mariadb(element: missed_count, compiler: SQLCompiler, **kwargs) -> str:
    (checklist,) = element.clauses
    # The paths of the missed items, NULL without any
    paths = func.json_search(checklist, "all", "missed", null(), "$[*].status")
    return compiler.process(func.coalesce(func.json_length(paths), 0), **kwargs)


def span(start: ColumnElement, end: ColumnElement) -> ColumnElement[float]:
    """Seconds from start to end, zulu seconds of the day, across midnight"""
    return case((end >= start, end - start), else_=end - start + DAY_S)


def at_off_block(
    out_z: ColumnElement, off_z: ColumnElement, out: ColumnElement, off: ColumnElement
) -> ColumnElement:
    """The value at off-block, as fix_off_block() gives it: out, or that of
    the takeoff, off, when off-block came after takeoff"""
    return case((span(out_z, off_z) > LATE_OFF_BLOCK_S, off), else_=out)
