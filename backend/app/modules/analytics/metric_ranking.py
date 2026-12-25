"""The first groups of a metric that has one group per Model or collection.

A library can hold 100,000 Models, so a caller that shows a few of them asks
for a ranking: the store sorts by the caller's own column and cuts, and the
totals still describe every group. Names live in the application database, so an
order by name is decided here and only the chosen groups are read back.
"""

import heapq
import re
import unicodedata
from dataclasses import dataclass, replace

from sqlmodel import Session

from app.db.models import Collection, Model, User
from app.modules.analytics.metric_catalog import (
    METRICS,
    MetricKind,
    MetricRanking,
    RankedSubject,
    RankingSort,
    SortDirection,
)
from app.modules.analytics.metric_labels import subject_names
from app.modules.analytics.metric_reads import (
    MeasureOrder,
    MetricFilters,
    MetricReader,
    MetricRequest,
    MetricRow,
    MetricScope,
    RankedRows,
    authorized_request,
    checked_rows,
)

_SUBJECT_MODELS = {
    RankedSubject.MODEL: Model,
    RankedSubject.COLLECTION: Collection,
}
_WIDEN = 8


@dataclass(frozen=True)
class RankingCut:
    """The first *limit* groups; without a sort, by the metric's own measure."""

    limit: int
    sort: RankingSort | None = None
    direction: SortDirection | None = None


def read_ranking(
    reader: MetricReader,
    session: Session,
    user: User,
    kind: MetricKind,
    filters: MetricFilters,
    cut: RankingCut,
    *,
    settled: bool = False,
) -> RankedRows:
    """Read one ranking under the caller's current permissions.

    Groups whose subject has no current name follow every named group.
    """
    ranking = METRICS[kind].ranking
    if ranking is None:
        raise ValueError("This metric has no ranking")
    sort = cut.sort or ranking.measure or RankingSort.NAME
    request, scope = authorized_request(session, user, kind, filters, None, settled)
    if sort is RankingSort.NAME:
        direction = cut.direction or SortDirection.ASCENDING
        ranked = _by_name(
            reader, session, request, scope, ranking.subject, direction, cut.limit
        )
    elif ranking.measure is not None and sort.value in METRICS[kind].outputs:
        order = MeasureOrder(sort, cut.direction or SortDirection.DESCENDING, cut.limit)
        ranked = _by_measure(reader, session, request, scope, ranking, order)
    else:
        raise ValueError(f"This metric cannot be ranked by {sort.value}")
    checked_rows(request, ranked.rows)
    return ranked


def _by_measure(
    reader: MetricReader,
    session: Session,
    request: MetricRequest,
    scope: MetricScope,
    ranking: MetricRanking,
    order: MeasureOrder,
) -> RankedRows:
    window = order.limit + 1
    while True:
        first = reader.read_first(request, scope, replace(order, limit=window))
        ids = [_subject(row, ranking.subject) for row in first.rows]
        names = _names(session, ranking.subject, ids)
        named = [row for row, id in zip(first.rows, ids, strict=True) if id in names]
        if len(named) >= order.limit or len(first.rows) < window:
            unnamed = [
                row for row, id in zip(first.rows, ids, strict=True) if id not in names
            ]
            return replace(first, rows=[*named, *unnamed][: order.limit])
        window *= _WIDEN


def _by_name(
    reader: MetricReader,
    session: Session,
    request: MetricRequest,
    scope: MetricScope,
    subject: RankedSubject,
    direction: SortDirection,
    limit: int,
) -> RankedRows:
    ranked = reader.read_subjects(request, scope)
    names = _names(session, subject, ranked.ids)
    named = [
        (name_order_key(names[id]), id)
        for id in ranked.ids
        if id is not None and id in names
    ]
    choose = heapq.nsmallest if direction is SortDirection.ASCENDING else heapq.nlargest
    chosen: list[int | None] = [
        id for _, id in choose(limit, named, key=lambda entry: entry[0])
    ]
    if len(chosen) < limit:
        chosen += [id for id in ranked.ids if id not in names]
    chosen = chosen[:limit]
    rows = {
        _subject(row, subject): row for row in reader.read_only(request, scope, chosen)
    }
    return RankedRows([rows[id] for id in chosen if id in rows], ranked.totals)


def _names(
    session: Session, subject: RankedSubject, ids: list[int | None]
) -> dict[int, str]:
    return subject_names(
        session, _SUBJECT_MODELS[subject], (id for id in ids if id is not None)
    )


def _subject(row: MetricRow, subject: RankedSubject) -> int | None:
    id = row.keys[subject]
    if id is None or isinstance(id, int):
        return id
    raise ValueError(f"{subject} is not an id")


_PUNCTUATION = str.maketrans(
    {
        character: chr(position)
        for position, character in enumerate(
            " _-,;:!?.'\"()[]{}@*/\\&#%`^+<=>|~$", start=1
        )
    }
)
_DIGITS = re.compile(r"[0-9]+")


def name_order_key(name: str) -> str:
    """Order names as the browser shows them: case and accents aside, "v9" before "v10"."""
    text = name.casefold()
    if not text.isascii():
        decomposed = unicodedata.normalize("NFKD", text)
        text = "".join(c for c in decomposed if not unicodedata.combining(c))
    text = text.translate(_PUNCTUATION)
    return _DIGITS.sub(_number_key, text)


def _number_key(match: re.Match[str]) -> str:
    digits = match[0].lstrip("0")
    return f"0{chr(len(digits))}{digits}"
