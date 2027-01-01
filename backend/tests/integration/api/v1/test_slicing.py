"""Authenticated slicing from a Library Artifact to a private, reviewable draft."""

import hashlib
from datetime import timedelta
from uuid import uuid4

import pytest
from sqlmodel import select

from app.core.config import _overlay, settings
from app.db.models import (
    CollectionRole,
    File,
    FileRevisionStatus,
    Job,
    JobKind,
    Model,
    SliceRequest,
    StagingLease,
)
from app.modules.storage.storage_backend.runtime import get_backend
from tests.factories.meshes import box_stl
from tests.factories.printers import build_material_slot, build_printer_tool
from tests.factories.slicing import CONFIG, PROFILE, RUNNER, slice_input
from tests.factories.storage import store_owned_bytes

_ROOT = "/api/v1/slicing"
_REQUESTS = f"{_ROOT}/requests"


@pytest.fixture
def plate(local_storage, make_file, make_model, make_collection, db_session):
    _overlay.update(slicing_runner=str(RUNNER), slicing_config=str(CONFIG))
    mesh = box_stl(10, 12, 16)
    digest = hashlib.sha256(mesh).hexdigest()
    backend = get_backend()
    model = make_model(collection=make_collection())
    key = backend.blob_key(model.slug, 1, "test.stl")
    store_owned_bytes(db_session, backend, key, mesh, object_kind="artifact")
    artifact = make_file(
        model, filename="test.stl", path=key, size_bytes=len(mesh), sha256=digest
    )
    db_session.commit()
    return slice_input(
        artifact.model_id, artifact.design_version_id, artifact.id, digest
    ).model_dump(mode="json")


@pytest.fixture
def loaded_spool(db_session, make_printer, plate):
    printer = make_printer(model_name=PROFILE.machine_model)
    build_printer_tool(db_session, printer)
    slot = build_material_slot(db_session, printer, spool_id=7)
    plate["configuration"].update(
        printer_id=printer.id, feed_id="manual:slot0", spool_id=slot.spool_id
    )
    return slot


def _validate(client, headers, plate):
    return client.post(f"{_ROOT}/validate", headers=headers, json=plate)


def _validated(client, headers, plate):
    checked = _validate(client, headers, plate)
    assert checked.status_code == 200, checked.text
    return {
        "input": plate,
        "validation_token": checked.json()["validation_token"],
        "idempotency_key": uuid4().hex,
    }


def _submit(client, headers, plate):
    request = _validated(client, headers, plate)
    submitted = client.post(_REQUESTS, headers=headers, json=request)
    assert submitted.status_code == 202, submitted.text
    return submitted.json()["id"]


class TestSlicingDiscovery:
    def test_is_disabled_on_an_ordinary_installation(self, client, auth_headers):
        reply = client.get(f"{_ROOT}/engines", headers=auth_headers)
        assert reply.status_code == 200
        assert reply.json() == {"engines": [], "enabled": False}

    @pytest.mark.parametrize(
        ("method", "path"),
        [
            ("GET", "engines"),
            ("GET", "profiles"),
            ("POST", "sources"),
            ("POST", "validate"),
            ("POST", "requests"),
            ("GET", "requests"),
            ("GET", "requests/example"),
            ("POST", "requests/example/cancel"),
            ("POST", "requests/example/save"),
            ("GET", "requests/example/gcode"),
            ("GET", "requests/example/sources/1"),
            ("GET", "compare"),
        ],
    )
    def test_requires_authentication_for_slicing(self, client, method, path):
        assert client.request(method, f"{_ROOT}/{path}").status_code == 401

    def test_classifies_missing_profiles_when_disabled(self, client, auth_headers):
        reply = client.get(
            f"{_ROOT}/profiles", params={"engine_id": "0"}, headers=auth_headers
        )

        assert reply.status_code == 409, reply.text
        assert reply.json() == {"detail": "slicing_unavailable"}

    def test_reports_an_unknown_engine(self, client, auth_headers, plate):
        reply = client.get(
            f"{_ROOT}/profiles", params={"engine_id": "other"}, headers=auth_headers
        )

        assert reply.status_code == 404, reply.text
        assert reply.json() == {"detail": "slicing_unavailable"}

    def test_reports_a_partial_installation(self, client, auth_headers):
        _overlay.update(slicing_runner="relative/path")
        reply = client.get(f"{_ROOT}/engines", headers=auth_headers)
        assert reply.status_code == 503
        assert reply.json()["detail"] == "slicing_unavailable"

    def test_serves_approved_profiles(self, client, auth_headers, plate):
        discovery = client.get(f"{_ROOT}/engines", headers=auth_headers).json()
        engine = discovery["engines"][0]
        reply = client.get(
            f"{_ROOT}/profiles",
            params={"engine_id": engine["id"]},
            headers=auth_headers,
        )
        assert reply.status_code == 200
        assert (
            reply.json()["profiles"][0]["defaults"]
            == plate["configuration"]["settings"]
        )


@pytest.fixture
def editing_operator(db_session, plate, make_user, headers_for, grant_role):
    operator = make_user()
    model = db_session.get(Model, plate["model_id"])
    grant = grant_role(operator, model.collection_id, CollectionRole.EDIT)

    def demote():
        grant.role = CollectionRole.VIEW
        db_session.commit()

    return headers_for(operator), demote


def _stage_extra(client, headers, plate, mesh):
    return client.post(
        f"{_ROOT}/sources",
        data={"model_id": plate["model_id"]},
        files={"file": ("clip.stl", mesh, "model/stl")},
        headers=headers,
    )


class TestSlicePermissions:
    def test_declines_extra_parts_when_disabled(
        self, client, auth_headers, plate, db_session
    ):
        _overlay.update(slicing_runner="", slicing_config="")
        before = set(settings.incoming_dir.iterdir())

        reply = _stage_extra(client, auth_headers, plate, box_stl(6, 8, 10))

        assert reply.status_code == 409, reply.text
        assert reply.json() == {"detail": "slicing_unavailable"}
        assert db_session.exec(select(StagingLease)).all() == []
        assert set(settings.incoming_dir.iterdir()) == before

    def test_requires_edit_access_to_stage_extra_parts(
        self, client, plate, editing_operator
    ):
        headers, demote = editing_operator
        demote()

        reply = _stage_extra(client, headers, plate, box_stl(6, 8, 10))

        assert reply.status_code == 403
        assert reply.json()["detail"] == "collection_permission_denied"

    def test_requires_edit_access_to_validate_a_slice(
        self, client, plate, editing_operator
    ):
        headers, demote = editing_operator
        demote()

        reply = _validate(client, headers, plate)

        assert reply.status_code == 403
        assert reply.json()["detail"] == "collection_permission_denied"

    def test_refuses_a_valid_receipt_after_permission_changes(
        self, client, db_session, plate, editing_operator
    ):
        headers, demote = editing_operator
        request = _validated(client, headers, plate)
        demote()

        reply = client.post(_REQUESTS, headers=headers, json=request)

        assert reply.status_code == 403
        assert reply.json()["detail"] == "collection_permission_denied"
        assert not db_session.exec(select(SliceRequest)).all()
        assert not db_session.exec(
            select(Job).where(Job.kind == JobKind.SLICING_SLICE)
        ).all()

    @pytest.mark.parametrize(
        ("method", "path"),
        [
            ("GET", "requests?model_id={model}"),
            ("GET", "requests/{key}"),
            ("GET", "requests/{key}/gcode"),
            ("GET", "requests/{key}/sources/1"),
            ("GET", "compare?left={key}&right={key}"),
            ("POST", "requests/{key}/cancel"),
            ("POST", "requests/{key}/save"),
        ],
    )
    def test_protects_owned_requests_after_loss_of_edit_access(
        self, client, plate, editing_operator, work_engine, method, path
    ):
        headers, demote = editing_operator
        if path.endswith("/sources/1"):
            staged = _stage_extra(client, headers, plate, box_stl(6, 8, 10))
            assert staged.status_code == 201
            plate["extras"].append(staged.json())
            objects = plate["configuration"]["objects"]
            objects.append({**objects[0], "source": 1, "x": 45})
        key = _submit(client, headers, plate)
        if not path.endswith("/cancel"):
            work_engine.drain()
            status = client.get(f"{_REQUESTS}/{key}", headers=headers)
            assert status.json()["stage"] == "completed", status.text
        demote()
        url = f"{_ROOT}/" + path.format(key=key, model=plate["model_id"])
        payload = {"revision_label": None} if path.endswith("/save") else None

        reply = client.request(method, url, headers=headers, json=payload)

        assert reply.status_code == 403
        assert reply.json()["detail"] == "collection_permission_denied"


class TestSliceValidation:
    def test_rejects_validation_when_disabled(
        self, client, auth_headers, plate, db_session
    ):
        _overlay.update(slicing_runner="", slicing_config="")

        reply = _validate(client, auth_headers, plate)

        assert reply.status_code == 409, reply.text
        assert reply.json() == {"detail": "slicing_unavailable"}
        assert db_session.exec(select(SliceRequest)).all() == []

    def test_rejects_a_read_only_credential(self, client, user_headers, plate):
        assert (
            _validate(
                client, user_headers(is_superuser=True, scope="read"), plate
            ).status_code
            == 401
        )

    def test_rejects_a_configuration_edited_after_validation(
        self, client, auth_headers, plate
    ):
        request = _validated(client, auth_headers, plate)
        request["input"]["configuration"]["settings"]["wall_loops"] = 4

        reply = client.post(_REQUESTS, headers=auth_headers, json=request)

        assert reply.status_code == 409
        assert reply.json()["detail"] == "slicing_stale"

    def test_refuses_a_spool_changed_before_validation(
        self, client, auth_headers, db_session, plate, loaded_spool
    ):
        loaded_spool.spool_id = 8
        db_session.commit()

        reply = _validate(client, auth_headers, plate)

        assert reply.status_code == 409
        assert reply.json()["detail"] == "slicing_spool_changed"

    @pytest.mark.parametrize("tracked", [True, False], ids=["tracked", "untracked"])
    def test_refreshes_the_feed_when_a_spool_has_moved(
        self, client, auth_headers, db_session, plate, loaded_spool, tracked
    ):
        if not tracked:
            loaded_spool.spool_id = None
            plate["configuration"]["spool_id"] = None
            db_session.commit()
            _validated(client, auth_headers, plate)
        db_session.delete(loaded_spool)
        db_session.commit()

        reply = _validate(client, auth_headers, plate)

        assert reply.status_code == 409
        assert reply.json()["detail"] == "slicing_spool_changed"

    def test_rejects_spool_replacement_after_validation(
        self, client, auth_headers, db_session, plate, loaded_spool
    ):
        request = _validated(client, auth_headers, plate)
        loaded_spool.spool_id = 8
        db_session.commit()

        reply = client.post(_REQUESTS, headers=auth_headers, json=request)

        assert reply.status_code == 409
        assert reply.json()["detail"] == "slicing_spool_changed"

    def test_accepts_fresh_observations_of_the_same_spool(
        self, client, auth_headers, db_session, plate, loaded_spool
    ):
        request = _validated(client, auth_headers, plate)
        loaded_spool.observed_at += timedelta(seconds=2)
        db_session.commit()

        reply = client.post(_REQUESTS, headers=auth_headers, json=request)

        assert reply.status_code == 202, reply.text
        assert reply.json()["plan"]["target"]["feed"]["spool_id"] == 7

    def test_rejects_another_operators_confirmation(
        self, client, auth_headers, plate, user_headers
    ):
        request = _validated(client, auth_headers, plate)

        reply = client.post(
            _REQUESTS, headers=user_headers(is_superuser=True), json=request
        )

        assert reply.status_code == 409

    def test_rejects_a_forged_receipt(self, client, auth_headers, plate):
        request = {
            "input": plate,
            "validation_token": "untrusted",
            "idempotency_key": uuid4().hex,
        }
        assert (
            client.post(_REQUESTS, headers=auth_headers, json=request).status_code
            == 409
        )

    def test_rejects_a_replaced_source(self, client, auth_headers, plate):
        plate["source_sha256"] = "0" * 64
        assert _validate(client, auth_headers, plate).status_code == 409

    def test_refuses_an_invalid_plate_without_creating_work(
        self, client, auth_headers, plate
    ):
        plate["configuration"]["objects"][0]["x"] = 160
        reply = _validate(client, auth_headers, plate)
        assert reply.status_code == 422
        assert reply.json()["detail"] == "slicing_invalid_plate"
        assert client.get(
            _REQUESTS, headers=auth_headers, params={"model_id": plate["model_id"]}
        ).json() == {"items": [], "next_cursor": None}


class TestSliceRequests:
    def test_replays_the_same_submission_when_the_provider_is_offline(
        self, client, auth_headers, plate
    ):
        request = _validated(client, auth_headers, plate)
        first = client.post(_REQUESTS, headers=auth_headers, json=request)
        assert first.status_code == 202
        assert first.json()["stage"] == "queued"
        _overlay.update(slicing_runner="", slicing_config="")
        reply = client.post(_REQUESTS, headers=auth_headers, json=request)
        assert reply.status_code == 202
        assert reply.json() == first.json()

    def test_identifies_each_slice_in_history(self, client, auth_headers, plate):
        plate["configuration"]["settings"]["wall_loops"] = 4
        identifier = _submit(client, auth_headers, plate)

        reply = client.get(
            _REQUESTS, params={"model_id": plate["model_id"]}, headers=auth_headers
        )

        assert reply.status_code == 200
        (entry,) = reply.json()["items"]
        assert reply.json()["next_cursor"] is None
        assert entry["id"] == identifier
        assert entry["material"] == PROFILE.material
        assert entry["settings"] == plate["configuration"]["settings"]
        assert "plan" not in entry

    def test_pages_to_older_slices_after_cancellation(
        self, client, auth_headers, plate
    ):
        first = _submit(client, auth_headers, plate)
        second = _submit(client, auth_headers, plate)
        client.post(f"{_REQUESTS}/{second}/cancel", headers=auth_headers)
        params = {"model_id": plate["model_id"], "limit": 1}

        page = client.get(_REQUESTS, params=params, headers=auth_headers).json()

        assert [item["id"] for item in page["items"]] == [second]
        assert page["items"][0]["stage"] == "cancelled"
        assert page["next_cursor"] == second
        older = client.get(
            _REQUESTS,
            params={**params, "before": page["next_cursor"]},
            headers=auth_headers,
        ).json()
        assert [item["id"] for item in older["items"]] == [first]
        assert older["next_cursor"] is None

    def test_rejects_unknown_history_cursors(self, client, auth_headers, plate):
        reply = client.get(
            _REQUESTS,
            headers=auth_headers,
            params={"model_id": plate["model_id"], "before": uuid4().hex},
        )
        assert reply.status_code == 404
        assert reply.json()["detail"] == "slicing_not_found"

    def test_does_not_accept_post_validation_edits_to_another_plate(
        self, client, auth_headers, plate
    ):
        configuration = plate["configuration"]
        configuration["other_plates"] = [
            {
                "number": 2,
                "objects": configuration["objects"],
                "settings": dict(configuration["settings"]),
            }
        ]
        request = _validated(client, auth_headers, plate)
        configuration["other_plates"][0]["settings"]["wall_loops"] = 8

        reply = client.post(_REQUESTS, headers=auth_headers, json=request)

        assert reply.status_code == 409
        assert reply.json()["detail"] == "slicing_stale"

    def test_persists_each_plate_layout_with_its_reviewed_output(
        self, client, auth_headers, plate, work_engine, db_session
    ):
        configuration = plate["configuration"]
        configuration.update(
            plate_number=2,
            other_plates=[
                {
                    "number": 1,
                    "objects": [{**configuration["objects"][0], "x": -34}],
                    "settings": {**configuration["settings"], "wall_loops": 5},
                }
            ],
        )
        identifier = _submit(client, auth_headers, plate)
        work_engine.drain()
        url = f"{_REQUESTS}/{identifier}"
        saved = client.post(
            f"{url}/save", json={"revision_label": "Plate 2"}, headers=auth_headers
        )
        assert saved.status_code == 200, saved.text
        _overlay.update(slicing_runner="", slicing_config="")

        reopened = client.get(url, headers=auth_headers).json()

        assert reopened["plan"]["configuration"] == configuration
        revision = db_session.get(File, reopened["revision_file_id"])
        assert revision.design_version_id == plate["design_version_id"]
        assert revision.revision_status == FileRevisionStatus.NEEDS_TEST
        assert not revision.is_recommended
        page = client.get(
            _REQUESTS, params={"model_id": plate["model_id"]}, headers=auth_headers
        ).json()
        (entry,) = page["items"]
        assert entry["plate_number"] == 2
        assert entry["plate_count"] == 2

    def test_keeps_the_preview_private(
        self, client, auth_headers, user_headers, plate, work_engine
    ):
        identifier = _submit(client, auth_headers, plate)
        work_engine.drain()
        url = f"{_REQUESTS}/{identifier}/gcode"
        response = client.get(url, headers=auth_headers)
        status = client.get(f"{_REQUESTS}/{identifier}", headers=auth_headers).json()
        assert status["stage"] == "completed", status
        assert (
            status["result"]["sha256"] == hashlib.sha256(response.content).hexdigest()
        )
        assert b"G1 X130" in response.content
        assert "no-store" in response.headers["cache-control"]
        assert (
            client.get(url, headers=user_headers(is_superuser=True)).status_code == 404
        )

    def test_cancels_only_its_own_work(
        self, client, auth_headers, user_headers, plate, work_engine
    ):
        identifier = _submit(client, auth_headers, plate)
        url = f"{_REQUESTS}/{identifier}"
        assert (
            client.post(
                f"{url}/cancel", headers=user_headers(is_superuser=True)
            ).status_code
            == 404
        )
        assert (
            client.post(f"{url}/cancel", headers=auth_headers).json()["stage"]
            == "cancelled"
        )
        work_engine.drain()
        assert client.get(url, headers=auth_headers).json()["stage"] == "cancelled"

    def test_compares_repeated_slices(self, client, auth_headers, plate, work_engine):
        first = _submit(client, auth_headers, plate)
        plate["configuration"]["settings"]["wall_loops"] = 3
        plate["configuration"]["objects"][0]["rz"] = 20
        second = _submit(client, auth_headers, plate)
        work_engine.drain()

        response = client.get(
            f"{_ROOT}/compare",
            headers=auth_headers,
            params={"left": first, "right": second},
        )

        assert response.status_code == 200, response.text
        delta = response.json()
        assert delta["changed_settings"] == ["wall_loops"]
        assert delta["placement_changed"] is True
        assert delta["profile_changed"] is delta["source_changed"] is False
        assert (delta["seconds_delta"], delta["grams_delta"], delta["cost_delta"]) == (
            600,
            5,
            None,
        )

    def test_compares_repeated_spool_observations_as_the_same_profile(
        self, client, auth_headers, db_session, plate, loaded_spool, work_engine
    ):
        first = _submit(client, auth_headers, plate)
        loaded_spool.observed_at += timedelta(seconds=2)
        db_session.commit()
        second = _submit(client, auth_headers, plate)
        work_engine.drain()

        response = client.get(
            f"{_ROOT}/compare",
            headers=auth_headers,
            params={"left": first, "right": second},
        )

        assert response.status_code == 200, response.text
        assert response.json()["profile_changed"] is False

    def test_saves_an_unpromoted_revision(
        self, client, auth_headers, plate, work_engine, db_session
    ):
        identifier = _submit(client, auth_headers, plate)
        work_engine.drain()
        saved = client.post(
            f"{_REQUESTS}/{identifier}/save",
            json={"revision_label": "Bench trial"},
            headers=auth_headers,
        )

        assert saved.status_code == 200, saved.text
        assert saved.json()["stage"] == "saved"
        file = db_session.get(File, saved.json()["revision_file_id"])
        assert file.design_version_id == plate["design_version_id"]
        assert file.revision_status == FileRevisionStatus.NEEDS_TEST
        assert not file.is_recommended

    def test_exports_the_previewed_revision_with_the_provider_disabled(
        self, client, auth_headers, plate, work_engine, user_headers
    ):
        identifier = _submit(client, auth_headers, plate)
        work_engine.drain()
        url = f"{_REQUESTS}/{identifier}"
        saved = client.post(
            f"{url}/save", json={"revision_label": None}, headers=auth_headers
        )
        assert saved.status_code == 200
        _overlay.update(slicing_runner="", slicing_config="")

        reply = client.get(f"{url}/gcode", headers=auth_headers)

        assert reply.status_code == 200
        assert (
            hashlib.sha256(reply.content).hexdigest()
            == saved.json()["result"]["sha256"]
        )
        assert int(reply.headers["content-length"]) == len(reply.content)
        assert "no-store" in reply.headers["cache-control"]
        assert (
            client.get(
                f"{url}/gcode", headers=user_headers(is_superuser=True)
            ).status_code
            == 404
        )

    def test_refuses_changed_revision_bytes_before_sending_a_download(
        self, client, auth_headers, plate, work_engine, db_session
    ):
        identifier = _submit(client, auth_headers, plate)
        work_engine.drain()
        url = f"{_REQUESTS}/{identifier}"
        saved = client.post(
            f"{url}/save", json={"revision_label": None}, headers=auth_headers
        )
        assert saved.status_code == 200
        file = db_session.get(File, saved.json()["revision_file_id"])
        path = get_backend().direct_path(file.path)
        assert path is not None
        path.write_bytes(b"x" * file.size_bytes)

        reply = client.get(f"{url}/gcode", headers=auth_headers)

        assert reply.status_code == 409
        assert reply.json()["detail"] == "slicing_stale"

    def test_reuses_a_local_mesh_for_separate_plates(
        self, client, auth_headers, plate, work_engine
    ):
        extra = box_stl(6, 8, 10)
        staged = _stage_extra(client, auth_headers, plate, extra)
        assert staged.status_code == 201
        plate["extras"].append(staged.json())
        config = plate["configuration"]
        config["objects"].append({**config["objects"][0], "source": 1, "x": 45})
        identifiers = []
        for number in (1, 2):
            config["plate_number"] = number
            config["other_plates"] = [
                {
                    "number": 3 - number,
                    "objects": config["objects"],
                    "settings": config["settings"],
                }
            ]
            identifiers.append(_submit(client, auth_headers, plate))
            work_engine.drain()

        assert len(set(identifiers)) == 2
        for number, identifier in enumerate(identifiers, 1):
            url = f"{_REQUESTS}/{identifier}"
            result = client.get(url, headers=auth_headers).json()
            assert result["stage"] == "completed"
            assert result["plan"]["configuration"]["plate_number"] == number
            assert result["plan"]["extras"] == [staged.json()]
            assert client.get(f"{url}/sources/1", headers=auth_headers).content == extra

    def test_preserves_an_extra_mesh_for_private_preview_only(
        self, client, auth_headers, plate, work_engine
    ):
        extra = box_stl(6, 8, 10)
        staged = _stage_extra(client, auth_headers, plate, extra)
        assert staged.status_code == 201, staged.text
        plate["extras"].append(staged.json())
        objects = plate["configuration"]["objects"]
        objects.append({**objects[0], "source": 1, "x": 45})
        identifier = _submit(client, auth_headers, plate)
        work_engine.drain()

        url = f"{_REQUESTS}/{identifier}"
        assert client.get(f"{url}/sources/1", headers=auth_headers).content == extra
        assert client.get(f"{url}/sources/2", headers=auth_headers).status_code == 404
        assert (
            client.post(
                f"{url}/save", json={"revision_label": None}, headers=auth_headers
            ).status_code
            == 409
        )
