"""A physical build retains its requirements and every manufacturing attempt."""

import pytest
from sqlmodel import select

from app.db.models import (
    CollectionRole,
    FileType,
    Model,
    MultipartBuild,
    Printer,
    PrinterRole,
    PrinterStatus,
    PrintJob,
    PrintJobState,
)
from tests.factories import build_design_version, build_file


@pytest.fixture
def composition(client, auth_headers, make_model, make_file):
    model = make_model("Table leg")
    revision = make_file(model, file_type=FileType.GCODE, filename="one-leg.gcode")
    created = client.post(
        "/api/v1/multipart-models", headers=auth_headers, json={"name": "Table"}
    )
    assert created.status_code == 201
    saved = client.put(
        f"/api/v1/multipart-models/{created.json()['id']}",
        headers=auth_headers,
        json={
            "parts": [
                {"name": "Leg", "quantity": 4, "choices": [{"model_id": model.id}]}
            ]
        },
    )
    assert saved.status_code == 200, saved.text
    return saved.json(), revision


@pytest.fixture
def build(client, auth_headers, composition):
    assembly, revision = composition
    response = client.post(
        "/api/v1/multipart-builds",
        headers=auth_headers,
        json={
            "multipart_model_id": assembly["id"],
            "name": "Kitchen table",
            "object_quantity": 1,
        },
    )
    assert response.status_code == 201, response.text
    return response.json(), revision


@pytest.fixture
def queued_build(client, auth_headers, build):
    data, revision = build
    part_id = data["parts"][0]["id"]
    selected = client.patch(
        f"/api/v1/multipart-builds/{data['id']}/parts/{part_id}",
        headers=auth_headers,
        json={"version": data["version"], "revision_id": revision.id},
    )
    assert selected.status_code == 200
    queued = client.post(
        f"/api/v1/multipart-builds/{data['id']}/parts/{part_id}/queue",
        headers=auth_headers,
        json={"version": selected.json()["version"], "units_per_job": 4},
    )
    assert queued.status_code == 201, queued.text
    return queued.json()


@pytest.fixture
def finished_build(queued_build, db_session):
    attempt = queued_build["parts"][0]["attempts"][0]
    job = db_session.get(PrintJob, attempt["job_id"])
    job.state = PrintJobState.COMPLETED
    db_session.add(job)
    db_session.commit()
    return queued_build


class TestMultipartBuilds:
    def test_part_quantity_survives_composition_save(self, composition):
        assert composition[0]["parts"][0]["quantity"] == 4

    def test_build_snapshots_required_units(self, build):
        data, _ = build
        assert data["parts"][0]["required_units"] == 4
        assert data["parts"][0]["missing_units"] == 4

    def test_a_build_starts_from_each_members_active_design_version(
        self, client, auth_headers, db_session, make_model
    ):
        """A newer version's recommended G-code is not the design the library shows."""
        model = make_model("Bracket")
        v1 = build_design_version(db_session, model)
        v2 = build_design_version(db_session, model, parents=(v1,))
        build_file(
            db_session, model, design_version=v2, filename="v2.gcode", recommended=True
        )
        active = build_file(
            db_session, model, design_version=v1, filename="v1.gcode", recommended=True
        )
        assembly = client.post(
            "/api/v1/multipart-models", headers=auth_headers, json={"name": "Shelf"}
        ).json()
        client.put(
            f"/api/v1/multipart-models/{assembly['id']}",
            headers=auth_headers,
            json={"parts": [{"name": "Bracket", "choices": [{"model_id": model.id}]}]},
        ).raise_for_status()

        response = client.post(
            "/api/v1/multipart-builds",
            headers=auth_headers,
            json={
                "multipart_model_id": assembly["id"],
                "name": "Wall shelf",
                "object_quantity": 1,
            },
        )

        assert response.status_code == 201, response.text
        assert response.json()["parts"][0]["revision_id"] == active.id

    def test_build_without_revision_remains_a_draft(self, build):
        data, _ = build
        assert data["parts"][0]["revision_id"] is None
        assert data["parts"][0]["queueable"] is False

    def test_queue_requires_a_selected_revision(self, client, auth_headers, build):
        data, _ = build
        response = client.post(
            f"/api/v1/multipart-builds/{data['id']}/parts/{data['parts'][0]['id']}/queue",
            headers=auth_headers,
            json={"version": data["version"], "units_per_job": 1},
        )
        assert response.status_code == 409
        assert response.json()["detail"] == "build_revision_required"

    def test_revision_must_belong_to_the_selected_model(
        self, client, auth_headers, build, make_model, make_file
    ):
        data, _ = build
        other = make_file(make_model("Unrelated"), file_type=FileType.GCODE)
        response = client.patch(
            f"/api/v1/multipart-builds/{data['id']}/parts/{data['parts'][0]['id']}",
            headers=auth_headers,
            json={"version": data["version"], "revision_id": other.id},
        )
        assert response.status_code == 400
        assert response.json()["detail"] == "build_revision_invalid"

    def test_partial_confirmation_leaves_one_unit_missing(
        self, client, auth_headers, build, db_session
    ):
        data, revision = build
        part_id = data["parts"][0]["id"]
        selected = client.patch(
            f"/api/v1/multipart-builds/{data['id']}/parts/{part_id}",
            headers=auth_headers,
            json={"version": data["version"], "revision_id": revision.id},
        ).json()
        queued = client.post(
            f"/api/v1/multipart-builds/{data['id']}/parts/{part_id}/queue",
            headers=auth_headers,
            json={"version": selected["version"], "units_per_job": 4},
        )
        assert queued.status_code == 201, queued.text
        attempt = queued.json()["parts"][0]["attempts"][0]
        job = db_session.get(PrintJob, attempt["job_id"])
        job.state = PrintJobState.FAILED
        db_session.add(job)
        db_session.commit()
        result = client.post(
            f"/api/v1/multipart-builds/{data['id']}/attempts/{attempt['id']}/confirm",
            headers=auth_headers,
            json={"version": 0, "idempotency_key": "partial-result", "valid_units": 3},
        )
        assert result.status_code == 200, result.text
        assert result.json()["parts"][0]["missing_units"] == 1
        assert db_session.exec(select(PrintJob)).one().state == PrintJobState.FAILED

    def test_queueing_reads_the_plates_once_away_from_the_event_loop(
        self,
        client,
        auth_headers,
        build,
        db_session,
        sliced_container,
        reads_on_the_loop,
    ):
        data, revision = build
        revision.original_filename = sliced_container.original_filename
        revision.path = sliced_container.path
        db_session.add(revision)
        db_session.commit()
        part_id = data["parts"][0]["id"]
        selected = client.patch(
            f"/api/v1/multipart-builds/{data['id']}/parts/{part_id}",
            headers=auth_headers,
            json={"version": data["version"], "revision_id": revision.id},
        )
        assert selected.status_code == 200, selected.text

        queued = client.post(
            f"/api/v1/multipart-builds/{data['id']}/parts/{part_id}/queue",
            headers=auth_headers,
            json={"version": selected.json()["version"], "units_per_job": 4},
        )

        assert queued.status_code == 201, queued.text
        assert db_session.exec(select(PrintJob.plate_index)).all() == [10]
        assert reads_on_the_loop == [False]

    def test_active_jobs_reserve_planned_units(self, queued_build):
        part = queued_build["parts"][0]
        assert part["active_units"] == 4
        assert part["unreserved_units"] == 0
        assert part["missing_units"] == 4

    def test_completed_jobs_need_explicit_confirmation(
        self, client, auth_headers, finished_build
    ):
        response = client.get(
            f"/api/v1/multipart-builds/{finished_build['id']}", headers=auth_headers
        )
        part = response.json()["parts"][0]
        assert part["valid_units"] == 0
        assert part["unreviewed_units"] == 4
        assert part["attempts"][0]["suggested_valid_units"] == 4
        assert part["unreserved_units"] == 0

    def test_confirmed_output_completes_the_build(
        self, client, auth_headers, finished_build
    ):
        attempt = finished_build["parts"][0]["attempts"][0]
        response = client.post(
            f"/api/v1/multipart-builds/{finished_build['id']}/attempts/{attempt['id']}/confirm",
            headers=auth_headers,
            json={"version": 0, "valid_units": 4, "idempotency_key": "finished"},
        )
        assert response.status_code == 200
        assert response.json()["completed"] is True

    def test_repeated_confirmation_does_not_count_twice(
        self, client, auth_headers, finished_build
    ):
        attempt = finished_build["parts"][0]["attempts"][0]
        url = f"/api/v1/multipart-builds/{finished_build['id']}/attempts/{attempt['id']}/confirm"
        payload = {"version": 0, "valid_units": 3, "idempotency_key": "same-result"}
        first = client.post(url, headers=auth_headers, json=payload)
        second = client.post(url, headers=auth_headers, json=payload)
        assert first.status_code == second.status_code == 200
        assert second.json()["parts"][0]["valid_units"] == 3
        assert second.json()["version"] == first.json()["version"]

    def test_stale_result_cannot_overwrite_a_confirmation(
        self, client, auth_headers, finished_build
    ):
        attempt = finished_build["parts"][0]["attempts"][0]
        url = f"/api/v1/multipart-builds/{finished_build['id']}/attempts/{attempt['id']}/confirm"
        assert (
            client.post(
                url,
                headers=auth_headers,
                json={"version": 0, "valid_units": 3, "idempotency_key": "first"},
            ).status_code
            == 200
        )
        stale = client.post(
            url,
            headers=auth_headers,
            json={"version": 0, "valid_units": 4, "idempotency_key": "stale"},
        )
        assert stale.status_code == 409
        assert stale.json()["detail"] == "build_result_version_conflict"

    def test_replaying_an_old_receipt_preserves_a_later_correction(
        self, client, auth_headers, finished_build
    ):
        attempt = finished_build["parts"][0]["attempts"][0]
        url = f"/api/v1/multipart-builds/{finished_build['id']}/attempts/{attempt['id']}/confirm"
        first = {"version": 0, "valid_units": 3, "idempotency_key": "first"}
        assert client.post(url, headers=auth_headers, json=first).status_code == 200
        assert (
            client.post(
                url,
                headers=auth_headers,
                json={"version": 1, "valid_units": 2, "idempotency_key": "correction"},
            ).status_code
            == 200
        )
        replay = client.post(url, headers=auth_headers, json=first)
        assert replay.status_code == 200
        assert replay.json()["parts"][0]["valid_units"] == 2

    def test_a_reprint_preserves_the_failed_attempt(
        self, client, auth_headers, queued_build, db_session
    ):
        part = queued_build["parts"][0]
        attempt = part["attempts"][0]
        job = db_session.get(PrintJob, attempt["job_id"])
        job.state = PrintJobState.FAILED
        db_session.add(job)
        db_session.commit()
        result = client.post(
            f"/api/v1/multipart-builds/{queued_build['id']}/attempts/{attempt['id']}/confirm",
            headers=auth_headers,
            json={"version": 0, "valid_units": 3, "idempotency_key": "partial"},
        ).json()
        reprint = client.post(
            f"/api/v1/multipart-builds/{queued_build['id']}/parts/{part['id']}/queue",
            headers=auth_headers,
            json={"version": result["version"], "units_per_job": 1},
        )
        assert reprint.status_code == 201, reprint.text
        attempts = reprint.json()["parts"][0]["attempts"]
        assert len(attempts) == 2
        assert attempts[0]["state"] == "failed"
        assert attempts[0]["valid_units"] == 3
        assert attempts[1]["job_id"] != attempts[0]["job_id"]

    def test_generic_retry_cannot_reset_a_physical_attempt(
        self, client, auth_headers, queued_build, db_session
    ):
        job_id = queued_build["parts"][0]["attempts"][0]["job_id"]
        job = db_session.get(PrintJob, job_id)
        job.state = PrintJobState.FAILED
        job.retryable = True
        db_session.add(job)
        db_session.commit()
        response = client.post(
            f"/api/v1/fleet/queue/{job_id}/retry", headers=auth_headers
        )
        assert response.status_code == 400, response.text
        assert response.json()["detail"] == "build_reprint_requires_new_job"

    def test_duplicate_starts_without_results(
        self, client, auth_headers, finished_build
    ):
        response = client.post(
            f"/api/v1/multipart-builds/{finished_build['id']}/duplicate",
            headers=auth_headers,
            json={"name": "Second table"},
        )
        assert response.status_code == 201
        assert response.json()["parts"][0]["attempts"] == []
        assert response.json()["parts"][0]["missing_units"] == 4
        assert response.json()["id"] != finished_build["id"]

    def test_archived_build_cannot_enqueue_more_jobs(
        self, client, auth_headers, queued_build
    ):
        build_id = queued_build["id"]
        archived = client.patch(
            f"/api/v1/multipart-builds/{build_id}/archive",
            headers=auth_headers,
            json={"version": queued_build["version"]},
        )
        assert archived.status_code == 200
        response = client.post(
            f"/api/v1/multipart-builds/{build_id}/parts/{queued_build['parts'][0]['id']}/queue",
            headers=auth_headers,
            json={"version": archived.json()["version"]},
        )
        assert response.status_code == 409
        assert response.json()["detail"] == "build_archived"

    def test_composition_deletion_keeps_manufacturing_history(
        self, client, auth_headers, queued_build
    ):
        response = client.delete(
            f"/api/v1/multipart-models/{queued_build['multipart_model_id']}",
            headers=auth_headers,
        )
        assert response.status_code == 204
        read = client.get(
            f"/api/v1/multipart-builds/{queued_build['id']}", headers=auth_headers
        )
        assert read.status_code == 200
        assert read.json()["composition_name"] == "Table"
        assert read.json()["parts"][0]["required_units"] == 4
        assert len(read.json()["parts"][0]["attempts"]) == 1

    @pytest.mark.parametrize("quantity", [0, -1, 10_001])
    def test_rejects_invalid_object_quantities(
        self, client, auth_headers, composition, quantity
    ):
        response = client.post(
            "/api/v1/multipart-builds",
            headers=auth_headers,
            json={
                "multipart_model_id": composition[0]["id"],
                "name": "Invalid",
                "object_quantity": quantity,
            },
        )
        assert response.status_code == 422

    def test_history_requires_collection_access(self, client, user_headers, build):
        response = client.get(
            f"/api/v1/multipart-builds/{build[0]['id']}", headers=user_headers()
        )
        assert response.status_code == 403

    def test_create_requires_collection_access(
        self, client, user_headers, composition, db_session
    ):
        response = client.post(
            "/api/v1/multipart-builds",
            headers=user_headers(),
            json={"multipart_model_id": composition[0]["id"], "name": "Unauthorized"},
        )
        assert response.status_code == 403
        assert db_session.exec(select(MultipartBuild)).all() == []

    def test_read_scope_cannot_create_a_build(self, client, user_headers, composition):
        response = client.post(
            "/api/v1/multipart-builds",
            headers=user_headers(is_superuser=True, scope="read"),
            json={"multipart_model_id": composition[0]["id"], "name": "Unauthorized"},
        )
        assert response.status_code == 401
        assert response.json()["detail"] == "insufficient_scope"

    def test_excess_output_requires_confirmation(self, client, auth_headers, build):
        data, revision = build
        part_id = data["parts"][0]["id"]
        selected = client.patch(
            f"/api/v1/multipart-builds/{data['id']}/parts/{part_id}",
            headers=auth_headers,
            json={"version": data["version"], "revision_id": revision.id},
        ).json()
        response = client.post(
            f"/api/v1/multipart-builds/{data['id']}/parts/{part_id}/queue",
            headers=auth_headers,
            json={"version": selected["version"], "units_per_job": 3},
        )
        assert response.status_code == 409
        assert response.json()["detail"] == "build_excess_confirmation_required"
        accepted = client.post(
            f"/api/v1/multipart-builds/{data['id']}/parts/{part_id}/queue",
            headers=auth_headers,
            json={
                "version": selected["version"],
                "units_per_job": 3,
                "confirm_excess": True,
            },
        )
        assert accepted.status_code == 201
        assert accepted.json()["parts"][0]["active_units"] == 6

    def test_failed_link_creation_rolls_back_queued_jobs(
        self, client, auth_headers, build, monkeypatch, db_session
    ):
        from sqlmodel import Session

        from app.db.models import MultipartBuildAttempt

        data, revision = build
        part_id = data["parts"][0]["id"]
        selected = client.patch(
            f"/api/v1/multipart-builds/{data['id']}/parts/{part_id}",
            headers=auth_headers,
            json={"version": data["version"], "revision_id": revision.id},
        ).json()
        original = Session.add

        def fail_link(self, row, **kwargs):
            if isinstance(row, MultipartBuildAttempt):
                raise RuntimeError("injected link write failure")
            return original(self, row, **kwargs)

        monkeypatch.setattr(Session, "add", fail_link)
        with pytest.raises(RuntimeError, match="injected link write failure"):
            client.post(
                f"/api/v1/multipart-builds/{data['id']}/parts/{part_id}/queue",
                headers=auth_headers,
                json={"version": selected["version"], "units_per_job": 4},
            )
        db_session.expire_all()
        assert db_session.exec(select(PrintJob)).all() == []


class TestManufacturingRecoveryAndValidation:
    def test_list_respects_history_filters(self, client, auth_headers, build):
        data, _ = build
        base = "/api/v1/multipart-builds"
        listed = client.get(
            base,
            headers=auth_headers,
            params={"multipart_model_id": data["multipart_model_id"]},
        )
        assert [item["id"] for item in listed.json()] == [data["id"]]
        assert (
            client.get(
                base, headers=auth_headers, params={"multipart_model_id": 999999}
            ).json()
            == []
        )
        archived = client.patch(
            f"{base}/{data['id']}/archive",
            headers=auth_headers,
            json={"version": data["version"], "archived": True},
        )
        assert archived.status_code == 200
        assert client.get(base, headers=auth_headers).json() == []
        assert (
            client.get(base, headers=auth_headers, params={"archived": True}).json()[0][
                "id"
            ]
            == data["id"]
        )
        stale = client.patch(
            f"{base}/{data['id']}/archive",
            headers=auth_headers,
            json={"version": data["version"], "archived": False},
        )
        assert stale.status_code == 409
        restored = client.patch(
            f"{base}/{data['id']}/archive",
            headers=auth_headers,
            json={"version": archived.json()["version"], "archived": False},
        )
        assert restored.status_code == 200
        assert restored.json()["archived_at"] is None

    def test_private_build_is_absent_from_unauthorized_list(
        self, client, user_headers, build
    ):
        assert (
            client.get("/api/v1/multipart-builds", headers=user_headers()).json() == []
        )

    def test_unknown_resources_are_not_found(self, client, auth_headers, build):
        data, revision = build
        assert (
            client.get(
                "/api/v1/multipart-builds/999999", headers=auth_headers
            ).status_code
            == 404
        )
        response = client.patch(
            f"/api/v1/multipart-builds/{data['id']}/parts/999999",
            headers=auth_headers,
            json={"version": data["version"], "revision_id": revision.id},
        )
        assert response.status_code == 404
        assert response.json()["detail"] == "build_part_not_found"

    def test_empty_composition_cannot_create_build(self, client, auth_headers):
        composition = client.post(
            "/api/v1/multipart-models", headers=auth_headers, json={"name": "Empty"}
        ).json()
        response = client.post(
            "/api/v1/multipart-builds",
            headers=auth_headers,
            json={"multipart_model_id": composition["id"], "name": "Empty build"},
        )
        assert response.status_code == 400
        assert response.json()["detail"] == "build_composition_empty"

    @pytest.mark.parametrize("duplicate", [False, True])
    def test_whitespace_name_is_rejected(self, client, auth_headers, build, duplicate):
        data, _ = build
        base = "/api/v1/multipart-builds"
        payload = {"name": "   "}
        if not duplicate:
            payload["multipart_model_id"] = data["multipart_model_id"]
        url = f"{base}/{data['id']}/duplicate" if duplicate else base
        response = client.post(url, headers=auth_headers, json=payload)
        assert response.status_code == 400
        assert response.json()["detail"] == "build_name_empty"

    @pytest.mark.parametrize("selection", [{"choice_id": 999999}, {"model_id": 999999}])
    def test_selection_must_be_in_historical_choices(
        self, client, auth_headers, build, selection
    ):
        data, _ = build
        response = client.patch(
            f"/api/v1/multipart-builds/{data['id']}/parts/{data['parts'][0]['id']}",
            headers=auth_headers,
            json={"version": data["version"], **selection},
        )
        assert response.status_code == 400
        assert response.json()["detail"] == "build_choice_invalid"

    def test_stale_selection_cannot_overwrite_revision(
        self, client, auth_headers, build
    ):
        data, revision = build
        url = f"/api/v1/multipart-builds/{data['id']}/parts/{data['parts'][0]['id']}"
        payload = {
            "version": data["version"],
            "revision_id": revision.id,
            "choice_id": data["parts"][0]["selected_choice_id"],
        }
        assert client.patch(url, headers=auth_headers, json=payload).status_code == 200
        response = client.patch(
            url, headers=auth_headers, json={**payload, "revision_id": None}
        )
        assert response.status_code == 409
        assert response.json()["detail"] == "build_version_conflict"
        assert (
            client.get(
                f"/api/v1/multipart-builds/{data['id']}", headers=auth_headers
            ).json()["parts"][0]["revision_id"]
            == revision.id
        )

    def test_reserved_units_cannot_be_enqueued_twice(
        self, client, auth_headers, queued_build
    ):
        data = queued_build
        response = client.post(
            f"/api/v1/multipart-builds/{data['id']}/parts/{data['parts'][0]['id']}/queue",
            headers=auth_headers,
            json={"version": data["version"]},
        )
        assert response.status_code == 409
        assert response.json()["detail"] == "build_no_unreserved_units"

    @pytest.mark.parametrize(
        "units, expected",
        [(5, "build_valid_units_exceed_planned"), (1, "build_job_not_finished")],
    )
    def test_invalid_result_does_not_change_output(
        self, client, auth_headers, queued_build, units, expected
    ):
        data = queued_build
        attempt = data["parts"][0]["attempts"][0]
        response = client.post(
            f"/api/v1/multipart-builds/{data['id']}/attempts/{attempt['id']}/confirm",
            headers=auth_headers,
            json={"version": 0, "valid_units": units, "idempotency_key": "invalid"},
        )
        assert response.status_code in (400, 409)
        assert response.json()["detail"] == expected
        part = client.get(
            f"/api/v1/multipart-builds/{data['id']}", headers=auth_headers
        ).json()["parts"][0]
        assert part["valid_units"] == 0
        assert part["attempts"][0]["version"] == 0

    def test_confirmation_key_cannot_be_reused_for_different_output(
        self, client, auth_headers, finished_build
    ):
        data = finished_build
        attempt = data["parts"][0]["attempts"][0]
        url = f"/api/v1/multipart-builds/{data['id']}/attempts/{attempt['id']}/confirm"
        payload = {"version": 0, "valid_units": 3, "idempotency_key": "fixed-result"}
        assert client.post(url, headers=auth_headers, json=payload).status_code == 200
        response = client.post(
            url, headers=auth_headers, json={**payload, "valid_units": 4}
        )
        assert response.status_code == 409
        assert response.json()["detail"] == "build_idempotency_conflict"

    def test_unknown_attempt_is_not_found(self, client, auth_headers, build):
        data, _ = build
        response = client.post(
            f"/api/v1/multipart-builds/{data['id']}/attempts/999999/confirm",
            headers=auth_headers,
            json={"version": 0, "valid_units": 0, "idempotency_key": "missing"},
        )
        assert response.status_code == 404
        assert response.json()["detail"] == "build_attempt_not_found"

    def test_archived_build_rejects_new_confirmation(
        self, client, auth_headers, finished_build
    ):
        data = finished_build
        attempt = data["parts"][0]["attempts"][0]
        assert (
            client.patch(
                f"/api/v1/multipart-builds/{data['id']}/archive",
                headers=auth_headers,
                json={"version": data["version"], "archived": True},
            ).status_code
            == 200
        )
        response = client.post(
            f"/api/v1/multipart-builds/{data['id']}/attempts/{attempt['id']}/confirm",
            headers=auth_headers,
            json={"version": 0, "valid_units": 3, "idempotency_key": "archived"},
        )
        assert response.status_code == 409
        assert response.json()["detail"] == "build_archived"


@pytest.fixture
def hundred_piece_build(client, auth_headers, composition):
    assembly, revision = composition
    created = client.post(
        "/api/v1/multipart-builds",
        headers=auth_headers,
        json={
            "multipart_model_id": assembly["id"],
            "name": "Hundred legs",
            "object_quantity": 25,
        },
    )
    assert created.status_code == 201, created.text
    data = created.json()
    selected = client.patch(
        f"/api/v1/multipart-builds/{data['id']}/parts/{data['parts'][0]['id']}",
        headers=auth_headers,
        json={"version": data["version"], "revision_id": revision.id},
    )
    assert selected.status_code == 200, selected.text
    return selected.json()


def _plan_url(build):
    return (
        f"/api/v1/multipart-builds/{build['id']}/parts/{build['parts'][0]['id']}/plan"
    )


def _queue_url(build):
    return (
        f"/api/v1/multipart-builds/{build['id']}/parts/{build['parts'][0]['id']}/queue"
    )


class TestSavePartPlan:
    """The plan a person made for a part outlives the page that made it."""

    @pytest.fixture
    def printer(self, make_printer):
        return make_printer(name="Neptune 4")

    @pytest.fixture
    def planned(self, client, auth_headers, hundred_piece_build, printer):
        saved = client.put(
            _plan_url(hundred_piece_build),
            headers=auth_headers,
            json={
                "version": hundred_piece_build["version"],
                "units_per_job": 40,
                "job_count": 3,
                "strategy": "manual",
                "printer_id": printer.id,
            },
        )
        assert saved.status_code == 200, saved.text
        return saved.json()

    def test_a_build_without_a_plan_reports_none(self, hundred_piece_build):
        assert hundred_piece_build["parts"][0]["plan"] is None

    def test_reopening_a_build_returns_the_saved_plan(
        self, client, auth_headers, planned, printer
    ):
        reopened = client.get(
            f"/api/v1/multipart-builds/{planned['id']}", headers=auth_headers
        )

        part = reopened.json()["parts"][0]
        assert part["plan"] == {
            "units_per_job": 40,
            "job_count": 3,
            "remaining_units": 100,
            "revision_id": part["revision_id"],
            "strategy": "manual",
            "printer_id": printer.id,
            "target_group": None,
            "changes": [],
        }

    def test_saving_again_replaces_the_plan(self, client, auth_headers, planned):
        response = client.put(
            _plan_url(planned),
            headers=auth_headers,
            json={
                "version": planned["version"],
                "units_per_job": 25,
                "job_count": 4,
                "strategy": "least_busy",
            },
        )

        plan = response.json()["parts"][0]["plan"]
        assert (plan["units_per_job"], plan["job_count"]) == (25, 4)
        assert (plan["strategy"], plan["printer_id"]) == ("least_busy", None)

    def test_a_new_revision_marks_the_plan_for_review(
        self, client, auth_headers, planned, db_session, make_file
    ):
        part = planned["parts"][0]
        other = make_file(
            db_session.get(Model, part["selected_model_id"]),
            file_type=FileType.GCODE,
            filename="two-legs.gcode",
        )

        response = client.patch(
            f"/api/v1/multipart-builds/{planned['id']}/parts/{part['id']}",
            headers=auth_headers,
            json={"version": planned["version"], "revision_id": other.id},
        )

        plan = response.json()["parts"][0]["plan"]
        assert plan["changes"] == ["revision"]
        assert plan["printer_id"] is not None

    def test_queued_runs_mark_the_plan_for_review_once_cancelled(
        self, client, auth_headers, planned, db_session
    ):
        queued = client.post(
            _queue_url(planned),
            headers=auth_headers,
            json={
                "version": planned["version"],
                "units_per_job": 25,
                "job_count": 1,
                "routing": {"strategy": "least_busy"},
            },
        )
        assert queued.status_code == 201, queued.text
        assert queued.json()["parts"][0]["plan"]["changes"] == []
        job = db_session.exec(select(PrintJob)).one()
        attempt = queued.json()["parts"][0]["attempts"][0]
        job.state = PrintJobState.FAILED
        db_session.add(job)
        db_session.commit()

        confirmed = client.post(
            f"/api/v1/multipart-builds/{planned['id']}/attempts/{attempt['id']}/confirm",
            headers=auth_headers,
            json={"version": 0, "valid_units": 0, "idempotency_key": "none"},
        )

        plan = confirmed.json()["parts"][0]["plan"]
        assert plan["remaining_units"] == 75
        assert plan["changes"] == ["remaining"]

    def test_a_deleted_printer_keeps_the_plan_manual(
        self, client, auth_headers, planned, printer, db_session
    ):
        db_session.delete(db_session.get(Printer, printer.id))
        db_session.commit()

        reopened = client.get(
            f"/api/v1/multipart-builds/{planned['id']}", headers=auth_headers
        )

        plan = reopened.json()["parts"][0]["plan"]
        assert (plan["strategy"], plan["printer_id"]) == ("manual", None)
        assert plan["changes"] == ["printer"]

    def test_queueing_remembers_the_printer_that_was_chosen(
        self, client, auth_headers, hundred_piece_build, printer
    ):
        queued = client.post(
            _queue_url(hundred_piece_build),
            headers=auth_headers,
            json={
                "version": hundred_piece_build["version"],
                "units_per_job": 50,
                "job_count": 1,
                "routing": {"strategy": "manual", "printer_id": printer.id},
            },
        )

        assert queued.status_code == 201, queued.text
        plan = queued.json()["parts"][0]["plan"]
        assert (plan["strategy"], plan["printer_id"]) == ("manual", printer.id)
        assert plan["remaining_units"] == 50

    def test_queueing_some_runs_leaves_the_plan_for_the_rest(
        self, client, auth_headers, hundred_piece_build
    ):
        queued = client.post(
            _queue_url(hundred_piece_build),
            headers=auth_headers,
            json={
                "version": hundred_piece_build["version"],
                "units_per_job": 20,
                "job_count": 3,
            },
        )

        assert queued.status_code == 201, queued.text
        plan = queued.json()["parts"][0]["plan"]
        assert (plan["remaining_units"], plan["job_count"]) == (40, 2)

    def test_a_stale_plan_does_not_overwrite_a_newer_build(
        self, client, auth_headers, planned
    ):
        response = client.put(
            _plan_url(planned),
            headers=auth_headers,
            json={
                "version": planned["version"] - 1,
                "units_per_job": 1,
                "job_count": 1,
                "strategy": "least_busy",
            },
        )

        assert response.status_code == 409, response.text
        assert response.json()["detail"] == "build_version_conflict"

    def test_a_plan_needs_a_selected_revision(self, client, auth_headers, build):
        data, _ = build

        response = client.put(
            _plan_url(data),
            headers=auth_headers,
            json={
                "version": data["version"],
                "units_per_job": 1,
                "job_count": 1,
                "strategy": "least_busy",
            },
        )

        assert response.status_code == 409, response.text
        assert response.json()["detail"] == "build_revision_required"

    @pytest.mark.parametrize(
        "field",
        [
            pytest.param({"units_per_job": 1.5}, id="fractional-units"),
            pytest.param({"units_per_job": 0}, id="no-units"),
            pytest.param({"job_count": 0}, id="no-jobs"),
            pytest.param({"strategy": "manual"}, id="manual-without-printer"),
        ],
    )
    def test_refuses_a_plan_nobody_could_print(
        self, client, auth_headers, hundred_piece_build, field
    ):
        response = client.put(
            _plan_url(hundred_piece_build),
            headers=auth_headers,
            json={
                "version": hundred_piece_build["version"],
                "units_per_job": 1,
                "job_count": 1,
                "strategy": "least_busy",
                **field,
            },
        )

        assert response.status_code == 422, response.text

    def test_duplicating_a_build_keeps_the_chosen_printer(
        self, client, auth_headers, planned, printer
    ):
        copy = client.post(
            f"/api/v1/multipart-builds/{planned['id']}/duplicate",
            headers=auth_headers,
            json={"name": "Second batch"},
        )

        plan = copy.json()["parts"][0]["plan"]
        assert (plan["units_per_job"], plan["printer_id"]) == (40, printer.id)


class TestQueueAgainstCurrentBalance:
    def test_refuses_runs_planned_against_another_balance(
        self, client, auth_headers, hundred_piece_build, db_session
    ):
        response = client.post(
            _queue_url(hundred_piece_build),
            headers=auth_headers,
            json={
                "version": hundred_piece_build["version"],
                "units_per_job": 50,
                "job_count": 1,
                "expected_remaining_units": 50,
            },
        )

        assert response.status_code == 409, response.text
        assert response.json()["detail"] == "build_balance_changed"
        assert db_session.exec(select(PrintJob)).all() == []

    def test_accepts_runs_planned_against_the_current_balance(
        self, client, auth_headers, hundred_piece_build
    ):
        response = client.post(
            _queue_url(hundred_piece_build),
            headers=auth_headers,
            json={
                "version": hundred_piece_build["version"],
                "units_per_job": 50,
                "job_count": 1,
                "expected_remaining_units": 100,
            },
        )

        assert response.status_code == 201, response.text
        assert response.json()["parts"][0]["unreserved_units"] == 50


def _reopen(client, headers, build):
    response = client.get(f"/api/v1/multipart-builds/{build['id']}", headers=headers)
    assert response.status_code == 200, response.text
    return response.json()["parts"][0]


class TestAttemptJob:
    """History says where each job went and what happened to it."""

    @pytest.fixture
    def away(self, make_printer):
        return make_printer(name="P2S", status=PrinterStatus.OFFLINE)

    @pytest.fixture
    def waiting(self, client, auth_headers, hundred_piece_build, away):
        queued = client.post(
            _queue_url(hundred_piece_build),
            headers=auth_headers,
            json={
                "version": hundred_piece_build["version"],
                "units_per_job": 100,
                "routing": {"strategy": "manual", "printer_id": away.id},
            },
        )
        assert queued.status_code == 201, queued.text
        return queued.json()

    def test_a_waiting_attempt_reports_its_printer_with_the_reason(self, waiting, away):
        attempt = waiting["parts"][0]["attempts"][0]

        assert attempt["state"] == "queued"
        assert attempt["job"] == {
            "printer_id": away.id,
            "printer_name": "P2S",
            "target_group": None,
            "blocked_reason": "printer_unavailable",
            "hold_reason": None,
            "error": None,
        }

    def test_an_attempt_follows_its_job_to_another_printer(
        self, client, auth_headers, waiting, make_printer
    ):
        other = make_printer(name="Creality K1")
        attempt = waiting["parts"][0]["attempts"][0]
        moved = client.patch(
            f"/api/v1/fleet/queue/{attempt['job_id']}",
            headers=auth_headers,
            json={"strategy": "manual", "printer_id": other.id},
        )
        assert moved.status_code == 200, moved.text

        job = _reopen(client, auth_headers, waiting)["attempts"][0]["job"]

        assert (job["printer_id"], job["printer_name"]) == (other.id, "Creality K1")
        assert job["blocked_reason"] is None

    def test_a_failed_attempt_reports_its_cause(
        self, client, auth_headers, waiting, db_session
    ):
        attempt = waiting["parts"][0]["attempts"][0]
        job = db_session.get(PrintJob, attempt["job_id"])
        job.state = PrintJobState.FAILED
        job.error = "Lost communication with MCU 'mcu'"
        db_session.add(job)
        db_session.commit()

        failed = _reopen(client, auth_headers, waiting)["attempts"][0]

        assert failed["state"] == "failed"
        assert failed["job"]["error"] == "Lost communication with MCU 'mcu'"

    @pytest.mark.parametrize("granted", [False, True])
    def test_only_a_reader_of_the_printer_sees_the_job(
        self,
        client,
        waiting,
        away,
        db_session,
        make_collection,
        make_user,
        headers_for,
        grant_role,
        grant_printer_role,
        granted,
    ):
        collection = make_collection("Shared")
        stored = db_session.get(MultipartBuild, waiting["id"])
        stored.collection_id = collection.id
        db_session.add(stored)
        db_session.commit()
        member = make_user()
        grant_role(member, collection)
        if granted:
            grant_printer_role(member, away, PrinterRole.VIEW)

        attempt = _reopen(client, headers_for(member), waiting)["attempts"][0]

        assert attempt["state"] == "queued"
        assert (attempt["job"] is not None) is granted

    def test_a_job_withdrawn_from_the_queue_has_no_destination(
        self, client, auth_headers, waiting
    ):
        attempt = waiting["parts"][0]["attempts"][0]
        withdrawn = client.delete(
            f"/api/v1/fleet/queue/{attempt['job_id']}", headers=auth_headers
        )
        assert withdrawn.is_success, withdrawn.text

        attempt = _reopen(client, auth_headers, waiting)["attempts"][0]

        assert attempt["state"] == "cancelled"
        assert attempt["job"] is None


class TestListArchivedBuilds:
    def test_including_archived_builds_keeps_the_active_ones(
        self, client, auth_headers, build
    ):
        original, _ = build
        base = "/api/v1/multipart-builds"
        copy = client.post(
            f"{base}/{original['id']}/duplicate",
            headers=auth_headers,
            json={"name": "Archived copy"},
        ).json()
        client.patch(
            f"{base}/{copy['id']}/archive",
            headers=auth_headers,
            json={"version": copy["version"], "archived": True},
        )

        listed = client.get(
            base, headers=auth_headers, params={"include_archived": True}
        )

        assert [item["id"] for item in listed.json()] == [copy["id"], original["id"]]


class TestQueueToGroup:
    """A group is a limit: its jobs wait rather than print anywhere else."""

    ROUTING = {"strategy": "least_busy", "target_group": "F31-B"}

    @pytest.fixture
    def grouped(self, make_printer):
        return make_printer(name="Neptune 4", group="F31-B")

    @pytest.fixture
    def outside(self, make_printer):
        return make_printer(name="Idle K1", group="F31-A")

    @pytest.fixture
    def planned(self, client, auth_headers, hundred_piece_build, grouped):
        saved = client.put(
            _plan_url(hundred_piece_build),
            headers=auth_headers,
            json={
                "version": hundred_piece_build["version"],
                "units_per_job": 50,
                "job_count": 2,
                **self.ROUTING,
            },
        )
        assert saved.status_code == 200, saved.text
        return saved.json()

    def _queue(self, client, headers, build, **routing):
        return client.post(
            _queue_url(build),
            headers=headers,
            json={
                "version": build["version"],
                "units_per_job": 50,
                "job_count": 1,
                "routing": {**self.ROUTING, **routing},
            },
        )

    def test_pieces_go_to_a_printer_of_the_group(
        self, client, auth_headers, hundred_piece_build, outside, grouped
    ):
        queued = self._queue(client, auth_headers, hundred_piece_build)

        assert queued.status_code == 201, queued.text
        job = queued.json()["parts"][0]["attempts"][0]["job"]
        assert (job["printer_id"], job["target_group"]) == (grouped.id, "F31-B")

    def test_pieces_wait_when_only_other_groups_are_free(
        self, client, auth_headers, hundred_piece_build, outside, grouped, db_session
    ):
        grouped.status = PrinterStatus.OFFLINE
        db_session.add(grouped)
        db_session.commit()

        queued = self._queue(client, auth_headers, hundred_piece_build)

        assert queued.status_code == 201, queued.text
        job = queued.json()["parts"][0]["attempts"][0]["job"]
        assert (job["printer_id"], job["target_group"]) == (None, "F31-B")
        assert job["blocked_reason"] == "no_eligible_printer"

    def test_reopening_a_build_returns_the_planned_group(
        self, client, auth_headers, planned
    ):
        plan = _reopen(client, auth_headers, planned)["plan"]

        assert (plan["strategy"], plan["target_group"]) == ("least_busy", "F31-B")
        assert plan["changes"] == []

    def test_queueing_remembers_the_group_for_the_rest(
        self, client, auth_headers, hundred_piece_build, grouped
    ):
        queued = self._queue(client, auth_headers, hundred_piece_build)

        plan = queued.json()["parts"][0]["plan"]
        assert (plan["target_group"], plan["remaining_units"]) == ("F31-B", 50)

    def test_a_printer_that_automatic_routing_ignores_is_not_planned(
        self, client, auth_headers, hundred_piece_build, outside
    ):
        queued = client.post(
            _queue_url(hundred_piece_build),
            headers=auth_headers,
            json={
                "version": hundred_piece_build["version"],
                "units_per_job": 50,
                "job_count": 1,
                "routing": {"strategy": "least_busy", "printer_id": outside.id},
            },
        )

        assert queued.status_code == 201, queued.text
        plan = queued.json()["parts"][0]["plan"]
        assert (plan["strategy"], plan["printer_id"]) == ("least_busy", None)

    def test_duplicating_a_build_keeps_the_group(self, client, auth_headers, planned):
        copy = client.post(
            f"/api/v1/multipart-builds/{planned['id']}/duplicate",
            headers=auth_headers,
            json={"name": "Second batch"},
        )

        assert copy.status_code == 201, copy.text
        assert copy.json()["parts"][0]["plan"]["target_group"] == "F31-B"

    def test_a_group_left_without_printers_stays_in_the_plan(
        self, client, auth_headers, planned, grouped, db_session
    ):
        grouped.group = "F31-C"
        db_session.add(grouped)
        db_session.commit()

        plan = _reopen(client, auth_headers, planned)["plan"]

        assert (plan["strategy"], plan["target_group"]) == ("least_busy", "F31-B")
        assert plan["changes"] == ["group"]

    def test_choosing_every_printer_again_clears_the_group(
        self, client, auth_headers, planned
    ):
        saved = client.put(
            _plan_url(planned),
            headers=auth_headers,
            json={
                "version": planned["version"],
                "units_per_job": 50,
                "job_count": 2,
                "strategy": "least_busy",
            },
        )

        assert saved.json()["parts"][0]["plan"]["target_group"] is None

    @pytest.mark.parametrize(
        "routing",
        [
            pytest.param({"target_group": ""}, id="empty"),
            pytest.param({"target_group": "   "}, id="blank"),
            pytest.param({"target_group": "x" * 129}, id="too-long"),
            pytest.param({"strategy": "manual", "printer_id": 1}, id="one-printer"),
            pytest.param({"strategy": "default"}, id="default-printer"),
            pytest.param({"printer_id": 1}, id="group-with-printer"),
        ],
    )
    @pytest.mark.parametrize("operation", ["plan", "queue"])
    def test_refuses_a_group_it_could_not_keep(
        self,
        client,
        auth_headers,
        hundred_piece_build,
        grouped,
        db_session,
        routing,
        operation,
    ):
        if operation == "queue":
            response = self._queue(client, auth_headers, hundred_piece_build, **routing)
        else:
            response = client.put(
                _plan_url(hundred_piece_build),
                headers=auth_headers,
                json={
                    "version": hundred_piece_build["version"],
                    "units_per_job": 50,
                    "job_count": 2,
                    **self.ROUTING,
                    **routing,
                },
            )

        assert response.status_code == 422, response.text
        assert db_session.exec(select(PrintJob)).all() == []

    def test_a_member_cannot_send_pieces_to_a_group(
        self,
        client,
        hundred_piece_build,
        grouped,
        db_session,
        make_collection,
        make_user,
        headers_for,
        grant_role,
        grant_printer_role,
    ):
        collection = make_collection("Shared")
        part = hundred_piece_build["parts"][0]
        for row in (
            db_session.get(MultipartBuild, hundred_piece_build["id"]),
            db_session.get(Model, part["selected_model_id"]),
        ):
            row.collection_id = collection.id
            db_session.add(row)
        db_session.commit()
        member = make_user()
        grant_role(member, collection, CollectionRole.EDIT)
        grant_printer_role(member, grouped)

        response = self._queue(client, headers_for(member), hundred_piece_build)

        assert response.status_code == 403, response.text
        assert response.json()["detail"] == "printer_permission_denied"
        assert db_session.exec(select(PrintJob)).all() == []
