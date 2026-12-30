"""Each attempt of a print that went on accounts only for what it added.

A printer can restore its counters after a power cut and print the rest of the
file. Its next attempt then reports the whole print, while cost reports and cost
lots add up the attempts of a job.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest
from fastapi.testclient import TestClient
from printstash_core.printers import ProviderRun, RunOutcome
from sqlmodel import Session, col, select

from app.core.time import ensure_utc, utcnow
from app.db.models import Metadata, PrinterProvider, PrintJob, PrintJobState
from app.db.models.attempt_receipts import AttemptSettlement
from app.db.models.production_attempts import ProductionAttempt
from app.modules.printing import job_import, production_attempts
from app.modules.printing.expenses import jobs as settlement_jobs
from app.modules.printing.printer_hub import PrinterHub
from app.modules.printing.production_costing import launch_job_cost
from tests.factories import (
    build_file,
    build_model,
    build_print_job,
    build_printer,
    build_printer_profile,
)

FILE = "hook.gcode"
_EXPENSES = {
    "acquisition_cost": 500,
    "lifetime_hours": 1000,
    "lifetime_maintenance": 100,
    "power_watts": 200,
    "electricity_per_kwh": 0.25,
    "extra_per_hour": 1,
    "failure_rate_percent": 20,
}
type Share = tuple[int | None, float | None]


class Bench:
    """One print, what its printer reports about it and what its history keeps."""

    def __init__(
        self,
        session: Session,
        hub: PrinterHub,
        *,
        provider: PrinterProvider = PrinterProvider.MOONRAKER,
        sent: bool = True,
    ) -> None:
        profile = build_printer_profile(session, expenses=_EXPENSES)
        printer = build_printer(session, provider=provider, cost_profile_id=profile.id)
        assert printer.id is not None
        self.session, self.hub, self.printer_id = session, hub, printer.id
        self.runs = 0
        self.began: datetime = ensure_utc(utcnow()) - timedelta(hours=2)
        if not sent:
            session.commit()
            return
        artifact = build_file(
            session,
            build_model(session),
            filename=FILE,
            metadata={
                "material_type": "PLA",
                "filament_weight_g": 100,
                "filament_cost": 2,
                "estimated_time_s": 3600,
            },
        )
        job = build_print_job(
            session, artifact, printer=printer, state=PrintJobState.STARTED
        )
        launch_job_cost(session, printer, job, artifact)
        session.add(job)
        session.commit()

    def report(self, state: str, seconds: float, millimetres: float | None) -> None:
        said: dict[str, object] = {
            "total_duration": seconds,
            "run_id": f"{self.runs:06}",
            "run_started_at": self.began.timestamp(),
        }
        if millimetres is not None:
            said["filament_used"] = millimetres
        progress = 1.0 if state == "complete" else 0.5
        self.hub._sync_active_job_db(self.printer_id, state, FILE, progress, said)
        self.session.expire_all()

    def begin(self, seconds: float, millimetres: float | None) -> None:
        self.runs += 1
        self.began += timedelta(minutes=10)
        self.report("printing", seconds, millimetres)

    def cut(self) -> None:
        self.hub._sync_active_job_db(self.printer_id, "standby", None, 0.0, {})
        self.session.expire_all()
        assert self.job.state is PrintJobState.FAILED

    def kept(
        self, run: int, seconds: float, millimetres: float, *, ended: bool = False
    ) -> ProviderRun:
        """What the printer's history says about one run, on its own counters."""
        began = self.began - timedelta(minutes=10 * (self.runs - run))
        return ProviderRun(
            filename=FILE,
            run_id=f"{run:06}",
            started_at=began,
            finished_at=ensure_utc(utcnow()) if ended else began + timedelta(minutes=9),
            outcome=RunOutcome.COMPLETED if ended else RunOutcome.FAILED,
            status="completed" if ended else "interrupted",
            total_duration_s=seconds,
            filament_used_mm=millimetres,
        )

    def read_history(self, *runs: ProviderRun) -> None:
        job_import.import_runs(self.session, printer_id=self.printer_id, runs=runs)
        self.session.expire_all()

    @property
    def job(self) -> PrintJob:
        return self.session.exec(select(PrintJob)).one()

    @property
    def attempts(self) -> list[ProductionAttempt]:
        rows = select(ProductionAttempt).order_by(col(ProductionAttempt.ordinal))
        return list(self.session.exec(rows))

    def shares(self) -> list[Share]:
        return [(row.actual_duration_s, row.filament_used_mm) for row in self.attempts]

    def weights(self) -> list[float]:
        weights = [row.filament_used_g for row in self.attempts]
        return [weight for weight in weights if weight is not None]

    def materials(self) -> list[float]:
        costs = [row.production_cost for row in self.attempts]
        return [cost["material"] for cost in costs if cost is not None]

    def machines(self) -> list[float]:
        costs = [row.production_cost for row in self.attempts]
        return [cost["machine"] for cost in costs if cost is not None]

    def cost(self) -> dict[str, Any]:
        cost = self.job.production_cost
        assert cost is not None
        return cost

    def total(self) -> Share:
        return self.job.actual_duration_s, self.job.filament_used_mm

    def settle(self) -> None:
        for work in self.session.exec(select(AttemptSettlement)).all():
            work.due_at = utcnow() - timedelta(seconds=1)
            settlement_jobs.settle(self.session, work.attempt_id)
        self.session.commit()


type Report = Callable[[], dict[str, Any]]


@pytest.fixture
def bench(db_session: Session, hub: PrinterHub) -> Bench:
    return Bench(db_session, hub)


@pytest.fixture
def watched(db_session: Session, hub: PrinterHub) -> Bench:
    """A print started at the printer: it is measured only when it ends."""
    return Bench(db_session, hub, sent=False)


@pytest.fixture
def cost_report(
    client: TestClient, auth_headers: dict[str, str], db_session: Session
) -> Report:
    def read() -> dict[str, Any]:
        now = ensure_utc(utcnow())
        response = client.get(
            "/api/v1/cost-reports",
            params={
                "start": (now - timedelta(days=1)).isoformat(),
                "end": (now + timedelta(days=1)).isoformat(),
                "currency": "USD",
            },
            headers=auth_headers,
        )
        assert response.status_code == 200, response.text
        return response.json()

    return read


class TestResumedPrint:
    def _finish_after_a_cut(self, bench: Bench) -> None:
        bench.begin(1800, 500)
        bench.cut()
        bench.begin(1800, 500)
        bench.report("complete", 3600, 1000)
        bench.read_history(
            bench.kept(1, 1800, 500), bench.kept(2, 3600, 1000, ended=True)
        )

    def test_cost_report_counts_a_resumed_print_once(
        self, bench: Bench, cost_report: Report
    ) -> None:
        self._finish_after_a_cut(bench)
        bench.settle()

        report = cost_report()

        cost = bench.job.production_cost
        assert len(report["attempts"]) == 2
        assert cost is not None
        assert Decimal(report["totals"]["attempts"]["known_cost"]) == Decimal(
            str(cost["total"])
        )

    def test_cost_report_shows_a_part_whose_end_nobody_recorded(
        self, bench: Bench, cost_report: Report
    ) -> None:
        """Moonraker keeps no end of a job that a power cut took from it."""
        bench.begin(1800, 500)
        bench.cut()
        bench.begin(1800, 500)
        bench.report("complete", 3600, 1000)
        bench.settle()

        report = cost_report()

        by_outcome = report["totals"]["by_outcome"]
        for outcome in ("failed", "completed"):
            assert Decimal(by_outcome[outcome]["known_cost"]) == pytest.approx(
                Decimal("0.8298"), abs=Decimal("0.03")
            )

    def test_a_cut_noticed_late_ends_when_the_print_was_last_seen(
        self, bench: Bench
    ) -> None:
        bench.begin(1800, 500)
        job = bench.job
        began = utcnow().replace(tzinfo=None) - timedelta(hours=5)
        job.started_at = began
        bench.session.commit()
        bench.cut()

        bench.begin(1800, 500)

        assert bench.attempts[0].observed_finished_at == began + timedelta(minutes=30)

    def test_cost_lot_counts_a_resumed_print_once(
        self, bench: Bench, client: TestClient, auth_headers: dict[str, str]
    ) -> None:
        self._finish_after_a_cut(bench)
        bench.settle()

        lot = client.post(
            "/api/v1/cost-lots",
            headers=auth_headers | {"Idempotency-Key": "lot"},
            json={
                "reference": "Hooks",
                "currency": "USD",
                "attempt_ids": [row.id for row in bench.attempts],
            },
        ).json()
        preview = client.post(
            f"/api/v1/cost-lots/{lot['id']}/preview", headers=auth_headers
        ).json()

        materials = [
            Decimal(charge["breakdown"]["material"]) for charge in preview["attempts"]
        ]
        assert sum(materials) == Decimal("0.0596")

    def test_job_keeps_the_figures_of_the_whole_print(self, bench: Bench) -> None:
        self._finish_after_a_cut(bench)

        assert bench.total() == (3600, 1000)
        assert bench.job.production_cost == {
            "currency": "USD",
            "material": 0.0596,
            "machine": 1.65,
            "total": 1.7096,
            "estimated": False,
        }

    def test_weight_follows_the_length_each_attempt_added(self, bench: Bench) -> None:
        self._finish_after_a_cut(bench)

        weights = bench.weights()
        assert weights == [pytest.approx(1.49, abs=0.01)] * 2
        assert sum(weights) == pytest.approx(bench.job.filament_used_g)

    def test_each_attempt_after_two_cuts_holds_its_own_part(self, bench: Bench) -> None:
        bench.begin(1000, 300)
        bench.cut()
        bench.begin(1000, 300)
        bench.report("printing", 1800, 500)
        bench.cut()
        bench.begin(1800, 500)
        bench.report("complete", 3600, 1000)

        assert bench.shares() == [(1000, 300), (800, 200), (1800, 500)]
        assert bench.total() == (3600, 1000)

    @pytest.mark.parametrize("ending", [800, 300], ids=["longer", "shorter"])
    def test_a_counter_that_starts_again_adds_to_the_print(
        self, bench: Bench, ending: float
    ) -> None:
        bench.begin(1800, 500)
        bench.cut()
        bench.begin(1800, 0)
        bench.report("complete", 3600, ending)

        assert bench.shares() == [(1800, 500), (1800, ending)]
        assert bench.total() == (3600, 500 + ending)
        cost = bench.job.production_cost
        assert cost is not None
        assert sum(bench.materials()) == pytest.approx(cost["material"])

    def test_a_counter_saved_before_the_cut_counts_the_repeated_part(
        self, bench: Bench
    ) -> None:
        bench.begin(1800, 500)
        bench.cut()
        bench.begin(1700, 480)
        bench.report("complete", 3600, 1000)

        assert bench.shares() == [(1800, 500), (1900, 520)]
        assert bench.total() == (3700, 1020)

    def test_a_counter_restored_after_the_first_report_counts_once(
        self, bench: Bench
    ) -> None:
        bench.begin(1800, 500)
        bench.cut()
        bench.begin(1800, 0)
        bench.report("printing", 1802, 500)
        bench.report("complete", 3600, 1000)

        assert bench.shares() == [(1800, 500), (1800, 500)]
        assert bench.total() == (3600, 1000)

    def test_a_counter_restored_late_counts_once_for_a_print_nobody_sent(
        self, watched: Bench
    ) -> None:
        watched.begin(1800, 500)
        watched.cut()
        watched.begin(1800, 0)
        watched.report("printing", 1802, 500)
        watched.report("complete", 3600, 1000)

        watched.read_history(watched.kept(1, 1800, 500))

        assert watched.shares() == [(1800, 500), (1800, 500)]
        assert watched.total() == (3600, 1000)

    def test_a_counter_missing_at_first_can_still_start_again(
        self, bench: Bench
    ) -> None:
        bench.begin(1800, 500)
        bench.cut()
        bench.begin(1800, None)
        bench.report("printing", 1801, 0)
        bench.report("complete", 3600, 400)

        assert bench.shares() == [(1800, 500), (1800, 400)]
        assert bench.total() == (3600, 900)

    def test_a_counter_that_drops_for_one_report_changes_nothing(
        self, bench: Bench
    ) -> None:
        bench.begin(1800, 500)
        bench.cut()
        bench.begin(1800, 500)
        bench.report("printing", 0, 0)
        bench.report("printing", 1802, 501)
        bench.report("complete", 3600, 1000)

        assert bench.shares() == [(1800, 500), (1800, 500)]
        assert bench.total() == (3600, 1000)

    def test_weights_add_up_when_the_material_is_corrected_between_parts(
        self, bench: Bench
    ) -> None:
        bench.begin(1800, 500)
        bench.cut()
        metadata = bench.session.exec(select(Metadata)).one()
        metadata.material_type = "ABS"
        bench.session.commit()

        bench.begin(1800, 500)
        bench.report("complete", 3600, 1000)

        assert sum(bench.weights()) == pytest.approx(bench.job.filament_used_g)

    def test_a_second_cut_before_any_progress_adds_nothing(self, bench: Bench) -> None:
        bench.begin(1800, 500)
        bench.cut()
        bench.begin(1800, 500)
        bench.cut()

        assert bench.shares() == [(1800, 500), (0, 0)]
        assert bench.total() == (1800, 500)

    def test_a_printer_without_a_filament_counter_splits_its_estimate(
        self, bench: Bench
    ) -> None:
        bench.begin(1800, None)
        bench.cut()
        bench.begin(1800, None)
        bench.report("complete", 3600, None)

        assert bench.materials() == [1, 1]
        assert bench.job.production_cost is not None
        assert bench.job.production_cost["material"] == 2

    def test_a_retried_print_starts_from_nothing(self, bench: Bench) -> None:
        bench.begin(1800, 500)
        bench.cut()
        job = bench.job
        rates = job.production_rates
        production_attempts.retire_for_retry(bench.session, job)
        job.state = PrintJobState.STARTED
        job.error = None
        job.production_rates = rates
        bench.session.commit()
        bench.begin(0, 0)
        bench.report("complete", 3600, 1000)

        assert bench.shares() == [(1800, 500), (3600, 1000)]
        assert bench.total() == (3600, 1000)

    def test_a_retry_that_is_cut_goes_on_from_itself_only(self, bench: Bench) -> None:
        bench.begin(1800, 500)
        bench.cut()
        bench.begin(1800, 500)
        bench.report("printing", 2000, 600)
        bench.cut()
        job = bench.job
        rates = job.production_rates
        production_attempts.retire_for_retry(bench.session, job)
        job.state = PrintJobState.STARTED
        job.error = None
        job.production_rates = rates
        bench.session.commit()
        bench.begin(0, 0)
        bench.report("printing", 900, 300)
        bench.cut()
        bench.begin(900, 300)
        bench.report("complete", 3600, 1000)

        assert bench.shares() == [(1800, 500), (200, 100), (900, 300), (2700, 700)]
        assert bench.total() == (3600, 1000)


class TestHistoryOfAResumedPrint:
    @pytest.mark.parametrize("newest_first", [False, True], ids=["in-order", "back"])
    def test_a_late_history_moves_each_part_to_its_attempt(
        self, watched: Bench, newest_first: bool
    ) -> None:
        watched.begin(1000, 300)
        watched.cut()
        watched.begin(1000, 300)
        watched.cut()
        watched.begin(1800, 500)
        watched.report("complete", 3600, 1000)
        assert watched.total() == (3600, 1000)
        runs = [
            watched.kept(1, 1000, 300),
            watched.kept(2, 1800, 500),
            watched.kept(3, 3600, 1000, ended=True),
        ]

        for run in reversed(runs) if newest_first else runs:
            watched.read_history(run)

        assert watched.shares() == [(1000, 300), (800, 200), (1800, 500)]
        assert len(watched.weights()) == 3
        assert sum(watched.weights()) == pytest.approx(watched.job.filament_used_g)
        assert watched.total() == (3600, 1000)

    def test_reading_the_history_again_changes_nothing(self, watched: Bench) -> None:
        watched.begin(1800, 500)
        watched.cut()
        watched.begin(1800, 500)
        watched.report("complete", 3600, 1000)
        runs = [
            watched.kept(1, 1800, 500),
            watched.kept(2, 3600, 1000, ended=True),
        ]
        watched.read_history(*runs)
        before = [row.model_dump() for row in (watched.job, *watched.attempts)]

        watched.read_history(*runs)

        assert [row.model_dump() for row in (watched.job, *watched.attempts)] == before

    def test_a_late_part_the_counter_forgot_adds_to_the_print(
        self, watched: Bench
    ) -> None:
        watched.begin(1800, 500)
        watched.cut()
        watched.begin(1800, 0)
        watched.report("complete", 3600, 400)
        assert watched.job.filament_used_g is not None
        weight = watched.job.filament_used_g / 400

        watched.read_history(watched.kept(1, 1800, 500))

        assert watched.shares() == [(1800, 500), (1800, 400)]
        assert watched.total() == (3600, 900)
        assert watched.job.filament_used_g == pytest.approx(900 * weight)

    def test_an_end_only_the_history_saw_counts_once(self, watched: Bench) -> None:
        watched.begin(1800, 500)
        watched.cut()
        watched.begin(1800, 500)

        watched.read_history(
            watched.kept(1, 1800, 500), watched.kept(2, 3600, 1000, ended=True)
        )

        assert watched.shares() == [(1800, 500), (1800, 500)]
        assert watched.total() == (3600, 1000)

    @pytest.mark.parametrize("millimetres", [500, None], ids=["counted", "never"])
    def test_a_late_length_replaces_the_estimate_of_its_part(
        self, bench: Bench, millimetres: float | None
    ) -> None:
        bench.begin(1800, None)
        bench.cut()
        bench.begin(1800, millimetres)
        bench.report("complete", 3600, millimetres and 1000)

        bench.read_history(
            bench.kept(1, 1800, 500), bench.kept(2, 3600, 1000, ended=True)
        )

        assert bench.materials() == [0.0298, 0.0298]
        assert bench.cost()["material"] == 0.0596
        assert bench.weights() == [pytest.approx(1.49)] * 2

    def test_a_late_part_the_counter_forgot_adds_its_cost(self, bench: Bench) -> None:
        bench.begin(1800, None)
        bench.cut()
        bench.begin(1800, 0)
        bench.report("complete", 3600, 400)

        bench.read_history(bench.kept(1, 1800, 500))

        assert bench.total() == (3600, 900)
        assert bench.materials()[0] == pytest.approx(0.0298, abs=0.0001)
        assert sum(bench.materials()) == pytest.approx(bench.cost()["material"])

    def test_a_late_length_reaches_the_cost_report(
        self, bench: Bench, cost_report: Report
    ) -> None:
        bench.begin(1800, None)
        bench.cut()
        bench.begin(1800, 500)
        bench.report("complete", 3600, 1000)
        bench.settle()

        bench.read_history(bench.kept(1, 1800, 500))
        bench.settle()

        known = Decimal(cost_report()["totals"]["attempts"]["known_cost"])
        assert known == Decimal(str(bench.cost()["total"]))

    def test_a_trashed_print_keeps_its_parts_apart(self, watched: Bench) -> None:
        watched.begin(1800, 500)
        watched.cut()
        watched.begin(1800, 500)
        watched.cut()
        watched.job.deleted_at = utcnow()
        watched.session.commit()

        watched.read_history(watched.kept(2, 3600, 1000, ended=True))
        watched.read_history(watched.kept(1, 1800, 500))

        assert watched.shares() == [(1800, 500), (1800, 500)]
        assert watched.attempts[1].state is PrintJobState.COMPLETED


class TestMeasuredEnergy:
    def _finish(self, bench: Bench) -> tuple[ProviderRun, ProviderRun]:
        bench.begin(1800, 500)
        bench.cut()
        bench.begin(1800, 500)
        bench.report("complete", 3600, 1000)
        return (
            replace(bench.kept(1, 1800, 500), energy_kwh=0.1),
            replace(bench.kept(2, 3600, 1000, ended=True), energy_kwh=0.3),
        )

    @pytest.mark.parametrize("newest_first", [False, True], ids=["in-order", "back"])
    def test_job_pays_for_the_energy_of_every_part(
        self, bench: Bench, newest_first: bool
    ) -> None:
        runs = self._finish(bench)

        for run in reversed(runs) if newest_first else runs:
            bench.read_history(run)

        assert [row.energy_kwh for row in bench.attempts] == [0.1, 0.3]
        assert bench.job.energy_kwh == pytest.approx(0.4)
        assert bench.cost()["machine"] == 1.7
        assert sum(bench.machines()) == pytest.approx(1.7)

    def test_a_part_without_a_meter_leaves_the_job_estimated(
        self, bench: Bench
    ) -> None:
        first, last = self._finish(bench)

        bench.read_history(replace(first, energy_kwh=None), last)

        assert [row.energy_kwh for row in bench.attempts] == [None, 0.3]
        assert bench.job.energy_kwh is None
        assert bench.cost()["machine"] == 1.65
        assert sum(bench.machines()) == pytest.approx(1.65)


class TestCorrectedCost:
    def test_a_late_history_keeps_an_amount_corrected_by_hand(
        self, bench: Bench, client: TestClient, auth_headers: dict[str, str]
    ) -> None:
        bench.begin(1800, 500)
        bench.cut()
        bench.begin(1800, 500)
        bench.report("complete", 3600, 1000)
        bench.settle()
        url = f"/api/v1/production-attempts/{bench.attempts[1].id}"
        shown = client.get(f"{url}/cost", headers=auth_headers).json()
        corrected = client.post(
            f"{url}/reconcile",
            headers=auth_headers | {"Idempotency-Key": "by-hand"},
            json={
                "version": shown["version"],
                "preview_hash": shown["preview_hash"],
                "manual": {"material": "7"},
                "reason": "Weighed",
            },
        )
        assert corrected.status_code in (200, 201), corrected.text

        bench.read_history(
            bench.kept(1, 1800, 500), bench.kept(2, 3600, 1000, ended=True)
        )
        bench.settle()

        kept = client.get(f"{url}/cost", headers=auth_headers).json()
        assert Decimal(kept["breakdown"]["material"]) == 7


class TestBambuPrintThatGoesOn:
    def test_stays_one_attempt_with_the_cost_of_one_print(
        self, db_session: Session, hub: PrinterHub
    ) -> None:
        bench = Bench(db_session, hub, provider=PrinterProvider.BAMBU_LAN)
        said: dict[str, object] = {
            "external_task_id": "42",
            "external_current_layer": 40,
            "external_total_layers": 80,
        }

        sent = bench.job
        sent.external_task_id = sent.provider_job_id = "42"
        db_session.commit()

        def tell(state: str, progress: float, **more: object) -> None:
            hub._sync_active_job_db(
                bench.printer_id, state, FILE, progress, said | more
            )
            db_session.expire_all()

        tell("printing", 0.5)
        bench.cut()
        tell("printing", 0.5, run_first_layer=40)
        tell("complete", 1.0, external_current_layer=80)

        [attempt] = bench.attempts
        assert attempt.state is PrintJobState.COMPLETED
        assert attempt.production_cost == bench.job.production_cost
        assert bench.job.production_cost is not None
        assert bench.job.production_cost["material"] == 2
