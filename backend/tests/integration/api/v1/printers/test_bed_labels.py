"""The label on a printer: what it opens, and for whom.

Whoever stands at the machine scans it, says how the print came out and that the bed is
clear, and the queue goes on. The label alone may be the permission, so it must open that
one printer, show little, change nothing but the bed and the verdict, and stop working at
once when an administrator replaces it. An administrator may also ask for an account: the
printed label then opens nothing for anybody who could not release that bed anyway.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import delete, update
from sqlmodel import Session, select

from app.core.time import ensure_utc, utcnow
from app.db.models import (
    AuditLog,
    BedLabelAccess,
    CollectionRole,
    File,
    JobKind,
    Model,
    OperatorGateState,
    Printer,
    PrinterBedLabel,
    PrinterPermission,
    PrinterRole,
    PrinterStatus,
    PrintJob,
    PrintJobState,
    PrintPhotoKind,
    PrintReview,
    PrintVerdict,
    RestoreHoldReason,
    User,
)
from app.db.session import get_session_factory
from app.db.transactions import begin_write
from app.modules.printing import bed_labels
from app.modules.storage.storage_backend.runtime import get_backend
from app.modules.work.sources import idle_mark, mark_idle
from tests.factories import (
    a_gcode_artifact,
    build_print_job,
    build_printer,
    build_printer_maintenance_window,
    build_stored_print_photo,
    build_user,
)

from ._helpers import grant_printer, user_headers

TOKEN = "label-of-the-bench"
BED = f"/api/v1/bed-labels/{TOKEN}"
CLEAR = f"{BED}/clear"
PENDING = OperatorGateState.PENDING
OPEN = {"access": "label"}
ACCOUNT = {"access": "account"}


@pytest.fixture
def printer(db_session: Session, make_printer_bed_label) -> Printer:
    printer = build_printer(
        db_session,
        name="Bench",
        moonraker_url="http://bench.local",
        api_key="printer-secret",
        operator_release_required=True,
    )
    make_printer_bed_label(printer, token=TOKEN)
    return printer


@pytest.fixture
def ended(db_session: Session, printer: Printer, artifact: File) -> PrintJob:
    return build_print_job(
        db_session,
        artifact,
        printer=printer,
        remote_filename="bracket.gcode",
        state=PrintJobState.COMPLETED,
        started_at=utcnow(),
        finished_at=utcnow(),
        operator_gate_state=PENDING,
    )


@pytest.fixture
def artifact(db_session: Session) -> File:
    return a_gcode_artifact(db_session)


@pytest.fixture
def operator(db_session: Session) -> User:
    return build_user(db_session, "operator")


def _queue_sleeps() -> bool:
    until = idle_mark(JobKind.PRINTING_DISPATCH)
    return until is not None and ensure_utc(until) > ensure_utc(utcnow())


def _label(printer: Printer) -> str:
    return f"/api/v1/printers/{printer.id}/bed-label"


def _bed(client: TestClient) -> dict[str, Any]:
    response = client.get(BED)
    assert response.status_code == 200, response.text
    return response.json()


def _clear(client: TestClient, *prints: PrintJob, **fields: Any):
    return client.post(
        CLEAR, json={"prints": [{"id": job.id, **fields} for job in prints]}
    )


class TestReadBed:
    def test_shows_the_print_on_the_bed_before_the_next_one(
        self,
        client: TestClient,
        db_session: Session,
        printer: Printer,
        ended: PrintJob,
        artifact: File,
    ) -> None:
        following = build_print_job(
            db_session, artifact, printer=printer, remote_filename="hinge.gcode"
        )

        bed = _bed(client)

        assert bed["printer_name"] == "Bench"
        assert bed["prints"] == [
            {
                "id": ended.id,
                "name": "bracket.gcode",
                "ended": "completed",
                "finished_at": bed["prints"][0]["finished_at"],
                "has_image": False,
                "has_finish_photo": False,
                "can_judge": True,
            }
        ]
        assert bed["next_print"]["id"] == following.id
        assert bed["next_print"]["name"] == "hinge.gcode"

    def test_shows_nothing_else_about_the_printer(
        self, client: TestClient, printer: Printer, ended: PrintJob
    ) -> None:
        response = client.get(BED)

        assert set(response.json()) == {
            "printer_name",
            "status",
            "waits_for_release",
            "has_current_print",
            "current_name",
            "remaining_minutes",
            "paused_queue",
            "maintenance",
            "prints",
            "next_print",
        }
        for private in ("bench.local", "printer-secret", TOKEN):
            assert private not in response.text
        assert "no-store" in response.headers["Cache-Control"]

    @pytest.mark.parametrize(
        ("state", "error", "said"),
        [
            (PrintJobState.CANCELLED, None, "cancelled"),
            (PrintJobState.FAILED, "http://bench.local refused", "failed"),
            (PrintJobState.FAILED, "provider_job_disappeared", "unknown"),
            (PrintJobState.FAILED, "dispatch_outcome_unknown", "unknown"),
            (PrintJobState.FAILED, "print_end_unexplained", "unknown"),
        ],
    )
    def test_says_how_a_print_ended_without_its_error_text(
        self,
        client: TestClient,
        db_session: Session,
        ended: PrintJob,
        state: PrintJobState,
        error: str | None,
        said: str,
    ) -> None:
        ended.state, ended.error = state, error
        db_session.add(ended)
        db_session.commit()

        response = client.get(BED)

        assert response.json()["prints"][0]["ended"] == said
        assert "bench.local" not in response.text

    @pytest.mark.parametrize("shown", ["paused_queue", "maintenance"])
    def test_says_what_keeps_the_next_print_waiting(
        self, client: TestClient, db_session: Session, printer: Printer, shown: str
    ) -> None:
        assert _bed(client)[shown] is False
        if shown == "paused_queue":
            printer.drain_mode = True
            db_session.add(printer)
            db_session.commit()
        else:
            build_printer_maintenance_window(db_session, printer)

        assert _bed(client)[shown] is True

    def test_leaves_the_label_out_of_the_log(
        self, client: TestClient, printer: Printer, caplog: pytest.LogCaptureFixture
    ) -> None:
        caplog.set_level(logging.INFO)

        client.get(BED)

        assert "/api/v1/bed-labels/[token]" in caplog.text
        assert TOKEN not in caplog.text

    def test_leaves_the_label_out_of_the_log_of_a_failure(
        self,
        app: FastAPI,
        printer: Printer,
        caplog: pytest.LogCaptureFixture,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        def broken(*_: object) -> None:
            raise RuntimeError("broken")

        monkeypatch.setattr(bed_labels, "describe", broken)

        response = TestClient(app, raise_server_exceptions=False).get(BED)

        assert response.status_code == 500
        assert "unhandled request error" in caplog.text
        assert TOKEN not in caplog.text

    def test_leaves_out_the_prints_of_other_printers(
        self, client: TestClient, db_session: Session, printer: Printer, artifact: File
    ) -> None:
        other = build_printer(db_session, name="Other", moonraker_url="http://other")
        for state, gate in (
            (PrintJobState.COMPLETED, PENDING),
            (PrintJobState.QUEUED, OperatorGateState.NOT_REQUIRED),
        ):
            build_print_job(
                db_session,
                artifact,
                printer=other,
                state=state,
                operator_gate_state=gate,
            )

        bed = _bed(client)

        assert (bed["prints"], bed["next_print"]) == ([], None)

    def test_a_removed_printer_reads_like_a_wrong_label(
        self, client: TestClient, db_session: Session, printer: Printer
    ) -> None:
        printer.deleted_at = utcnow()
        db_session.add(printer)
        db_session.commit()

        removed = client.get(BED)
        wrong = client.get("/api/v1/bed-labels/nobody-made-this")

        assert (removed.status_code, removed.json()) == (404, wrong.json())
        assert wrong.status_code == 404

    def test_the_label_opens_nothing_else(
        self, client: TestClient, printer: Printer
    ) -> None:
        by = {"Authorization": f"Bearer {TOKEN}"}

        for path in (f"/printers/{printer.id}", "/fleet/queue", "/models/browse"):
            assert client.get(f"/api/v1{path}", headers=by).status_code == 401


class TestClearBed:
    def test_lets_the_queue_go_on(
        self,
        client: TestClient,
        db_session: Session,
        ended: PrintJob,
    ) -> None:
        mark_idle(JobKind.PRINTING_DISPATCH, seconds=30)

        response = _clear(client, ended)

        assert response.json() == {"confirmed": True}
        db_session.refresh(ended)
        assert ended.operator_gate_state is OperatorGateState.RELEASED
        assert ended.operator_decided_at is not None
        assert ended.operator_decided_by is None
        assert not _queue_sleeps()
        assert _bed(client)["prints"] == []

    def test_leaves_a_trace_that_names_the_printer(
        self, client: TestClient, db_session: Session, printer: Printer, ended: PrintJob
    ) -> None:
        _clear(client, ended)

        [entry] = db_session.exec(
            select(AuditLog).where(AuditLog.action == "printer.bed_cleared_from_label")
        ).all()
        assert (entry.resource_id, entry.actor_id) == (printer.id, None)

    @pytest.mark.parametrize("verdict", list(PrintVerdict))
    def test_keeps_how_the_print_came_out(
        self,
        client: TestClient,
        db_session: Session,
        ended: PrintJob,
        verdict: PrintVerdict,
    ) -> None:
        _clear(client, ended, verdict=verdict.value)

        review = db_session.get_one(PrintReview, ended.id)
        assert (review.verdict, review.reviewed_by) == (verdict, None)

    def test_never_replaces_what_somebody_with_an_account_said(
        self, client: TestClient, db_session: Session, ended: PrintJob, operator: User
    ) -> None:
        db_session.add(
            PrintReview(
                job_id=ended.id, verdict=PrintVerdict.BAD, reviewed_by=operator.id
            )
        )
        db_session.commit()
        assert _bed(client)["prints"][0]["can_judge"] is False

        response = _clear(client, ended, verdict="good")

        assert response.json() == {"confirmed": True}
        review = db_session.get_one(PrintReview, ended.id)
        assert (review.verdict, review.reviewed_by) == (PrintVerdict.BAD, operator.id)

    def test_leaves_the_verdict_of_a_build_to_its_pieces(
        self,
        client: TestClient,
        db_session: Session,
        ended: PrintJob,
        make_multipart_build,
        make_multipart_model,
        make_multipart_build_part,
        make_multipart_build_attempt,
    ) -> None:
        build = make_multipart_build(make_multipart_model())
        part = make_multipart_build_part(
            build, db_session.get_one(Model, ended.model_id)
        )
        make_multipart_build_attempt(part, ended)
        assert _bed(client)["prints"][0]["can_judge"] is False

        assert _clear(client, ended, verdict="bad").json() == {"confirmed": True}
        assert db_session.get(PrintReview, ended.id) is None

    def test_an_account_that_may_not_print_there_leaves_no_name(
        self, client: TestClient, db_session: Session, ended: PrintJob
    ) -> None:
        headers = user_headers(db_session, "passer-by")

        response = client.post(
            CLEAR, headers=headers, json={"prints": [{"id": ended.id}]}
        )

        assert response.json() == {"confirmed": True}
        db_session.refresh(ended)
        assert ended.operator_decided_by is None
        passer_by = db_session.exec(
            select(User.id).where(User.username == "passer-by")
        ).one()
        actors = db_session.exec(select(AuditLog.actor_id)).all()
        assert passer_by not in actors

    def test_a_second_phone_is_told_that_it_was_not_the_one(
        self, client: TestClient, ended: PrintJob
    ) -> None:
        _clear(client, ended)
        mark_idle(JobKind.PRINTING_DISPATCH, seconds=30)

        assert _clear(client, ended).json() == {"confirmed": False}
        assert _queue_sleeps()

    def test_a_print_that_ended_since_still_waits(
        self,
        client: TestClient,
        db_session: Session,
        printer: Printer,
        ended: PrintJob,
        artifact: File,
    ) -> None:
        newer = build_print_job(
            db_session,
            artifact,
            printer=printer,
            state=PrintJobState.COMPLETED,
            operator_gate_state=PENDING,
        )

        _clear(client, ended)

        assert [job["id"] for job in _bed(client)["prints"]] == [newer.id]

    def test_never_releases_a_print_of_another_printer(
        self, client: TestClient, db_session: Session, printer: Printer, artifact: File
    ) -> None:
        other = build_printer(db_session, name="Other", moonraker_url="http://other")
        elsewhere = build_print_job(
            db_session,
            artifact,
            printer=other,
            state=PrintJobState.COMPLETED,
            operator_gate_state=PENDING,
        )

        response = _clear(client, elsewhere, verdict="bad")

        assert response.json() == {"confirmed": False}
        db_session.refresh(elsewhere)
        assert elsewhere.operator_gate_state is PENDING
        assert db_session.get(PrintReview, elsewhere.id) is None

    def test_never_lifts_the_hold_of_a_restored_print(
        self, client: TestClient, db_session: Session, printer: Printer, artifact: File
    ) -> None:
        restored = build_print_job(
            db_session,
            artifact,
            printer=printer,
            hold_reason=RestoreHoldReason.RESTORED,
        )

        assert _clear(client, restored).json() == {"confirmed": False}
        db_session.refresh(restored)
        assert restored.hold_reason is RestoreHoldReason.RESTORED

    @pytest.mark.parametrize(
        "body",
        [
            {},
            {"prints": []},
            {"prints": [{"id": 0}]},
            {"prints": [{"id": 1, "verdict": "great"}]},
            {"prints": [{"id": 1}], "action": "hold"},
            {"prints": [{"id": index} for index in range(1, 52)]},
        ],
    )
    def test_refuses_a_malformed_answer(
        self, client: TestClient, ended: PrintJob, body: dict[str, Any]
    ) -> None:
        assert client.post(CLEAR, json=body).status_code == 422

    def test_a_withdrawn_label_confirms_nothing(
        self,
        client: TestClient,
        db_session: Session,
        printer: Printer,
        ended: PrintJob,
        auth_headers: dict[str, str],
    ) -> None:
        client.delete(_label(printer), headers=auth_headers)

        assert _clear(client, ended).status_code == 404
        db_session.refresh(ended)
        assert ended.operator_gate_state is PENDING


class TestBedPrintImage:
    @pytest.fixture
    def pictured(self, db_session: Session, artifact: File) -> File:
        backend = get_backend()
        key = backend.thumbnail_key(artifact.id)
        backend.write_bytes(b"picture", key)
        model = db_session.get_one(Model, artifact.model_id)
        model.thumbnail_file_id, model.thumbnail_path = artifact.id, key
        db_session.add(model)
        db_session.commit()
        return artifact

    def test_shows_the_print_on_the_bed(
        self, client: TestClient, ended: PrintJob, pictured: File
    ) -> None:
        assert _bed(client)["prints"][0]["has_image"] is True

        response = client.get(f"{BED}/prints/{ended.id}/image")

        assert response.content == b"picture"
        assert str(pictured.id) not in response.headers.get("content-disposition", "")

    def test_hides_the_prints_the_label_does_not_show(
        self,
        client: TestClient,
        db_session: Session,
        printer: Printer,
        ended: PrintJob,
        pictured: File,
    ) -> None:
        other = build_printer(db_session, name="Other", moonraker_url="http://other")
        elsewhere = build_print_job(db_session, pictured, printer=other)
        _clear(client, ended)

        for job in (ended, elsewhere):
            assert client.get(f"{BED}/prints/{job.id}/image").status_code == 404

    def test_is_not_found_without_a_picture(
        self, client: TestClient, ended: PrintJob
    ) -> None:
        assert client.get(f"{BED}/prints/{ended.id}/image").status_code == 404


class TestBedPhoto:
    @pytest.fixture
    def photo_url(self, db_session: Session, ended: PrintJob) -> str:
        build_stored_print_photo(db_session, get_backend(), ended)
        return f"{BED}/prints/{ended.id}/finish-photo"

    @pytest.mark.parametrize("access", ["hidden", "camera"])
    def test_suppresses_private_photos(
        self,
        client: TestClient,
        printer: Printer,
        photo_url: str,
        auth_headers: dict[str, str],
        access: str,
    ) -> None:
        saved = client.patch(
            _label(printer), headers=auth_headers, json={**OPEN, "photo_access": access}
        )
        assert saved.status_code == 200, saved.text

        assert not _bed(client)["prints"][0]["has_finish_photo"]
        assert client.get(photo_url).status_code == 404

    def test_shares_only_until_the_bed_is_cleared(
        self,
        client: TestClient,
        printer: Printer,
        photo_url: str,
        ended: PrintJob,
        auth_headers: dict[str, str],
    ) -> None:
        saved = client.patch(
            _label(printer),
            headers=auth_headers,
            json={**OPEN, "photo_access": "label"},
        )
        assert saved.json()["path"] == f"/bed/{TOKEN}"
        assert _bed(client)["prints"][0]["has_finish_photo"]

        response = client.get(photo_url)

        assert response.status_code == 200
        assert response.headers["content-type"] == "image/webp"
        assert "no-store" in response.headers["cache-control"]
        assert response.content.startswith(b"RIFF")
        assert _clear(client, ended).status_code == 200
        assert client.get(photo_url).status_code == 404

    def test_requires_camera_access_in_camera_mode(
        self,
        client: TestClient,
        printer: Printer,
        photo_url: str,
        auth_headers: dict[str, str],
        db_session: Session,
    ) -> None:
        client.patch(
            _label(printer),
            headers=auth_headers,
            json={**OPEN, "photo_access": "camera"},
        )
        headers = user_headers(db_session, "printing")
        grant_printer(db_session, "printing", printer, PrinterRole.PRINT)

        assert client.get(photo_url, headers=headers).status_code == 404
        assert client.get(photo_url, headers=auth_headers).status_code == 200

    def test_does_not_bypass_label_login(
        self,
        client: TestClient,
        printer: Printer,
        photo_url: str,
        auth_headers: dict[str, str],
    ) -> None:
        client.patch(
            _label(printer),
            headers=auth_headers,
            json={**ACCOUNT, "photo_access": "label"},
        )

        assert client.get(photo_url).status_code == 401
        assert client.get(photo_url, headers=auth_headers).status_code == 200

    def test_only_a_camera_manager_can_share_with_the_label(
        self, client: TestClient, db_session: Session, printer: Printer, photo_url: str
    ) -> None:
        headers = user_headers(db_session, "manager")
        grant_printer(db_session, "manager", printer, PrinterRole.ADMIN)

        saved = client.patch(
            _label(printer), headers=headers, json={**OPEN, "photo_access": "label"}
        )

        assert saved.status_code == 403
        assert client.get(photo_url).status_code == 404

    def test_hides_other_printers(
        self,
        client: TestClient,
        printer: Printer,
        artifact: File,
        auth_headers: dict[str, str],
        db_session: Session,
        make_printer,
    ) -> None:
        other = make_printer("Elsewhere")
        job = build_print_job(
            db_session,
            artifact,
            printer=other,
            state=PrintJobState.COMPLETED,
            finished_at=utcnow(),
            operator_gate_state=PENDING,
        )
        build_stored_print_photo(db_session, get_backend(), job)
        client.patch(
            _label(printer),
            headers=auth_headers,
            json={**OPEN, "photo_access": "label"},
        )

        assert client.get(f"{BED}/prints/{job.id}/finish-photo").status_code == 404

    def test_never_shares_alerts(
        self,
        client: TestClient,
        printer: Printer,
        ended: PrintJob,
        auth_headers: dict[str, str],
        db_session: Session,
    ) -> None:
        build_stored_print_photo(
            db_session, get_backend(), ended, kind=PrintPhotoKind.ALERT
        )
        client.patch(
            _label(printer),
            headers=auth_headers,
            json={**OPEN, "photo_access": "label"},
        )

        assert not _bed(client)["prints"][0]["has_finish_photo"]
        assert client.get(f"{BED}/prints/{ended.id}/finish-photo").status_code == 404


class TestBedLabel:
    @pytest.fixture
    def bare(self, db_session: Session) -> Printer:
        return build_printer(db_session, name="Bare", moonraker_url="http://bare")

    def test_is_the_same_label_when_read_again(
        self, client: TestClient, bare: Printer, auth_headers: dict[str, str]
    ) -> None:
        assert client.get(_label(bare), headers=auth_headers).json() is None

        made = client.post(_label(bare), headers=auth_headers, json=OPEN)

        assert made.status_code == 201
        assert client.get(_label(bare), headers=auth_headers).json() == made.json()
        token = made.json()["path"].removeprefix("/bed/")
        assert client.get(f"/api/v1/bed-labels/{token}").json()["printer_name"] == (
            "Bare"
        )

    def test_a_new_label_stops_the_one_before(
        self, client: TestClient, printer: Printer, auth_headers: dict[str, str]
    ) -> None:
        client.post(_label(printer), headers=auth_headers, json=OPEN)

        assert client.get(BED).status_code == 404

    def test_can_be_taken_away_twice(
        self, client: TestClient, printer: Printer, auth_headers: dict[str, str]
    ) -> None:
        for _ in range(2):
            response = client.delete(_label(printer), headers=auth_headers)
            assert response.status_code == 204

        assert client.get(BED).status_code == 404

    def test_never_stores_its_token_readable(
        self,
        client: TestClient,
        db_session: Session,
        bare: Printer,
        auth_headers: dict[str, str],
    ) -> None:
        made = client.post(_label(bare), headers=auth_headers, json=OPEN).json()
        token = made["path"].removeprefix("/bed/")

        stored = db_session.connection().exec_driver_sql(
            f"SELECT token, token_hash FROM {PrinterBedLabel.__tablename__}"
        )
        assert token not in str(stored.all())
        entries = db_session.exec(select(AuditLog)).all()
        assert "printer.bed_label_created" in {entry.action for entry in entries}
        assert all(token not in entry.diff_json for entry in entries)

    @pytest.mark.parametrize("body", [{}, {"access": "everyone"}, None])
    def test_is_never_made_without_saying_who_may_use_it(
        self,
        client: TestClient,
        bare: Printer,
        auth_headers: dict[str, str],
        body: dict[str, str] | None,
    ) -> None:
        response = client.post(_label(bare), headers=auth_headers, json=body)

        assert response.status_code == 422
        assert client.get(_label(bare), headers=auth_headers).json() is None

    def test_there_is_nothing_to_change_before_it_is_made(
        self, client: TestClient, bare: Printer, auth_headers: dict[str, str]
    ) -> None:
        response = client.patch(_label(bare), headers=auth_headers, json=ACCOUNT)

        assert response.status_code == 404

    @pytest.mark.parametrize("method", ["GET", "POST", "PATCH", "DELETE"])
    @pytest.mark.parametrize(
        ("role", "scope", "status"),
        [
            (PrinterRole.PRINT, "write", 403),
            (PrinterRole.VIEW, "write", 403),
            (None, "write", 403),
            (PrinterRole.ADMIN, "read", 401),
        ],
    )
    def test_belongs_to_the_printers_administrators(
        self,
        client: TestClient,
        db_session: Session,
        printer: Printer,
        method: str,
        role: PrinterRole | None,
        scope: str,
        status: int,
    ) -> None:
        headers = user_headers(db_session, "somebody", scope=scope)
        if role is not None:
            grant_printer(db_session, "somebody", printer, role)

        response = client.request(
            method,
            _label(printer),
            headers=headers,
            json=ACCOUNT if method in {"POST", "PATCH"} else None,
        )

        assert response.status_code == status
        assert TOKEN not in response.text
        assert client.get(BED).status_code == 200

    def test_a_busy_printer_says_so(
        self, client: TestClient, db_session: Session, printer: Printer, artifact: File
    ) -> None:
        printer.status = PrinterStatus.PRINTING
        db_session.add(printer)
        build_print_job(
            db_session,
            artifact,
            printer=printer,
            remote_filename="running.gcode",
            state=PrintJobState.PRINTING,
        )

        bed = _bed(client)

        assert (bed["status"], bed["has_current_print"]) == ("printing", True)
        assert bed["current_name"] == "running.gcode"


class TestLabelThatAsksForAnAccount:
    @pytest.fixture(autouse=True)
    def closed(
        self, client: TestClient, printer: Printer, auth_headers: dict[str, str]
    ) -> None:
        response = client.patch(_label(printer), headers=auth_headers, json=ACCOUNT)
        assert response.json()["path"] == f"/bed/{TOKEN}"

    def test_opens_nothing_for_a_phone_without_an_account(
        self, client: TestClient, db_session: Session, ended: PrintJob
    ) -> None:
        for response in (
            client.get(BED),
            client.get(f"{BED}/prints/{ended.id}/image"),
            _clear(client, ended, verdict="good"),
        ):
            assert response.status_code == 401
            assert response.json() == {"detail": "not_authenticated"}
        db_session.refresh(ended)
        assert ended.operator_gate_state is PENDING
        assert db_session.get(PrintReview, ended.id) is None

    @pytest.mark.parametrize("role", [PrinterRole.VIEW, None])
    def test_opens_nothing_for_an_account_that_may_not_print_there(
        self,
        client: TestClient,
        db_session: Session,
        printer: Printer,
        ended: PrintJob,
        role: PrinterRole | None,
    ) -> None:
        headers = user_headers(db_session, "somebody")
        if role is not None:
            grant_printer(db_session, "somebody", printer, role)

        body = {"prints": [{"id": ended.id}]}
        assert client.get(BED, headers=headers).status_code == 403
        assert client.post(CLEAR, headers=headers, json=body).status_code == 403
        db_session.refresh(ended)
        assert ended.operator_gate_state is PENDING

    def test_opens_nothing_for_a_key_that_may_only_read(
        self, client: TestClient, db_session: Session, printer: Printer, ended: PrintJob
    ) -> None:
        headers = user_headers(db_session, "reader", scope="read")
        grant_printer(db_session, "reader", printer, PrinterRole.PRINT)

        response = client.post(
            CLEAR, headers=headers, json={"prints": [{"id": ended.id}]}
        )

        assert response.status_code == 401

    def test_lets_an_account_that_may_print_there_confirm_in_its_name(
        self, client: TestClient, db_session: Session, printer: Printer, ended: PrintJob
    ) -> None:
        headers = user_headers(db_session, "somebody")
        grant_printer(db_session, "somebody", printer, PrinterRole.PRINT)
        somebody = db_session.exec(
            select(User.id).where(User.username == "somebody")
        ).one()

        response = client.post(
            CLEAR,
            headers=headers,
            json={"prints": [{"id": ended.id, "verdict": "bad"}]},
        )

        assert response.json() == {"confirmed": True}
        db_session.refresh(ended)
        assert ended.operator_decided_by == somebody
        assert db_session.get_one(PrintReview, ended.id).reviewed_by == somebody

    def test_a_wrong_label_does_not_ask_for_an_account(
        self, client: TestClient
    ) -> None:
        assert client.get("/api/v1/bed-labels/nobody-made-this").status_code == 404

    def test_can_be_opened_again_without_printing_another(
        self, client: TestClient, printer: Printer, auth_headers: dict[str, str]
    ) -> None:
        client.patch(_label(printer), headers=auth_headers, json=OPEN)

        assert _bed(client)["printer_name"] == "Bench"

    def test_shows_a_picture_only_to_who_may_see_the_model(
        self,
        client: TestClient,
        db_session: Session,
        printer: Printer,
        make_collection,
        grant_role,
    ) -> None:
        shelf = make_collection("Private")
        private = a_gcode_artifact(db_session, "Secret gear")
        model = db_session.get_one(Model, private.model_id)
        key = get_backend().thumbnail_key(private.id)
        get_backend().write_bytes(b"picture", key)
        model.collection_id = shelf.id
        model.thumbnail_file_id, model.thumbnail_path = private.id, key
        db_session.add(model)
        db_session.commit()
        job = build_print_job(
            db_session,
            private,
            printer=printer,
            remote_filename=(
                f"Secret gear__vault-f{private.id}-{private.sha256[:12]}.gcode"
            ),
            state=PrintJobState.COMPLETED,
            operator_gate_state=PENDING,
        )
        headers = user_headers(db_session, "somebody")
        grant_printer(db_session, "somebody", printer, PrinterRole.PRINT)
        somebody = db_session.exec(select(User).where(User.username == "somebody"))
        image = f"{BED}/prints/{job.id}/image"

        hidden = client.get(BED, headers=headers).json()["prints"][0]
        assert hidden["has_image"] is False
        assert client.get(image, headers=headers).status_code == 404

        grant_role(somebody.one(), shelf, CollectionRole.VIEW)
        shown = client.get(BED, headers=headers).json()["prints"][0]
        assert shown["has_image"] is True
        assert client.get(image, headers=headers).content == b"picture"


class TestEndedWhileConfirming:
    """What allowed the confirmation ends after it was sent and before it counts."""

    @pytest.fixture
    def just_before_the_write(self, monkeypatch: pytest.MonkeyPatch):
        def happens(change: Callable[[Session], object]) -> None:
            def begin(session: Session, *, immediate: bool = False) -> None:
                with get_session_factory().scoped_session() as other:
                    change(other)
                    other.commit()
                begin_write(session, immediate=immediate)

            monkeypatch.setattr(bed_labels, "begin_write", begin)

        return happens

    @staticmethod
    def _withdraw(session: Session) -> None:
        session.exec(delete(PrinterBedLabel))

    @staticmethod
    def _ask_for_an_account(session: Session) -> None:
        session.exec(update(PrinterBedLabel).values(access=BedLabelAccess.ACCOUNT))

    @staticmethod
    def _remove_the_printer(session: Session) -> None:
        session.exec(update(Printer).values(deleted_at=utcnow()))

    @pytest.mark.parametrize(
        ("change", "status"),
        [
            ("_withdraw", 404),
            ("_ask_for_an_account", 401),
            ("_remove_the_printer", 404),
        ],
    )
    def test_the_label_confirms_nothing(
        self,
        client: TestClient,
        db_session: Session,
        ended: PrintJob,
        just_before_the_write,
        change: str,
        status: int,
    ) -> None:
        just_before_the_write(getattr(self, change))

        assert _clear(client, ended, verdict="good").status_code == status
        db_session.refresh(ended)
        assert ended.operator_gate_state is PENDING

    @pytest.mark.parametrize(
        ("change", "status"),
        [
            (delete(PrinterPermission), 403),
            (update(User).values(is_active=False), 401),
            (update(User).values(auth_version=User.auth_version + 1), 401),
        ],
        ids=["role", "account", "sessions"],
    )
    @pytest.mark.parametrize("waits_for_the_label", [False, True])
    def test_the_account_confirms_nothing(
        self,
        client: TestClient,
        db_session: Session,
        printer: Printer,
        ended: PrintJob,
        auth_headers: dict[str, str],
        just_before_the_write,
        monkeypatch: pytest.MonkeyPatch,
        change: Any,
        status: int,
        waits_for_the_label: bool,
    ) -> None:
        client.patch(_label(printer), headers=auth_headers, json=ACCOUNT)
        headers = user_headers(db_session, "somebody")
        grant_printer(db_session, "somebody", printer, PrinterRole.PRINT)
        if waits_for_the_label:
            lock = bed_labels._lock_label

            def lock_late(session: Session, token: str) -> None:
                lock(session, token)
                session.exec(change)

            monkeypatch.setattr(bed_labels, "_lock_label", lock_late)
        else:
            just_before_the_write(lambda session: session.exec(change))

        response = client.post(
            CLEAR, headers=headers, json={"prints": [{"id": ended.id}]}
        )

        assert response.status_code == status
        db_session.refresh(ended)
        assert ended.operator_gate_state is PENDING
