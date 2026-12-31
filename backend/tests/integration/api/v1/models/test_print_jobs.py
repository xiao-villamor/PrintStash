"""A model's print history: what was printed, where, and how it went.

Print history is what turns a library into a record of what actually works, so the two
things it must get right are attribution and arithmetic. A job can name a printer
PrintStash knows (and is then linked to it, so retiring that printer keeps the history) or
a printer it does not — someone's garage machine typed in by hand — and both are valid;
what is not valid is a job with no printer at all, because an unattributed print says
nothing.

The per-artifact outcome summary is the arithmetic: a success rate over the jobs that
finished, an average duration, and a **zero** for a mesh that was never printed rather
than an absent row. Asking about a file that is not there is a 404, not a silent gap in
the comparison.
"""

from __future__ import annotations

from datetime import datetime

import pytest
from fastapi.testclient import TestClient
from sqlmodel import Session, select

from app.core.time import utcnow
from app.db.models import (
    DesignVersion,
    FileType,
    Metadata,
    Model,
    Printer,
    PrinterFile,
    PrinterProvider,
    PrintJobState,
    ProductionAttempt,
)
from tests.factories import (
    a_gcode_artifact,
    build_design_version,
    build_filament_profile,
    build_print_job,
    build_printer,
    build_printer_file,
)


@pytest.fixture
def model(make_model) -> Model:
    return make_model("Bracket")


@pytest.fixture
def printer(db_session: Session) -> Printer:
    row = build_printer(db_session, name="Ender", moonraker_url="http://10.0.0.1:7125")
    return row


class TestModelPrinterFiles:
    def test_lists_the_printers_holding_a_revision(
        self,
        client: TestClient,
        db_session: Session,
        auth_headers,
        model: Model,
        make_file,
        printer: Printer,
    ) -> None:
        row = make_file(model)
        db_session.add(
            PrinterFile(
                printer_id=printer.id,
                file_id=row.id,
                remote_filename="file-1.gcode",
                matched_by="upload_history",
            )
        )
        db_session.commit()

        response = client.get(
            f"/api/v1/models/{model.id}/printer-files", headers=auth_headers
        )

        assert response.status_code == 200, response.text
        listed = response.json()[0]
        assert listed["file_id"] == row.id
        assert listed["printer_name"] == "Ender"
        assert listed["matched_by"] == "upload_history"

    def test_orders_only_linked_files_by_printer_then_name(
        self, client, auth_headers, db_session, model, make_file
    ):
        revision = make_file(model)
        second = build_printer(db_session, name="Second")
        first = build_printer(db_session, name="First")
        build_printer_file(db_session, second, file=revision, remote_filename="a.gcode")
        build_printer_file(db_session, first, file=revision, remote_filename="c.gcode")
        build_printer_file(db_session, first, remote_filename="a.gcode")
        build_printer_file(db_session, first, file=revision, remote_filename="b.gcode")

        response = client.get(
            f"/api/v1/models/{model.id}/printer-files", headers=auth_headers
        )

        assert response.status_code == 200, response.text
        assert [
            (row["printer_id"], row["remote_filename"]) for row in response.json()
        ] == [
            (first.id, "b.gcode"),
            (first.id, "c.gcode"),
            (second.id, "a.gcode"),
        ]

    def test_breaks_equal_display_names_by_inventory_id(
        self, client, auth_headers, db_session, model, make_file
    ):
        revision = make_file(model)
        first = build_printer(db_session, name="Twin")
        second = build_printer(db_session, name="Twin")
        for printer, identity in [(first, 502), (second, 501)]:
            build_printer_file(
                db_session,
                printer,
                id=identity,
                file=revision,
                remote_filename="same.gcode",
            )

        response = client.get(
            f"/api/v1/models/{model.id}/printer-files", headers=auth_headers
        )

        assert response.status_code == 200, response.text
        assert [row["printer_id"] for row in response.json()] == [second.id, first.id]

    def test_says_a_revision_is_on_no_printer(
        self, client: TestClient, auth_headers, model: Model, make_file
    ) -> None:
        make_file(model)

        response = client.get(
            f"/api/v1/models/{model.id}/printer-files", headers=auth_headers
        )

        assert response.json() == []

    def test_rejects_an_unauthenticated_caller(
        self, client: TestClient, model: Model
    ) -> None:
        assert client.get(f"/api/v1/models/{model.id}/printer-files").status_code == 401


class TestListModelPrintJobs:
    def test_says_a_model_has_never_been_printed(
        self, client: TestClient, auth_headers, model: Model
    ) -> None:
        response = client.get(
            f"/api/v1/models/{model.id}/print-jobs", headers=auth_headers
        )

        assert response.status_code == 200, response.text
        assert response.json() == []

    def test_skips_profile_reads_for_an_empty_history(
        self, client, auth_headers, model, sql_statements
    ):
        with sql_statements.recording():
            response = client.get(
                f"/api/v1/models/{model.id}/print-jobs", headers=auth_headers
            )

        assert response.status_code == 200, response.text
        assert response.json() == []
        assert not any("filament_profiles" in q.sql for q in sql_statements.statements)

    def test_prices_jobs_with_the_synced_filament_profile(
        self, client, auth_headers, db_session, printer, model, make_file
    ):
        build_filament_profile(db_session, spoolman_filament_id=39, cost_per_kg=30.0)
        build_print_job(
            db_session,
            make_file(model),
            printer=printer,
            state=PrintJobState.COMPLETED,
            spool_filament_id=39,
            filament_used_g=50.0,
        )
        response = client.get(
            f"/api/v1/models/{model.id}/print-jobs", headers=auth_headers
        )

        assert response.status_code == 200, response.text
        [job] = response.json()
        assert job["filament_cost"] == 1.5

    def test_names_the_printer_each_job_ran_on(
        self,
        client: TestClient,
        db_session: Session,
        auth_headers,
        model: Model,
        make_file,
        printer: Printer,
    ) -> None:
        row = make_file(model)
        build_print_job(
            db_session,
            row,
            printer=printer,
            remote_filename="file-1.gcode",
            state=PrintJobState.COMPLETED,
        )

        response = client.get(
            f"/api/v1/models/{model.id}/print-jobs", headers=auth_headers
        )

        assert response.json()[0]["printer_name"] == "Ender"
        assert response.json()[0]["state"] == "completed"

    @pytest.mark.parametrize(
        ("job", "is_print"),
        [
            pytest.param({}, False, id="only-uploaded"),
            pytest.param({"state": PrintJobState.FAILED}, False, id="upload-failed"),
            pytest.param({"state": PrintJobState.CANCELLED}, False, id="never-sent"),
            pytest.param({"started_at": utcnow()}, True, id="printed"),
            pytest.param({"start_requested_at": utcnow()}, True, id="told-by-hand"),
            pytest.param(
                {"state": PrintJobState.FAILED, "start_requested_at": utcnow()},
                True,
                id="start-failed",
            ),
            pytest.param(
                {"provider_started_at": utcnow()}, True, id="printer-names-start"
            ),
            pytest.param({"progress": 1.0}, True, id="resolved-as-printed"),
            pytest.param({"source": "manual"}, True, id="recorded-by-hand"),
            pytest.param({"source": "external"}, True, id="seen-at-the-printer"),
        ],
    )
    def test_tells_a_sent_file_from_a_print(
        self,
        client: TestClient,
        db_session: Session,
        auth_headers: dict[str, str],
        job: dict,
        is_print: bool,
    ) -> None:
        artifact = a_gcode_artifact(db_session)
        build_print_job(
            db_session,
            artifact,
            printer=build_printer(db_session),
            **{
                "state": PrintJobState.COMPLETED,
                "start_requested_at": None,
                **job,
            },
        )

        history = client.get(
            f"/api/v1/models/{artifact.model_id}/print-jobs", headers=auth_headers
        )

        assert [row["is_print"] for row in history.json()] == [is_print]

    def test_carries_the_revision_the_job_printed(
        self,
        client: TestClient,
        db_session: Session,
        auth_headers,
        model: Model,
        make_file,
        printer: Printer,
    ) -> None:
        row = make_file(model)
        row.revision_label = "PETG baseline"
        db_session.add(row)
        build_print_job(
            db_session,
            row,
            printer=printer,
            remote_filename="file-1.gcode",
            state=PrintJobState.COMPLETED,
        )

        listed = client.get(
            f"/api/v1/models/{model.id}/print-jobs", headers=auth_headers
        ).json()[0]

        # "Which revision was this?" is the first question about a failed print.
        assert listed["revision_label"] == "PETG baseline"
        assert listed["gcode_revision_number"] == 1

    def test_numbers_the_revision_within_its_design_version(
        self,
        client: TestClient,
        db_session: Session,
        auth_headers,
        model: Model,
        make_file,
        printer: Printer,
    ) -> None:
        make_file(model, filename="v1.gcode")
        v1 = db_session.get(DesignVersion, model.active_design_version_id)
        v2 = build_design_version(db_session, model, parents=(v1,))
        row = make_file(model, filename="v2.gcode", design_version=v2)
        build_print_job(
            db_session,
            row,
            printer=printer,
            remote_filename="v2.gcode",
            state=PrintJobState.COMPLETED,
        )

        listed = client.get(
            f"/api/v1/models/{model.id}/print-jobs", headers=auth_headers
        ).json()[0]

        assert listed["gcode_revision_number"] == 1

    def test_carries_the_material_the_job_was_sliced_for(
        self,
        client: TestClient,
        db_session: Session,
        auth_headers,
        model: Model,
        make_file,
        printer: Printer,
    ) -> None:
        row = make_file(model)
        db_session.add(
            Metadata(file_id=row.id, slicer_name="OrcaSlicer", material_type="PETG")
        )
        build_print_job(
            db_session,
            row,
            printer=printer,
            remote_filename="file-1.gcode",
            state=PrintJobState.COMPLETED,
        )

        listed = client.get(
            f"/api/v1/models/{model.id}/print-jobs", headers=auth_headers
        ).json()[0]

        assert listed["material_type"] == "PETG"

    def test_rejects_an_unauthenticated_caller(
        self, client: TestClient, model: Model
    ) -> None:
        assert client.get(f"/api/v1/models/{model.id}/print-jobs").status_code == 401


class TestCreateManualPrintJob:
    @pytest.mark.parametrize(
        ("started_at", "finished_at"),
        [
            ("2025-01-02T00:15:00.123456+02:00", "2025-01-02T01:15:00.654321+02:00"),
            ("2025-01-01T22:15:00.123456", "2025-01-01T23:15:00.654321"),
        ],
    )
    def test_records_the_same_utc_times_as_the_attempt(
        self,
        client,
        auth_headers,
        db_session,
        model,
        make_file,
        printer,
        started_at,
        finished_at,
    ):
        url = f"/api/v1/models/{model.id}/print-jobs"
        response = client.post(
            url,
            headers=auth_headers,
            json={
                "printer_id": printer.id,
                "file_id": make_file(model).id,
                "started_at": started_at,
                "finished_at": finished_at,
            },
        )

        assert response.status_code == 200, response.text
        receipt = response.json()
        [saved] = client.get(url, headers=auth_headers).json()
        assert saved["id"] == receipt["id"]
        assert receipt["elapsed_known"] is saved["elapsed_known"] is True
        attempt = db_session.exec(
            select(ProductionAttempt).where(ProductionAttempt.job_id == receipt["id"])
        ).one()
        assert (
            receipt["started_at"]
            == saved["started_at"]
            == "2025-01-01T22:15:00.123456Z"
        )
        assert (
            receipt["finished_at"]
            == saved["finished_at"]
            == "2025-01-01T23:15:00.654321Z"
        )
        assert attempt.started_at == datetime(2025, 1, 1, 22, 15, 0, 123456)
        assert attempt.finished_at == datetime(2025, 1, 1, 23, 15, 0, 654321)

    @pytest.mark.parametrize("field", ["started_at", "finished_at"])
    def test_rejects_utc_overflow_without_writing(
        self, client, auth_headers, model, make_file, field
    ):
        url = f"/api/v1/models/{model.id}/print-jobs"
        response = client.post(
            url,
            headers=auth_headers,
            json={
                "printer_name": "Garage Prusa",
                "file_id": make_file(model).id,
                field: "9999-12-31T23:59:59-02:00",
            },
        )

        assert response.status_code == 422, response.text
        assert client.get(url, headers=auth_headers).json() == []

    def test_links_a_job_to_a_printer_the_library_knows(
        self,
        client: TestClient,
        auth_headers,
        model: Model,
        make_file,
        printer: Printer,
    ) -> None:
        row = make_file(model)

        response = client.post(
            f"/api/v1/models/{model.id}/print-jobs",
            headers=auth_headers,
            json={"file_id": row.id, "printer_id": printer.id},
        )

        assert response.status_code == 200, response.text
        assert response.json()["printer_id"] == printer.id
        assert response.json()["printer_name"] == "Ender"

    def test_accepts_a_printer_the_library_does_not_know(
        self, client: TestClient, auth_headers, model: Model, make_file
    ) -> None:
        row = make_file(model)

        response = client.post(
            f"/api/v1/models/{model.id}/print-jobs",
            headers=auth_headers,
            json={
                "printer_name": "Garage Prusa",
                "file_id": row.id,
                "state": "completed",
            },
        )

        # Someone's garage machine is still a printer worth recording.
        assert response.status_code == 200, response.text
        assert response.json()["printer_id"] is None
        assert response.json()["printer_name"] == "Garage Prusa"

    def test_shows_the_new_job_in_the_history(
        self, client: TestClient, auth_headers, model: Model, make_file
    ) -> None:
        row = make_file(model)
        client.post(
            f"/api/v1/models/{model.id}/print-jobs",
            headers=auth_headers,
            json={"printer_name": "Garage Prusa", "file_id": row.id},
        )

        listed = client.get(
            f"/api/v1/models/{model.id}/print-jobs", headers=auth_headers
        ).json()

        assert listed[0]["printer_name"] == "Garage Prusa"

    def test_refuses_a_job_with_no_printer_at_all(
        self, client: TestClient, auth_headers, model: Model, make_file
    ) -> None:
        row = make_file(model)

        response = client.post(
            f"/api/v1/models/{model.id}/print-jobs",
            headers=auth_headers,
            json={"file_id": row.id, "printer_name": "   "},
        )

        # An unattributed print says nothing about what works.
        assert response.status_code == 422, response.text
        assert response.json()["detail"]["code"] == "printer_required"

    def test_refuses_a_state_it_does_not_recognise(
        self, client: TestClient, auth_headers, model: Model, make_file
    ) -> None:
        row = make_file(model)

        response = client.post(
            f"/api/v1/models/{model.id}/print-jobs",
            headers=auth_headers,
            json={
                "file_id": row.id,
                "printer_name": "Bench",
                "state": "not_a_real_state",
            },
        )

        assert response.status_code == 422, response.text

    def test_refuses_a_file_that_does_not_exist(
        self, client: TestClient, auth_headers, model: Model
    ) -> None:
        response = client.post(
            f"/api/v1/models/{model.id}/print-jobs",
            headers=auth_headers,
            json={"file_id": 999999, "printer_name": "Bench"},
        )

        assert response.status_code == 404, response.text
        assert response.json()["detail"]["code"] == "file_not_found"

    def test_refuses_a_file_that_is_in_the_trash(
        self,
        client: TestClient,
        db_session: Session,
        auth_headers,
        model: Model,
        make_file,
    ) -> None:
        row = make_file(model)
        row.deleted_at = utcnow()
        db_session.add(row)
        db_session.commit()

        response = client.post(
            f"/api/v1/models/{model.id}/print-jobs",
            headers=auth_headers,
            json={"file_id": row.id, "printer_name": "Bench"},
        )

        assert response.status_code == 404, response.text
        assert response.json()["detail"]["code"] == "file_not_found"

    def test_refuses_a_printer_id_that_does_not_exist(
        self, client: TestClient, auth_headers, model: Model, make_file
    ) -> None:
        row = make_file(model)

        response = client.post(
            f"/api/v1/models/{model.id}/print-jobs",
            headers=auth_headers,
            json={"file_id": row.id, "printer_id": 999999},
        )

        assert response.status_code == 404, response.text
        assert response.json()["detail"]["code"] == "printer_not_found"

    def test_rejects_an_unauthenticated_caller(
        self, client: TestClient, model: Model, make_file
    ) -> None:
        row = make_file(model)

        response = client.post(
            f"/api/v1/models/{model.id}/print-jobs",
            json={"file_id": row.id, "printer_name": "Bench"},
        )

        assert response.status_code == 401, response.text


class TestImportPrintJobsFromPrinter:
    @pytest.mark.parametrize("settlement_queued", [False, True], ids=["cold", "queued"])
    def test_audited_history_import_scales_by_report(
        self,
        client,
        db_session,
        auth_headers,
        make_model,
        make_printer,
        monkeypatch,
        sql_statements,
        settlement_queued,
    ):
        import httpx
        from sqlmodel import col

        from app.db.models import AuditLog, FileRevisionStatus, JobKind, PrintJob
        from app.modules.administration.audit import install_audit_listeners
        from app.modules.work.submission import forget_queued_passes, nudge
        from tests.factories import build_file

        install_audit_listeners()
        counts = []
        for size in (4, 32):
            # A queued settlement pass coalesces the next nudge. Compare
            # like queue states, counting the full submission path in both.
            forget_queued_passes()
            if settlement_queued:
                nudge(JobKind.PRINTING_SETTLE)
            model = make_model()
            printer = make_printer()
            files = [
                build_file(
                    db_session,
                    model,
                    filename=f"RÉVISION-{i}.gcode",
                    file_type=FileType.GCODE,
                    status=FileRevisionStatus.FAILED
                    if i % 4 == 2
                    else FileRevisionStatus.NEEDS_TEST,
                    metadata={
                        "material_type": "PLA",
                        "filament_weight_g": 8.0,
                        "filament_cost": 2.5,
                    },
                )
                for i in range(size)
            ]
            history = [
                {
                    "filename": file.original_filename.lower(),
                    "status": "cancelled" if i % 4 == 3 else "completed",
                    "start_time": 1_700_000_000.0 + i * 1000,
                    "end_time": 1_700_000_500.0 + i * 1000,
                }
                for i, file in enumerate(files)
            ]
            history += [
                history[0],
                {
                    "filename": "unmatched.gcode",
                    "status": "completed",
                    "start_time": 1_600_000_000.0,
                },
            ]

            jobs = {"result": {"jobs": history}}

            class MoonrakerHistory:
                async def request(self, _method, url, *, _jobs=jobs, **_kwargs):
                    if url.endswith("/server/history/totals"):
                        return httpx.Response(200, json={"result": {}})
                    return httpx.Response(200, json=_jobs)

            monkeypatch.setattr(
                "app.modules.printing.moonraker.get_http_client", MoonrakerHistory
            )
            url = f"/api/v1/models/{model.id}/print-jobs/import-printer/{printer.id}"
            per_size = []
            for first in (True, False):
                with sql_statements.recording():
                    response = client.post(url, headers=auth_headers)
                assert response.status_code == 200, response.text
                # Oldest first: the repeated first run follows it, and a run
                # of a file outside the Model is not reported.
                assert [r["imported"] for r in response.json()] == [first, False] + [
                    first
                ] * (size - 1)
                per_size.append(sql_statements.count)
            db_session.expire_all()
            jobs = db_session.exec(
                select(PrintJob)
                .where(PrintJob.model_id == model.id)
                .order_by(col(PrintJob.id))
            ).all()
            assert [j.cost for j in jobs] == [
                None if i % 4 == 3 else 2.5 for i in range(size)
            ]
            assert [f.revision_status for f in files] == [
                FileRevisionStatus.FAILED
                if i % 4 == 2
                else FileRevisionStatus.NEEDS_TEST
                for i in range(size)
            ]
            created = db_session.exec(
                select(AuditLog).where(
                    AuditLog.resource_type == "print_jobs",
                    AuditLog.action == "create",
                    col(AuditLog.resource_id).in_([j.id for j in jobs]),
                )
            ).all()
            assert {r.resource_id for r in created} == {j.id for j in jobs}
            assert all(r.actor_id is not None for r in created)
            counts.append(per_size)
        assert counts[0] == counts[1], counts

    def test_refuses_a_printer_with_no_address_to_ask(
        self, client: TestClient, db_session: Session, auth_headers, model: Model
    ) -> None:
        # Explicitly addressless: `build_printer` fills in the provider's
        # connection details, so the omission has to be stated or the endpoint
        # gets a reachable printer and this row asserts nothing.
        printer = build_printer(db_session, name="No URL", moonraker_url="")

        response = client.post(
            f"/api/v1/models/{model.id}/print-jobs/import-printer/{printer.id}",
            headers=auth_headers,
        )

        assert response.status_code == 400, response.text
        assert response.json()["detail"]["code"] == "printer_no_url"

    def test_refuses_a_printer_that_keeps_no_history(
        self, client: TestClient, db_session: Session, auth_headers, model: Model
    ) -> None:
        printer = build_printer(
            db_session, name="Prusa", provider=PrinterProvider.PRUSALINK
        )

        response = client.post(
            f"/api/v1/models/{model.id}/print-jobs/import-printer/{printer.id}",
            headers=auth_headers,
        )

        assert response.status_code == 400, response.text
        assert response.json()["detail"]["code"] == "printer_history_unsupported"

    def test_refuses_a_printer_that_does_not_exist(
        self, client: TestClient, auth_headers, model: Model
    ) -> None:
        response = client.post(
            f"/api/v1/models/{model.id}/print-jobs/import-printer/999999",
            headers=auth_headers,
        )

        assert response.status_code == 404, response.text
        assert response.json()["detail"]["code"] == "printer_not_found"

    def test_reports_a_printer_it_cannot_reach(
        self,
        client: TestClient,
        auth_headers,
        model: Model,
        printer: Printer,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        import httpx

        class Refused:
            async def request(self, method: str, url: str, **_kwargs: object):
                raise httpx.ConnectError("refused", request=httpx.Request(method, url))

        monkeypatch.setattr("app.modules.printing.moonraker.get_http_client", Refused)

        response = client.post(
            f"/api/v1/models/{model.id}/print-jobs/import-printer/{printer.id}",
            headers=auth_headers,
        )

        # 502, not 500: the fault is the printer's, and a retry may work.
        assert response.status_code == 502, response.text
        assert response.json()["detail"]["code"] == "printer_unreachable"

    def test_rejects_an_unauthenticated_caller(
        self, client: TestClient, model: Model, printer: Printer
    ) -> None:
        response = client.post(
            f"/api/v1/models/{model.id}/print-jobs/import-printer/{printer.id}"
        )

        assert response.status_code == 401, response.text


class TestArtifactOutcomes:
    def test_summarizes_how_a_revision_has_printed(
        self,
        client: TestClient,
        db_session: Session,
        auth_headers,
        model: Model,
        make_file,
    ) -> None:
        gcode = make_file(model)
        build_print_job(
            db_session,
            gcode,
            state=PrintJobState.COMPLETED,
            source="manual",
            actual_duration_s=100,
            filament_g_effective=12.5,
            cost=1.25,
        )
        build_print_job(
            db_session,
            gcode,
            state=PrintJobState.FAILED,
            source="manual",
            actual_duration_s=50,
        )

        response = client.get(
            f"/api/v1/models/{model.id}/artifact-outcomes?file_id={gcode.id}",
            headers=auth_headers,
        )

        assert response.status_code == 200, response.text
        row = response.json()[0]
        assert row["completed_count"] == 1
        assert row["failed_count"] == 1
        assert row["success_rate"] == 0.5
        assert row["average_duration_s"] == 75

    def test_reports_zero_for_a_file_that_was_never_printed(
        self, client: TestClient, auth_headers, model: Model, make_file
    ) -> None:
        mesh = make_file(model, file_type=FileType.STL)

        response = client.get(
            f"/api/v1/models/{model.id}/artifact-outcomes?file_id={mesh.id}",
            headers=auth_headers,
        )

        # A zero row and an absent row read very differently in a comparison.
        assert response.json()[0]["print_count"] == 0

    def test_compares_several_files_in_one_answer(
        self, client: TestClient, auth_headers, model: Model, make_file
    ) -> None:
        mesh = make_file(model, file_type=FileType.STL)
        gcode = make_file(model)

        response = client.get(
            f"/api/v1/models/{model.id}/artifact-outcomes"
            f"?file_id={mesh.id}&file_id={gcode.id}",
            headers=auth_headers,
        )

        assert {row["file_id"] for row in response.json()} == {mesh.id, gcode.id}

    def test_refuses_when_any_named_file_does_not_exist(
        self, client: TestClient, auth_headers, model: Model, make_file
    ) -> None:
        real = make_file(model, file_type=FileType.STL)

        response = client.get(
            f"/api/v1/models/{model.id}/artifact-outcomes"
            f"?file_id={real.id}&file_id=999999",
            headers=auth_headers,
        )

        # A silent gap would read as "that revision has never been printed".
        assert response.status_code == 404, response.text
        assert response.json()["detail"] == "file_not_found"

    def test_rejects_an_unauthenticated_caller(
        self, client: TestClient, model: Model, make_file
    ) -> None:
        row = make_file(model)

        response = client.get(
            f"/api/v1/models/{model.id}/artifact-outcomes?file_id={row.id}"
        )

        assert response.status_code == 401, response.text


class TestRecordedFault:
    """A maker's code reads in the words of the printer page, not as a number."""

    @pytest.mark.parametrize(
        ("provider", "source", "error", "fault"),
        [
            pytest.param(
                PrinterProvider.BAMBU_LAN,
                "vault",
                str(0x07008011),
                {"code": "0700_8011", "part": "ams", "cause": "filament_runout"},
                id="bambu-known-cause",
            ),
            pytest.param(
                PrinterProvider.BAMBU_LAN,
                "vault",
                str(0x03008003),
                {"code": "0300_8003", "part": "motion", "cause": None},
                id="bambu-known-part",
            ),
            pytest.param(
                PrinterProvider.ELEGOO_CENTAURI,
                "external",
                "1",
                {"code": "1", "part": None, "cause": "file_damaged"},
                id="elegoo",
            ),
            pytest.param(
                PrinterProvider.BAMBU_LAN,
                "vault",
                "provider_job_disappeared",
                None,
                id="our-own-code",
            ),
            pytest.param(
                PrinterProvider.BAMBU_LAN, "vault", None, None, id="no-reason"
            ),
            pytest.param(
                PrinterProvider.BAMBU_LAN,
                "manual",
                str(0x07008011),
                None,
                id="written-by-a-person",
            ),
            pytest.param(
                PrinterProvider.MOONRAKER,
                "vault",
                str(0x07008011),
                None,
                id="maker-without-codes",
            ),
        ],
    )
    def test_reads_the_code_of_a_failed_print(
        self,
        client,
        auth_headers,
        db_session,
        make_printer,
        make_file,
        model,
        provider,
        source,
        error,
        fault,
    ):
        build_print_job(
            db_session,
            make_file(model),
            printer=make_printer(provider=provider),
            state=PrintJobState.FAILED,
            source=source,
            error=error,
        )

        [job] = client.get(
            f"/api/v1/models/{model.id}/print-jobs", headers=auth_headers
        ).json()

        assert (job["error"], job["fault"]) == (error, fault)
