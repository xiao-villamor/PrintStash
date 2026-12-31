"""A catalog report names the printers, Models and collections in its rows."""

from __future__ import annotations

from sqlmodel import Session

from app.modules.analytics.metric_labels import MetricLabels, metric_labels
from app.modules.analytics.metric_reads import Measurement, MetricRow
from tests._statements import StatementLog
from tests.factories.protocols import MakeCollection, MakeModel, MakePrinter

_SQLITE_VARIABLES = 32_766


def _row(**keys: int | str | None) -> MetricRow:
    return MetricRow(keys=keys, n=1, values={"completed": Measurement(1, 1)})


class TestMetricLabels:
    def test_names_each_subject_by_its_current_name(
        self,
        db_session: Session,
        make_printer: MakePrinter,
        make_model: MakeModel,
        make_collection: MakeCollection,
    ) -> None:
        printer = make_printer(name="Voron")
        model = make_model(name="Benchy")
        collection = make_collection("Brackets")

        labels = metric_labels(
            db_session,
            [
                _row(printer_id=printer.id),
                _row(model_id=model.id),
                _row(collection_id=collection.id),
            ],
        )

        assert labels == MetricLabels(
            printers={printer.id: "Voron"},
            models={model.id: "Benchy"},
            collections={collection.id: "Brackets"},
        )

    def test_names_only_the_subjects_in_the_rows(
        self, db_session: Session, make_printer: MakePrinter
    ) -> None:
        shown = make_printer(name="Shown")
        make_printer(name="Elsewhere")

        labels = metric_labels(db_session, [_row(printer_id=shown.id)])

        assert labels.printers == {shown.id: "Shown"}

    def test_leaves_out_an_id_that_no_longer_exists(self, db_session: Session) -> None:
        labels = metric_labels(db_session, [_row(model_id=999_999)])

        assert labels.models == {}

    def test_skips_rows_without_a_subject(self, db_session: Session) -> None:
        labels = metric_labels(db_session, [_row(material_type="PLA", model_id=None)])

        assert labels == MetricLabels()

    def test_names_more_subjects_than_one_statement_can_bind(
        self,
        db_session: Session,
        sql_statements: StatementLog,
        make_model: MakeModel,
        make_printer: MakePrinter,
        make_collection: MakeCollection,
    ) -> None:
        model = make_model(name="Benchy")
        printer = make_printer(name="Voron")
        collection = make_collection("Brackets")
        absent = range(1_000_000, 1_000_000 + _SQLITE_VARIABLES + 1)
        named = _row(
            model_id=model.id, printer_id=printer.id, collection_id=collection.id
        )
        rows = [_row(model_id=id, printer_id=id, collection_id=id) for id in absent]

        with sql_statements.recording() as log:
            labels = metric_labels(db_session, [*rows, named])

        assert labels == MetricLabels(
            printers={printer.id: "Voron"},
            models={model.id: "Benchy"},
            collections={collection.id: "Brackets"},
        )
        assert log.max_bound_parameters <= 1_000
