"""What the queue tells about a job beyond its own row.

A page of the queue holds part of a batch, a retried job has another printer than
the one that refused it, and a printer in maintenance looks only unavailable. When
this goes red, a person reads a wrong copy count, loses where a print failed, or
waits without knowing until when.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

import pytest

from app.core.time import ensure_utc, utcnow
from app.db.models import (
    MaterialSlotState,
    OperatorGateState,
    PrinterProvider,
    PrinterRole,
    PrinterStatus,
    PrintJob,
    PrintJobState,
    RestoreHoldReason,
    RoutingStrategy,
    StartMode,
)
from app.db.stored_ids import stored_id
from app.modules.printing import attempt_shares, production_attempts, queue_context
from tests.factories import (
    a_gcode_artifact,
    bearer,
    build_material_requirement,
    build_material_slot,
    build_model,
    build_print_job,
    build_printer,
    build_printer_maintenance_window,
    build_user,
    grant_printer_role,
)
from tests.factories.printable import build_printable

QUEUE = "/api/v1/fleet/queue"


def _listed(client, headers) -> dict[int, dict]:
    response = client.get(QUEUE, headers=headers)
    assert response.status_code == 200, response.text
    return {row["id"]: row for row in response.json()}


def _refuse(session, job_id: int, printer, code: str) -> None:
    """The state a refused start leaves: failed, safe to retry, never executed."""
    job = session.get_one(PrintJob, job_id, populate_existing=True)
    job.state = PrintJobState.FAILED
    job.printer_id, job.printer_name = printer.id, printer.name
    job.error, job.retryable = code, True
    job.finished_at = utcnow()
    session.add(job)
    session.commit()


def _retry(client, headers, job_id: int) -> dict:
    response = client.post(f"{QUEUE}/{job_id}/retry", headers=headers)
    assert response.status_code == 200, response.text
    return response.json()


class TestBatchQuantity:
    def test_a_partly_finished_batch_keeps_its_size(
        self, client, auth_headers, db_session
    ):
        printer = build_printer(db_session, status=PrinterStatus.READY)
        artifact = a_gcode_artifact(db_session, dispatchable=True)
        created = client.post(
            "/api/v1/fleet/batches",
            headers=auth_headers,
            json={
                "file_id": artifact.id,
                "strategy": "manual",
                "printer_id": printer.id,
                "quantity": 2,
            },
        )
        assert created.status_code == 201, created.text
        first, second = (row["id"] for row in created.json()["jobs"])
        _refuse(db_session, first, printer, "provider_error")

        listed = _listed(client, auth_headers)

        assert {key: listed[key]["batch_quantity"] for key in (first, second)} == {
            first: 2,
            second: 2,
        }

    def test_a_single_job_has_no_batch_size(self, client, auth_headers, db_session):
        job = build_print_job(db_session, a_gcode_artifact(db_session))

        assert _listed(client, auth_headers)[stored_id(job)]["batch_quantity"] is None


class TestMaintenanceWait:
    @pytest.mark.parametrize(
        ("windows", "ends"),
        [
            pytest.param([(-60, 60)], 60, id="active"),
            pytest.param([(-60, 60), (30, 120)], 120, id="overlapping"),
            pytest.param([(-60, 60), (60, 90)], 90, id="next-one-touches"),
            pytest.param([(-60, 60), (61, 90)], 60, id="gap-before-the-next"),
            pytest.param([(-60, 90), (-30, 30)], 90, id="shorter-one-inside"),
            pytest.param([(10, 60)], None, id="future"),
            pytest.param([(-60, -1)], None, id="ended"),
            pytest.param([], None, id="none"),
        ],
    )
    def test_a_waiting_job_says_when_maintenance_ends(
        self, client, auth_headers, db_session, windows, ends
    ):
        printer = build_printer(db_session, status=PrinterStatus.READY)
        job = build_print_job(db_session, a_gcode_artifact(db_session), printer=printer)
        now = utcnow()
        for start, end in windows:
            build_printer_maintenance_window(
                db_session,
                printer,
                starts_at=now + timedelta(minutes=start),
                ends_at=now + timedelta(minutes=end),
            )

        shown = _listed(client, auth_headers)[stored_id(job)][
            "waits_for_maintenance_until"
        ]

        expected = None if ends is None else ensure_utc(now + timedelta(minutes=ends))
        assert (shown and datetime.fromisoformat(shown)) == expected

    def test_a_deleted_window_holds_nothing(self, client, auth_headers, db_session):
        printer = build_printer(db_session, status=PrinterStatus.READY)
        job = build_print_job(db_session, a_gcode_artifact(db_session), printer=printer)
        build_printer_maintenance_window(db_session, printer, deleted_at=utcnow())

        listed = _listed(client, auth_headers)

        assert listed[stored_id(job)]["waits_for_maintenance_until"] is None

    def test_a_running_job_does_not_wait(self, client, auth_headers, db_session):
        printer = build_printer(db_session, status=PrinterStatus.PRINTING)
        job = build_print_job(
            db_session,
            a_gcode_artifact(db_session),
            printer=printer,
            state=PrintJobState.PRINTING,
        )
        build_printer_maintenance_window(db_session, printer)

        listed = _listed(client, auth_headers)

        assert listed[stored_id(job)]["waits_for_maintenance_until"] is None


class TestGroupMaintenanceWait:
    """A print for any printer of a group, before one of them has taken it."""

    @pytest.fixture
    def now(self):
        return utcnow()

    @pytest.fixture
    def rack(self, db_session, now):
        printers = [
            build_printer(db_session, name=name, group="Rack") for name in ("A", "B")
        ]
        for printer, windows in zip(
            printers, ([(-60, 60), (60, 90)], [(-60, 120)]), strict=True
        ):
            for start, end in windows:
                build_printer_maintenance_window(
                    db_session,
                    printer,
                    starts_at=now + timedelta(minutes=start),
                    ends_at=now + timedelta(minutes=end),
                )
        return printers

    @pytest.fixture
    def artifact(self, db_session):
        return a_gcode_artifact(db_session, dispatchable=True)

    @staticmethod
    def _queue(session, artifact, **fields: Any) -> PrintJob:
        fields.setdefault("routing_strategy", RoutingStrategy.LEAST_BUSY)
        fields.setdefault("target_group", "Rack")
        return build_print_job(session, artifact, **fields)

    @staticmethod
    def _until(client, headers, job) -> datetime | None:
        row = _listed(client, headers)[stored_id(job)]
        assert row["printer_id"] is None
        shown = row["waits_for_maintenance_until"]
        return shown and datetime.fromisoformat(shown)

    @pytest.mark.parametrize("reason", [None, "no_eligible_printer"])
    def test_the_first_printer_back_sets_the_hour(
        self, client, auth_headers, db_session, now, rack, artifact, reason
    ):
        job = self._queue(db_session, artifact, blocked_reason=reason)

        assert self._until(client, auth_headers, job) == ensure_utc(
            now + timedelta(minutes=90)
        )

    @pytest.mark.parametrize(
        "other",
        [
            pytest.param({}, id="ready"),
            pytest.param({"status": PrinterStatus.OFFLINE}, id="offline"),
            pytest.param({"drain_mode": True}, id="drained"),
        ],
    )
    def test_a_printer_outside_maintenance_hides_the_hour(
        self, client, auth_headers, db_session, rack, artifact, other
    ):
        build_printer(db_session, name="C", group="Rack", **other)
        job = self._queue(db_session, artifact)

        assert self._until(client, auth_headers, job) is None

    @pytest.mark.parametrize(
        "change",
        [
            pytest.param({"status": PrinterStatus.OFFLINE}, id="offline"),
            pytest.param({"status": PrinterStatus.PRINTING}, id="printing"),
            pytest.param({"drain_mode": True}, id="drained"),
        ],
    )
    def test_a_second_reason_on_one_printer_hides_the_hour(
        self, client, auth_headers, db_session, rack, artifact, change
    ):
        for field, value in change.items():
            setattr(rack[0], field, value)
        db_session.add(rack[0])
        db_session.commit()
        job = self._queue(db_session, artifact)

        assert self._until(client, auth_headers, job) is None

    def test_known_wrong_material_hides_the_hour(
        self, client, auth_headers, db_session, rack, artifact
    ):
        build_material_requirement(db_session, artifact, material_type="PETG")
        build_material_slot(
            db_session,
            rack[0],
            state=MaterialSlotState.LOADED,
            material_type="PLA",
        )
        job = self._queue(db_session, artifact)

        assert self._until(client, auth_headers, job) is None

    def test_a_printer_kept_for_a_scheduled_print_hides_the_hour(
        self, client, auth_headers, db_session, now, rack, artifact
    ):
        build_print_job(
            db_session,
            artifact,
            printer=rack[0],
            routing_strategy=RoutingStrategy.MANUAL,
            start_mode=StartMode.AT_TIME,
            scheduled_start_at=now + timedelta(hours=3),
        )
        job = self._queue(db_session, artifact)

        assert self._until(client, auth_headers, job) is None

    @pytest.mark.parametrize(
        "never",
        [
            pytest.param({"provider": PrinterProvider.FLASHFORGE}, id="only-watched"),
            pytest.param({"model_name": "MK4"}, id="another-machine"),
        ],
    )
    @pytest.mark.parametrize(
        "reason", [None, "no_eligible_printer", "no_machine_compatible_printer"]
    )
    def test_a_printer_that_can_never_take_the_file_does_not_count(
        self, client, auth_headers, db_session, now, rack, never, reason
    ):
        for printer in rack:
            printer.model_name = "Voron 2.4"
        db_session.commit()
        build_printer(db_session, name="Never", group="Rack", **never)
        artifact = build_printable(
            db_session,
            build_model(db_session),
            machine="Voron 2.4",
            materials=(),
            nozzle_mm=None,
        )
        job = self._queue(db_session, artifact, blocked_reason=reason)

        assert self._until(client, auth_headers, job) == ensure_utc(
            now + timedelta(minutes=90)
        )

    def test_a_group_of_other_machines_has_no_hour(
        self, client, auth_headers, db_session, rack
    ):
        for printer in rack:
            printer.model_name = "MK4"
        db_session.commit()
        build_printer(db_session, group="Elsewhere", model_name="Voron 2.4")
        artifact = build_printable(
            db_session, build_model(db_session), machine="Voron 2.4"
        )
        job = self._queue(db_session, artifact)

        assert self._until(client, auth_headers, job) is None

    @pytest.mark.parametrize(
        "fields",
        [
            pytest.param({"target_group": None}, id="any-group"),
            pytest.param({"target_group": "Empty"}, id="group-without-printers"),
            pytest.param(
                {"hold_reason": RestoreHoldReason.RESTORED}, id="held-by-a-person"
            ),
            pytest.param(
                {
                    "start_mode": StartMode.AT_TIME,
                    "scheduled_start_at": utcnow() + timedelta(days=1),
                },
                id="scheduled-for-later",
            ),
        ],
    )
    def test_a_job_that_waits_for_something_else_has_no_hour(
        self, client, auth_headers, db_session, rack, artifact, fields
    ):
        job = self._queue(db_session, artifact, **fields)

        assert self._until(client, auth_headers, job) is None

    def test_a_reader_without_the_whole_group_gets_no_hour(
        self, client, db_session, rack, artifact
    ):
        member = build_user(db_session, "half-a-rack")
        grant_printer_role(db_session, member, rack[0], PrinterRole.VIEW)
        job = self._queue(db_session, artifact)

        context = queue_context.for_jobs(db_session, member, [job])

        assert context[stored_id(job)]["waits_for_maintenance_until"] is None

    def test_a_reader_of_the_whole_group_gets_the_hour(
        self, client, db_session, now, rack, artifact
    ):
        member = build_user(db_session, "whole-rack")
        for printer in rack:
            grant_printer_role(db_session, member, printer, PrinterRole.VIEW)
        job = self._queue(db_session, artifact)

        context = queue_context.for_jobs(db_session, member, [job])

        assert context[stored_id(job)]["waits_for_maintenance_until"] == ensure_utc(
            now + timedelta(minutes=90)
        )

    def test_reads_as_many_statements_for_twenty_jobs_as_for_one(
        self, client, auth_headers, db_session, sql_statements, rack
    ):
        def queue_one() -> None:
            self._queue(db_session, a_gcode_artifact(db_session, dispatchable=True))

        def statements() -> int:
            _listed(client, auth_headers)
            with sql_statements.recording():
                rows = _listed(client, auth_headers)
            assert all(row["waits_for_maintenance_until"] for row in rows.values())
            return sql_statements.count

        queue_one()
        one = statements()
        for _ in range(19):
            queue_one()

        assert statements() == one


class TestEarlierAttempts:
    @pytest.fixture
    def farm(self, db_session):
        return [
            build_printer(
                db_session, name=name, group="F31-B", status=PrinterStatus.READY
            )
            for name in ("P2S", "H2S", "A2L")
        ]

    @pytest.fixture
    def queued(self, client, auth_headers, db_session, farm):
        response = client.post(
            QUEUE,
            headers=auth_headers,
            json={
                "file_id": a_gcode_artifact(db_session, dispatchable=True).id,
                "strategy": "least_busy",
                "target_group": "F31-B",
            },
        )
        assert response.status_code == 201, response.text
        return response.json()["id"]

    def test_each_retry_keeps_where_the_last_start_was_refused(
        self, client, auth_headers, db_session, farm, queued
    ):
        first, second, _ = farm
        _refuse(db_session, queued, first, "bambu_command_not_accepted")
        _retry(client, auth_headers, queued)
        _refuse(db_session, queued, second, "provider_error")

        retried = _retry(client, auth_headers, queued)

        shown = [
            (row["printer_id"], row["printer_name"], row["error"])
            for row in retried["earlier_attempts"]
        ]
        assert shown == [
            (first.id, "P2S", "bambu_command_not_accepted"),
            (second.id, "H2S", "provider_error"),
        ]
        assert all(row["failed_at"] for row in retried["earlier_attempts"])
        assert (
            _listed(client, auth_headers)[queued]["earlier_attempts"]
            == (retried["earlier_attempts"])
        )

    def test_an_execution_that_failed_is_listed_once(
        self, client, auth_headers, db_session, farm, queued
    ):
        job = db_session.get_one(PrintJob, queued)
        job.started_at = utcnow() - timedelta(hours=1)
        db_session.commit()
        _refuse(db_session, queued, farm[0], "provider_error")

        retried = _retry(client, auth_headers, queued)

        assert [
            (row["printer_name"], row["error"]) for row in retried["earlier_attempts"]
        ] == [("P2S", "provider_error")]

    def test_a_print_its_printer_went_on_with_did_not_fail_there(
        self, client, auth_headers, db_session, farm, queued
    ):
        job = db_session.get_one(PrintJob, queued)
        job.started_at = utcnow() - timedelta(hours=1)
        db_session.commit()
        _refuse(db_session, queued, farm[0], "provider_error")
        production_attempts.retire_for_resumption(
            db_session,
            db_session.get_one(PrintJob, queued),
            dict.fromkeys(attempt_shares.Counter),
        )
        db_session.commit()

        assert _listed(client, auth_headers)[queued]["earlier_attempts"] == []

    def test_a_new_destination_keeps_the_earlier_ones(
        self, client, auth_headers, db_session, farm, queued
    ):
        _refuse(db_session, queued, farm[0], "provider_error")
        _retry(client, auth_headers, queued)

        moved = client.patch(
            f"{QUEUE}/{queued}",
            headers=auth_headers,
            json={"strategy": "manual", "printer_id": farm[2].id},
        )

        assert moved.status_code == 200, moved.text
        assert moved.json()["printer_id"] == farm[2].id
        assert [row["printer_name"] for row in moved.json()["earlier_attempts"]] == [
            "P2S"
        ]

    def test_a_printer_the_reader_cannot_see_stays_out(
        self,
        client,
        auth_headers,
        db_session,
        farm,
        queued,
    ):
        for printer in farm[:2]:
            _refuse(db_session, queued, printer, "provider_error")
            _retry(client, auth_headers, queued)
        job = db_session.get_one(PrintJob, queued, populate_existing=True)
        job.printer_id = farm[1].id
        db_session.commit()
        member = build_user(db_session, "one-printer")
        grant_printer_role(db_session, member, farm[1], PrinterRole.VIEW)

        listed = _listed(client, bearer(member))

        assert [row["printer_name"] for row in listed[queued]["earlier_attempts"]] == [
            "H2S"
        ]

    def test_printer_history_tells_the_earlier_attempts(
        self, client, auth_headers, db_session, farm, queued
    ):
        _refuse(db_session, queued, farm[0], "provider_error")
        _retry(client, auth_headers, queued)
        _refuse(db_session, queued, farm[1], "provider_error")

        history = client.get(
            f"/api/v1/printers/{farm[1].id}/jobs", headers=auth_headers
        )

        assert history.status_code == 200, history.text
        (row,) = history.json()
        assert [past["printer_name"] for past in row["earlier_attempts"]] == ["P2S"]

    def test_a_refused_retry_records_nothing(
        self, client, auth_headers, db_session, farm, queued
    ):
        _refuse(db_session, queued, farm[0], "provider_error")
        job = db_session.get_one(PrintJob, queued)
        job.operator_gate_state = OperatorGateState.PENDING
        db_session.commit()

        response = client.post(f"{QUEUE}/{queued}/retry", headers=auth_headers)

        assert response.status_code == 409, response.text
        assert _listed(client, auth_headers)[queued]["earlier_attempts"] == []


class TestReadWork:
    def test_reads_as_many_statements_for_twenty_jobs_as_for_one(
        self, client, auth_headers, db_session, sql_statements
    ):
        printer = build_printer(db_session, status=PrinterStatus.READY)
        build_printer_maintenance_window(db_session, printer)
        artifact = a_gcode_artifact(db_session, dispatchable=True)

        def add_retried() -> None:
            job = build_print_job(db_session, artifact, printer=printer)
            _refuse(db_session, stored_id(job), printer, "provider_error")
            _retry(client, auth_headers, stored_id(job))

        def statements() -> int:
            _listed(client, auth_headers)
            with sql_statements.recording():
                rows = _listed(client, auth_headers)
            assert all(len(row["earlier_attempts"]) == 1 for row in rows.values())
            return sql_statements.count

        add_retried()
        one = statements()
        for _ in range(19):
            add_retried()

        assert statements() == one
