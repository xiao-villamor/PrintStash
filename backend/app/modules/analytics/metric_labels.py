"""Current names for the subjects a catalog report groups by.

The projection keys rows by id. A report names the printers, Models and
collections it returns, read from the application database when it is served,
so a rename shows at once and an id is only named for a caller who could
already see its row.
"""

from collections.abc import Iterable
from itertools import batched

from pydantic import BaseModel, Field
from sqlmodel import Session, col, select

from app.db.models import Collection, Model, Printer
from app.modules.analytics.metric_reads import MetricRow

_IDS_PER_STATEMENT = 500


class MetricLabels(BaseModel):
    printers: dict[int, str] = Field(default_factory=dict)
    models: dict[int, str] = Field(default_factory=dict)
    collections: dict[int, str] = Field(default_factory=dict)


def _ids(rows: Iterable[MetricRow], key: str) -> set[int]:
    return {value for row in rows if isinstance(value := row.keys.get(key), int)}


def subject_names(
    session: Session,
    subject: type[Printer] | type[Model] | type[Collection],
    ids: Iterable[int],
) -> dict[int, str]:
    names: dict[int, str] = {}
    for batch in batched(ids, _IDS_PER_STATEMENT, strict=False):
        names.update(
            session.exec(
                select(subject.id, subject.name).where(col(subject.id).in_(batch))
            ).all()
        )
    return names


def metric_labels(session: Session, rows: list[MetricRow]) -> MetricLabels:
    return MetricLabels(
        printers=subject_names(session, Printer, _ids(rows, "printer_id")),
        models=subject_names(session, Model, _ids(rows, "model_id")),
        collections=subject_names(session, Collection, _ids(rows, "collection_id")),
    )
