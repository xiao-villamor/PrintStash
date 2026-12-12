"""Durable evidence and scheduling for a bound meter."""

from dataclasses import replace
from datetime import datetime, timedelta
from uuid import uuid4

import pytest
from sqlmodel import Session, col, select

from app.core.time import utcnow
from app.db.models import PrinterStatus
from app.db.models.energy import (
    EnergyBinding,
    EnergyConnection,
    EnergyReading,
    EnergyWork,
)
from app.db.models.energy import EnergyProvider as StoredProvider
from app.modules.printing.energy import (
    EnergyProvider,
    MeterReading,
    ReadingQuality,
    SensorSemantics,
    SourceIdentity,
    SourceUnit,
    sampling,
)
from tests.factories.protocols import MakePrinter


@pytest.fixture
def binding(db_session: Session, make_printer: MakePrinter) -> EnergyBinding:
    printer = make_printer()
    connection = EnergyConnection(
        name="Workshop", provider=StoredProvider.HOME_ASSISTANT
    )
    db_session.add(connection)
    db_session.flush()
    assert connection.id is not None
    row = EnergyBinding(
        connection_id=connection.id,
        connection_version=1,
        printer_id=printer.id,
        physical_id="bench",
        energy_entity="sensor.energy",
        started_at=utcnow() - timedelta(hours=1),
        max_power_w=360,
    )
    db_session.add(row)
    db_session.commit()
    return row


def counter(
    at: datetime, value: int, quality: ReadingQuality = ReadingQuality.REPORTED
) -> MeterReading:
    return MeterReading(
        source=SourceIdentity(
            EnergyProvider.HOME_ASSISTANT,
            "device",
            "sensor.energy",
            SourceUnit.WATT_HOUR,
            SensorSemantics.TOTAL_INCREASING,
        ),
        value=value,
        quality=quality,
        source_at=at,
        report_id=at.isoformat(),
        requested_at=at,
        received_at=at,
    )


def shelly_query(start: datetime, end: datetime, value: int) -> MeterReading:
    return MeterReading(
        source=SourceIdentity(
            EnergyProvider.SHELLY,
            "device",
            "0",
            SourceUnit.WATT_HOUR,
            SensorSemantics.SWITCH_COUNTER,
        ),
        value=value,
        quality=ReadingQuality.QUERY_WINDOW,
        source_at=None,
        report_id=None,
        requested_at=start,
        received_at=end,
    )


@pytest.fixture
def series(db_session: Session, binding: EnergyBinding) -> EnergyWork:
    assert binding.id is not None
    item = EnergyWork(
        connection_id=binding.connection_id, connection_version=1, binding_id=binding.id
    )
    db_session.add(item)
    db_session.commit()
    return item


class TestSampling:
    def test_shelly_query_replay_keeps_one_point_per_window(
        self, db_session: Session, binding: EnergyBinding
    ) -> None:
        start = utcnow()
        first = shelly_query(start, start + timedelta(seconds=2), 1000)
        second = shelly_query(
            start + timedelta(seconds=8), start + timedelta(seconds=10), 1000
        )
        for query in (first, second, first):
            sampling.store(db_session, binding, (query,), now=second.received_at)
            db_session.commit()

        points = db_session.exec(
            select(EnergyReading).order_by(col(EnergyReading.id))
        ).all()
        assert len({point.source_key for point in points}) == len(points) == 2
        for point, query in zip(points, (first, second), strict=True):
            assert not point.verified_time
            assert point.requested_at == query.requested_at.replace(tzinfo=None)
            assert point.received_at == query.received_at.replace(tzinfo=None)
            assert point.observed_at == query.requested_at.replace(
                tzinfo=None
            ) + timedelta(seconds=1)

    def test_shelly_query_replay_rejects_conflicting_value(
        self, db_session: Session, binding: EnergyBinding
    ) -> None:
        now = utcnow()
        query = shelly_query(now - timedelta(seconds=2), now, 1000)
        sampling.store(db_session, binding, (query,), now=now)
        db_session.commit()
        with pytest.raises(sampling.ReportConflict):
            sampling.store(db_session, binding, (replace(query, value=2000),), now=now)
        assert [point.value for point in db_session.exec(select(EnergyReading))] == [
            1000
        ]

    @pytest.mark.parametrize(
        ("start", "end", "binding_start", "binding_end"),
        [
            (0, -1, -60, None),
            (-1000, -999, -3600, None),
            (-1, 1, -60, None),
            (-2, 0, -1, None),
            (-2, 0, -60, -1),
        ],
    )
    def test_shelly_rejects_query_outside_live_window(
        self,
        db_session: Session,
        binding: EnergyBinding,
        start: int,
        end: int,
        binding_start: int,
        binding_end: int | None,
    ) -> None:
        now = utcnow()
        binding.started_at = now + timedelta(seconds=binding_start)
        if binding_end is not None:
            binding.ended_at = now + timedelta(seconds=binding_end)
        query = shelly_query(
            now + timedelta(seconds=start), now + timedelta(seconds=end), 0
        )
        assert sampling.store(db_session, binding, (query,), now=now) is None
        db_session.commit()
        assert db_session.exec(select(EnergyReading)).first() is None

    def test_repeated_report_does_not_extend_series(
        self, db_session: Session, binding: EnergyBinding
    ) -> None:
        at = utcnow()
        first = counter(at, 1000)
        sampling.store(db_session, binding, (first,), now=at)
        db_session.commit()
        later = at + timedelta(minutes=10)
        repeated = counter(at, 1000, ReadingQuality.STALE)
        sampling.store(db_session, binding, (repeated,), now=later)
        db_session.commit()
        points = db_session.exec(select(EnergyReading)).all()
        assert len(points) == 1
        assert points[0].received_at == at.replace(tzinfo=None)
        assert points[0].requested_at is None
        assert points[0].verified_time

    def test_same_report_with_different_value_requires_review(
        self, db_session: Session, binding: EnergyBinding
    ) -> None:
        at = utcnow()
        sampling.store(db_session, binding, (counter(at, 1000),), now=at)
        db_session.commit()
        with pytest.raises(sampling.ReportConflict):
            sampling.store(db_session, binding, (counter(at, 1001),), now=at)
        assert [point.value for point in db_session.exec(select(EnergyReading))] == [
            1000
        ]

    @pytest.mark.parametrize(
        ("next_value", "ha_epoch", "shelly_epoch"),
        [
            (0, 1, 1),
            (1000, 0, 0),
            (2001, 0, 0),
            (2002, 1, 0),
            (2201, 1, 0),
            (2202, 1, 1),
        ],
    )
    @pytest.mark.parametrize("shelly", [False, True])
    def test_counter_discontinuity_starts_new_epoch(
        self,
        db_session: Session,
        binding: EnergyBinding,
        next_value: int,
        ha_epoch: int,
        shelly_epoch: int,
        shelly: bool,
    ) -> None:
        at = utcnow()
        later = at + timedelta(seconds=10)
        first = (
            shelly_query(at - timedelta(seconds=2), at, 1000)
            if shelly
            else counter(at, 1000)
        )
        second = (
            shelly_query(later - timedelta(seconds=2), later, next_value)
            if shelly
            else counter(later, next_value)
        )
        sampling.store(db_session, binding, (first,), now=at)
        db_session.commit()
        sampling.store(db_session, binding, (second,), now=later)
        db_session.commit()
        points = db_session.exec(
            select(EnergyReading).order_by(col(EnergyReading.id))
        ).all()
        assert [(point.value, point.epoch) for point in points] == [
            (1000, 0),
            (next_value, shelly_epoch if shelly else ha_epoch),
        ]

    def test_work_source_discovers_only_due_series(
        self, db_session: Session, series: EnergyWork
    ) -> None:
        now = utcnow()
        future = now + timedelta(minutes=1)
        probe = EnergyWork(
            connection_id=series.connection_id,
            connection_version=1,
            due_at=now,
            expires_at=future,
        )
        db_session.add(probe)
        db_session.commit()
        source = sampling.SamplingSource()
        assert not source.pending(db_session, now=now, limit=0)
        assert [
            item.subject_key for item in source.pending(db_session, now=now, limit=1)
        ] == [sampling.subject(series.id)]
        series.lease_id = uuid4()
        series.due_at = future
        db_session.commit()
        assert not source.pending(db_session, now=now, limit=10)
        assert source.next_due(db_session, now=now) == future
        assert [
            item.subject_key
            for item in source.pending(db_session, now=future, limit=10)
        ] == [sampling.subject(series.id)]

    def test_transition_request_is_transactional(
        self, db_session: Session, binding: EnergyBinding, series: EnergyWork
    ) -> None:
        assert binding.printer_id is not None
        series.due_at = utcnow() + timedelta(minutes=2)
        db_session.commit()
        initial_due = series.due_at
        sampling.request(db_session, binding.printer_id)
        db_session.rollback()
        db_session.refresh(series)
        assert series.due_at == initial_due
        sampling.request(db_session, binding.printer_id)
        db_session.commit()
        db_session.refresh(series)
        assert initial_due is not None and series.due_at is not None
        assert series.due_at < initial_due

    @pytest.mark.parametrize(
        ("status", "seconds"),
        [
            (PrinterStatus.READY, 120),
            (PrinterStatus.PRINTING, 30),
            (PrinterStatus.PAUSED, 30),
        ],
    )
    def test_reports_cadence(
        self, binding: EnergyBinding, status: PrinterStatus, seconds: int
    ) -> None:
        assert sampling.interval(binding, status) == timedelta(seconds=seconds)

    def test_no_source_report_means_no_series_point(
        self, db_session: Session, binding: EnergyBinding
    ) -> None:
        now = utcnow()
        reading = replace(
            counter(now, 0),
            quality=ReadingQuality.FRESHNESS_UNVERIFIABLE,
            report_id=None,
        )
        assert sampling.store(db_session, binding, (reading,), now=now) is None
        db_session.commit()
        assert db_session.exec(select(EnergyReading)).first() is None

    def test_only_new_enclosing_reports_wake_finished_attempts(
        self, db_session: Session, binding: EnergyBinding
    ) -> None:
        from app.db.models import PrintJobState
        from app.db.models.attempt_receipts import AttemptSettlement
        from app.db.models.production_attempts import (
            ProductionAttempt,
            ProductionAttemptSource,
        )

        now = utcnow()
        first = counter(now - timedelta(seconds=60), 1000)
        sampling.store(db_session, binding, (first,), now=now)
        db_session.commit()
        work = []
        for ordinal, seconds in enumerate((90, 45, 20), 1):
            end = now - timedelta(seconds=seconds)
            row = ProductionAttempt(
                historical_job_id=1,
                ordinal=ordinal,
                printer_id=binding.printer_id,
                file_id=1,
                model_id=1,
                remote_filename="plate.gcode",
                source=ProductionAttemptSource.VAULT,
                state=PrintJobState.COMPLETED,
                progress=1,
                started_at=end - timedelta(seconds=10),
                finished_at=end,
            )
            db_session.add(row)
            db_session.flush()
            assert row.id is not None
            item = AttemptSettlement(
                attempt_id=row.id,
                due_at=now + timedelta(minutes=1) if ordinal == 3 else None,
            )
            db_session.add(item)
            work.append(item)
        db_session.commit()
        observation = counter(now, 1100)
        sampling.store(db_session, binding, (observation,), now=now)
        db_session.commit()
        db_session.expire_all()
        assert [item.due_at for item in work] == [
            None,
            now.replace(tzinfo=None),
            now.replace(tzinfo=None),
        ]
        for item in work:
            item.due_at = None
        db_session.commit()
        sampling.store(db_session, binding, (observation,), now=now)
        db_session.commit()
        db_session.expire_all()
        assert all(item.due_at is None for item in work)
