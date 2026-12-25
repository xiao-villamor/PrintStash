"""Prove retention against persisted evidence and immutable receipts."""

from datetime import datetime, timedelta, timezone

import pytest
from sqlmodel import Session, col, select

from app.db.models import Printer
from app.db.models.attempt_receipts import (
    AttemptReceipt,
    AttemptSettlement,
    ReceiptState,
)
from app.db.models.energy import EnergyReading, EnergyWork, Quantity
from app.db.models.production_attempts import ProductionAttempt
from app.db.models.types import PrintJobState
from tests.factories.energy_meters import (
    RATES,
    Meter,
)
from tests.factories.energy_meters import (
    meter as meter,
)
from tests.factories.protocols import MakeFile, MakeModel, MakePrintJob

START = datetime(2026, 1, 15, 23, 58)
MINUTE = timedelta(minutes=1)
NOW = START + timedelta(days=31)


def _receipt(
    session: Session,
    attempt: ProductionAttempt,
    *,
    version: int = 1,
    previous_id: int | None = None,
    review: bool = False,
) -> AttemptReceipt:
    assert attempt.id is not None
    row = AttemptReceipt(
        attempt_id=attempt.id,
        version=version,
        previous_id=previous_id,
        state=ReceiptState.CLOSED,
        command_key=f"test-{version}",
        command_hash="test",
        currency="EUR",
        total_micros=100_000,
        created_at=START + timedelta(days=1, hours=1),
        energy_mwh=1000,
        snapshot={
            "missing": [],
            "energy": {
                "requires_review": review,
                "energy_mwh": 1000,
                "evidence": {"endpoints": [0, 1000]},
            },
        },
    )
    session.add(row)
    session.flush()
    return row


class TestRetention:
    def test_rolls_up_only_power_pairs_in_the_same_epoch(self, meter: Meter) -> None:
        from app.db.models.energy_rollups import EnergyRollup, RollupGrain
        from app.modules.printing.energy.retention import compact

        binding = meter.bind(START)
        for offset, epoch in enumerate((0, 1, 1)):
            meter.reading(
                binding,
                START + offset * MINUTE,
                42_000,
                quantity=Quantity.POWER,
                epoch=epoch,
            )
        meter.session.commit()

        counts = compact(meter.session, now=NOW)
        meter.session.commit()

        assert counts["pairs_retained"] == 1
        assert counts["pairs_compacted"] == 1
        assert counts["readings_deleted"] == 0
        hour = meter.session.exec(
            select(EnergyRollup).where(EnergyRollup.grain == RollupGrain.HOUR)
        ).one()
        assert hour.power_covered_us == 60_000_000
        assert hour.power_integral_twice_mw_us == 2 * 42_000 * 60_000_000

    def test_preserves_receipt_history_after_compaction(
        self, meter: Meter, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from app.db.models.energy_rollups import EnergyRollup, RollupGrain
        from app.modules.printing.energy.retention import compact
        from app.modules.printing.expenses import attempt_receipts

        monkeypatch.setattr(attempt_receipts, "utcnow", lambda: NOW - timedelta(days=1))
        binding = meter.bind(START)
        attempt = meter.attempt(
            (START, START + MINUTE),
            production_rates=RATES,
            actual_duration_s=60,
            filament_used_g=2,
        )
        for i in range(2):
            meter.reading(binding, START + i * MINUTE, i * 1000)
        draft = attempt_receipts.preview(meter.session, attempt)
        assert draft.total == "0.066917"
        assert draft.missing == []
        draft.state = ReceiptState.CLOSED
        first = attempt_receipts.persist(
            meter.session,
            draft,
            None,
            actor_id=None,
            key="issue",
            digest="test",
            reason=None,
        )
        corrected = attempt_receipts.persist(
            meter.session,
            first.model_copy(),
            first,
            actor_id=None,
            key="revise",
            digest="test-2",
            reason="Confirm synthetic test receipt",
        )
        frozen = corrected.model_dump(mode="json")
        meter.session.commit()

        assert compact(meter.session, now=NOW)["readings_deleted"] == 1
        meter.session.commit()

        receipts = meter.session.exec(
            select(AttemptReceipt).order_by(col(AttemptReceipt.version))
        ).all()
        assert [row.total_micros for row in receipts] == [66_917, 66_917]
        assert receipts[1].previous_id == receipts[0].id
        assert attempt.id is not None
        latest = attempt_receipts.latest(meter.session, attempt.id)
        assert latest is not None
        assert latest.model_dump(mode="json") == frozen
        day = meter.session.exec(
            select(EnergyRollup).where(EnergyRollup.grain == RollupGrain.DAY)
        ).one()
        assert (day.valid_mwh, day.printing_mwh, day.unassigned_mwh) == (1000, 1000, 0)
        assert len(meter.session.exec(select(EnergyReading)).all()) == 1

    def test_splits_short_pairs_at_utc_midnight(self, meter: Meter) -> None:
        from app.db.models.energy_rollups import EnergyRollup, RollupGrain
        from app.modules.printing.energy.retention import compact

        binding = meter.bind(START)
        before = START + 90 * timedelta(seconds=1)
        after = before + MINUTE
        meter.reading(binding, before, 0)
        meter.reading(binding, after, 1001)
        meter.reading(binding, before, 100_000, quantity=Quantity.POWER)
        meter.reading(binding, after, 140_000, quantity=Quantity.POWER)
        meter.session.commit()

        compact(
            meter.session,
            now=NOW.replace(tzinfo=timezone.utc).astimezone(
                timezone(timedelta(hours=-8))
            ),
        )
        hours = meter.session.exec(
            select(EnergyRollup)
            .where(EnergyRollup.grain == RollupGrain.HOUR)
            .order_by(col(EnergyRollup.bucket_start))
        ).all()
        assert [row.bucket_start for row in hours] == [
            datetime(2026, 1, 15, 23),
            datetime(2026, 1, 16),
        ]
        assert [row.valid_mwh for row in hours] == [501, 500]
        assert [row.counter_covered_us for row in hours] == [30_000_000] * 2
        assert [row.estimated_counter_covered_us for row in hours] == [30_000_000] * 2
        days = meter.session.exec(
            select(EnergyRollup)
            .where(EnergyRollup.grain == RollupGrain.DAY)
            .order_by(col(EnergyRollup.bucket_start))
        ).all()
        assert [row.valid_mwh for row in days] == [501, 500]
        assert [row.power_covered_us for row in hours] == [30_000_000] * 2
        assert [row.power_integral_twice_mw_us for row in hours] == [
            2 * 110_000 * 30_000_000,
            2 * 130_000 * 30_000_000,
        ]

    def test_retains_indivisible_counter_endpoints(self, meter: Meter) -> None:
        from app.db.models.energy_rollups import EnergyRollup, RollupGrain
        from app.modules.printing.energy.retention import compact

        binding = meter.bind(START)
        later = START + timedelta(days=1)
        meter.reading(binding, START, 0)
        meter.reading(binding, later, 100_000)
        meter.reading(binding, later + MINUTE, 101_000)
        meter.session.commit()

        compact(meter.session, now=NOW + MINUTE)
        retained = meter.session.exec(
            select(EnergyReading.observed_at).order_by(col(EnergyReading.observed_at))
        ).all()
        assert retained == [START, later, later + MINUTE]
        hour = meter.session.exec(
            select(EnergyRollup).where(EnergyRollup.grain == RollupGrain.HOUR)
        ).one()
        assert hour.valid_mwh == 1000

    @pytest.mark.parametrize(
        "reason", ["open", "missing", "review", "due", "proposal", "error"]
    )
    def test_protects_unsettled_attempt_evidence(
        self, meter: Meter, reason: str
    ) -> None:
        from app.db.models.energy_rollups import EnergyRollup
        from app.modules.printing.energy.retention import compact

        binding = meter.bind(START - MINUTE)
        attempt = meter.attempt(
            (START, None if reason == "open" else START + MINUTE),
            state=PrintJobState.PRINTING
            if reason == "open"
            else PrintJobState.COMPLETED,
        )
        assert attempt.id is not None
        if reason in {"review", "due", "proposal", "error"}:
            _receipt(meter.session, attempt, review=reason == "review")
        if reason in {"due", "proposal", "error"}:
            meter.session.add(
                AttemptSettlement(
                    attempt_id=attempt.id,
                    due_at=NOW if reason == "due" else None,
                    proposal={"change": 1} if reason == "proposal" else None,
                    error_code="reconciliation_failed" if reason == "error" else None,
                )
            )
        for i in range(3):
            meter.reading(binding, START + (i - 1) * MINUTE, i * 1000)
        meter.session.commit()

        assert compact(meter.session, now=NOW)["readings_deleted"] == 0
        assert len(meter.session.exec(select(EnergyReading)).all()) == 3
        assert not meter.session.exec(select(EnergyRollup)).all()

    def test_compacts_evidence_of_a_withdrawn_settlement(self, meter: Meter) -> None:
        from app.modules.printing.energy.retention import compact

        binding = meter.bind(START - MINUTE)
        attempt = meter.attempt((START, START + MINUTE))
        assert attempt.id is not None
        _receipt(meter.session, attempt, review=False)
        meter.session.add(
            AttemptSettlement(
                attempt_id=attempt.id, error_code="reconciliation_withdrawn"
            )
        )
        for i in range(3):
            meter.reading(binding, START + (i - 1) * MINUTE, i * 1000)
        meter.session.commit()

        assert compact(meter.session, now=NOW)["readings_deleted"] > 0

    def test_resumes_without_recounting(self, meter: Meter) -> None:
        from app.db.models.energy_rollups import EnergyRollup, RollupGrain
        from app.modules.printing.energy.retention import compact

        binding = meter.bind(START)
        for i in range(4):
            meter.reading(binding, START + i * MINUTE, i * 1000)
        meter.session.commit()
        assert compact(meter.session, now=NOW, limit=0)["readings_deleted"] == 0
        for _ in range(3):
            assert compact(meter.session, now=NOW, limit=1)["readings_deleted"] == 1
            meter.session.commit()

        assert compact(meter.session, now=NOW, limit=1)["readings_deleted"] == 0
        days = meter.session.exec(
            select(EnergyRollup).where(EnergyRollup.grain == RollupGrain.DAY)
        ).all()
        assert sum(row.valid_mwh for row in days) == 3000

    def test_purges_only_expired_hourly_rows(self, meter: Meter) -> None:
        from app.db.models.energy_rollups import EnergyRollup, RollupGrain
        from app.modules.printing.energy.retention import compact

        binding = meter.bind(START)
        for i in range(2):
            meter.reading(binding, START + i * MINUTE, i * 1000)
        meter.session.commit()
        compact(meter.session, now=NOW)
        meter.session.commit()

        cutoff_edge = datetime(2026, 1, 16) + timedelta(days=365)
        assert (
            compact(meter.session, now=cutoff_edge - timedelta(microseconds=1))[
                "hours_deleted"
            ]
            == 0
        )
        assert compact(meter.session, now=cutoff_edge)["hours_deleted"] == 1
        rows = meter.session.exec(select(EnergyRollup)).all()
        assert [(row.grain, row.valid_mwh) for row in rows] == [(RollupGrain.DAY, 1000)]

    def test_purges_expired_unbound_probes(self, meter: Meter) -> None:
        from app.db.models.energy import EnergyBinding
        from app.modules.printing.energy.retention import PROBE_RECOVERY_GRACE, compact

        binding = meter.session.get(EnergyBinding, meter.bind(START))
        assert binding is not None
        edge = NOW - PROBE_RECOVERY_GRACE
        works = [
            EnergyWork(
                connection_id=binding.connection_id,
                connection_version=1,
                expires_at=edge + offset,
                due_at=None,
            )
            for offset in (-MINUTE, timedelta(), MINUTE)
        ]
        bound = EnergyWork(
            connection_id=binding.connection_id,
            connection_version=1,
            binding_id=binding.id,
        )
        meter.session.add_all([*works, bound])
        meter.session.commit()
        expected = {works[2].id, bound.id}

        assert compact(meter.session, now=NOW, limit=1)["probes_deleted"] == 1
        assert compact(meter.session, now=NOW, limit=1)["probes_deleted"] == 1
        assert compact(meter.session, now=NOW, limit=1)["probes_deleted"] == 0
        assert {row.id for row in meter.session.exec(select(EnergyWork))} == expected

    def test_rolls_back_a_batch(self, meter: Meter) -> None:
        from app.db.models.energy_rollups import EnergyRollup
        from app.modules.printing.energy.retention import compact

        binding = meter.bind(START)
        for i in range(2):
            meter.reading(binding, START + i * MINUTE, i * 1000)
        meter.session.commit()
        assert compact(meter.session, now=NOW)["readings_deleted"] == 1
        meter.session.rollback()

        assert not meter.session.exec(select(EnergyRollup)).all()
        assert len(meter.session.exec(select(EnergyReading)).all()) == 2
        assert compact(meter.session, now=NOW)["readings_deleted"] == 1

    def test_protects_legacy_open_job(
        self,
        meter: Meter,
        make_model: MakeModel,
        make_file: MakeFile,
        make_print_job: MakePrintJob,
    ) -> None:
        from app.modules.printing.energy.retention import compact

        binding = meter.bind(START)
        printer = meter.session.get(Printer, meter.printer_id)
        make_print_job(
            make_file(make_model()),
            printer=printer,
            state=PrintJobState.PRINTING,
            started_at=START,
        )
        meter.reading(binding, START, 0)
        meter.reading(binding, START + MINUTE, 1000)
        meter.session.commit()

        assert compact(meter.session, now=NOW)["readings_deleted"] == 0
        assert len(meter.session.exec(select(EnergyReading)).all()) == 2

    def test_preserves_overlapping_bindings(self, meter: Meter) -> None:
        from app.db.models.energy_rollups import EnergyRollup
        from app.modules.printing.energy.retention import compact

        for offset in (timedelta(), -MINUTE):
            binding = meter.bind(START + offset, START + 2 * MINUTE)
            meter.reading(binding, START, 0)
            meter.reading(binding, START + MINUTE, 1000)
        meter.session.commit()

        assert compact(meter.session, now=NOW)["readings_deleted"] == 0
        assert not meter.session.exec(select(EnergyRollup)).all()

    def test_preserves_receipt_evidence_received_after_close(
        self, meter: Meter
    ) -> None:
        from app.modules.printing.energy.retention import compact

        attempt = meter.attempt((START, START + MINUTE))
        receipt = _receipt(meter.session, attempt)
        receipt.created_at = START
        binding = meter.bind(START)
        meter.reading(binding, START, 0)
        meter.reading(binding, START + MINUTE, 1000)
        meter.session.commit()

        assert compact(meter.session, now=NOW)["readings_deleted"] == 0
        assert len(meter.session.exec(select(EnergyReading)).all()) == 2

    def test_keeps_shared_delta_unassigned(self, meter: Meter) -> None:
        from app.db.models.energy_rollups import EnergyRollup, RollupGrain
        from app.modules.printing.energy.retention import compact

        middle = START + MINUTE / 2
        end = START + MINUTE
        _receipt(meter.session, meter.attempt((START, middle)))
        _receipt(meter.session, meter.attempt((middle, end), ordinal=2))
        binding = meter.bind(START)
        meter.reading(binding, START, 0)
        meter.reading(binding, end, 1000)
        meter.session.commit()

        assert compact(meter.session, now=NOW)["readings_deleted"] == 1
        hour = meter.session.exec(
            select(EnergyRollup).where(EnergyRollup.grain == RollupGrain.HOUR)
        ).one()
        assert (hour.valid_mwh, hour.printing_mwh, hour.unassigned_mwh) == (
            1000,
            0,
            1000,
        )

    def test_ignores_late_reading_behind_position(self, meter: Meter) -> None:
        from app.db.models.energy_rollups import EnergyRollup, RollupGrain
        from app.modules.printing.energy.retention import compact

        binding = meter.bind(START)
        meter.reading(binding, START, 0)
        meter.reading(binding, START + MINUTE, 1000)
        meter.session.commit()
        assert compact(meter.session, now=NOW)["readings_deleted"] == 1
        meter.session.commit()

        late = START + MINUTE / 2
        meter.reading(binding, late, 500)
        meter.reading(binding, START + 2 * MINUTE, 2000)
        meter.session.commit()

        assert compact(meter.session, now=NOW)["readings_deleted"] == 1
        assert (
            meter.session.exec(
                select(EnergyRollup.valid_mwh).where(
                    EnergyRollup.grain == RollupGrain.DAY
                )
            ).one()
            == 2000
        )
        assert set(meter.session.exec(select(EnergyReading.observed_at))) == {
            late,
            START + 2 * MINUTE,
        }

    def test_keeps_raw_when_right_endpoint_is_recent(self, meter: Meter) -> None:
        from app.modules.printing.energy.retention import compact

        binding = meter.bind(START)
        meter.reading(binding, START, 0)
        meter.reading(binding, START + MINUTE, 1000)
        endpoint = meter.session.exec(
            select(EnergyReading).where(EnergyReading.observed_at == START + MINUTE)
        ).one()
        endpoint.received_at = NOW - timedelta(days=30) + timedelta(microseconds=1)
        meter.session.commit()

        assert compact(meter.session, now=NOW)["readings_deleted"] == 0
        assert (
            compact(meter.session, now=NOW + timedelta(microseconds=1))[
                "readings_deleted"
            ]
            == 1
        )

    def test_retains_live_probe_lease_after_grace(self, meter: Meter) -> None:
        from uuid import uuid4

        from app.db.models.energy import EnergyBinding
        from app.modules.printing.energy.retention import PROBE_RECOVERY_GRACE, compact

        binding = meter.session.get(EnergyBinding, meter.bind(START))
        assert binding is not None
        work = EnergyWork(
            connection_id=binding.connection_id,
            connection_version=1,
            expires_at=NOW - PROBE_RECOVERY_GRACE,
            due_at=NOW + MINUTE,
            lease_id=uuid4(),
        )
        meter.session.add(work)
        meter.session.commit()

        assert compact(meter.session, now=NOW)["probes_deleted"] == 0
        assert compact(meter.session, now=NOW + MINUTE)["probes_deleted"] == 1

    def test_releases_raw_after_settlement(self, meter: Meter) -> None:
        from app.modules.printing.energy.retention import compact

        binding = meter.bind(START)
        attempt = meter.attempt((START, START + MINUTE))
        meter.reading(binding, START, 0)
        meter.reading(binding, START + MINUTE, 1000)
        meter.session.commit()
        assert compact(meter.session, now=NOW)["readings_deleted"] == 0
        meter.session.commit()

        _receipt(meter.session, attempt)
        meter.session.commit()
        assert compact(meter.session, now=NOW)["readings_deleted"] == 1

    def test_preserves_both_sides_of_epoch_cut(self, meter: Meter) -> None:
        from app.db.models.energy_rollups import EnergyRollup, RollupGrain
        from app.modules.printing.energy.retention import compact

        binding = meter.bind(START)
        middle = START + MINUTE / 2
        meter.reading(binding, START, 600)
        meter.reading(binding, middle, 1600)
        meter.reading(binding, middle, 10, epoch=1)
        meter.reading(binding, START + MINUTE, 2010, epoch=1)
        meter.session.commit()

        assert compact(meter.session, now=NOW, limit=2)["pairs_compacted"] == 1
        meter.session.commit()
        assert compact(meter.session, now=NOW, limit=2)["pairs_compacted"] == 1
        hourly = meter.session.exec(
            select(EnergyRollup).where(EnergyRollup.grain == RollupGrain.HOUR)
        ).one()
        assert (hourly.valid_mwh, hourly.counter_covered_us) == (3000, 60_000_000)

    def test_rolls_back_after_delete_failure(self, meter: Meter) -> None:
        from sqlalchemy import event

        from app.db.models.energy_rollups import EnergyRollup
        from app.modules.printing.energy.retention import compact

        binding = meter.bind(START)
        meter.reading(binding, START, 0)
        meter.reading(binding, START + MINUTE, 1000)
        meter.session.commit()
        connection = meter.session.connection()

        def refuse_delete(
            conn, cursor, statement, params, context, executemany
        ) -> None:
            if statement.startswith("DELETE FROM energy_readings"):
                raise RuntimeError("synthetic delete failure")

        event.listen(connection, "before_cursor_execute", refuse_delete)
        try:
            with pytest.raises(RuntimeError, match="synthetic delete failure"):
                compact(meter.session, now=NOW)
        finally:
            event.remove(connection, "before_cursor_execute", refuse_delete)

        assert not meter.session.exec(select(EnergyRollup)).all()
        assert len(meter.session.exec(select(EnergyReading)).all()) == 2
        assert compact(meter.session, now=NOW)["readings_deleted"] == 1

    def test_reloads_position_after_another_transaction(self, meter: Meter) -> None:
        from app.db.models.energy_rollups import (
            EnergyRetentionPosition,
            EnergyRollup,
            RollupGrain,
        )
        from app.db.session import get_session_factory
        from app.modules.printing.energy.retention import compact

        binding = meter.bind(START)
        for i in range(4):
            meter.reading(binding, START + i * (MINUTE / 2), i * 1000)
        meter.session.commit()
        assert compact(meter.session, now=NOW, limit=1)["readings_deleted"] == 1
        meter.session.commit()
        meter.session.expire_on_commit = False
        cached = meter.session.get(EnergyRetentionPosition, (binding, Quantity.ENERGY))
        assert cached is not None and cached.anchor_at == START + MINUTE / 2
        cached_day = meter.session.get(
            EnergyRollup, (binding, RollupGrain.DAY, START.replace(hour=0, minute=0))
        )
        assert cached_day is not None and cached_day.valid_mwh == 1000
        meter.session.commit()

        with get_session_factory().scoped_session() as other:
            assert compact(other, now=NOW, limit=1)["readings_deleted"] == 1
            other.commit()

        assert compact(meter.session, now=NOW, limit=1)["readings_deleted"] == 1
        assert cached_day.valid_mwh == 3000
        assert (
            sum(
                meter.session.exec(
                    select(EnergyRollup.valid_mwh).where(
                        EnergyRollup.grain == RollupGrain.DAY
                    )
                )
            )
            == 3000
        )

    @pytest.mark.parametrize("quantity", [Quantity.ENERGY, Quantity.POWER])
    def test_preserves_query_time_evidence(
        self, meter: Meter, quantity: Quantity
    ) -> None:
        from app.db.models.energy_rollups import EnergyRollup
        from app.modules.printing.energy.retention import compact

        binding = meter.bind(START - MINUTE)
        for i in range(2):
            meter.reading(
                binding,
                START + i * (MINUTE / 2),
                i * 1000,
                quantity=quantity,
                verified=False,
            )
        for reading in meter.session.exec(select(EnergyReading)):
            reading.requested_at = reading.observed_at - timedelta(seconds=1)
            reading.received_at = reading.observed_at + timedelta(seconds=1)
        meter.session.commit()

        assert compact(meter.session, now=NOW)["readings_deleted"] == 0
        assert len(meter.session.exec(select(EnergyReading)).all()) == 2
        assert not meter.session.exec(select(EnergyRollup)).all()

    def test_prunes_only_idle_intervals_outside_largest_alert_window(
        self, meter: Meter
    ) -> None:
        from app.db.models.energy_alerts import MAX_WINDOW_MINUTES, EnergyIdleInterval
        from app.modules.printing.energy.retention import compact

        cutoff = NOW - timedelta(minutes=MAX_WINDOW_MINUTES)
        for end in (cutoff - MINUTE, cutoff, cutoff + MINUTE):
            meter.session.add(
                EnergyIdleInterval(
                    printer_id=meter.printer_id, started_at=end - MINUTE, ended_at=end
                )
            )
        meter.session.commit()
        assert compact(meter.session, now=NOW, limit=1)["idle_intervals_deleted"] == 1
        assert compact(meter.session, now=NOW, limit=1)["idle_intervals_deleted"] == 1
        assert (
            meter.session.exec(select(EnergyIdleInterval)).one().ended_at
            == cutoff + MINUTE
        )
