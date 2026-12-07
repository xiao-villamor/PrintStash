"""Current names for the subjects a catalog report groups by.

The projection keys rows by id. A report names the printers, Models and
collections it returns, read from the application database when it is served,
so a rename shows at once and an id is only named for a caller who could
already see its row.
"""

from collections.abc import Iterable

from pydantic import BaseModel, Field
from sqlmodel import Session, col, select

from app.db.models import Collection, Model, Printer
from app.modules.analytics.metric_reads import MetricRow


class MetricLabels(BaseModel):
    printers: dict[int, str] = Field(default_factory=dict)
    models: dict[int, str] = Field(default_factory=dict)
    collections: dict[int, str] = Field(default_factory=dict)


def _ids(rows: Iterable[MetricRow], key: str) -> set[int]:
    return {value for row in rows if isinstance(value := row.keys.get(key), int)}


def metric_labels(session: Session, rows: list[MetricRow]) -> MetricLabels:
    printers = _ids(rows, "printer_id")
    models = _ids(rows, "model_id")
    collections = _ids(rows, "collection_id")
    return MetricLabels(
        printers=dict(
            session.exec(
                select(Printer.id, Printer.name).where(col(Printer.id).in_(printers))
            ).all()
        )
        if printers
        else {},
        models=dict(
            session.exec(
                select(Model.id, Model.name).where(col(Model.id).in_(models))
            ).all()
        )
        if models
        else {},
        collections=dict(
            session.exec(
                select(Collection.id, Collection.name).where(
                    col(Collection.id).in_(collections)
                )
            ).all()
        )
        if collections
        else {},
    )
