"""Queue advice reads the queued plate's estimate and the projected history."""

import json

import pytest
from pydantic import SecretStr
from sqlmodel import select

from app.core.config import _overlay
from app.core.time import utcnow
from app.db.models import (
    DerivativeKind,
    DurationCorrection,
    FileType,
    InsightDirection,
    InsightFinding,
    JobKind,
    PrintJobState,
)
from app.modules.analytics.duckdb_projection import connect
from app.modules.analytics.insight_statistics import DurationFinding, PrinterCohort
from app.modules.analytics.insights import reconcile_duration
from app.modules.analytics.queue_advice import (
    QueueAdvice,
    QueueEstimate,
    QueueRisk,
    read_queue_advice,
)
from app.modules.work import nudge
from tests.factories import (
    build_derivative,
    build_filament_profile,
    build_file,
    build_model,
    build_print_job,
    build_printer,
)

_FILAMENT = 5011


def _plate(number, seconds):
    return {
        "number": number,
        "metadata": {
            "estimated_time_s": seconds,
            "slicer_name": "OrcaSlicer",
            "material_type": "PLA",
        },
    }


@pytest.fixture
def corrected_printer(db_session):
    """A printer whose confirmed correction runs OrcaSlicer prints 1.25 times longer."""
    printer = build_printer(db_session)
    profile = build_filament_profile(db_session, spoolman_filament_id=_FILAMENT)
    now = utcnow()
    reconcile_duration(
        db_session,
        now,
        [
            DurationFinding(
                PrinterCohort(printer.id, profile.id, "OrcaSlicer"),
                InsightDirection.SLOWER,
                40,
                35,
                40,
                5,
                1.25,
                0.001,
            )
        ],
    )
    db_session.commit()
    finding = db_session.exec(select(InsightFinding)).one()
    db_session.add(
        DurationCorrection(
            finding_id=finding.id,
            observed_through=finding.observed_through,
            factor=1.25,
        )
    )
    db_session.commit()
    return printer


@pytest.fixture
def container(db_session):
    def build(*plates):
        file = build_file(
            db_session,
            build_model(db_session),
            file_type=FileType.THREE_MF,
            filename="plates.3mf",
        )
        build_derivative(
            db_session,
            file,
            DerivativeKind.METADATA,
            output_json=json.dumps({"plate_metadata": list(plates)}),
        )
        return file

    return build


@pytest.fixture
def projected(db_session, work_engine, monkeypatch, tmp_path):
    monkeypatch.setitem(_overlay, "data_root", tmp_path)
    monkeypatch.setitem(
        _overlay, "analytics_url", SecretStr("duckdb:///analytics/prints.duckdb")
    )

    def project():
        nudge(JobKind.ANALYTICS_PROJECT)
        work_engine.drain()
        return tmp_path / "analytics/prints.duckdb"

    return project


def _history(db_session, failed, completed):
    file = build_file(
        db_session, build_model(db_session), metadata={"material_type": "PLA"}
    )
    printer = build_printer(db_session)
    for state in [PrintJobState.FAILED] * failed + [
        PrintJobState.COMPLETED
    ] * completed:
        build_print_job(
            db_session, file, printer=printer, state=state, finished_at=utcnow()
        )
    return file, printer


class TestReadQueueAdvice:
    def test_corrects_the_only_plate_of_an_unnumbered_container(
        self, db_session, corrected_printer, container
    ):
        file = container(_plate(1, 1000))

        advice = read_queue_advice(
            db_session, file, corrected_printer.id, None, _FILAMENT
        )

        assert advice == QueueAdvice(None, QueueEstimate(1000, 1250, 1.25))

    def test_corrects_the_requested_plate(
        self, db_session, corrected_printer, container
    ):
        file = container(_plate(1, 1000), _plate(2, 2000))

        advice = read_queue_advice(db_session, file, corrected_printer.id, 2, _FILAMENT)

        assert advice == QueueAdvice(None, QueueEstimate(2000, 2500, 1.25))

    def test_gives_no_advice_for_an_unnumbered_multi_plate_container(
        self, db_session, corrected_printer, container
    ):
        file = container(_plate(1, 1000), _plate(2, 2000))

        advice = read_queue_advice(
            db_session, file, corrected_printer.id, None, _FILAMENT
        )

        assert advice == QueueAdvice(None, None)

    def test_gives_no_advice_for_a_plate_of_a_single_gcode(
        self, db_session, corrected_printer
    ):
        file = build_file(
            db_session,
            build_model(db_session),
            metadata={"estimated_time_s": 1000, "slicer_name": "OrcaSlicer"},
        )

        advice = read_queue_advice(db_session, file, corrected_printer.id, 1, _FILAMENT)

        assert advice == QueueAdvice(None, None)

    def test_warns_when_most_projected_prints_failed(self, db_session, projected):
        file, printer = _history(db_session, failed=3, completed=2)
        projected()

        advice = read_queue_advice(db_session, file, printer.id, None, None)

        assert advice.risk == QueueRisk(3, 2)

    @pytest.mark.parametrize(
        ("failed", "completed"),
        [(2, 0), (3, 3)],
        ids=["too-few-failures", "no-failure-majority"],
    )
    def test_stays_quiet_without_a_failure_pattern(
        self, db_session, projected, failed, completed
    ):
        file, printer = _history(db_session, failed=failed, completed=completed)
        projected()

        advice = read_queue_advice(db_session, file, printer.id, None, None)

        assert advice.risk is None

    def test_stays_quiet_when_the_projection_cannot_be_read(
        self, db_session, projected
    ):
        file, printer = _history(db_session, failed=3, completed=0)
        path = projected()
        with connect(path) as engine:
            engine.execute("DROP TABLE combo_outcomes")

        advice = read_queue_advice(db_session, file, printer.id, None, None)

        assert advice.risk is None
