"""The batch preview says what queueing would do, and stores nothing.

People leave copies to print overnight from this answer. It asks for the same roles
as queueing, refuses what queueing refuses, and promises no finish it cannot know.
"""

from __future__ import annotations

from datetime import datetime

import pytest
from fastapi.testclient import TestClient
from sqlmodel import Session, select

from app.core.config import settings
from app.db.models import (
    CollectionRole,
    File,
    Model,
    PrintBatch,
    Printer,
    PrinterProvider,
    PrinterRole,
    PrinterStatus,
    PrintJob,
    User,
)
from app.modules.printing import start_schedule
from app.modules.storage.storage_backend.runtime import get_backend
from tests.factories import (
    bearer,
    build_collection,
    build_file,
    build_model,
    build_print_job,
    build_user,
    grant_collection_role,
    grant_printer_role,
)
from tests.factories.energy_tariffs import build_energy_tariff
from tests.factories.printable import (
    SlicedPlate,
    build_free_printer,
    build_printable,
    build_printable_plates,
)
from tests.fixtures.three_mf_projects import build_sliced_project

PREVIEW = "/api/v1/fleet/batches/preview"
BATCHES = "/api/v1/fleet/batches"
NOW = datetime(2026, 1, 5, 18)
NIGHT = "2026-01-05T22:00:00Z"
MORNING = "2026-01-06T08:00:00Z"
AT_NIGHT = {"mode": "at_time", "at": NIGHT}


@pytest.fixture(autouse=True)
def evening(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(start_schedule, "utcnow", lambda: NOW)


@pytest.fixture
def printer(db_session: Session) -> Printer:
    return build_free_printer(db_session)


@pytest.fixture
def artifact(db_session: Session) -> File:
    collection = build_collection(db_session, name="Parts")
    return build_printable(
        db_session, build_model(db_session, "Hook", collection=collection)
    )


@pytest.fixture
def member(db_session: Session, artifact: File) -> User:
    user = build_user(db_session, "member")
    collection_id = db_session.get_one(Model, artifact.model_id).collection_id
    assert collection_id is not None
    grant_collection_role(db_session, user, collection_id, CollectionRole.EDIT)
    return user


def _body(artifact: File, printer: Printer | None, **changes) -> dict[str, object]:
    return {
        "file_id": artifact.id,
        "printer_id": printer.id if printer else None,
        "strategy": "manual",
        "quantity": 3,
        "start": AT_NIGHT,
    } | changes


class TestPreviewBatch:
    def test_adds_up_the_copies(
        self, client: TestClient, auth_headers, artifact, printer
    ) -> None:
        reply = client.post(
            PREVIEW, headers=auth_headers, json=_body(artifact, printer)
        )

        assert reply.status_code == 200, reply.text
        assert reply.json() == {
            "file_id": artifact.id,
            "plate_index": None,
            "quantity": 3,
            "printer": {
                "id": printer.id,
                "name": "Workhorse",
                "status": "ready",
                "waiting_jobs": 0,
                "bed_release_between_copies": False,
            },
            "blocked_reason": None,
            "start_at": NIGHT,
            "latest_start_at": None,
            "copy_time_s": 3600,
            "total_print_time_s": 10800,
            "copy_filament_g": 20.0,
            "total_filament_g": 60.0,
            "first_copy_finishes_at": "2026-01-05T23:00:00Z",
            "all_copies_finish_at": "2026-01-06T01:00:00Z",
        }

    def test_stores_nothing(
        self, client: TestClient, auth_headers, db_session, artifact, printer
    ) -> None:
        reply = client.post(
            PREVIEW, headers=auth_headers, json=_body(artifact, printer)
        )

        assert reply.status_code == 200, reply.text
        assert db_session.exec(select(PrintBatch)).all() == []
        assert db_session.exec(select(PrintJob)).all() == []

    @pytest.mark.parametrize(
        ("quantity", "all_finish"), [(1, "2026-01-05T23:00:00Z"), (2, None)]
    )
    def test_promises_no_end_when_a_person_must_clear_the_bed(
        self,
        client: TestClient,
        auth_headers,
        db_session,
        artifact,
        quantity,
        all_finish,
    ) -> None:
        printer = build_free_printer(
            db_session, "Attended", operator_release_required=True
        )

        body = client.post(
            PREVIEW,
            headers=auth_headers,
            json=_body(artifact, printer, quantity=quantity),
        ).json()

        assert body["printer"]["bed_release_between_copies"] is True
        assert body["first_copy_finishes_at"] == "2026-01-05T23:00:00Z"
        assert body["all_copies_finish_at"] == all_finish

    @pytest.mark.parametrize("recorded", [None, 0])
    def test_leaves_facts_the_slicer_did_not_record_unknown(
        self, client: TestClient, auth_headers, db_session, artifact, printer, recorded
    ) -> None:
        silent = build_printable(
            db_session, artifact.model, seconds=recorded, grams=recorded
        )

        body = client.post(
            PREVIEW, headers=auth_headers, json=_body(silent, printer)
        ).json()

        assert {
            key: body[key]
            for key in (
                "copy_time_s",
                "total_print_time_s",
                "copy_filament_g",
                "total_filament_g",
                "first_copy_finishes_at",
                "all_copies_finish_at",
            )
        } == dict.fromkeys(
            (
                "copy_time_s",
                "total_print_time_s",
                "copy_filament_g",
                "total_filament_g",
                "first_copy_finishes_at",
                "all_copies_finish_at",
            )
        )

    def test_dates_no_finish_past_the_calendar(
        self, client: TestClient, auth_headers, db_session, artifact, printer
    ) -> None:
        plates = build_printable_plates(
            db_session,
            db_session.get_one(Model, artifact.model_id),
            {1: SlicedPlate(seconds=10**12), 2: SlicedPlate()},
        )
        get_backend().write_bytes(build_sliced_project(), plates.path)

        reply = client.post(
            PREVIEW,
            headers=auth_headers,
            json=_body(plates, None, plate_index=1, strategy="least_busy"),
        )

        assert reply.status_code == 200, reply.text
        body = reply.json()
        assert (body["copy_time_s"], body["first_copy_finishes_at"]) == (10**12, None)

    def test_gives_no_clock_time_when_starting_as_soon_as_possible(
        self, client: TestClient, auth_headers, artifact, printer
    ) -> None:
        body = client.post(
            PREVIEW,
            headers=auth_headers,
            json=_body(artifact, printer, start={"mode": "asap"}),
        ).json()

        assert (body["start_at"], body["all_copies_finish_at"]) == (None, None)
        assert body["total_print_time_s"] == 10800

    def test_shows_the_cheapest_start(
        self, client: TestClient, auth_headers, db_session, artifact, printer
    ) -> None:
        build_energy_tariff(db_session, printer)

        body = client.post(
            PREVIEW,
            headers=auth_headers,
            json=_body(
                artifact,
                printer,
                start={"mode": "cheapest", "latest_start_at": MORNING},
            ),
        ).json()

        assert (body["start_at"], body["latest_start_at"]) == (NIGHT, MORNING)

    def test_reports_what_occupies_the_printer(
        self, client: TestClient, auth_headers, db_session, artifact
    ) -> None:
        busy = build_free_printer(db_session, "Busy", status=PrinterStatus.PRINTING)
        build_print_job(db_session, artifact, printer=busy)

        body = client.post(
            PREVIEW, headers=auth_headers, json=_body(artifact, busy)
        ).json()

        assert body["printer"]["waiting_jobs"] == 1
        assert body["blocked_reason"] == "printer_unavailable"

    def test_names_no_printer_with_automatic_routing(
        self, client: TestClient, auth_headers, artifact, printer
    ) -> None:
        body = client.post(
            PREVIEW,
            headers=auth_headers,
            json=_body(artifact, None, strategy="least_busy"),
        ).json()

        assert (body["printer"], body["all_copies_finish_at"]) == (None, None)
        assert body["total_print_time_s"] == 10800

    def test_routes_an_omitted_strategy_as_queueing_does(
        self, client: TestClient, auth_headers, artifact, printer
    ) -> None:
        body = _body(artifact, printer)
        del body["strategy"]

        preview = client.post(PREVIEW, headers=auth_headers, json=body).json()
        queued = client.post(BATCHES, headers=auth_headers, json=body).json()

        assert queued["routing_strategy"] == "least_busy"
        assert preview["printer"] is None

    @pytest.mark.parametrize(
        ("plate", "status", "seconds"),
        [(1, 200, 600), (2, 200, 7200), (None, 400, None)],
    )
    def test_reads_the_chosen_plate(
        self,
        client: TestClient,
        auth_headers,
        db_session,
        artifact,
        plate,
        status,
        seconds,
    ) -> None:
        printer = build_free_printer(
            db_session, "Plates", provider=PrinterProvider.BAMBU_LAN
        )
        project = build_printable_plates(
            db_session,
            db_session.get_one(Model, artifact.model_id),
            {1: SlicedPlate(seconds=600), 2: SlicedPlate(seconds=7200)},
        )
        get_backend().write_bytes(build_sliced_project(), project.path)

        reply = client.post(
            PREVIEW,
            headers=auth_headers,
            json=_body(project, printer, plate_index=plate, strategy="least_busy"),
        )

        assert reply.status_code == status, reply.text
        assert reply.json().get("copy_time_s") == seconds

    def test_accepts_the_largest_batch(
        self, client: TestClient, auth_headers, artifact, printer
    ) -> None:
        reply = client.post(
            PREVIEW,
            headers=auth_headers,
            json=_body(artifact, printer, quantity=settings.fleet_batch_max_quantity),
        )

        assert reply.status_code == 200, reply.text


class TestPreviewRefusals:
    @pytest.mark.parametrize(
        ("changes", "status", "detail"),
        [
            pytest.param(
                {"quantity": settings.fleet_batch_max_quantity + 1},
                400,
                "batch_quantity_exceeds_limit",
                id="too-many",
            ),
            pytest.param(
                {"start": {"mode": "at_time", "at": "2026-01-05T17:00:00Z"}},
                400,
                "start_time_past",
                id="past",
            ),
            pytest.param(
                {"start": {"mode": "cheapest", "latest_start_at": MORNING}},
                400,
                "cheapest_start_no_tariff",
                id="no-tariff",
            ),
            pytest.param({"file_id": 999_999}, 404, "file_not_found", id="no-file"),
            pytest.param({"plate_index": 2}, 400, "plate_not_supported", id="plate"),
        ],
    )
    def test_refuses_exactly_what_queueing_refuses(
        self,
        client: TestClient,
        auth_headers,
        artifact,
        printer,
        changes,
        status,
        detail,
    ) -> None:
        body = _body(artifact, printer, **changes)

        replies = [
            client.post(path, headers=auth_headers, json=body)
            for path in (PREVIEW, BATCHES)
        ]

        assert [(reply.status_code, reply.json()["detail"]) for reply in replies] == [
            (status, detail)
        ] * 2

    def test_refuses_a_material_mismatch(
        self, client: TestClient, auth_headers, db_session, artifact
    ) -> None:
        petg = build_free_printer(db_session, "PETG", materials=("PETG",))
        body = _body(artifact, petg)

        replies = [
            client.post(path, headers=auth_headers, json=body)
            for path in (PREVIEW, BATCHES)
        ]

        assert [reply.status_code for reply in replies] == [409, 409]
        assert {reply.json()["detail"] for reply in replies} == {
            "material_mismatch_confirmation_required"
        }

    def test_refuses_a_file_that_is_not_sliced(
        self, client: TestClient, auth_headers, db_session, artifact, printer
    ) -> None:
        mesh = build_file(db_session, artifact.model, filename="hook.stl")

        reply = client.post(PREVIEW, headers=auth_headers, json=_body(mesh, printer))

        assert (reply.status_code, reply.json()["detail"]) == (400, "file_not_gcode")

    def test_refuses_a_trashed_revision(
        self, client: TestClient, auth_headers, db_session, artifact, printer
    ) -> None:
        trashed = build_printable(db_session, artifact.model, trashed=True)

        reply = client.post(PREVIEW, headers=auth_headers, json=_body(trashed, printer))

        assert (reply.status_code, reply.json()["detail"]) == (404, "file_not_found")

    @pytest.mark.parametrize(
        "changes",
        [
            pytest.param({"quantity": 0}, id="no-copies"),
            pytest.param({"printer_id": None}, id="manual-without-printer"),
            pytest.param({"spool_id": 1}, id="spool"),
            pytest.param(
                {"start": {"mode": "at_time", "at": "2026-01-05T22:00:00"}},
                id="no-offset",
            ),
        ],
    )
    def test_rejects_an_invalid_request(
        self, client: TestClient, auth_headers, artifact, printer, changes
    ) -> None:
        reply = client.post(
            PREVIEW, headers=auth_headers, json=_body(artifact, printer, **changes)
        )

        assert reply.status_code == 422, reply.text


class TestPreviewAccess:
    def test_a_member_previews_on_their_printer(
        self, client: TestClient, db_session, artifact, printer, member
    ) -> None:
        grant_printer_role(db_session, member, printer, PrinterRole.PRINT)

        reply = client.post(
            PREVIEW, headers=bearer(member), json=_body(artifact, printer)
        )

        assert reply.status_code == 200, reply.text

    @pytest.mark.parametrize(
        ("role", "changes"),
        [
            pytest.param(PrinterRole.VIEW, {}, id="view-role"),
            pytest.param(None, {}, id="no-role"),
            pytest.param(PrinterRole.PRINT, {"strategy": "least_busy"}, id="automatic"),
        ],
    )
    def test_refuses_someone_who_could_not_queue_it(
        self, client: TestClient, db_session, artifact, printer, member, role, changes
    ) -> None:
        if role is not None:
            grant_printer_role(db_session, member, printer, role)

        reply = client.post(
            PREVIEW, headers=bearer(member), json=_body(artifact, printer, **changes)
        )

        assert reply.status_code == 403, reply.text

    def test_refuses_a_file_the_caller_may_not_print(
        self, client: TestClient, db_session, artifact, printer
    ) -> None:
        stranger = build_user(db_session, "stranger")
        grant_printer_role(db_session, stranger, printer, PrinterRole.PRINT)

        reply = client.post(
            PREVIEW, headers=bearer(stranger), json=_body(artifact, printer)
        )

        assert reply.status_code in {403, 404}, reply.text

    def test_requires_a_session(self, client: TestClient, artifact, printer) -> None:
        assert client.post(PREVIEW, json=_body(artifact, printer)).status_code == 401
