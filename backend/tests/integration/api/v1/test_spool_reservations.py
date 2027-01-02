"""Stock review advertises only valid corrections for the current queue.

Administrators can repair a waiting job before dispatch. Only a durable hold
can be released, and failed corrections preserve the job's verified plan.
"""

from __future__ import annotations

from contextlib import contextmanager
from time import time
from uuid import uuid4

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlmodel import Session, select

from app.core.security import (
    DelegatedMCPIdentity,
    McpPrinterOperation,
    delegated_mcp_identity,
)
from app.db.models import ApiKeyAccess, LibraryRevision, User
from app.modules.identity.auth import create_access_token, create_api_key
from tests.factories.protocols import MakeUser

ROOT = "/api/v1/spoolman/reservations"
_PREVIEW = {"mode": "send", "file_id": 1, "printer_id": 1}
_ACCOUNTING = {"spools": [{"spool_id": 3, "resolution": "already_accounted"}]}
_ROUTES = [
    ("GET", "/queue", None),
    ("POST", "/preview", _PREVIEW),
    ("PUT", "/margin", {"margin_g": "2.5"}),
    ("POST", "/queue/1/decision", {"action": "release"}),
    ("POST", "/attempts/1/accounting", _ACCOUNTING),
]


@pytest.fixture(autouse=True)
def reject_provider_io(monkeypatch: pytest.MonkeyPatch) -> None:
    def unexpected(
        _self: httpx.HTTPTransport, request: httpx.Request
    ) -> httpx.Response:
        pytest.fail(f"Unexpected provider I/O: {request.method} {request.url.host}")

    async def unexpected_async(
        _self: httpx.AsyncHTTPTransport, request: httpx.Request
    ) -> httpx.Response:
        pytest.fail(f"Unexpected provider I/O: {request.method} {request.url.host}")

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", unexpected)
    monkeypatch.setattr(
        httpx.AsyncHTTPTransport, "handle_async_request", unexpected_async
    )


def _headers(user: User) -> dict[str, str]:
    assert user.id is not None
    token = create_access_token(
        user.id,
        user.username,
        auth_version=user.auth_version,
        scope="admin" if user.is_superuser else "write",
    )
    return {"Authorization": f"Bearer {token}"}


class TestReservationAuthentication:
    @pytest.mark.parametrize(("method", "path", "payload"), _ROUTES)
    def test_requires_authenticated_session(
        self, client: TestClient, method, path, payload
    ):
        assert client.request(method, ROOT + path, json=payload).status_code == 401

    @pytest.mark.parametrize(("method", "path", "payload"), _ROUTES)
    def test_denies_member(
        self, client: TestClient, make_user: MakeUser, method, path, payload
    ):
        user = make_user(superuser=False)
        response = client.request(
            method, ROOT + path, json=payload, headers=_headers(user)
        )
        assert response.status_code == 403
        assert response.json() == {"detail": "admin_required"}

    def test_denies_scoped_key(
        self, client: TestClient, db_session: Session, make_user: MakeUser
    ):
        user = make_user(superuser=True)
        assert user.id is not None
        _, key = create_api_key(
            db_session, user.id, name="Review scope", access=ApiKeyAccess.LIBRARY_READ
        )
        response = client.get(
            ROOT + "/queue", headers={"Authorization": f"Bearer {key}"}
        )
        assert response.status_code == 403


@contextmanager
def _delegated(user: User):
    assert user.id is not None
    token = delegated_mcp_identity.set(
        DelegatedMCPIdentity(
            user_id=user.id,
            auth_version=user.auth_version,
            expires_at=int(time()) + 600,
            operations=frozenset(),
            administration=True,
            printer_operations=frozenset(McpPrinterOperation),
        )
    )
    try:
        yield
    finally:
        delegated_mcp_identity.reset(token)


class TestReservationRequests:
    def test_denies_delegated_printer_credential(
        self, client: TestClient, make_user: MakeUser
    ):
        with _delegated(make_user(superuser=True)):
            response = client.get(ROOT + "/queue")
        assert response.status_code == 403

    @pytest.mark.parametrize(("method", "path", "payload"), _ROUTES[2:])
    def test_requires_if_match(
        self, client: TestClient, auth_headers, method, path, payload
    ):
        response = client.request(
            method, ROOT + path, json=payload, headers=auth_headers
        )
        assert response.status_code == 428

    @pytest.mark.parametrize(
        "tag",
        [
            "*",
            f'W/"spool-reservation-margin-e{"a" * 32}-v1"',
            f'"spool-reservation-job-1-e{"a" * 32}-v1"',
        ],
    )
    def test_rejects_wrong_aggregate(self, client: TestClient, auth_headers, tag):
        response = client.put(
            ROOT + "/margin",
            headers={**auth_headers, "If-Match": tag},
            json={"margin_g": "2"},
        )
        assert response.status_code == 412

    @pytest.mark.parametrize("grams", ["-0.1", "Infinity", "NaN", True, "unknown"])
    def test_rejects_invalid_margin(self, client: TestClient, auth_headers, grams):
        response = client.put(
            ROOT + "/margin",
            headers={
                **auth_headers,
                "If-Match": f'"spool-reservation-margin-e{"a" * 32}-v1"',
            },
            json={"margin_g": grams},
        )
        assert response.status_code == 422

    def test_rejects_duplicate_accounting_rolls(self, client: TestClient, auth_headers):
        response = client.post(
            ROOT + "/attempts/1/accounting",
            headers={
                **auth_headers,
                "If-Match": f'"spool-reservation-attempt-1-e{"a" * 32}-v1"',
            },
            json={"spools": _ACCOUNTING["spools"] * 2},
        )
        assert response.status_code == 422

    def test_rejects_invalid_send_quantity(self, client: TestClient, auth_headers):
        response = client.post(
            ROOT + "/preview", headers=auth_headers, json={**_PREVIEW, "quantity": 2}
        )
        assert response.status_code == 422

    def test_empty_review_has_explicit_policy(self, client: TestClient, auth_headers):
        response = client.get(ROOT + "/queue", headers=auth_headers)
        assert response.status_code == 200
        assert response.headers["Cache-Control"] == "no-store"
        body = response.json()
        assert body["margin"]["margin_g"] == "0"
        assert body["margin"]["etag"].startswith('"spool-reservation-margin-e')
        assert body["jobs"] == []
        assert body["first_shortage"] is None
        assert body["observation"]["state"] in {"disabled", "not_required"}


def _margin_tag(db_session: Session) -> str:
    epoch = db_session.exec(select(LibraryRevision.epoch)).one()
    return f'"spool-reservation-margin-e{epoch}-v1"'


class TestReservationMargin:
    def test_margin_persists(
        self, client: TestClient, auth_headers, db_session: Session
    ):
        initial = _margin_tag(db_session)
        response = client.put(
            ROOT + "/margin",
            headers={**auth_headers, "If-Match": initial},
            json={"margin_g": "2.5"},
        )
        assert response.status_code == 200
        saved = response.json()
        assert saved["etag"] == response.headers["ETag"] != initial
        assert saved["margin_g"] == "2.5"
        assert (
            client.get(ROOT + "/queue", headers=auth_headers).json()["margin"] == saved
        )

    def test_stale_margin_write_keeps_saved_policy(
        self, client: TestClient, auth_headers, db_session: Session
    ):
        headers = {**auth_headers, "If-Match": _margin_tag(db_session)}
        assert (
            client.put(
                ROOT + "/margin", headers=headers, json={"margin_g": "2.5"}
            ).status_code
            == 200
        )
        assert (
            client.put(
                ROOT + "/margin", headers=headers, json={"margin_g": "9"}
            ).status_code
            == 412
        )
        assert (
            client.get(ROOT + "/queue", headers=auth_headers).json()["margin"][
                "margin_g"
            ]
            == "2.5"
        )

    def test_rejects_margin_tag_from_restored_database(
        self, client: TestClient, auth_headers
    ):
        response = client.put(
            ROOT + "/margin",
            headers={
                **auth_headers,
                "If-Match": f'"spool-reservation-margin-e{uuid4().hex}-v1"',
            },
            json={"margin_g": "2.5"},
        )
        assert response.status_code == 412


@pytest.fixture
def prepared_artifact(db_session, make_file, make_model):
    from app.db.models import FileType
    from tests.factories.stock_reservations import build_plain_demand

    artifact = make_file(
        make_model(),
        filename="reservation-test.gcode",
        file_type=FileType.GCODE,
        metadata={"filament_weight_g": 60, "material_type": "PLA"},
    )
    build_plain_demand(db_session, artifact, 60)
    return artifact


@pytest.fixture
def inventory_materials():
    return {6: "PETG"}


@pytest.fixture
def inventory(monkeypatch, db_session, inventory_materials):
    from app.modules.administration import runtime_config
    from app.modules.printing import spoolman_editing

    host = "reservation-spoolman.invalid"
    remaining = {3: 100, 4: 100}
    runtime_config.set_spoolman_config(db_session, base_url=f"http://{host}")
    runtime_config.set_spoolman_enabled(db_session, True)

    async def inventory_response(_transport, request):
        assert request.method == "GET"
        assert request.url.host == host
        assert request.url.path == "/api/v1/spool"
        return httpx.Response(
            200,
            json=[
                {
                    "id": spool_id,
                    "location": None if spool_id == 5 else f"Shelf {spool_id}",
                    "archived": spool_id == 7,
                    "remaining_weight": weight,
                    "filament": {
                        "id": 8,
                        "material": inventory_materials.get(spool_id, "PLA"),
                        "name": "Red PLA",
                        "color_hex": "00FF00" if spool_id == 5 else "FF0000",
                    },
                }
                for spool_id, weight in remaining.items()
            ],
            request=request,
        )

    monkeypatch.setattr(
        httpx.AsyncHTTPTransport, "handle_async_request", inventory_response
    )
    base, config = spoolman_editing.read(db_session)
    return spoolman_editing.inventory_target(base, config), remaining


def _draft(artifact, printer, target, *, quantity=1):
    return {
        "file_id": artifact.id,
        "printer_id": printer.id,
        "quantity": quantity,
        "mode": "queue",
        "spool_id": 3,
        "spool_filament_id": 8,
        "spool_selection_target": target,
    }


def _enqueue(client, headers, artifact, printer, target):
    draft = _draft(artifact, printer, target)
    body = {
        key: value for key, value in draft.items() if key not in {"mode", "quantity"}
    }
    response = client.post("/api/v1/fleet/queue", headers=headers, json=body)
    assert response.status_code == 201, response.text
    return response.json()["id"]


class TestReservationPreview:
    def test_rechecks_the_routed_printer_after_observing_stock(
        self,
        client,
        auth_headers,
        db_session,
        prepared_artifact,
        inventory,
        monkeypatch,
    ):
        import asyncio

        from app.db.models import (
            PrinterDispatchLease,
            PrinterProvider,
            PrintJob,
            PrintJobState,
        )
        from app.modules.printing import printer_jobs, printer_provider
        from app.modules.storage.storage_backend.runtime import get_backend
        from tests.factories import build_printer
        from tests.fakes.ready_printer import ReadyPrinter

        target, _ = inventory
        build_printer(db_session, provider=PrinterProvider.OCTOPRINT)
        printer = build_printer(db_session)
        registry = printer_provider.PrinterProviderRegistry(
            {PrinterProvider.MOONRAKER: printer_provider.MoonrakerProvider}
        )
        monkeypatch.setattr(client.app.state, "printer_provider_registry", registry)
        get_backend().write_bytes(b"G28\n", prepared_artifact.path)
        draft = _draft(prepared_artifact, printer, target)
        draft.update(strategy="least_busy", printer_id=None)

        preview = client.post(ROOT + "/preview", headers=auth_headers, json=draft)
        assert preview.status_code == 200, preview.text
        assert preview.json()["printer_id"] == printer.id
        assert preview.json()["state"] == "fits"
        queued = client.post(
            "/api/v1/fleet/queue",
            headers=auth_headers,
            json={
                key: value
                for key, value in draft.items()
                if key not in {"mode", "quantity"}
            },
        )
        assert queued.status_code == 201, queued.text
        assert queued.json()["printer_id"] == printer.id
        job_id = queued.json()["id"]

        build = ReadyPrinter(registry)
        assert asyncio.run(printer_jobs.dispatch_next(build)) == job_id
        db_session.expire_all()
        saved = db_session.get_one(PrintJob, job_id)
        assert build.contacted == [printer.id]
        assert saved.state == PrintJobState.STARTED
        assert saved.printer_id == printer.id
        build.client.start.assert_awaited_once_with(saved.remote_filename)
        assert not db_session.exec(select(PrinterDispatchLease)).all()

    def test_preview_counts_copies_in_order(
        self, client, auth_headers, prepared_artifact, make_printer, inventory
    ):
        target, _ = inventory
        response = client.post(
            ROOT + "/preview",
            headers=auth_headers,
            json=_draft(prepared_artifact, make_printer(), target, quantity=2),
        )
        assert response.status_code == 200, response.text
        preview = response.json()
        assert preview["first_short_copy"] == 2
        assert float(preview["rolls"][0]["shortage_g"]) == 20

    def test_unbound_preview_skips_provider(
        self, client, auth_headers, prepared_artifact, make_printer
    ):
        response = client.post(
            ROOT + "/preview",
            headers=auth_headers,
            json={
                **_PREVIEW,
                "file_id": prepared_artifact.id,
                "printer_id": make_printer().id,
            },
        )
        assert response.status_code == 200, response.text
        assert response.json()["state"] == "no_plan"

    def test_filtered_review_counts_global_competition(
        self, client, auth_headers, prepared_artifact, make_printer, inventory
    ):
        target, _ = inventory
        _enqueue(client, auth_headers, prepared_artifact, make_printer(), target)
        printer = make_printer()
        job = _enqueue(client, auth_headers, prepared_artifact, printer, target)
        response = client.get(
            ROOT + "/queue",
            params={"job_id": job, "printer_id": printer.id},
            headers=auth_headers,
        )
        assert response.status_code == 200, response.text
        review = response.json()
        assert review["first_shortage"]["job_id"] == job
        assert float(review["first_shortage"]["rolls"][0]["shortage_g"]) == 20

    def test_focus_does_not_change_shortage_summary(
        self, client, auth_headers, prepared_artifact, make_printer, inventory
    ):
        target, _ = inventory
        printer = make_printer()
        first = _enqueue(client, auth_headers, prepared_artifact, printer, target)
        second = _enqueue(client, auth_headers, prepared_artifact, printer, target)
        response = client.get(
            ROOT + "/queue", params={"job_id": first}, headers=auth_headers
        )
        assert response.status_code == 200, response.text
        review = response.json()
        assert [row["job_id"] for row in review["jobs"]] == [first]
        assert review["first_shortage"]["job_id"] == second


def _reselect_body(target):
    return {
        "action": "reselect",
        "spool_selection_target": target,
        "spool_plan": [{"spool_id": 4, "spool_filament_id": 8}],
    }


def _held_job(client, headers, artifact, printer, target):
    _enqueue(client, headers, artifact, printer, target)
    job = _enqueue(client, headers, artifact, printer, target)
    response = client.get(ROOT + "/queue", params={"job_id": job}, headers=headers)
    assert response.status_code == 200, response.text
    (row,) = response.json()["jobs"]
    assert row["held"]
    return job, row["etag"]


class TestHeldPlanDecisions:
    @pytest.mark.parametrize(
        ("spool", "filament", "status"),
        [(4, None, 422), (4, 9, 409), (99, 8, 409), (7, 8, 409)],
    )
    def test_refuses_unverified_reselection_identity(
        self,
        client,
        auth_headers,
        prepared_artifact,
        make_printer,
        inventory,
        spool,
        filament,
        status,
    ):
        target, remaining = inventory
        remaining[7] = 100
        job, tag = _held_job(
            client, auth_headers, prepared_artifact, make_printer(), target
        )
        original = _role_review(client, auth_headers, job)
        plan = {"spool_id": spool}
        if filament is not None:
            plan["spool_filament_id"] = filament
        response = client.post(
            ROOT + f"/queue/{job}/decision",
            headers={**auth_headers, "If-Match": tag},
            json={**_reselect_body(target), "spool_plan": [plan]},
        )
        assert response.status_code == status, response.text
        current = _role_review(client, auth_headers, job)
        assert (current["planned"], current["etag"], current["held"]) == (
            original["planned"],
            tag,
            True,
        )

    @pytest.mark.parametrize("switch_inventory", [False, True])
    def test_preserves_verified_material_when_plain_artifact_is_silent(
        self,
        client,
        auth_headers,
        db_session,
        make_file,
        make_model,
        make_printer,
        inventory,
        switch_inventory,
    ):
        from app.db.models import FileType
        from app.modules.administration import runtime_config
        from app.modules.printing import spoolman_editing
        from tests.factories.stock_reservations import build_plain_demand

        target, remaining = inventory
        remaining[6] = 100
        artifact = make_file(
            make_model(), filename="silent.gcode", file_type=FileType.GCODE
        )
        build_plain_demand(db_session, artifact, 60)
        job, _ = _held_job(client, auth_headers, artifact, make_printer(), target)
        if switch_inventory:
            runtime_config.set_spoolman_config(
                db_session, api_key="fixture-new-inventory-key"
            )
            edit, config = spoolman_editing.read(db_session)
            target = spoolman_editing.inventory_target(edit, config)
        original = _role_review(client, auth_headers, job)
        assert original["plan_requirements"]["required_materials"] == [
            {"tool_index": None, "material": "pla"}
        ]
        response = client.post(
            ROOT + f"/queue/{job}/decision",
            headers={**auth_headers, "If-Match": original["etag"]},
            json={
                **_reselect_body(target),
                "spool_plan": [{"spool_id": 6, "spool_filament_id": 8}],
            },
        )
        assert response.status_code == 409, response.text
        assert response.json()["detail"] == "material_changed"
        current = _role_review(client, auth_headers, job)
        assert (current["planned"], current["etag"], current["held"]) == (
            original["planned"],
            original["etag"],
            True,
        )

    def test_saves_verified_replacement_without_location(
        self,
        client,
        auth_headers,
        prepared_artifact,
        make_printer,
        inventory,
    ):
        target, remaining = inventory
        remaining.update({4: 20, 5: 100})
        job, tag = _held_job(
            client, auth_headers, prepared_artifact, make_printer(), target
        )
        (shortage,) = _role_review(client, auth_headers, job)["rolls"]
        assert shortage["replacements"] == []
        result = client.post(
            ROOT + f"/queue/{job}/decision",
            headers={**auth_headers, "If-Match": tag},
            json={
                **_reselect_body(target),
                "spool_plan": [{"spool_id": 5, "spool_filament_id": 8}],
            },
        )
        assert result.status_code == 200, result.text
        assert result.json()["held"]
        assert _role_review(client, auth_headers, job)["planned"][0]["spool_id"] == 5

    def test_reselect_preserves_hold(
        self, client, auth_headers, prepared_artifact, make_printer, inventory
    ):
        target, _ = inventory
        job, tag = _held_job(
            client, auth_headers, prepared_artifact, make_printer(), target
        )
        response = client.post(
            ROOT + f"/queue/{job}/decision",
            headers={**auth_headers, "If-Match": tag},
            json=_reselect_body(target),
        )
        assert response.status_code == 200, response.text
        assert response.json()["held"]
        assert response.headers["etag"] != tag
        (row,) = client.get(
            ROOT + "/queue", params={"job_id": job}, headers=auth_headers
        ).json()["jobs"]
        assert {roll["stock"]["spool_id"] for roll in row["rolls"]} == {4}

    def test_release_refuses_stale_stock(
        self, client, auth_headers, prepared_artifact, make_printer, inventory
    ):
        target, remaining = inventory
        job, tag = _held_job(
            client, auth_headers, prepared_artifact, make_printer(), target
        )
        result = client.post(
            ROOT + f"/queue/{job}/decision",
            headers={**auth_headers, "If-Match": tag},
            json=_reselect_body(target),
        )
        assert result.status_code == 200, result.text
        remaining[4] = 50
        response = client.post(
            ROOT + f"/queue/{job}/decision",
            headers={**auth_headers, "If-Match": result.headers["etag"]},
            json={"action": "release"},
        )
        assert response.status_code == 409, response.text
        (row,) = client.get(
            ROOT + "/queue", params={"job_id": job}, headers=auth_headers
        ).json()["jobs"]
        assert row["held"]

    @pytest.mark.parametrize("change", ["demote", "deactivate", "delete", "missing"])
    def test_withholds_release_for_revoked_requester(
        self, client, auth_headers, db_session, make_user, seed_sliced_hold, change
    ):
        from app.core.time import utcnow
        from app.db.models import PrintJob

        job_id = seed_sliced_hold({2: 20.0})
        reviewer = _headers(make_user(superuser=True))
        job = db_session.get_one(PrintJob, job_id)
        owner = db_session.get_one(User, job.requested_by)
        owner_id = owner.id
        row = _role_review(client, reviewer, job_id)
        assert "release" in row["actions"]
        if change == "missing":
            job.requested_by = None
        elif change == "delete":
            owner.deleted_at = utcnow()
        elif change == "deactivate":
            owner.is_active = False
        else:
            owner.is_superuser = False
        db_session.commit()
        after = _role_review(client, reviewer, job_id)
        assert after["held"] and "release" not in after["actions"]
        assert after["reason"] == "requester_access_revoked"
        response = client.post(
            ROOT + f"/queue/{job_id}/decision",
            headers={**reviewer, "If-Match": after["etag"]},
            json={"action": "release"},
        )
        assert response.status_code == 409
        assert response.json() == {"detail": "requester_access_revoked"}
        assert _role_review(client, reviewer, job_id) == after
        db_session.refresh(job)
        assert job.requested_by == (None if change == "missing" else owner_id)
        if change == "missing":
            return
        owner.is_active = owner.is_superuser = True
        owner.deleted_at = None
        db_session.commit()
        restored = _role_review(client, reviewer, job_id)
        assert restored["held"] and "release" in restored["actions"]
        response = client.post(
            ROOT + f"/queue/{job_id}/decision",
            headers={**reviewer, "If-Match": restored["etag"]},
            json={"action": "release"},
        )
        assert response.status_code == 200 and not response.json()["held"]
        db_session.refresh(job)
        assert job.requested_by == owner_id

    def test_release_rechecks_original_requester_after_observation(
        self, client, db_session, make_user, seed_sliced_hold, monkeypatch
    ):
        from app.db.models import PrintJob
        from app.db.session import get_session_factory

        job_id = seed_sliced_hold({2: 20.0})
        reviewer = _headers(make_user(superuser=True))
        owner_id = db_session.get_one(PrintJob, job_id).requested_by
        row = _role_review(client, reviewer, job_id)
        assert "release" in row["actions"]
        original = httpx.AsyncHTTPTransport.handle_async_request

        async def revoke(transport, request):
            response = await original(transport, request)
            with get_session_factory().session() as session:
                owner = session.get_one(User, owner_id)
                owner.is_superuser = False
                session.commit()
            return response

        with monkeypatch.context() as patch:
            patch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", revoke)
            response = client.post(
                ROOT + f"/queue/{job_id}/decision",
                headers={**reviewer, "If-Match": row["etag"]},
                json={"action": "release"},
            )
        assert response.status_code == 409
        assert response.json() == {"detail": "requester_access_revoked"}
        after = _role_review(client, reviewer, job_id)
        assert after["held"] and after["etag"] == row["etag"]
        assert after["planned"] == row["planned"]
        assert db_session.get_one(PrintJob, job_id).requested_by == owner_id

    def test_release_wakes_committed_job(
        self,
        client,
        auth_headers,
        prepared_artifact,
        make_printer,
        inventory,
        monkeypatch,
    ):
        from app.api.v1 import spool_reservations
        from app.db.session import get_session_factory
        from app.modules.printing import spool_reservations as stock

        target, _ = inventory
        job, tag = _held_job(
            client, auth_headers, prepared_artifact, make_printer(), target
        )
        first = client.post(
            ROOT + f"/queue/{job}/decision",
            headers={**auth_headers, "If-Match": tag},
            json=_reselect_body(target),
        )
        assert first.status_code == 200, first.text
        calls = []

        def wake():
            with get_session_factory().session() as session:
                calls.append(stock.is_held(session, job))

        monkeypatch.setattr(spool_reservations, "wake_dispatch", wake)
        result = client.post(
            ROOT + f"/queue/{job}/decision",
            headers={**auth_headers, "If-Match": first.headers["etag"]},
            json={"action": "release"},
        )
        assert result.status_code == 200, result.text
        assert calls == [False]

    def test_superseded_inventory_is_redacted(
        self,
        client,
        auth_headers,
        prepared_artifact,
        make_printer,
        inventory,
        monkeypatch,
    ):
        from app.db.session import get_session_factory
        from app.modules.administration import runtime_config

        original = httpx.AsyncHTTPTransport.handle_async_request

        async def switched(transport, request):
            result = await original(transport, request)
            with get_session_factory().session() as session:
                runtime_config.set_spoolman_config(
                    session, base_url="http://replacement-spoolman.invalid"
                )
            return result

        monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", switched)
        target, _ = inventory
        response = client.post(
            ROOT + "/preview",
            headers=auth_headers,
            json=_draft(prepared_artifact, make_printer(), target),
        )
        assert response.status_code == 412
        assert response.json() == {"detail": "spool_selection_target_changed"}

    def test_reselection_reads_the_saved_roles(
        self, client, auth_headers, prepared_artifact, make_printer, inventory
    ):
        target, _ = inventory
        job, tag = _held_job(
            client, auth_headers, prepared_artifact, make_printer(), target
        )
        response = client.post(
            ROOT + f"/queue/{job}/decision",
            headers={**auth_headers, "If-Match": tag},
            json=_reselect_body(target),
        )
        assert response.status_code == 200, response.text
        (row,) = client.get(
            ROOT + "/queue", params={"job_id": job}, headers=auth_headers
        ).json()["jobs"]
        assert row["selection_target"] == target
        assert row["planned"] == [
            {
                "tool_index": None,
                "spool_id": 4,
                "spool_filament_id": 8,
                "spool_name": "Red PLA",
            }
        ]


@pytest.fixture
def terminal_entry(
    client, auth_headers, prepared_artifact, make_printer, inventory, db_session
):
    from app.core.time import utcnow
    from app.db.models import PrintJob, PrintJobState
    from app.modules.printing import production_attempts
    from tests.factories.printers import build_print_job

    terminal = PrintJobState.COMPLETED
    printer = make_printer()
    unrelated = build_print_job(
        db_session,
        prepared_artifact,
        printer=printer,
        state=terminal,
        source="manual",
        finished_at=utcnow(),
    )
    production_attempts.record(db_session, unrelated)
    db_session.commit()

    target, _ = inventory
    job_id = _enqueue(client, auth_headers, prepared_artifact, printer, target)
    job = db_session.get_one(PrintJob, job_id)
    job.state = terminal
    job.finished_at = utcnow()
    db_session.add(job)
    production = production_attempts.record(
        db_session, job, observed=True, terminal_usage=True
    )
    assert production is not None
    db_session.commit()
    queue = client.get(ROOT + "/queue", headers=auth_headers)
    assert queue.status_code == 200, queue.text
    (item,) = queue.json()["accounting"]
    assert item["attempt_id"] != production.id
    return job_id, item


class TestReservationRecovery:
    def test_accounting_rejects_replayed_version(
        self, client, auth_headers, terminal_entry
    ):
        _, item = terminal_entry
        url = ROOT + f"/attempts/{item['attempt_id']}/accounting"
        headers = {**auth_headers, "If-Match": item["etag"]}
        first = client.post(url, headers=headers, json=_ACCOUNTING)
        assert first.status_code == 200, first.text
        assert first.headers["etag"] != item["etag"]
        assert client.post(url, headers=headers, json=_ACCOUNTING).status_code == 412
        assert (
            client.get(ROOT + "/queue", headers=auth_headers).json()["accounting"] == []
        )

    def test_accounting_does_not_retarget_purged_attempt(
        self, client, auth_headers, terminal_entry, db_session
    ):
        from app.db.models import PrintJob

        job_id, item = terminal_entry
        db_session.delete(db_session.get_one(PrintJob, job_id))
        db_session.commit()
        queue = client.get(ROOT + "/queue", headers=auth_headers)
        assert queue.status_code == 200, queue.text
        (retained,) = queue.json()["accounting"]
        assert retained["job_id"] is None
        assert retained["attempt_id"] == item["attempt_id"]
        result = client.post(
            ROOT + f"/attempts/{item['attempt_id']}/accounting",
            headers={**auth_headers, "If-Match": retained["etag"]},
            json=_ACCOUNTING,
        )
        assert result.status_code == 200, result.text

    def test_accounting_rejects_eligible_receipt(
        self, client, auth_headers, terminal_entry, db_session
    ):
        from app.core.time import utcnow
        from app.db.models import PrintJob
        from app.modules.printing import spool_reservations as stock
        from tests.factories.ops import build_spool_consumption_receipt

        job_id, item = terminal_entry
        job = db_session.get_one(PrintJob, job_id)
        receipt = build_spool_consumption_receipt(
            db_session,
            job.printer_id,
            finished_at=utcnow(),
            print_job_id=job_id,
            print_job_ref=job_id,
            spool_id=3,
            spool_selection_target=job.spool_selection_target,
        )
        stock.stage_terminal(db_session, job, receipt_id=receipt.id)
        db_session.commit()
        url = ROOT + f"/attempts/{item['attempt_id']}/accounting"
        response = client.post(
            url,
            headers={**auth_headers, "If-Match": item["etag"]},
            json=_ACCOUNTING,
        )
        assert response.status_code == 412, response.text
        (row,) = client.get(ROOT + "/queue", headers=auth_headers).json()["accounting"]
        assert row["receipt_id"] == receipt.id
        assert row["can_account"] is False

    def test_reselects_current_target_after_inventory_switch(
        self,
        client,
        auth_headers,
        db_session,
        prepared_artifact,
        make_printer,
        inventory,
    ):
        from app.modules.administration import runtime_config
        from app.modules.printing import spoolman_editing

        old, _ = inventory
        job, _ = _held_job(client, auth_headers, prepared_artifact, make_printer(), old)
        runtime_config.set_spoolman_config(
            db_session, api_key="fixture-new-inventory-key"
        )
        edit, config = spoolman_editing.read(db_session)
        current = spoolman_editing.inventory_target(edit, config)
        assert current != old
        (row,) = client.get(
            ROOT + "/queue", params={"job_id": job}, headers=auth_headers
        ).json()["jobs"]
        assert row["selection_target"] == old
        assert row["planned"][0]["spool_name"] is None
        response = client.post(
            ROOT + f"/queue/{job}/decision",
            headers={**auth_headers, "If-Match": row["etag"]},
            json=_reselect_body(current),
        )
        assert response.status_code == 200, response.text

    def test_reselect_repairs_a_preupgrade_bound_plan(
        self,
        client,
        auth_headers,
        db_session,
        prepared_artifact,
        make_printer,
        inventory,
    ):
        from app.modules.printing import print_spools
        from tests.factories.printers import build_print_job

        target, _ = inventory
        job = build_print_job(db_session, prepared_artifact, printer=make_printer())
        print_spools.stage_plan(
            db_session,
            job,
            print_spools.plan_from_legacy(3, "Legacy caller label", 8),
            selection_target=print_spools.VerifiedSpoolTarget(target),
        )
        db_session.commit()
        job_id = job.id
        (row,) = client.get(
            ROOT + "/queue", params={"job_id": job_id}, headers=auth_headers
        ).json()["jobs"]
        assert row["held"]
        assert row["actions"] == ["reselect"]
        assert row["planned"][0]["spool_name"] is None
        response = client.post(
            ROOT + f"/queue/{job_id}/decision",
            headers={**auth_headers, "If-Match": row["etag"]},
            json=_reselect_body(target),
        )
        assert response.status_code == 200, response.text
        assert response.json()["held"]


@pytest.fixture
def seed_sliced_hold(
    db_session, make_file, make_model, make_printer, inventory, auth_headers
):
    from app.db.models import FileType, SpoolReservationPlan, StockReason
    from app.modules.printing import print_spools
    from tests.factories.printers import build_print_job
    from tests.factories.stock_reservations import build_sliced_demand

    actor = db_session.exec(select(User).where(User.username == "test-writer")).one()
    target, _ = inventory

    def seed(
        weights, *, assignments=((2, 3),), identities=None, verified=True, printer=None
    ):
        artifact = make_file(
            make_model(), filename="roles.gcode.3mf", file_type=FileType.GCODE
        )
        build_sliced_demand(db_session, artifact, 1, {0: 90.0})
        if weights is not None:
            build_sliced_demand(db_session, artifact, 7, weights)
        job = build_print_job(
            db_session,
            artifact,
            printer=printer if printer is not None else make_printer(),
            plate_index=7,
            requested_by=actor.id,
        )
        plan = tuple(
            print_spools.PlannedSpool(tool, print_spools.SpoolSnapshot(spool, None, 8))
            for tool, spool in assignments
        )
        print_spools.stage_plan(
            db_session,
            job,
            plan,
            selection_target=print_spools.VerifiedSpoolTarget(target),
        )
        assert job.id is not None
        db_session.add(
            SpoolReservationPlan(
                job_id=job.id,
                identities=(
                    identities
                    if identities is not None
                    else {str(spool): [8, "pla", "#FF0000"] for _, spool in assignments}
                )
                if verified
                else {},
                hold_reason=StockReason.DEMAND_UNKNOWN
                if verified
                else StockReason.REVIEW_REQUIRED,
            )
        )
        db_session.commit()
        return job.id

    return seed


def _role_review(client, headers, job_id):
    (row,) = _queue_review(client, headers, job_id=job_id)["jobs"]
    return row


@pytest.fixture
def seed_feed_hold(db_session, make_printer, seed_sliced_hold):
    from app.core.time import utcnow
    from app.db.models import (
        FilePlate,
        MaterialSlotState,
        MaterialSource,
        PrinterMaterialSlot,
        PrinterProvider,
        PrintJob,
        PrintJobFeedAssignment,
    )

    def seed():
        printer = make_printer(
            provider=PrinterProvider.BAMBU_LAN,
            bambu_serial="00M000000000001",
            provider_material_sync_enabled=True,
        )
        job_id = seed_sliced_hold({2: 20.0}, printer=printer)
        job = db_session.get_one(PrintJob, job_id)
        plate = db_session.exec(
            select(FilePlate).where(
                FilePlate.file_id == job.file_id, FilePlate.number == 7
            )
        ).one()
        plate.project_filament_count = 3
        tray = PrinterMaterialSlot(
            printer_id=printer.id,
            label="Test tray",
            slot_key="ams:0:1",
            source=MaterialSource.BAMBU_AMS,
            state=MaterialSlotState.LOADED,
            material_type="PLA",
            color_hex="#FF0000",
            observed_at=utcnow(),
        )
        db_session.add_all(
            [
                plate,
                tray,
                PrintJobFeedAssignment(
                    job_id=job_id,
                    filament_index=2,
                    slot_key=tray.slot_key,
                    expected_material="PLA",
                    expected_color="#FF0000",
                    assigned_by=job.requested_by,
                ),
            ]
        )
        db_session.commit()
        return job_id, tray

    return seed


class TestFocusedReleaseBlocker:
    @pytest.mark.parametrize(
        ("change", "code"),
        [
            ("empty", "feed_slot_empty"),
            ("color", "feed_color_changed"),
            ("missing", "feed_unit_missing"),
            ("stale", "feed_unit_missing"),
            ("unknown", "feed_state_unknown"),
        ],
    )
    def test_projects_saved_feed_blocker(
        self, client, auth_headers, db_session, seed_feed_hold, change, code
    ):
        from app.db.models import MaterialSlotState

        job_id, tray = seed_feed_hold()
        if change == "empty":
            tray.state = MaterialSlotState.EMPTY
        elif change == "color":
            tray.color_hex = "#0000FF"
        elif change == "missing":
            db_session.delete(tray)
        elif change == "stale":
            tray.observed_at = None
        else:
            tray.state = MaterialSlotState.UNKNOWN
        db_session.commit()

        row = _role_review(client, auth_headers, job_id)

        assert row["release_blocker"] == {"code": code, "slot_key": "ams:0:1"}
        assert row["held"] and row["actions"] == ["reselect"]
        assert row["rolls"]

    @pytest.mark.parametrize("during_observation", [False, True])
    def test_refuses_newly_invalid_feed(
        self,
        client,
        auth_headers,
        db_session,
        seed_feed_hold,
        monkeypatch,
        during_observation,
    ):
        from app.api.v1 import spool_reservations
        from app.db.models import MaterialSlotState, PrinterMaterialSlot
        from app.db.session import get_session_factory

        job_id, tray = seed_feed_hold()
        before = _role_review(client, auth_headers, job_id)
        assert "release" in before["actions"]
        tray_id = tray.id
        original = httpx.AsyncHTTPTransport.handle_async_request

        async def unload(transport, request):
            response = await original(transport, request)
            with get_session_factory().session() as session:
                session.get_one(
                    PrinterMaterialSlot, tray_id
                ).state = MaterialSlotState.EMPTY
                session.commit()
            return response

        if not during_observation:
            tray.state = MaterialSlotState.EMPTY
            db_session.commit()
        wakes = []
        monkeypatch.setattr(
            spool_reservations, "wake_dispatch", lambda: wakes.append(job_id)
        )

        with monkeypatch.context() as patch:
            if during_observation:
                patch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", unload)
            refusal = _decide(client, auth_headers, before, {"action": "release"})

        assert refusal.status_code == 409
        assert refusal.json()["detail"] == "feed_slot_empty"
        after = _role_review(client, auth_headers, job_id)
        assert after["release_blocker"]["code"] == "feed_slot_empty"
        assert after["held"] and after["etag"] == before["etag"]
        assert after["planned"] == before["planned"]
        assert not wakes

    def test_projects_changed_physical_confirmation(
        self, client, auth_headers, db_session, seed_sliced_hold
    ):
        from app.db.models import (
            CompatibilityPolicy,
            Printer,
            PrintJob,
            SpoolReservationPlan,
        )
        from app.modules.printing.materials import compatibility_for_printer
        from tests.factories.printers import build_material_slot

        job_id = seed_sliced_hold({2: 20.0})
        job = db_session.get_one(PrintJob, job_id)
        printer = db_session.get_one(Printer, job.printer_id)
        tray = build_material_slot(db_session, printer, material_type="PETG")
        proof = compatibility_for_printer(
            db_session, job.file_id, printer.id, job.plate_index
        )
        assert proof.compatibility_confirmation
        job.compatibility_policy = CompatibilityPolicy.ALLOW_MISMATCH
        db_session.get_one(
            SpoolReservationPlan, job_id
        ).compatibility_confirmation = proof.compatibility_confirmation
        db_session.commit()
        before = _role_review(client, auth_headers, job_id)
        assert "release" in before["actions"] and before["release_blocker"] is None
        tray.material_type = "ABS"
        db_session.commit()

        row = _role_review(client, auth_headers, job_id)

        assert row["release_blocker"] == {
            "code": "material_mismatch_confirmation_required",
            "slot_key": None,
        }
        assert row["actions"] == ["reselect"]
        assert row["etag"] == before["etag"]

    def test_masks_physical_blocker_for_revoked_requester(
        self, client, db_session, make_user, seed_feed_hold
    ):
        from app.db.models import MaterialSlotState, PrintJob

        job_id, tray = seed_feed_hold()
        tray.state = MaterialSlotState.EMPTY
        owner_id = db_session.get_one(PrintJob, job_id).requested_by
        db_session.get_one(User, owner_id).is_superuser = False
        db_session.commit()
        reviewer = _headers(make_user(superuser=True))

        row = _role_review(client, reviewer, job_id)

        assert row["reason"] == "requester_access_revoked"
        assert row["release_blocker"] is None

    def test_overview_skips_physical_verification(
        self, client, auth_headers, seed_feed_hold
    ):
        from tests._statements import StatementLog

        for _ in range(3):
            seed_feed_hold()
        with StatementLog().recording() as statements:
            overview = _queue_review(client, auth_headers)

        assert len(overview["jobs"]) == 3
        assert all(job["release_blocker"] is None for job in overview["jobs"])
        assert not any(
            "printer_material_slots" in statement.sql
            for statement in statements.statements
        )


def _queue_review(client, headers, **filters):
    response = client.get(ROOT + "/queue", params=filters, headers=headers)
    assert response.status_code == 200, response.text
    return response.json()


def _decide(client, headers, row, body):
    return client.post(
        ROOT + f"/queue/{row['job_id']}/decision",
        headers={**headers, "If-Match": row["etag"]},
        json=body,
    )


def _save_margin(client, headers, grams):
    margin = _queue_review(client, headers)["margin"]
    response = client.put(
        ROOT + "/margin",
        headers={**headers, "If-Match": margin["etag"]},
        json={"margin_g": grams},
    )
    assert response.status_code == 200, response.text


class TestQueueReviewAdvisoryActions:
    def test_finds_earliest_shortage_after_priority_change(
        self, client, auth_headers, prepared_artifact, make_printer, inventory
    ):
        target, remaining = inventory
        remaining[3] = 180
        first = _enqueue(
            client, auth_headers, prepared_artifact, make_printer(), target
        )
        _enqueue(client, auth_headers, prepared_artifact, make_printer(), target)
        rush = _enqueue(client, auth_headers, prepared_artifact, make_printer(), target)
        remaining[3] = 100
        response = client.patch(
            f"/api/v1/fleet/queue/{rush}",
            headers=auth_headers,
            json={"priority": "rush"},
        )
        assert response.status_code == 200, response.text

        review = _queue_review(client, auth_headers, limit=1)

        assert [row["job_id"] for row in review["jobs"]] == [rush]
        assert review["first_shortage"]["job_id"] == first
        assert float(review["first_shortage"]["rolls"][0]["shortage_g"]) == 20
        row = _role_review(client, auth_headers, first)
        assert row["actions"] == ["reselect"]
        assert row["held"] is False
        result = _decide(client, auth_headers, row, _reselect_body(target))
        assert result.status_code == 200, result.text
        assert result.json()["held"] is True

    def test_recalculates_shortage_after_reorder(
        self, client, auth_headers, prepared_artifact, make_printer, inventory
    ):
        target, remaining = inventory
        remaining[3] = 120
        first = _enqueue(
            client, auth_headers, prepared_artifact, make_printer(), target
        )
        second = _enqueue(
            client, auth_headers, prepared_artifact, make_printer(), target
        )
        remaining[3] = 100
        reviewed = _role_review(client, auth_headers, second)
        assert reviewed["state"] == "shortage"

        response = client.patch(
            f"/api/v1/fleet/queue/{second}",
            headers=auth_headers,
            json={"queue_position": 1},
        )

        assert response.status_code == 200, response.text
        assert (
            _decide(client, auth_headers, reviewed, _reselect_body(target)).status_code
            == 412
        )
        current = _queue_review(client, auth_headers)
        assert current["first_shortage"]["job_id"] == first
        assert [(row["job_id"], row["actions"]) for row in current["jobs"]] == [
            (second, []),
            (first, ["reselect"]),
        ]

    def test_recalculates_loading_after_reassignment(
        self, client, auth_headers, prepared_artifact, make_printer, inventory
    ):
        target, remaining = inventory
        printer = make_printer()
        destination = make_printer()
        job = _enqueue(client, auth_headers, prepared_artifact, printer, target)
        remaining[3] = 50
        reviewed = _role_review(client, auth_headers, job)
        assert reviewed["rolls"][0]["loading"]["printer_id"] == printer.id

        response = client.patch(
            f"/api/v1/fleet/queue/{job}",
            headers=auth_headers,
            json={"strategy": "manual", "printer_id": destination.id},
        )

        assert response.status_code == 200, response.text
        assert (
            _decide(client, auth_headers, reviewed, _reselect_body(target)).status_code
            == 412
        )
        current = _role_review(client, auth_headers, job)
        assert current["printer_id"] == destination.id
        assert current["rolls"][0]["loading"]["printer_id"] == destination.id
        assert current["actions"] == ["reselect"]

    def test_recalculates_after_deleting_earlier_allocation(
        self, client, auth_headers, prepared_artifact, make_printer, inventory
    ):
        target, remaining = inventory
        remaining[3] = 120
        first = _enqueue(
            client, auth_headers, prepared_artifact, make_printer(), target
        )
        second = _enqueue(
            client, auth_headers, prepared_artifact, make_printer(), target
        )
        remaining[3] = 100
        reviewed = _role_review(client, auth_headers, second)
        assert reviewed["actions"] == ["reselect"]

        result = client.delete(f"/api/v1/fleet/queue/{first}", headers=auth_headers)

        assert result.status_code == 200, result.text
        current = _queue_review(client, auth_headers, job_id=second)
        assert current["first_shortage"] is None
        (row,) = current["jobs"]
        assert row["state"] == "fits"
        assert row["actions"] == []
        assert (
            _decide(client, auth_headers, reviewed, _reselect_body(target)).status_code
            == 412
        )

    def test_excludes_superseded_inventory_from_durable_hold_total(
        self,
        client,
        auth_headers,
        db_session,
        prepared_artifact,
        make_printer,
        inventory,
    ):
        from app.modules.administration import runtime_config

        target, _ = inventory
        job = _enqueue(client, auth_headers, prepared_artifact, make_printer(), target)
        runtime_config.set_spoolman_config(
            db_session, api_key="fixture-new-inventory-key"
        )

        review = _queue_review(client, auth_headers, job_id=job)

        (row,) = review["jobs"]
        assert row["held"] is True
        assert row["actions"] == ["reselect"]
        assert review["held_jobs"] == 0

    def test_withholds_correction_for_inventory_outage(
        self,
        client,
        auth_headers,
        prepared_artifact,
        make_printer,
        inventory,
        monkeypatch,
    ):
        target, _ = inventory
        job = _enqueue(client, auth_headers, prepared_artifact, make_printer(), target)

        async def unavailable(_transport, request):
            return httpx.Response(503, request=request)

        monkeypatch.setattr(
            httpx.AsyncHTTPTransport, "handle_async_request", unavailable
        )

        row = _role_review(client, auth_headers, job)

        assert row["reason"] == "inventory_unavailable"
        assert row["actions"] == []
        result = _decide(client, auth_headers, row, _reselect_body(target))
        assert result.status_code == 409, result.text
        assert _role_review(client, auth_headers, job)["held"] is False

    def test_withholds_correction_for_stale_observation(
        self,
        client,
        auth_headers,
        prepared_artifact,
        make_printer,
        inventory,
        monkeypatch,
    ):
        from app.db.session import get_session_factory
        from app.modules.printing import spool_reservations as stock

        target, remaining = inventory
        job = _enqueue(client, auth_headers, prepared_artifact, make_printer(), target)
        remaining[3] = 50
        original = httpx.AsyncHTTPTransport.handle_async_request

        async def changed(transport, request):
            result = await original(transport, request)
            with get_session_factory().session() as session:
                stock.stage_accounting_change(session, target, 3)
                session.commit()
            return result

        monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", changed)

        row = _role_review(client, auth_headers, job)

        assert row["reason"] == "inventory_unavailable"
        assert row["actions"] == []
        assert row["plan_requirements"]["preserved"] == []
        result = _decide(client, auth_headers, row, _reselect_body(target))
        assert result.status_code == 409, result.text
        assert _role_review(client, auth_headers, job)["held"] is False


class TestAdvisoryPlanDecisions:
    def test_saves_correction_after_margin_change(
        self, client, auth_headers, prepared_artifact, make_printer, inventory
    ):
        target, remaining = inventory
        remaining[4] = 120
        _save_margin(client, auth_headers, "45")
        printer = make_printer(drain_mode=True)
        job = _enqueue(client, auth_headers, prepared_artifact, printer, target)
        _save_margin(client, auth_headers, "0")
        held = _role_review(client, auth_headers, job)
        release = _decide(client, auth_headers, held, {"action": "release"})
        assert release.status_code == 200, release.text
        _save_margin(client, auth_headers, "45")

        review = _queue_review(client, auth_headers, job_id=job)

        (row,) = review["jobs"]
        assert float(row["rolls"][0]["shortage_g"]) == 5
        assert row["etag"] == release.headers["etag"]
        assert review["held_jobs"] == 0
        assert row["held"] is False
        assert row["actions"] == ["reselect"]
        result = _decide(client, auth_headers, row, _reselect_body(target))
        assert result.status_code == 200, result.text
        current = _role_review(client, auth_headers, job)
        assert current["held"] is True
        assert current["planned"][0]["spool_id"] == 4
        assert current["etag"] == result.headers["etag"] != row["etag"]

    @pytest.mark.parametrize(
        ("weights", "material", "reason"),
        [
            pytest.param({3: 100, 4: 100}, "PETG", "selection_changed", id="material"),
            pytest.param({4: 100}, "PLA", "selection_changed", id="missing"),
            pytest.param(
                {3: None, 4: 100}, "PLA", "inventory_unavailable", id="weight"
            ),
        ],
    )
    def test_saves_correction_after_inventory_change(
        self,
        client,
        auth_headers,
        prepared_artifact,
        make_printer,
        inventory,
        inventory_materials,
        weights,
        material,
        reason,
    ):
        target, remaining = inventory
        job = _enqueue(client, auth_headers, prepared_artifact, make_printer(), target)
        inventory_materials[3] = material
        remaining.clear()
        remaining.update(weights)

        row = _role_review(client, auth_headers, job)

        assert row["reason"] == reason
        assert row["held"] is False
        assert row["actions"] == ["reselect"]
        result = _decide(client, auth_headers, row, _reselect_body(target))
        assert result.status_code == 200, result.text
        current = _role_review(client, auth_headers, job)
        assert current["held"] is True
        assert current["planned"][0]["spool_id"] == 4

    def test_refuses_correction_if_original_plan_recovers_during_observation(
        self,
        client,
        auth_headers,
        prepared_artifact,
        make_printer,
        inventory,
        monkeypatch,
    ):
        target, remaining = inventory
        job = _enqueue(client, auth_headers, prepared_artifact, make_printer(), target)
        remaining[3] = 50
        row = _role_review(client, auth_headers, job)
        assert row["actions"] == ["reselect"]
        original = httpx.AsyncHTTPTransport.handle_async_request

        async def recovered(transport, request):
            remaining[3] = 100
            return await original(transport, request)

        monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", recovered)

        result = _decide(client, auth_headers, row, _reselect_body(target))

        assert result.status_code == 409, result.text
        current = _role_review(client, auth_headers, job)
        assert current["state"] == "fits"
        assert current["actions"] == []
        assert current["held"] is False
        assert current["planned"] == row["planned"]
        assert current["etag"] == row["etag"]

    @pytest.mark.parametrize(
        ("plan", "foreign_target", "status", "code"),
        [
            (
                [{"tool_index": 0, "spool_id": 4, "spool_filament_id": 8}],
                False,
                422,
                "spool_plan_unknown_tool",
            ),
            (
                [{"spool_id": 4, "spool_filament_id": 8}],
                True,
                412,
                "spool_selection_target_changed",
            ),
            (
                [{"spool_id": 4, "spool_filament_id": 9}],
                False,
                409,
                "stock_selection_changed",
            ),
            ([{"spool_id": 6, "spool_filament_id": 8}], False, 409, "material_changed"),
        ],
    )
    def test_rolls_back_invalid_advisory_correction(
        self,
        client,
        auth_headers,
        db_session,
        make_file,
        make_model,
        make_printer,
        inventory,
        plan,
        foreign_target,
        status,
        code,
    ):
        from app.db.models import FileType, SpoolReservationPlan
        from tests.factories.stock_reservations import build_plain_demand

        target, remaining = inventory
        remaining[6] = 100
        artifact = make_file(
            make_model(), filename="silent.gcode", file_type=FileType.GCODE
        )
        build_plain_demand(db_session, artifact, 60)
        job = _enqueue(client, auth_headers, artifact, make_printer(), target)
        remaining[3] = 50
        row = _role_review(client, auth_headers, job)

        result = _decide(
            client,
            auth_headers,
            row,
            {
                **_reselect_body(
                    f"{target.rsplit('v', 1)[0]}v999" if foreign_target else target
                ),
                "spool_plan": plan,
            },
        )

        assert result.status_code == status, result.text
        assert result.json()["detail"] == code
        current = _role_review(client, auth_headers, job)
        assert current["planned"] == row["planned"]
        assert current["etag"] == row["etag"]
        persisted = db_session.get(SpoolReservationPlan, job, populate_existing=True)
        assert persisted is not None
        assert persisted.identities == {"3": [8, "pla", "#FF0000"]}
        assert persisted.hold_reason is None

    @pytest.mark.parametrize("weight", [50, 100])
    def test_rejects_release_without_durable_hold(
        self,
        client,
        auth_headers,
        prepared_artifact,
        make_printer,
        inventory,
        monkeypatch,
        weight,
    ):
        from app.api.v1 import spool_reservations

        target, remaining = inventory
        job = _enqueue(client, auth_headers, prepared_artifact, make_printer(), target)
        remaining[3] = weight
        row = _role_review(client, auth_headers, job)
        wake_calls = []
        monkeypatch.setattr(
            spool_reservations, "wake_dispatch", lambda: wake_calls.append(job)
        )

        result = _decide(client, auth_headers, row, {"action": "release"})

        assert result.status_code == 409, result.text
        assert wake_calls == []
        assert _role_review(client, auth_headers, job) == row


class TestPlanRequirements:
    def test_reports_both_short_rolls(
        self,
        client,
        auth_headers,
        inventory,
        seed_sliced_hold,
    ):
        _, remaining = inventory
        remaining.update({3: 40, 4: 50, 5: 200})
        job = seed_sliced_hold({2: 60.0, 5: 60.0}, assignments=((2, 3), (5, 4)))
        rolls = _role_review(client, auth_headers, job)["rolls"]
        assert [(roll["shortage_g"], roll["replacements"]) for roll in rolls] == [
            ("20", []),
            ("10", []),
        ]

    def test_projects_manual_loading_without_a_recommendation(
        self,
        client,
        auth_headers,
        db_session,
        inventory,
        seed_sliced_hold,
    ):
        from app.db.models import PrintJob, PrintJobFeedAssignment

        _, remaining = inventory
        remaining.update({3: 40, 4: 50})
        job_id = seed_sliced_hold({2: 60.0, 5: 60.0}, assignments=((2, 3), (5, 4)))
        job = db_session.get_one(PrintJob, job_id)
        for tool, slot in ((2, "ams:0:1"), (5, "ams:1:0")):
            db_session.add(
                PrintJobFeedAssignment(
                    job_id=job_id,
                    filament_index=tool,
                    slot_key=slot,
                    expected_material="PLA",
                    expected_color="#FF0000",
                    assigned_by=job.requested_by,
                )
            )
        db_session.commit()
        rolls = _role_review(client, auth_headers, job_id)["rolls"]
        assert [roll["loading"]["slot_key"] for roll in rolls] == ["ams:0:1", "ams:1:0"]

    def test_projects_exact_sparse_roles_for_selected_plate(
        self, client, auth_headers, seed_sliced_hold
    ):
        job_id = seed_sliced_hold({2: 20.0, 5: 30.0})
        row = _role_review(client, auth_headers, job_id)
        assert row["plate_index"] == 7
        assert row["plan_requirements"] == {
            "kind": "per_tool",
            "tool_indexes": [2, 5],
            "demand_ready": True,
            "preserved": [{"tool_index": 2, "material": "pla", "color_hex": "#FF0000"}],
            "required_materials": [
                {"tool_index": 2, "material": "pla"},
                {"tool_index": 5, "material": "pla"},
            ],
        }
        assert [entry["tool_index"] for entry in row["planned"]] == [2]
        assert [roll["stock"]["spool_id"] for roll in row["rolls"]] == [3]

    @pytest.mark.parametrize("weight", [None, 0.0, -1.0, float("inf")])
    def test_exposes_known_roles_with_unverified_estimate(
        self, client, auth_headers, seed_sliced_hold, weight
    ):
        job_id = seed_sliced_hold({2: 20.0, 5: weight}, assignments=((2, 3), (5, 4)))
        row = _role_review(client, auth_headers, job_id)
        assert row["plan_requirements"]["tool_indexes"] == [2, 5]
        assert row["plan_requirements"]["demand_ready"] is False
        assert row["reason"] == "demand_unverified"
        assert row["actions"] == ["reselect"]
        assert row["rolls"][1]["demand_g"] is None

    def test_preserves_whole_print_shape_for_single_tool(
        self, client, auth_headers, seed_sliced_hold
    ):
        job_id = seed_sliced_hold({5: 30.0}, assignments=((None, 3),))
        row = _role_review(client, auth_headers, job_id)
        assert row["plan_requirements"]["kind"] == "whole"
        assert row["plan_requirements"]["tool_indexes"] == [5]
        assert row["planned"][0]["tool_index"] is None

    def test_preserves_explicit_index_for_single_tool(
        self, client, auth_headers, seed_sliced_hold
    ):
        job_id = seed_sliced_hold({5: 30.0}, assignments=((5, 3),))
        row = _role_review(client, auth_headers, job_id)
        assert row["plan_requirements"]["kind"] == "per_tool"
        assert row["plan_requirements"]["tool_indexes"] == [5]

    def test_does_not_invent_roles_before_publication(
        self, client, auth_headers, seed_sliced_hold
    ):
        job_id = seed_sliced_hold(None, assignments=((None, 3),))
        row = _role_review(client, auth_headers, job_id)
        assert row["held"]
        assert row["plan_requirements"] == {
            "kind": "unknown",
            "tool_indexes": [],
            "demand_ready": False,
            "preserved": [],
            "required_materials": [],
        }
        assert row["rolls"][0]["demand_g"] is None

    def test_preserves_unaffected_same_target_choices(
        self, client, auth_headers, seed_sliced_hold
    ):
        job_id = seed_sliced_hold(
            {2: 20.0, 5: 30.0},
            assignments=((2, 3), (5, 4)),
            identities={"3": [8, "petg", "#FF0000"], "4": [8, "pla", "#FF0000"]},
        )
        row = _role_review(client, auth_headers, job_id)
        assert row["reason"] == "selection_changed"
        assert row["plan_requirements"]["preserved"] == [
            {"tool_index": 5, "material": "pla", "color_hex": "#FF0000"},
        ]


def _replace_tools(client, headers, row, tools, *, target=None):
    return client.post(
        ROOT + f"/queue/{row['job_id']}/decision",
        headers={**headers, "If-Match": row["etag"]},
        json={
            "action": "reselect",
            "spool_selection_target": target or row["selection_target"],
            "spool_plan": [
                {"tool_index": tool, "spool_id": spool, "spool_filament_id": 8}
                for tool, spool in tools
            ],
        },
    )


class TestRoleDecisions:
    def test_saves_two_explicit_replacements_as_one_held_plan(
        self,
        client,
        auth_headers,
        inventory,
        seed_sliced_hold,
    ):
        _, remaining = inventory
        remaining.update({3: 40, 4: 50, 5: 100, 8: 100})
        job_id = seed_sliced_hold({2: 60.0, 5: 60.0}, assignments=((2, 3), (5, 4)))
        row = _role_review(client, auth_headers, job_id)
        response = _replace_tools(client, auth_headers, row, [(2, 5), (5, 8)])
        assert response.status_code == 200, response.text
        assert response.json()["held"]
        current = _role_review(client, auth_headers, job_id)
        assert current["reason"] == "operator_review"
        assert [entry["spool_id"] for entry in current["planned"]] == [5, 8]

    def test_refuses_partial_replacement_atomically(
        self, client, auth_headers, seed_sliced_hold
    ):
        job_id = seed_sliced_hold({2: 20.0, 5: 30.0})
        row = _role_review(client, auth_headers, job_id)
        response = _replace_tools(client, auth_headers, row, [(2, 4)])
        assert response.status_code == 409, response.text
        assert response.json()["detail"] == "stock_demand_unknown"
        current = _role_review(client, auth_headers, job_id)
        assert current["held"]
        assert current["planned"] == row["planned"]
        assert current["etag"] == row["etag"]

    def test_keeps_repaired_plan_held(self, client, auth_headers, seed_sliced_hold):
        job_id = seed_sliced_hold({2: 20.0, 5: 30.0})
        row = _role_review(client, auth_headers, job_id)
        response = _replace_tools(client, auth_headers, row, [(2, 3), (5, 4)])
        assert response.status_code == 200, response.text
        assert response.json()["held"]
        current = _role_review(client, auth_headers, job_id)
        assert current["held"]
        assert current["etag"] == response.headers["etag"]
        assert [
            (entry["tool_index"], entry["spool_id"]) for entry in current["planned"]
        ] == [(2, 3), (5, 4)]

    def test_refuses_stale_job_tag(self, client, auth_headers, seed_sliced_hold):
        job_id = seed_sliced_hold({2: 20.0, 5: 30.0})
        row = _role_review(client, auth_headers, job_id)
        saved = _replace_tools(client, auth_headers, row, [(2, 3), (5, 4)])
        assert saved.status_code == 200, saved.text
        response = _replace_tools(client, auth_headers, row, [(2, 4), (5, 3)])
        assert response.status_code == 412, response.text
        current = _role_review(client, auth_headers, job_id)
        assert current["etag"] == saved.headers["etag"]
        assert [entry["spool_id"] for entry in current["planned"]] == [3, 4]

    def test_refuses_stale_inventory_target(
        self, client, auth_headers, db_session, seed_sliced_hold
    ):
        from app.modules.administration import runtime_config

        job_id = seed_sliced_hold({2: 20.0, 5: 30.0})
        row = _role_review(client, auth_headers, job_id)
        runtime_config.set_spoolman_config(
            db_session, api_key="fixture-new-inventory-key"
        )
        response = _replace_tools(client, auth_headers, row, [(2, 3), (5, 4)])
        assert response.status_code == 412, response.text
        current = _role_review(client, auth_headers, job_id)
        assert current["selection_target"] == row["selection_target"]
        assert [entry["tool_index"] for entry in current["planned"]] == [2]
        assert current["plan_requirements"]["preserved"] == []

    def test_releases_unchanged_verified_plan_after_publication(
        self, client, auth_headers, db_session, seed_sliced_hold, monkeypatch
    ):
        from app.api.v1 import spool_reservations
        from app.db.models import FilePlate, FilePlateMaterialRequirement, PrintJob

        monkeypatch.setattr(spool_reservations, "wake_dispatch", lambda: None)
        job_id = seed_sliced_hold({2: 20.0, 5: None}, assignments=((2, 3), (5, 4)))
        before = _role_review(client, auth_headers, job_id)
        assert before["actions"] == ["reselect"]
        saved = db_session.get(PrintJob, job_id)
        plate = db_session.exec(
            select(FilePlate).where(
                FilePlate.file_id == saved.file_id, FilePlate.number == 7
            )
        ).one()
        need = db_session.get(FilePlateMaterialRequirement, (plate.id, 5))
        need.used_g = 30.0
        db_session.add(need)
        db_session.commit()

        ready = _role_review(client, auth_headers, job_id)
        assert ready["etag"] == before["etag"]
        assert "release" in ready["actions"]
        response = client.post(
            ROOT + f"/queue/{job_id}/decision",
            headers={**auth_headers, "If-Match": ready["etag"]},
            json={"action": "release"},
        )
        assert response.status_code == 200, response.text
        current = _role_review(client, auth_headers, job_id)
        assert not current["held"]
        assert current["planned"] == before["planned"]

    def test_withholds_release_without_saved_identity_evidence(
        self, client, auth_headers, seed_sliced_hold
    ):
        job_id = seed_sliced_hold(
            {2: 20.0, 5: 30.0}, assignments=((2, 3), (5, 4)), verified=False
        )
        row = _role_review(client, auth_headers, job_id)
        assert row["actions"] == ["reselect"]
        response = client.post(
            ROOT + f"/queue/{job_id}/decision",
            headers={**auth_headers, "If-Match": row["etag"]},
            json={"action": "release"},
        )
        assert response.status_code == 409, response.text
        assert _role_review(client, auth_headers, job_id)["held"]

    def test_loads_roles_in_batches(
        self, client, auth_headers, seed_sliced_hold, sql_statements
    ):
        seed_sliced_hold({2: 20.0, 5: 30.0})

        def evidence_reads():
            with sql_statements.recording():
                response = client.get(ROOT + "/queue", headers=auth_headers)
            assert response.status_code == 200, response.text
            reads = sum(
                "JOIN file_plate_material_requirements" in statement.sql
                for statement in sql_statements.statements
            )
            return reads, response.json()["jobs"]

        single_count, _ = evidence_reads()
        for _ in range(3):
            seed_sliced_hold({2: 20.0, 5: 30.0})
        batch_count, rows = evidence_reads()
        assert len(rows) == 4
        assert all(row["plan_requirements"]["tool_indexes"] == [2, 5] for row in rows)
        assert 0 < single_count == batch_count

    def test_projects_proven_whole_role_without_tool_index(
        self,
        client,
        auth_headers,
        db_session,
        make_file,
        make_model,
        make_printer,
        inventory,
    ):
        from app.db.models import FileType, SpoolReservationPlan, StockReason
        from tests.factories.stock_reservations import build_plain_demand

        target, _ = inventory
        artifact = make_file(
            make_model(),
            filename="proven-whole.gcode",
            file_type=FileType.GCODE,
            metadata={"filament_weight_g": 6.8},
        )
        printer = make_printer()
        job_id = _enqueue(client, auth_headers, artifact, printer, target)
        held = db_session.get_one(SpoolReservationPlan, job_id)
        assert held.hold_reason is StockReason.DEMAND_UNKNOWN
        build_plain_demand(db_session, artifact, 6.8)

        row = _role_review(client, auth_headers, job_id)

        assert row["plan_requirements"] == {
            "kind": "whole",
            "tool_indexes": [],
            "demand_ready": True,
            "preserved": [
                {"tool_index": None, "material": "pla", "color_hex": "#FF0000"}
            ],
            "required_materials": [{"tool_index": None, "material": "pla"}],
        }
        assert row["planned"][0]["tool_index"] is None
        assert float(row["rolls"][0]["demand_g"]) == 6.8
        assert row["held"]
        assert "release" in row["actions"]

    def test_batches_plain_proof_reads(
        self,
        client,
        auth_headers,
        db_session,
        make_file,
        make_model,
        make_printer,
        inventory,
        sql_statements,
    ):
        from app.db.models import FileType
        from tests.factories.stock_reservations import build_plain_demand

        target, _ = inventory
        printer = make_printer()

        def queue_file(index):
            artifact = make_file(
                make_model(), file_type=FileType.GCODE, filename=f"plain-{index}.gcode"
            )
            build_plain_demand(db_session, artifact, 8)
            return _enqueue(client, auth_headers, artifact, printer, target)

        def proof_reads():
            with sql_statements.recording():
                response = client.get(ROOT + "/queue", headers=auth_headers)
            assert response.status_code == 200, response.text
            count = sum(
                "plain_gcode_demand_grams" in statement.sql
                for statement in sql_statements.statements
            )
            return count, response.json()["jobs"]

        queue_file(0)
        one, _ = proof_reads()
        for index in range(1, 4):
            queue_file(index)
        many, rows = proof_reads()

        assert len(rows) == 4
        assert 0 < one == many


def _feed_choices(slots):
    return [
        {
            "filament_index": tool,
            "slot_key": slot,
            "expected_material": "PLA",
            "expected_color": "#FF0000",
        }
        for tool, slot in zip((2, 5), slots, strict=True)
    ]


@pytest.fixture
def ams_mapping_setup(db_session, make_printer, seed_sliced_hold, inventory):
    from app.core.time import utcnow
    from app.db.models import (
        File,
        FilePlate,
        MaterialSlotState,
        MaterialSource,
        PrinterMaterialSlot,
        PrinterProvider,
        PrintJob,
        PrintJobFeedAssignment,
        SpoolReservationPlan,
    )
    from app.modules.storage.storage_backend.runtime import get_backend
    from tests.fixtures.three_mf_projects import build_sliced_project

    target, remaining = inventory

    def setup(rolls=(3, 4), slots=("ams:0:0", "ams:0:1"), *, held=True):
        printer = make_printer(
            provider=PrinterProvider.BAMBU_LAN,
            bambu_serial="00M000000000001",
            provider_material_sync_enabled=True,
        )
        job_id = seed_sliced_hold(
            {2: 30, 5: 30},
            assignments=tuple(zip((2, 5), rolls, strict=False)),
            printer=printer,
        )
        job = db_session.get_one(PrintJob, job_id)
        artifact = db_session.get_one(File, job.file_id)
        get_backend().write_bytes(
            build_sliced_project(plate_numbers=(1, 7)), artifact.path
        )
        plate = db_session.exec(
            select(FilePlate).where(
                FilePlate.file_id == job.file_id, FilePlate.number == 7
            )
        ).one()
        plate.project_filament_count = 6
        db_session.add(plate)
        db_session.add_all(
            PrinterMaterialSlot(
                printer_id=printer.id,
                label=f"Tray {index}",
                slot_key=f"ams:0:{index}",
                source=MaterialSource.BAMBU_AMS,
                state=MaterialSlotState.LOADED,
                material_type="PLA",
                color_hex="#FF0000",
                observed_at=utcnow(),
            )
            for index in range(2)
        )
        db_session.add_all(
            PrintJobFeedAssignment(
                job_id=job_id, assigned_by=job.requested_by, **choice
            )
            for choice in _feed_choices(slots)
            if choice["slot_key"]
        )
        if not held:
            db_session.get_one(SpoolReservationPlan, job_id).hold_reason = None
        db_session.commit()
        return job_id, {
            "file_id": artifact.id,
            "printer_id": printer.id,
            "plate_index": 7,
            "spool_selection_target": target,
            "spool_plan": [
                {"tool_index": tool, "spool_id": roll, "spool_filament_id": 8}
                for tool, roll in zip((2, 5), rolls, strict=False)
            ],
            "feed_assignment": _feed_choices(slots),
        }

    return setup, remaining


class TestAmsStockMapping:
    @pytest.mark.parametrize(
        ("rolls", "slots"),
        [
            ((3, 4), ("ams:0:0", "ams:0:0")),
            ((3, 3), ("ams:0:0", "ams:0:1")),
        ],
    )
    def test_flags_contradictory_physical_assignments(
        self, client, auth_headers, ams_mapping_setup, rolls, slots
    ):
        setup, remaining = ams_mapping_setup
        _, draft = setup(rolls, slots)
        remaining.update({3: 40 if rolls[0] != rolls[1] else 60, 4: 40})

        result = client.post(
            ROOT + "/preview", headers=auth_headers, json={**draft, "mode": "send"}
        )

        assert result.status_code == 200, result.text
        assert (result.json()["state"], result.json()["reason"]) == (
            "needs_review",
            "selection_changed",
        )

    @pytest.mark.parametrize("mode", ["queue", "send", "upload"])
    def test_refuses_contradictory_admission(
        self, client, auth_headers, ams_mapping_setup, db_session, monkeypatch, mode
    ):
        from app.db.models import PrintJob

        setup, remaining = ams_mapping_setup
        job_id, draft = setup((3, 4), ("ams:0:0", "ams:0:0"))
        remaining.update({3: 40, 4: 40})
        uploads = []
        if mode != "queue":
            from app.modules.printing.printer_provider import (
                BambuLanProvider,
                ProviderError,
            )

            async def record_upload(_provider, _local, remote):
                uploads.append(remote)
                raise ProviderError("test upload", code="provider_transport_error")

            async def ready(_provider):
                return {"result": {"status": {"print_stats": {"state": "idle"}}}}

            monkeypatch.setattr(BambuLanProvider, "query_status", ready)
            monkeypatch.setattr(BambuLanProvider, "upload", record_upload)
            printer_id = draft.pop("printer_id")
            path = f"/api/v1/printers/{printer_id}/send"
            draft["start_print"] = mode == "send"
        else:
            path = "/api/v1/fleet/queue"

        result = client.post(path, headers=auth_headers, json=draft)

        assert uploads == []
        assert result.status_code == 409, result.text
        assert result.json()["detail"] == "feed_spool_mapping_conflict"
        assert db_session.exec(select(PrintJob.id)).all() == [job_id]

    def test_sums_demand_of_a_shared_pair(
        self, client, auth_headers, ams_mapping_setup
    ):
        setup, remaining = ams_mapping_setup
        _, draft = setup((3, 3), ("ams:0:0", "ams:0:0"))
        remaining[3] = 40

        result = client.post(
            ROOT + "/preview", headers=auth_headers, json={**draft, "mode": "send"}
        )

        assert result.status_code == 200, result.text
        assert result.json()["state"] == "shortage"
        (roll,) = result.json()["rolls"]
        assert (roll["demand_g"], roll["shortage_g"]) == ("60", "20")

    @pytest.mark.parametrize("replace_spool", [False, True])
    def test_refuses_contradictory_edit(
        self, client, auth_headers, ams_mapping_setup, replace_spool
    ):
        setup, _ = ams_mapping_setup
        job_id, _ = setup()
        row = _role_review(client, auth_headers, job_id)
        if replace_spool:
            result = _replace_tools(client, auth_headers, row, [(2, 3), (5, 3)])
        else:
            result = client.patch(
                f"/api/v1/fleet/queue/{job_id}",
                headers=auth_headers,
                json={"feed_assignment": _feed_choices(("ams:0:0", "ams:0:0"))},
            )

        assert result.status_code == 409, result.text
        assert result.json()["detail"] == "feed_spool_mapping_conflict"
        assert _role_review(client, auth_headers, job_id) == row

    def test_repairs_partial_held_plan(self, client, auth_headers, ams_mapping_setup):
        setup, _ = ams_mapping_setup
        job_id, _ = setup((3,), ("ams:0:0", ""))
        row = _role_review(client, auth_headers, job_id)

        result = _replace_tools(client, auth_headers, row, [(2, 3), (5, 4)])

        assert result.status_code == 200, result.text
        repaired = _role_review(client, auth_headers, job_id)
        assert repaired["held"]
        assert [entry["spool_id"] for entry in repaired["planned"]] == [3, 4]

    def test_refuses_release_of_contradictory_plan(
        self, client, auth_headers, ams_mapping_setup
    ):
        setup, _ = ams_mapping_setup
        job_id, _ = setup((3, 4), ("ams:0:0", "ams:0:0"))
        row = _role_review(client, auth_headers, job_id)

        result = _decide(client, auth_headers, row, {"action": "release"})

        assert result.status_code == 409, result.text
        assert result.json()["detail"] == "feed_spool_mapping_conflict"
        assert _role_review(client, auth_headers, job_id) == row
        assert row["actions"] == ["reselect"]

    def test_preserves_unbound_explicit_feeds(
        self, client, auth_headers, ams_mapping_setup
    ):
        setup, _ = ams_mapping_setup
        _, draft = setup((3, 4), ("ams:0:0", "ams:0:0"))
        del draft["spool_selection_target"]

        result = client.post("/api/v1/fleet/queue", headers=auth_headers, json=draft)

        assert result.status_code == 201, result.text

    def test_skips_conflicting_replacement(
        self, client, auth_headers, ams_mapping_setup
    ):
        setup, remaining = ams_mapping_setup
        _, draft = setup()
        remaining.update({3: 20, 4: 100})

        result = client.post(
            ROOT + "/preview", headers=auth_headers, json={**draft, "mode": "send"}
        )

        assert result.status_code == 200, result.text
        assert result.json()["state"] == "shortage"
        assert result.json()["rolls"][0]["replacements"] == []

    def test_skips_allocation_for_contradictory_waiter(
        self, client, auth_headers, ams_mapping_setup
    ):
        setup, remaining = ams_mapping_setup
        _, draft = setup((3, 4), ("ams:0:0", "ams:0:0"), held=False)
        remaining.update({3: 40, 4: 40})
        draft["feed_assignment"] = _feed_choices(("ams:0:0", "ams:0:1"))

        result = client.post(
            ROOT + "/preview", headers=auth_headers, json={**draft, "mode": "queue"}
        )

        assert result.status_code == 200, result.text
        assert result.json()["state"] == "fits"

    @pytest.mark.parametrize("replace_spool", [False, True])
    def test_releases_corrected_physical_mapping(
        self, client, auth_headers, ams_mapping_setup, replace_spool
    ):
        setup, _ = ams_mapping_setup
        job_id, _ = setup((3, 4), ("ams:0:0", "ams:0:0"))
        if replace_spool:
            row = _role_review(client, auth_headers, job_id)
            response = _replace_tools(client, auth_headers, row, [(2, 3), (5, 3)])
        else:
            response = client.patch(
                f"/api/v1/fleet/queue/{job_id}",
                headers=auth_headers,
                json={"feed_assignment": _feed_choices(("ams:0:0", "ams:0:1"))},
            )
        assert response.status_code == 200, response.text

        repaired = _role_review(client, auth_headers, job_id)
        assert "release" in repaired["actions"]
        response = _decide(client, auth_headers, repaired, {"action": "release"})

        assert response.status_code == 200, response.text
        assert response.json()["held"] is False


class TestLocalReservations:
    def test_local_picker_reserves_stock_without_provider_io(
        self, client: TestClient, auth_headers, db_session: Session, make_local_spool
    ):
        from tests.factories import build_file, build_model, build_printer
        from tests.factories.stock_reservations import build_plain_demand

        roll = make_local_spool("Copper", remaining_g=100, color_hex="FA7000")
        printer = build_printer(db_session)
        artifact = build_file(
            db_session,
            build_model(db_session),
            filename="plate.gcode",
            metadata={"filament_weight_g": 60, "material_type": "PLA"},
        )
        build_plain_demand(db_session, artifact, 60)
        db_session.commit()
        status = client.get("/api/v1/spoolman", headers=auth_headers).json()
        assert status["local_inventory"] and not status["enabled"]
        (selected,) = client.get("/api/v1/spoolman/spools", headers=auth_headers).json()
        assert selected["name"] == roll.name
        assert selected["remaining_weight"] == 100
        assert selected["selection_target"] == f"local-target-e{status['edit_epoch']}"
        request = {
            "file_id": artifact.id,
            "printer_id": printer.id,
            "strategy": "manual",
            "spool_id": roll.id,
            "spool_selection_target": selected["selection_target"],
        }
        for held in (False, True):
            response = client.post(
                "/api/v1/fleet/queue", headers=auth_headers, json=request
            )
            assert response.status_code == 201, response.text
            assert response.json().get("stock_held", False) is held
        review = client.get(ROOT + "/queue", headers=auth_headers)
        assert review.status_code == 200, review.text
        assert review.json()["spools"][0]["spool_id"] == roll.id

    def test_measured_rolls_settle_together(
        self, client: TestClient, auth_headers, db_session: Session, make_local_spool
    ):
        from app.db.models import SpoolReservationAttempt, StockAttemptState
        from app.modules.printing import spoolman_editing
        from app.modules.printing.spool_inventory import source

        first = make_local_spool("Copper", remaining_g=100)
        second = make_local_spool("Silver", remaining_g=50)
        target = source.stock_target(*spoolman_editing.read(db_session))
        assert target is not None
        attempt = SpoolReservationAttempt(
            selection_target=target,
            printer_id=None,
            plate_index=None,
            state=StockAttemptState.TERMINAL,
            demands_g={str(first.id): "10", str(second.id): "20"},
        )
        db_session.add(attempt)
        db_session.commit()
        queue = client.get(ROOT + "/queue", headers=auth_headers)
        assert queue.status_code == 200, queue.text
        [item] = queue.json()["accounting"]
        assert item["local_rolls"][str(first.id)]["remaining_g"] == 100
        url = ROOT + f"/attempts/{attempt.id}/accounting"
        headers = {**auth_headers, "If-Match": item["etag"]}
        rolls = [
            {
                "resolution": "deduct",
                "spool_id": first.id,
                "grams": 12.345,
                "revision": 1,
            },
            {"resolution": "deduct", "spool_id": second.id, "grams": 51, "revision": 1},
        ]
        assert (
            client.post(url, headers=headers, json={"spools": rolls}).status_code == 422
        )
        db_session.refresh(first)
        assert first.remaining_mg == 100000
        rolls[1]["grams"] = 25
        rolls[1]["revision"] = 2
        assert (
            client.post(url, headers=headers, json={"spools": rolls}).status_code == 409
        )
        rolls[1]["revision"] = 1
        response = client.post(url, headers=headers, json={"spools": rolls})
        assert response.status_code == 200, response.text
        assert (
            client.post(url, headers=headers, json={"spools": rolls}).status_code == 412
        )
        db_session.refresh(first)
        db_session.refresh(second)
        assert (first.remaining_mg, second.remaining_mg) == (87655, 25000)

    @pytest.mark.parametrize("reweighed", [False, True])
    def test_tool_lengths_charge_each_roll_once(
        self,
        client: TestClient,
        auth_headers,
        db_session: Session,
        make_local_spool,
        reweighed,
    ):
        from app.core.time import utcnow
        from app.db.models import (
            PrintJobState,
            SpoolReservationAttempt,
            StockAttemptState,
        )
        from app.modules.printing import (
            print_spools,
            production_attempts,
            spoolman_editing,
        )
        from app.modules.printing.spool_inventory import source
        from tests.factories import (
            build_file,
            build_model,
            build_print_job,
            build_printer,
        )

        first = make_local_spool(
            "Copper",
            remaining_g=100,
            specifications={"diameter_mm": 2, "density_g_cm3": 1.25},
        )
        second = make_local_spool(
            "Silver",
            remaining_g=50,
            specifications={"diameter_mm": 2, "density_g_cm3": 1},
        )
        target = source.stock_target(*spoolman_editing.read(db_session))
        assert target is not None
        printer = build_printer(db_session)
        job = build_print_job(
            db_session,
            build_file(db_session, build_model(db_session)),
            printer=printer,
            state=PrintJobState.COMPLETED,
            started_at=utcnow(),
            finished_at=utcnow(),
            filament_used_mm=1200,
        )
        plan = [
            print_spools.PlannedSpool(
                i, print_spools.SpoolSnapshot(roll.id, roll.name, None)
            )
            for i, roll in enumerate([first, second, first])
        ]
        print_spools.stage_plan(
            db_session,
            job,
            plan,
            selection_target=print_spools.VerifiedSpoolTarget(target),
        )
        attempt = SpoolReservationAttempt(
            selection_target=target,
            job_id=job.id,
            printer_id=printer.id,
            plate_index=job.plate_index,
            dispatch_number=job.dispatch_attempts,
            state=StockAttemptState.COMMAND_PENDING,
            demands_g={str(first.id): "10", str(second.id): "20"},
        )
        db_session.add(attempt)
        db_session.commit()
        run = production_attempts.record(
            db_session,
            job,
            observed=True,
            end_observed=True,
            terminal_usage=True,
            terminal_filament_mm=1200,
        )
        assert run is not None
        db_session.commit()
        [item] = client.get(ROOT + "/queue", headers=auth_headers).json()["accounting"]
        url = ROOT + f"/attempts/{attempt.id}/accounting"
        headers = {**auth_headers, "If-Match": item["etag"]}
        tools = [
            {
                "tool_index": i,
                "spool_id": entry.spool.spool_id,
                "revision": 1,
                "length_mm": mm,
            }
            for i, (entry, mm) in enumerate(zip(plan, [300, 700, 200], strict=True))
        ]
        report = {"production_attempt_id": run.id, "tools": tools}
        for change in [
            {"production_attempt_id": run.id + 1},
            {"tools": tools[:-1]},
            {"tools": [tools[0], tools[1], tools[0]]},
            {"tools": [*tools[:2], {**tools[2], "length_mm": 199}]},
            {"tools": [*tools[:2], {**tools[2], "spool_id": second.id}]},
            {"tools": [*tools[:2], {**tools[2], "revision": 2}]},
        ]:
            response = client.post(url, headers=headers, json={**report, **change})
            assert response.status_code in {409, 422}, response.text
        db_session.refresh(first)
        db_session.refresh(second)
        assert (first.remaining_mg, second.remaining_mg) == (100000, 50000)
        if reweighed:
            weighed = client.post(
                f"/api/v1/inventory/spools/{second.id}/weigh",
                headers=auth_headers,
                json={
                    "operation_id": str(uuid4()),
                    "revision": 1,
                    "kind": "net",
                    "grams": 49,
                    "reason": "After printing",
                },
            )
            assert weighed.status_code == 200, weighed.text
            tools[1]["revision"] = weighed.json()["revision"]
            assert client.post(url, headers=headers, json=report).status_code == 409
            db_session.refresh(first)
            db_session.refresh(second)
            assert (first.remaining_mg, second.remaining_mg) == (100000, 49000)
            return
        response = client.post(url, headers=headers, json=report)
        assert response.status_code == 200, response.text
        assert client.post(url, headers=headers, json=report).status_code == 412
        db_session.refresh(first)
        db_session.refresh(second)
        assert (first.remaining_mg, second.remaining_mg) == (98037, 47801)
