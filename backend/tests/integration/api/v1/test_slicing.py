"""Authenticated slicing from a Library Artifact to a private, reviewable draft."""

import hashlib
import json
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from pathlib import Path
from uuid import uuid4

import pytest
from sqlmodel import select

from app.core.config import _overlay, settings
from app.core.time import ensure_utc, utcnow
from app.db.models import (
    ArtifactMaterialRequirement,
    CollectionRole,
    File,
    FileRevisionStatus,
    FileType,
    Job,
    JobKind,
    Model,
    SliceRequest,
    StagingLease,
)
from app.modules.ingestion import staging_cleanup
from app.modules.slicing import projects, provider
from app.modules.storage.storage_backend.runtime import get_backend
from app.runtime import preparation_runtime
from app.schemas.slicing import ProjectIdentity
from tests.factories.geometry import three_mf
from tests.factories.meshes import box_stl
from tests.factories.printers import build_material_slot, build_printer_tool
from tests.factories.slicing import CONFIG, PROFILE, RUNNER, slice_input
from tests.factories.slicing_browser import (
    PRESET,
    WASM,
    browser_bundle,
    browser_preset,
    trust_bundle,
)
from tests.factories.slicing_program import browser_program
from tests.factories.storage import store_owned_bytes
from tests.paths import FIXTURES_DIR

_ROOT = "/api/v1/slicing"
_REQUESTS = f"{_ROOT}/requests"


@pytest.fixture
def plate(local_storage, make_file, make_model, make_collection, db_session, request):
    _overlay.update(slicing_runner=str(RUNNER), slicing_config=str(CONFIG))
    mesh = box_stl(*getattr(request, "param", (10, 12, 16)))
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


def _fingerprint(client, headers, engine_id):
    available = client.get(f"{_ROOT}/engines", headers=headers).json()["engines"]
    return next(row["provider_sha256"] for row in available if row["id"] == engine_id)


@pytest.fixture
def registered(tmp_path, plate, client, auth_headers):
    registry = tmp_path / "providers.json"
    registry.write_text(
        json.dumps(
            {
                "providers": [
                    {
                        "id": name,
                        "label": name.title(),
                        "execution": mode,
                        "runner": str(RUNNER),
                        "config": str(CONFIG),
                        "enabled": True,
                    }
                    for name, mode in (("primary", "server"), ("desk", "desktop"))
                ]
            }
        )
    )
    _overlay.update(slicing_providers=str(registry))
    plate["configuration"].update(
        engine_id="desk", provider_sha256=_fingerprint(client, auth_headers, "desk")
    )
    return registry


class TestSlicingDiscovery:
    def test_routes_the_slice_to_the_chosen_installation(
        self, client, auth_headers, plate, registered
    ):
        engine = next(
            row
            for row in client.get(f"{_ROOT}/engines", headers=auth_headers).json()[
                "engines"
            ]
            if row["id"] == "desk"
        )
        assert engine["execution"] == "desktop"
        assert len(engine["provider_sha256"]) == 64
        reply = client.get(
            f"{_ROOT}/profiles", params={"engine_id": "desk"}, headers=auth_headers
        )
        assert reply.status_code == 200, reply.text
        slice_id = _submit(client, auth_headers, plate)
        draft = client.get(f"{_REQUESTS}/{slice_id}", headers=auth_headers).json()
        assert draft["plan"]["engine"] == engine
        assert draft["plan"]["configuration"]["engine_id"] == "desk"

    def test_refuses_provider_replacement_before_validation(
        self, client, auth_headers, plate, registered, db_session, monkeypatch
    ):
        changed = json.loads(registered.read_bytes())
        changed["providers"][1]["execution"] = "server"
        registered.write_text(json.dumps(changed))
        received = []
        monkeypatch.setattr(
            provider, "validate_plate", lambda *args: received.append(args)
        )

        reply = _validate(client, auth_headers, plate)

        assert reply.status_code == 409, reply.text
        assert reply.json()["detail"] == "slicing_stale"
        assert not received
        assert db_session.exec(select(SliceRequest)).first() is None

    def test_requires_the_selected_installation_fingerprint(
        self, client, auth_headers, plate, registered, monkeypatch
    ):
        del plate["configuration"]["provider_sha256"]
        received = []
        monkeypatch.setattr(
            provider, "validate_plate", lambda *args: received.append(args)
        )

        reply = _validate(client, auth_headers, plate)

        assert reply.status_code == 409, reply.text
        assert reply.json()["detail"] == "slicing_stale"
        assert not received

    def test_refuses_provider_replacement_after_validation(
        self, client, auth_headers, plate, registered, db_session
    ):
        request = _validated(client, auth_headers, plate)
        other = registered.with_name("another.json")
        other.write_bytes(CONFIG.read_bytes())
        changed = json.loads(registered.read_bytes())
        changed["providers"][1]["config"] = str(other)
        registered.write_text(json.dumps(changed))
        reply = client.post(_REQUESTS, headers=auth_headers, json=request)
        assert reply.status_code == 409, reply.text
        assert reply.json()["detail"] == "slicing_stale"
        assert db_session.exec(select(SliceRequest)).first() is None

    def test_is_disabled_on_an_ordinary_installation(self, client, auth_headers):
        reply = client.get(f"{_ROOT}/engines", headers=auth_headers)
        assert reply.status_code == 200
        assert reply.json() == {"engines": [], "enabled": False}

    @pytest.mark.parametrize(
        ("method", "path"),
        [
            ("GET", "engines"),
            ("GET", "profiles"),
            ("GET", "project"),
            ("GET", "project/geometry"),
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
        assert delta["placement_pairs"] == [{"number": 1, "previous_number": 1}]
        assert delta["artifact_changed"] is False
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


@pytest.fixture
def painted(plate, tmp_path, make_filament_profile, db_session):
    data = json.loads(CONFIG.read_bytes())
    data["capabilities"] = ["color_paint", "multicolor"]
    data["profiles"][0]["multicolor"] = True
    trusted = tmp_path / "multicolor.json"
    trusted.write_text(json.dumps(data))
    _overlay.update(slicing_config=str(trusted))
    base = make_filament_profile(material="PLA", cost_per_kg=10)
    detail = make_filament_profile(material="PLA", cost_per_kg=20)
    db_session.commit()
    config = plate["configuration"]
    primary = {
        "color": "#11AAFF",
        "profile_id": PROFILE.id,
        "profile_sha256": PROFILE.sha256,
    }
    config["filament_profile_id"] = base.id
    config["filaments"] = [
        primary,
        {**primary, "color": "#EE0000", "supply": {"filament_profile_id": detail.id}},
        {**primary, "color": "#00FF00"},
    ]
    config["objects"][0]["colors"] = [{"first": 0, "last": 4, "filament": 2}]
    return plate, detail


class TestPaintedPlate:
    def test_records_materials_actually_consumed(
        self, painted, client, auth_headers, db_session, work_engine
    ):
        plate, _ = painted
        identifier = _submit(client, auth_headers, plate)
        work_engine.drain()

        reply = client.post(
            f"{_REQUESTS}/{identifier}/save",
            json={"revision_label": "Two colors"},
            headers=auth_headers,
        )
        assert reply.status_code == 200, reply.text
        saved = reply.json()
        assert saved["result"]["cost"]["material"] == 0.16
        assert saved["result"]["filament_grams"] == [4, 6, 0]
        revision = db_session.get(File, saved["revision_file_id"])
        assert revision.revision_status == FileRevisionStatus.NEEDS_TEST
        assert revision.design_version_id == plate["design_version_id"]
        requirements = db_session.exec(
            select(ArtifactMaterialRequirement).where(
                ArtifactMaterialRequirement.file_id == revision.id
            )
        ).all()
        assert {(r.tool_index, r.material_type, r.color_hex) for r in requirements} == {
            (0, "PLA", "#11AAFF"),
            (1, "PLA", "#EE0000"),
        }

    def test_binds_the_palette_to_preflight(self, painted, client, auth_headers):
        plate, _ = painted
        request = _validated(client, auth_headers, plate)
        request["input"]["configuration"]["filaments"][1]["color"] = "#000000"

        reply = client.post(_REQUESTS, json=request, headers=auth_headers)

        assert reply.status_code == 409
        assert reply.json()["detail"] == "slicing_stale"

    def test_rejects_secondary_inventory_repricing(
        self, painted, client, auth_headers, db_session
    ):
        plate, profile = painted
        request = _validated(client, auth_headers, plate)
        profile.cost_per_kg = 25
        db_session.add(profile)
        db_session.commit()

        reply = client.post(_REQUESTS, json=request, headers=auth_headers)

        assert reply.status_code == 409
        assert reply.json()["detail"] == "slicing_stale"


@pytest.fixture
def imported_source(
    local_storage, make_file, make_model, make_collection, db_session, tmp_path
):
    data = json.loads(CONFIG.read_bytes())
    data["capabilities"] = [
        "multicolor",
        "color_paint",
        "modifiers",
        "object_settings",
        "support_paint",
    ]
    data["profiles"][0]["multicolor"] = True
    trusted = tmp_path / "source-profiles.json"
    trusted.write_text(json.dumps({**data, "fault": "capture_request"}))
    _overlay.update(slicing_runner=str(RUNNER), slicing_config=str(trusted))

    def create(kind="3mf", *, simple=True):
        model = make_model(collection=make_collection())
        source = (
            FIXTURES_DIR / "cascadio_material.stp"
            if kind == "step"
            else FIXTURES_DIR / "project-conversion" / "orca-2.5.3.3mf"
        )
        content = three_mf() if kind == "3mf" and simple else source.read_bytes()
        digest = hashlib.sha256(content).hexdigest()
        backend = get_backend()
        key = backend.blob_key(model.slug, 1, source.name)
        store_owned_bytes(db_session, backend, key, content, object_kind="artifact")
        artifact = make_file(
            model,
            filename=source.name,
            file_type=FileType(kind),
            path=key,
            size_bytes=len(content),
            sha256=digest,
        )
        db_session.commit()
        return {
            "format": kind,
            "model_id": model.id,
            "design_version_id": artifact.design_version_id,
            "source_file_id": artifact.id,
            "source_sha256": digest,
        }

    return create


def _prepared(client, headers, params):
    response = client.get(f"{_ROOT}/project", headers=headers, params=params)
    assert response.status_code == 200, response.text
    data = response.json()
    manifest = data["manifest"]
    item = slice_input(**{k: v for k, v in params.items() if k != "format"}).model_dump(
        mode="json"
    )
    item["project"] = {**data["project"], "acknowledged": True}
    config = item["configuration"]
    if len(manifest["filaments"]) > 1:
        config["filaments"] = [
            {
                "profile_id": PROFILE.id,
                "profile_sha256": PROFILE.sha256,
                "color": row["color"],
            }
            for row in manifest["filaments"]
        ]
    layouts = [
        {
            "number": plate["number"],
            "objects": plate["objects"],
            "settings": {
                **config["settings"],
                **{
                    k: v
                    for k, v in manifest["settings"].items()
                    if k in config["settings"]
                },
                **{
                    k: v
                    for k, v in plate["settings"].items()
                    if k in config["settings"]
                },
                "enable_support": True,
            },
        }
        for plate in manifest["plates"]
    ]
    chosen = layouts.pop()
    config.update(
        plate_number=chosen["number"],
        objects=chosen["objects"],
        settings=chosen["settings"],
        other_plates=layouts,
    )
    return item


class TestProjectPreparation:
    @pytest.mark.parametrize("disconnect", [True, False])
    def test_geometry_releases_the_preparation_thread_before_delivery(
        self, imported_source, db_session, make_user, disconnect
    ):
        operator = make_user(superuser=True)
        project = ProjectIdentity.model_validate(imported_source())
        stream, length = projects.geometry(db_session, operator, project)
        try:
            assert preparation_runtime.current_permit() is None
            with ThreadPoolExecutor(max_workers=1) as pool:
                if disconnect:
                    pool.submit(stream.close).result()
                    assert list(stream) == []
                else:
                    assert len(pool.submit(b"".join, stream).result()) == length
        finally:
            stream.close()
        assert (
            projects.describe(db_session, operator, project).manifest.source_sha256
            == project.source_sha256
        )

    @pytest.mark.parametrize("kind", ["step", "3mf"])
    def test_returns_a_verified_stream_of_parts(
        self, imported_source, client, auth_headers, kind
    ):
        params = imported_source(kind, simple=False)
        response = client.get(
            f"{_ROOT}/project/geometry", params=params, headers=auth_headers
        )

        assert response.status_code == 200, response.content[:128]
        assert "no-store" in response.headers["cache-control"]
        assert int(response.headers["content-length"]) == len(response.content)
        offset = 4 + int.from_bytes(response.content[:4], "little")
        document = json.loads(response.content[4:offset])
        assert (
            document
            == client.get(
                f"{_ROOT}/project", params=params, headers=auth_headers
            ).json()
        )
        assert document["manifest"]["source_sha256"] == params["source_sha256"]
        assert document["project"]["acknowledged"] is False
        for index, part in enumerate(document["manifest"]["parts"]):
            mesh = response.content[offset : offset + part["size_bytes"]]
            assert (
                hashlib.sha256(mesh).hexdigest() == document["project"]["parts"][index]
            )
            assert len(mesh) == 84 + 50 * part["triangles"]
            offset += len(mesh)
        assert offset == len(response.content)

    @pytest.mark.parametrize("endpoint", ["project", "project/geometry"])
    def test_limits_visibility_to_model_editors(
        self,
        imported_source,
        client,
        endpoint,
        db_session,
        make_user,
        headers_for,
        grant_role,
    ):
        params = imported_source()
        model = db_session.get(Model, params["model_id"])
        user = make_user()
        grant_role(user, model.collection_id, CollectionRole.VIEW)

        response = client.get(
            f"{_ROOT}/{endpoint}", params=params, headers=headers_for(user)
        )

        assert response.status_code == 403

    @pytest.mark.parametrize(
        "change",
        [
            {"model_id": 9999},
            {"design_version_id": 9999},
            {"source_sha256": "a" * 64},
            {"format": "step"},
            {"source_file_id": 9999},
            {"format": "gcode"},
        ],
        ids=["model", "version", "digest", "rename", "id", "invalid-format"],
    )
    def test_bounds_project_discovery_to_the_source(
        self, imported_source, client, auth_headers, change
    ):
        response = client.get(
            f"{_ROOT}/project/geometry",
            params={**imported_source(), **change},
            headers=auth_headers,
        )

        assert response.status_code in {404, 409, 422}
        assert "manifest" not in response.json()

    def test_requires_an_explicit_project_review(
        self, imported_source, client, auth_headers
    ):
        item = _prepared(client, auth_headers, imported_source("step"))
        item["project"]["acknowledged"] = False

        reply = _validate(client, auth_headers, item)

        assert reply.status_code == 422
        assert reply.json()["detail"] == "slicing_project_review"

    @pytest.mark.parametrize(
        "change",
        [
            {"parts": ["0" * 64]},
            {"warnings": ["hidden"]},
            {"manifest_sha256": "d" * 64},
        ],
        ids=["parts", "warnings", "digest"],
    )
    def test_checks_the_reviewed_representation(
        self, imported_source, client, auth_headers, change
    ):
        item = _prepared(client, auth_headers, imported_source())
        item["project"].update(change)

        reply = _validate(client, auth_headers, item)

        assert reply.status_code == 409, reply.text
        assert reply.json()["detail"] == "slicing_stale"

    @pytest.mark.parametrize("kind", ["step", "3mf"])
    def test_queues_a_project_revision(
        self,
        imported_source,
        client,
        auth_headers,
        kind,
        work_engine,
        db_session,
        tmp_path,
    ):
        params = imported_source(kind, simple=False)
        item = _prepared(client, auth_headers, params)
        identifier = _submit(client, auth_headers, item)
        work_engine.drain()

        detail = client.get(f"{_REQUESTS}/{identifier}", headers=auth_headers).json()
        assert detail["stage"] == "completed", detail
        assert detail["plan"]["source_sha256"] == params["source_sha256"]
        assert detail["plan"]["project"] == item["project"]
        assert (
            detail["plan"]["configuration"]["objects"]
            == item["configuration"]["objects"]
        )
        actual = json.loads((tmp_path / "slice.json").read_bytes())
        assert actual["stls"] == ["model.stl"]
        assert actual["request"]["objects"][0]["source"] == 0
        assert actual["request"]["source_sha256"] == item["project"]["parts"][-1]
        assert actual["request"]["source_sha256"] != params["source_sha256"]
        listed = client.get(
            _REQUESTS, params={"model_id": params["model_id"]}, headers=auth_headers
        ).json()
        assert listed["items"][0]["plate_count"] == (2 if kind == "3mf" else 1)
        reply = client.post(
            f"{_REQUESTS}/{identifier}/save",
            json={"revision_label": None},
            headers=auth_headers,
        )
        assert reply.status_code == 200, reply.text
        revision = db_session.get(File, reply.json()["revision_file_id"])
        assert revision.design_version_id == params["design_version_id"]
        assert revision.revision_status == FileRevisionStatus.NEEDS_TEST
        assert not revision.is_recommended

    def test_prevents_a_project_disguised_as_stl(
        self, imported_source, client, auth_headers
    ):
        params = imported_source()
        params.pop("format")
        reply = _validate(
            client, auth_headers, slice_input(**params).model_dump(mode="json")
        )

        assert reply.status_code == 422
        assert reply.json()["detail"] == "slicing_invalid_source"

    def test_detects_project_tampering_after_admission(
        self, imported_source, client, auth_headers, db_session, work_engine
    ):
        params = imported_source()
        item = _prepared(client, auth_headers, params)
        identifier = _submit(client, auth_headers, item)
        file = db_session.get(File, params["source_file_id"])
        Path(file.path).write_bytes(b"corrupt")
        work_engine.drain()

        detail = client.get(f"{_REQUESTS}/{identifier}", headers=auth_headers).json()

        assert detail["stage"] == "failed"
        assert detail["result"] is None
        assert detail["revision_file_id"] is None


@pytest.fixture
def browser_plate(plate, client, auth_headers, tmp_path, monkeypatch):
    folder, _ = browser_bundle(tmp_path, monkeypatch)
    catalog = client.get(
        f"{_ROOT}/profiles", params={"engine_id": "browser"}, headers=auth_headers
    )
    assert catalog.status_code == 200, catalog.text
    profile = catalog.json()["profiles"][0]
    plate["configuration"].update(
        engine_id="browser",
        provider_sha256=_fingerprint(client, auth_headers, "browser"),
        profile_id=profile["id"],
        profile_sha256=profile["sha256"],
        settings=profile["defaults"],
    )
    return folder, plate


@pytest.fixture
def client_program(plate, client, auth_headers, tmp_path, monkeypatch):
    folder, content = browser_bundle(tmp_path, monkeypatch)
    preset = browser_preset(PROFILE.machine_model)
    preset["machine"].update(
        name=PROFILE.machine,
        extruder_offset=["0x2"],
        printable_area=["0x0", "256x0", "256x256", "0x256"],
        printable_height="250",
    )
    preset["process"].update(
        PROFILE.defaults.model_dump(mode="json"),
        name=PROFILE.process,
        initial_layer_print_height="0.2",
    )
    preset["filaments"][0]["name"] = PROFILE.filament
    content[PRESET] = json.dumps(preset).encode()
    (folder / PRESET).write_bytes(content[PRESET])
    trust_bundle(monkeypatch, content)
    plan = plate["configuration"]
    plan.update(
        engine_id="browser",
        provider_sha256=_fingerprint(client, auth_headers, "browser"),
        profile_id=Path(PRESET).stem,
        profile_sha256=hashlib.sha256(content[PRESET]).hexdigest(),
    )
    plan["objects"][0].update(x=-15.5, y=-26)
    return _validated(client, auth_headers, plate), browser_program(
        monkeypatch
    ).encode()


class TestBrowserEngine:
    _ASSET = f"{_ROOT}/browser/runtime/engine-st.mjs"
    _CLIENT = f"{_ROOT}/browser/requests"

    @staticmethod
    def _upload(client, headers, request, *, gcode=b"untrusted bytes", sha=None):
        data = {
            "submission": request,
            "sha256": sha or hashlib.sha256(gcode).hexdigest(),
            "warnings": [],
        }
        return client.post(
            TestBrowserEngine._CLIENT,
            headers=headers,
            data={"delivery": json.dumps(data)},
            files={"file": ("client.gcode", gcode)},
        )

    @pytest.mark.parametrize("plate", [(25.5, 0.5, 0.2)], indirect=True)
    def test_renews_a_delayed_browser_preview(
        self, client, auth_headers, client_program, db_session, work_engine
    ):
        submission, program = client_program
        result = self._upload(client, auth_headers, submission, gcode=program)
        assert result.status_code == 202, result.text
        url = f"{_REQUESTS}/{result.json()['id']}"
        lease = db_session.exec(select(StagingLease)).one()
        lease.expires_at = utcnow() - timedelta(hours=1)
        db_session.commit()
        assert staging_cleanup.prune_expired(db_session) == (0, 0)
        db_session.commit()
        earliest = utcnow() + timedelta(hours=settings.staging_import_lease_hours)

        work_engine.drain()

        draft = client.get(url, headers=auth_headers).json()
        assert draft["stage"] == "completed", draft
        db_session.refresh(lease)
        request = db_session.get_one(SliceRequest, draft["id"])
        assert ensure_utc(lease.expires_at) >= earliest
        assert request.expires_at == lease.expires_at
        assert staging_cleanup.prune_expired(db_session) == (0, 0)
        db_session.commit()
        assert client.get(f"{url}/gcode", headers=auth_headers).content == program

    @pytest.mark.parametrize("plate", [(25.5, 0.5, 0.2)], indirect=True)
    def test_preserves_the_verified_browser_draft_as_a_trial_revision(
        self, client, auth_headers, client_program, plate, db_session, work_engine
    ):
        submission, program = client_program
        result = self._upload(client, auth_headers, submission, gcode=program)
        assert result.status_code == 202, result.text
        url = f"{_REQUESTS}/{result.json()['id']}"

        work_engine.drain()
        draft = client.get(url, headers=auth_headers).json()
        assert draft["stage"] == "completed", draft
        assert draft["result"]["layers"] == 1
        assert draft["result"]["grams"] == 0.34
        assert draft["result"]["warnings"] == ["browser_generated"]
        assert draft["plan"]["source_sha256"] == plate["source_sha256"]
        assert draft["revision_file_id"] is None
        saved = client.post(
            f"{url}/save", json={"revision_label": "Browser test"}, headers=auth_headers
        )
        assert saved.status_code == 200, saved.text
        revision = db_session.get(File, saved.json()["revision_file_id"])
        assert revision.design_version_id == plate["design_version_id"]
        assert revision.revision_status == FileRevisionStatus.NEEDS_TEST
        assert not revision.is_recommended
        assert revision.sha256 == hashlib.sha256(program).hexdigest()
        assert client.get(f"{url}/gcode", headers=auth_headers).content == program

    def test_refuses_a_shorter_browser_result_before_publication(
        self, client, auth_headers, client_program, work_engine
    ):
        submission, program = client_program
        result = self._upload(client, auth_headers, submission, gcode=program)
        assert result.status_code == 202, result.text
        url = f"{_REQUESTS}/{result.json()['id']}"

        work_engine.drain()

        draft = client.get(url, headers=auth_headers).json()
        assert draft["stage"] == "failed"
        assert draft["error"] == "slicing_browser_output"
        assert draft["result"] is None
        assert draft["revision_file_id"] is None
        assert client.get(f"{url}/gcode", headers=auth_headers).status_code == 409

    @pytest.mark.parametrize("stage", ["cancelled", "failed"])
    def test_reclaims_terminal_browser_uploads(
        self, client, auth_headers, client_program, db_session, work_engine, stage
    ):
        submission, program = client_program
        result = self._upload(client, auth_headers, submission, gcode=program)
        assert result.status_code == 202, result.text
        url = f"{_REQUESTS}/{result.json()['id']}"
        path = Path(db_session.exec(select(StagingLease)).one().path)
        db_session.commit()
        if stage == "cancelled":
            assert client.post(f"{url}/cancel", headers=auth_headers).status_code == 200
        work_engine.drain()

        assert client.get(url, headers=auth_headers).json()["stage"] == stage
        staging_cleanup.prune_expired(db_session)
        db_session.commit()

        assert not path.exists()
        assert db_session.exec(select(StagingLease)).first() is None
        assert client.get(url, headers=auth_headers).json()["stage"] == stage

    def test_protects_a_substituted_browser_upload(
        self, client, auth_headers, client_program, db_session, work_engine, tmp_path
    ):
        submission, program = client_program
        result = self._upload(client, auth_headers, submission, gcode=program)
        assert result.status_code == 202, result.text
        path = Path(db_session.exec(select(StagingLease)).one().path)
        db_session.commit()
        replacement = tmp_path / "replacement.gcode"
        replacement.write_bytes(b"other upload")
        replacement.replace(path)

        work_engine.drain()

        url = f"{_REQUESTS}/{result.json()['id']}"
        assert client.get(url, headers=auth_headers).json()["stage"] == "failed"
        assert staging_cleanup.prune_expired(db_session) == (0, 0)
        lease = db_session.exec(select(StagingLease)).one()
        assert ensure_utc(lease.expires_at) <= utcnow()
        assert path.read_bytes() == b"other upload"

    def test_keeps_browser_discovery_when_the_server_installation_fails(
        self, client, auth_headers, browser_plate, tmp_path, monkeypatch
    ):
        monkeypatch.setitem(
            _overlay, "slicing_providers", str(tmp_path / "missing.json")
        )

        reply = client.get(f"{_ROOT}/engines", headers=auth_headers)

        assert reply.status_code == 200, reply.text
        assert [row["id"] for row in reply.json()["engines"]] == ["browser"]
        assert reply.json()["unavailable"][0]["execution"] == "server"
        assert str(tmp_path) not in reply.text

    def test_runtime_requires_authentication(self, client):
        assert client.get(self._ASSET).status_code == 401

    def test_runtime_disabled_by_default(self, client, auth_headers):
        reply = client.get(self._ASSET, headers=auth_headers)
        assert reply.status_code == 404
        assert reply.json()["detail"] == "slicing_unavailable"
        assert (
            client.get(
                f"{_ROOT}/profiles",
                params={"engine_id": "browser"},
                headers=auth_headers,
            ).status_code
            == 404
        )

    def test_isolates_a_missing_browser_runtime(
        self, client, auth_headers, plate, tmp_path
    ):
        _overlay.update(slicing_browser_runtime=str(tmp_path))
        found = client.get(f"{_ROOT}/engines", headers=auth_headers)
        assert found.status_code == 200
        assert found.json()["unavailable"][0]["execution"] == "browser"
        assert found.json()["engines"][0]["id"] == "orca"
        assert str(tmp_path) not in found.text
        reply = client.get(self._ASSET, headers=auth_headers)
        assert reply.status_code == 503
        assert reply.json()["detail"] == "slicing_browser_invalid"
        _validated(client, auth_headers, plate)

    def test_requires_the_exact_browser_delivery(
        self, client, auth_headers, plate, db_session
    ):
        request = _validated(client, auth_headers, plate)
        response = self._upload(client, auth_headers, request)
        assert response.status_code == 422
        assert response.json()["detail"] == "slicing_browser_output"
        assert db_session.exec(select(SliceRequest)).first() is None

    @pytest.mark.parametrize("case", ["missing", "sha", "malformed", "empty"])
    def test_rejects_bad_client_forms_before_enqueue(
        self, client, auth_headers, browser_plate, db_session, case
    ):
        _, item = browser_plate
        request = _validated(client, auth_headers, item)
        if case == "missing":
            del request["validation_token"]
        if case == "malformed":
            request["input"]["configuration"]["post_process"] = "not supported"
        response = self._upload(
            client,
            auth_headers,
            request,
            sha="0" * 64 if case == "sha" else None,
            gcode=b"" if case == "empty" else b"diagnostic",
        )
        assert response.status_code == 422, response.text
        assert db_session.exec(select(SliceRequest)).first() is None
        assert db_session.exec(select(StagingLease)).first() is None

    def test_cannot_submit_a_browser_slice_as_a_server_job(
        self, client, auth_headers, plate, db_session
    ):
        request = _validated(client, auth_headers, plate)
        request["input"]["configuration"]["engine_id"] = "browser"
        response = client.post(_REQUESTS, headers=auth_headers, json=request)
        assert response.status_code == 422
        assert response.json()["detail"] == "slicing_browser_output"
        assert db_session.exec(select(SliceRequest)).first() is None

    def test_rejects_a_disabled_provider_after_preparing_the_client_upload(
        self, client, auth_headers, plate, db_session
    ):
        request = _validated(client, auth_headers, plate)
        request["input"]["configuration"]["engine_id"] = "browser"
        response = self._upload(client, auth_headers, request)
        assert response.status_code == 404, response.text
        assert response.json()["detail"] == "slicing_unavailable"
        assert db_session.exec(select(SliceRequest)).first() is None
        assert db_session.exec(select(StagingLease)).first() is None

    def test_stages_client_bytes_for_verification_without_trusting_the_result(
        self, client, auth_headers, browser_plate, db_session, work_engine
    ):
        _, item = browser_plate
        submission = _validated(client, auth_headers, item)
        response = self._upload(client, auth_headers, submission)
        assert response.status_code == 202, response.text
        status = response.json()
        identifier = status["id"]
        assert status["stage"] == "queued"
        assert status["result"] is None
        assert status["plan"]["warnings"] == ["browser_generated"]
        assert db_session.exec(select(StagingLease)).one().job_id == status["job_id"]
        assert (
            client.get(
                f"{_REQUESTS}/{identifier}/gcode", headers=auth_headers
            ).status_code
            == 409
        )
        work_engine.drain()
        reply = client.get(f"{_REQUESTS}/{identifier}", headers=auth_headers).json()
        assert reply["stage"] == "failed"
        assert reply["error"] == "slicing_browser_output"
        assert reply["result"] is None
        assert reply["revision_file_id"] is None

    def test_serves_only_authenticated_pinned_assets(
        self, client, auth_headers, tmp_path, monkeypatch
    ):
        _, content = browser_bundle(tmp_path, monkeypatch)
        root = f"{_ROOT}/browser/runtime"
        for name, media in (
            (WASM, "application/wasm"),
            ("engine-st.mjs", "application/javascript"),
            (PRESET, "application/json"),
        ):
            reply = client.get(f"{root}/{name}", headers=auth_headers)
            assert reply.content == content[name]
            assert reply.headers["content-type"] == media
            assert reply.headers["x-content-type-options"] == "nosniff"
            assert "no-store" in reply.headers["cache-control"]
            assert "private" in reply.headers["cache-control"]
        assert (
            client.get(f"{root}/config.json", headers=auth_headers).status_code == 404
        )

    def test_discloses_browser_without_a_native_provider(
        self, client, auth_headers, tmp_path, monkeypatch
    ):
        browser_bundle(tmp_path, monkeypatch)
        found = client.get(f"{_ROOT}/engines", headers=auth_headers).json()
        assert found["enabled"]
        assert [row["execution"] for row in found["engines"]] == ["browser"]
        catalog = client.get(
            f"{_ROOT}/profiles", headers=auth_headers, params={"engine_id": "browser"}
        )
        assert [item["id"] for item in catalog.json()["profiles"]] == [
            "bbl-x1c-0.4",
            "muon3d-m1-0.4",
        ]
        assert "unpublished" not in catalog.text

    def test_replays_a_delivery_by_digest(
        self, client, auth_headers, browser_plate, db_session
    ):
        _, item = browser_plate
        submission = _validated(client, auth_headers, item)
        first = self._upload(client, auth_headers, submission)
        other = self._upload(client, auth_headers, submission)
        conflict = self._upload(client, auth_headers, submission, gcode=b"substituted")
        assert first.status_code == other.status_code == 202
        assert first.json()["id"] == other.json()["id"]
        assert conflict.status_code == 409
        assert len(db_session.exec(select(StagingLease)).all()) == 1

    def test_preserves_cancellation_before_verification(
        self, client, auth_headers, browser_plate, work_engine
    ):
        _, item = browser_plate
        created = self._upload(
            client, auth_headers, _validated(client, auth_headers, item)
        )
        resource = f"{_REQUESTS}/{created.json()['id']}"
        assert (
            client.post(f"{resource}/cancel", headers=auth_headers).status_code == 200
        )
        work_engine.drain()
        reply = client.get(resource, headers=auth_headers).json()
        assert reply["stage"] == "cancelled"
        assert reply["result"] is None
        assert client.get(f"{resource}/gcode", headers=auth_headers).status_code == 409

    def test_refuses_a_replaced_runtime_before_verification(
        self, client, auth_headers, browser_plate, work_engine
    ):
        folder, item = browser_plate
        created = self._upload(
            client, auth_headers, _validated(client, auth_headers, item)
        )
        (folder / PRESET).unlink()
        work_engine.drain()
        reply = client.get(
            f"{_REQUESTS}/{created.json()['id']}", headers=auth_headers
        ).json()
        assert reply["stage"] == "failed"
        assert reply["error"] == "slicing_stale"

    def test_refuses_stale_geometry_before_verification(
        self, client, auth_headers, browser_plate, work_engine, db_session
    ):
        _, item = browser_plate
        created = self._upload(
            client, auth_headers, _validated(client, auth_headers, item)
        )
        artifact = db_session.get(File, item["source_file_id"])
        Path(artifact.path).write_bytes(b"corrupt")
        work_engine.drain()
        reply = client.get(
            f"{_REQUESTS}/{created.json()['id']}", headers=auth_headers
        ).json()
        assert reply["stage"] == "failed"
        assert reply["error"] == "slicing_invalid_source"

    def test_verifies_browser_placement_against_the_profile(
        self, client, auth_headers, browser_plate
    ):
        _, item = browser_plate
        item["configuration"]["objects"][0]["x"] = 500
        response = _validate(client, auth_headers, item)
        assert response.status_code == 422
        assert response.json()["detail"] == "slicing_invalid_plate"
