"""
LONG LISTS IN SQL: PostgreSQL's 32,767-parameter limit (found in Phase 6).

Every value SQLAlchemy sends separately is a "bind parameter" ($1, $2 ...),
and PostgreSQL's wire protocol numbers them with a 16-bit integer: one
statement can carry at most 32,767. Two everyday patterns hit that wall:

    WHERE id IN ($1, $2, ... $20000)          one parameter per id
    INSERT ... VALUES ($1..$11), ($12..$22)   one per column per row:
                                              10,000 topics x 11 columns = 110,000

Measuring search on a 10,000-topic catalog made the publish fail with
"the number of query arguments cannot exceed 32767". The fixes:

    id_in(column, ids)    ->  column = ANY($1)     ONE parameter: a PostgreSQL array
    batches(rows)         ->  several INSERTs, each under the limit
                              (same transaction, so still all or nothing)
"""

from collections.abc import Iterable

from sqlalchemy import String, all_, any_, literal
from sqlalchemy.dialects.postgresql import ARRAY

MAX_BIND_PARAMETERS = 32_767


def _array(ids: Iterable[str]):
    return literal(list(ids), ARRAY(String))


def id_in(column, ids: Iterable[str]):
    """column = ANY(:ids), one array parameter however many ids."""
    return column == any_(_array(ids))


def id_not_in(column, ids: Iterable[str]):
    """column <> ALL(:ids). With no ids at all, every row matches (like NOT IN ())."""
    return column != all_(_array(ids))


def batches(rows: list[dict]) -> list[list[dict]]:
    """Split rows for a multi-row INSERT so each statement stays under the parameter limit."""
    if not rows:
        return []
    per_row = len(rows[0]) + 2  # + a little room for extra values the caller adds
    size = max(1, MAX_BIND_PARAMETERS // per_row)
    result = []
    for start in range(0, len(rows), size):
        result.append(rows[start : start + size])
    return result
