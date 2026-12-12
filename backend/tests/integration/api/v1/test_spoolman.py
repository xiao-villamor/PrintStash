"""API coverage for the Spoolman integration (superuser-only)."""

from __future__ import annotations

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlmodel import select


@pytest.fixture(autouse=True)
def spoolman_offline(monkeypatch: pytest.MonkeyPatch) -> None:
    """Stand in for the Spoolman server for every test in this file.

    Saving a base URL makes the router probe it, and enabling the integration makes it
    pull filaments; both reach a real host. This file is about the router's own
    behaviour — status shape, secret masking, toggles, error handling — so the egress is
    stood in for once here instead of per test. A test that cares what the server
    returns re-patches these in its own body, which wins over this fixture.
    """
    import app.api.v1.spoolman as router_mod
    import app.modules.printing.spoolman as spoolman_mod
    from app.modules.printing.filament_sync import SyncResult

    async def offline(self, *args: object, **kwargs: object) -> None:
        raise spoolman_mod.SpoolmanError(
            "spoolman is offline in this test",
            code=spoolman_mod.SpoolmanFailure.UNREACHABLE,
        )

    async def no_sync(session: object) -> SyncResult:
        return SyncResult()

    monkeypatch.setattr(spoolman_mod.SpoolmanClient, "health_check", offline)
    monkeypatch.setattr(router_mod.filament_sync, "sync_from_spoolman", no_sync)


class TestGetStatus:
    def test_requires_superuser(self, client: TestClient):
        assert client.get("/api/v1/spoolman").status_code == 401

    def test_status_defaults_disabled(self, client: TestClient, auth_headers):
        body = client.get("/api/v1/spoolman", headers=auth_headers).json()
        assert body["enabled"] is False
        assert body["base_url"] is None
        assert body["has_api_key"] is False
        # Disabled means no network probe runs.
        assert body["connected"] is False

    def test_reports_the_version_a_reachable_spoolman_answers_with(
        self, client: TestClient, auth_headers, monkeypatch
    ):
        import app.modules.printing.spoolman as spoolman_mod

        async def fake_health_check(self):
            return {"version": "1.9.0"}

        monkeypatch.setattr(
            spoolman_mod.SpoolmanClient, "health_check", fake_health_check
        )
        client.put(
            "/api/v1/spoolman",
            json={"base_url": "http://s:7912", "enabled": True},
            headers=auth_headers,
        )

        resp = client.get("/api/v1/spoolman", headers=auth_headers)

        # The real `_probe` helper runs; only the outbound call is stood in for.
        assert resp.status_code == 200, resp.text
        assert resp.json()["connected"] is True
        assert resp.json()["version"] == "1.9.0"

    def test_probe_reports_the_failure_without_spoolmans_own_text(
        self, client: TestClient, auth_headers, monkeypatch
    ):
        import app.modules.printing.spoolman as spoolman_mod
        from app.modules.printing.spoolman import SpoolmanError, SpoolmanFailure

        async def fake_health_check(self):
            raise SpoolmanError(
                "spoolman 401: token=hunter2 rejected",
                code=SpoolmanFailure.HTTP,
                http_status=401,
            )

        monkeypatch.setattr(
            spoolman_mod.SpoolmanClient, "health_check", fake_health_check
        )

        client.put(
            "/api/v1/spoolman",
            json={"base_url": "http://s:7912", "enabled": True},
            headers=auth_headers,
        )
        resp = client.get("/api/v1/spoolman", headers=auth_headers)

        assert resp.status_code == 200
        body = resp.json()
        assert body["connected"] is False
        assert (body["error"], body["http_status"]) == ("http", 401)
        assert "hunter2" not in resp.text


class TestUpdateStatus:
    def test_stores_the_configured_base_url(self, client: TestClient, auth_headers):
        resp = client.put(
            "/api/v1/spoolman",
            json={"base_url": "http://spoolman.local:7912", "api_key": "secret"},
            headers=auth_headers,
        )

        assert resp.status_code == 200, resp.text
        assert resp.json()["base_url"] == "http://spoolman.local:7912"

    def test_never_returns_the_api_key_it_was_given(
        self, client: TestClient, auth_headers
    ):
        resp = client.put(
            "/api/v1/spoolman",
            json={"base_url": "http://spoolman.local:7912", "api_key": "secret"},
            headers=auth_headers,
        )

        # Only its presence, never the value: the response is rendered into a form
        # the browser keeps, and an echoed key ends up in caches and logs.
        assert resp.json()["has_api_key"] is True
        assert "secret" not in resp.text

    def test_update_preserves_key_when_masked(self, client: TestClient, auth_headers):
        client.put(
            "/api/v1/spoolman",
            json={"base_url": "http://spoolman.local:7912", "api_key": "secret"},
            headers=auth_headers,
        )
        # Re-sending the mask must not wipe the stored key.
        client.put(
            "/api/v1/spoolman",
            json={"base_url": "http://spoolman.local:7912", "api_key": "********"},
            headers=auth_headers,
        )
        body = client.get("/api/v1/spoolman", headers=auth_headers).json()
        assert body["has_api_key"] is True

    def test_enable_toggle(self, client: TestClient, auth_headers):
        client.put("/api/v1/spoolman", json={"enabled": True}, headers=auth_headers)
        assert (
            client.get("/api/v1/spoolman", headers=auth_headers).json()["enabled"]
            is True
        )

    def test_legacy_force_request_does_not_activate_override(
        self, client: TestClient, auth_headers
    ):
        resp = client.put(
            "/api/v1/spoolman",
            json={"write_enabled": False, "write_force": True},
            headers=auth_headers,
        )
        assert resp.status_code == 200
        body = resp.json()
        assert body["write_enabled"] is False
        assert body["write_force"] is False

    def test_enable_triggers_initial_filament_sync(
        self, client: TestClient, auth_headers, monkeypatch
    ):
        import app.api.v1.spoolman as mod
        from app.modules.printing.filament_sync import SyncResult

        called = {"n": 0}

        async def fake_sync(session):
            called["n"] += 1
            return SyncResult(created=3)

        monkeypatch.setattr(mod.filament_sync, "sync_from_spoolman", fake_sync)
        client.put(
            "/api/v1/spoolman",
            json={"base_url": "http://s:7912"},
            headers=auth_headers,
        )
        resp = client.put(
            "/api/v1/spoolman", json={"enabled": True}, headers=auth_headers
        )
        assert resp.status_code == 200
        assert called["n"] == 1

        # Re-enabling (already enabled) must not trigger a second sync.
        resp2 = client.put(
            "/api/v1/spoolman", json={"enabled": True}, headers=auth_headers
        )
        assert resp2.status_code == 200
        assert called["n"] == 1

    def test_enable_sync_failure_does_not_fail_the_save(
        self, client: TestClient, auth_headers, monkeypatch
    ):
        import app.api.v1.spoolman as mod
        from app.modules.printing.spoolman import SpoolmanError, SpoolmanFailure

        async def fake_sync(session):
            raise SpoolmanError("unreachable", code=SpoolmanFailure.UNREACHABLE)

        monkeypatch.setattr(mod.filament_sync, "sync_from_spoolman", fake_sync)
        resp = client.put(
            "/api/v1/spoolman",
            json={"base_url": "http://s:7912", "enabled": True},
            headers=auth_headers,
        )
        assert resp.status_code == 200
        assert resp.json()["enabled"] is True


class TestSyncFilaments:
    def test_sync_filaments_endpoint_success(
        self, client: TestClient, auth_headers, monkeypatch
    ):
        import app.api.v1.spoolman as mod
        from app.modules.printing.filament_sync import SyncResult

        async def fake_sync(session):
            return SyncResult(created=1, updated=2, adopted=3, unlinked=4)

        monkeypatch.setattr(mod.filament_sync, "sync_from_spoolman", fake_sync)
        resp = client.post("/api/v1/spoolman/sync-filaments", headers=auth_headers)

        assert resp.status_code == 200
        assert resp.json() == {"created": 1, "updated": 2, "adopted": 3, "unlinked": 4}

    def test_refuses_a_sync_while_spoolman_is_switched_off(
        self, client: TestClient, auth_headers, monkeypatch
    ):
        import app.api.v1.spoolman as mod
        from app.modules.printing.spoolman import SpoolmanError, SpoolmanFailure

        async def fake_sync(session):
            raise SpoolmanError(
                "Spoolman is not enabled", code=SpoolmanFailure.DISABLED
            )

        monkeypatch.setattr(mod.filament_sync, "sync_from_spoolman", fake_sync)
        resp = client.post("/api/v1/spoolman/sync-filaments", headers=auth_headers)

        assert resp.status_code == 400
        assert resp.json()["detail"] == {
            "code": "spoolman_unavailable",
            "reason": "disabled",
            "http_status": None,
        }

    def test_reports_a_failed_sync_without_spoolmans_response_body(
        self, client: TestClient, auth_headers, monkeypatch
    ):
        import app.api.v1.spoolman as mod
        from app.modules.printing.spoolman import SpoolmanError, SpoolmanFailure

        async def fake_sync(session):
            raise SpoolmanError(
                "spoolman 502: <html>proxy at 10.0.0.5 api_key=hunter2</html>",
                code=SpoolmanFailure.HTTP,
                http_status=502,
            )

        monkeypatch.setattr(mod.filament_sync, "sync_from_spoolman", fake_sync)
        resp = client.post("/api/v1/spoolman/sync-filaments", headers=auth_headers)

        assert resp.status_code == 503
        assert resp.json()["detail"] == {
            "code": "spoolman_unavailable",
            "reason": "http",
            "http_status": 502,
        }
        assert "hunter2" not in resp.text


class TestTestConnection:
    def test_test_connection_probes_typed_values(
        self, client: TestClient, auth_headers, monkeypatch
    ):
        # /test should probe the values posted from the form, not just saved config,
        # so a connection can be verified before Save.
        import app.api.v1.spoolman as mod

        captured: dict = {}

        async def fake_probe(c):
            captured["base_url"] = c.base_url
            captured["api_key"] = c.api_key
            return {
                "connected": True,
                "version": "1.2.3",
                "error": None,
                "native_hook_detected": False,
            }

        monkeypatch.setattr(mod, "_probe", fake_probe)
        resp = client.post(
            "/api/v1/spoolman/test",
            json={"base_url": "http://typed:7912"},
            headers=auth_headers,
        )
        assert resp.status_code == 200
        assert resp.json()["version"] == "1.2.3"
        assert captured["base_url"] == "http://typed:7912"

    def test_test_connection_preserves_saved_key_on_mask(
        self, client: TestClient, auth_headers, monkeypatch
    ):
        import app.api.v1.spoolman as mod

        captured: dict = {}

        async def fake_probe(c):
            captured["api_key"] = c.api_key
            return {
                "connected": True,
                "version": None,
                "error": None,
                "native_hook_detected": False,
            }

        monkeypatch.setattr(mod, "_probe", fake_probe)
        client.put(
            "/api/v1/spoolman",
            json={"base_url": "http://s:7912", "api_key": "secret"},
            headers=auth_headers,
        )
        resp = client.post(
            "/api/v1/spoolman/test",
            json={"base_url": "http://s:7912", "api_key": "********"},
            headers=auth_headers,
        )
        assert resp.status_code == 200
        assert captured["api_key"] == "secret"

    def test_test_connection_requires_base_url(self, client: TestClient, auth_headers):
        assert (
            client.post(
                "/api/v1/spoolman/test", json={}, headers=auth_headers
            ).status_code
            == 400
        )

    def test_test_connection_uses_typed_api_key_override(
        self, client: TestClient, auth_headers, monkeypatch
    ):
        import app.api.v1.spoolman as mod

        client.put(
            "/api/v1/spoolman",
            json={"base_url": "http://s:7912", "api_key": "old-key"},
            headers=auth_headers,
        )

        captured: dict = {}

        async def fake_probe(c):
            captured["api_key"] = c.api_key
            return {
                "connected": True,
                "version": None,
                "error": None,
                "native_hook_detected": False,
            }

        monkeypatch.setattr(mod, "_probe", fake_probe)
        resp = client.post(
            "/api/v1/spoolman/test",
            json={"api_key": "brand-new-key"},
            headers=auth_headers,
        )
        assert resp.status_code == 200
        assert captured["api_key"] == "brand-new-key"


class TestListSpools:
    def test_list_spools_returns_flattened_records(
        self, client: TestClient, auth_headers, monkeypatch
    ):
        import app.api.v1.spoolman as mod

        client.put(
            "/api/v1/spoolman",
            json={"base_url": "http://s:7912", "enabled": True},
            headers=auth_headers,
        )

        async def fake_list_spools(self, *, include_archived=False):
            return [
                {
                    "id": 7,
                    "price": 15.0,
                    "initial_weight": 750.0,
                    "remaining_weight": 500.0,
                    "used_weight": 250.0,
                    "archived": False,
                    "location": "CANVAS-1",
                    "filament": {
                        "id": 3,
                        "name": "PLA Red",
                        "material": "PLA",
                        "color_hex": "ff0000",
                        "vendor": {"name": "Acme"},
                    },
                },
            ]

        monkeypatch.setattr(mod.SpoolmanClient, "list_spools", fake_list_spools)
        resp = client.get("/api/v1/spoolman/spools", headers=auth_headers)

        assert resp.status_code == 200
        body = resp.json()
        assert len(body) == 1
        assert body[0]["id"] == 7
        assert body[0]["filament_name"] == "PLA Red"
        assert body[0]["vendor_name"] == "Acme"
        assert body[0]["location"] == "CANVAS-1"
        assert body[0]["cost_per_kg"] == 20.0

    @pytest.mark.parametrize(
        "body",
        [
            pytest.param(b"token=private", id="non-json"),
            pytest.param(b'{"token":"private"}', id="wrong-envelope"),
            pytest.param(b'[{"id":7},{"name":"private"}]', id="partial-inventory"),
            pytest.param(b'[{"id":7},{"id":2147483648}]', id="oversized-spool-id"),
            pytest.param(
                b'[{"id":7,"filament":{"id":2147483648}}]', id="oversized-filament-id"
            ),
        ],
    )
    def test_inventory_rejects_malformed_results(
        self, client: TestClient, auth_headers, monkeypatch, body
    ):
        from app.modules.printing import spoolman

        client.put(
            "/api/v1/spoolman",
            json={"base_url": "http://s:7912", "enabled": True},
            headers=auth_headers,
        )
        transport = httpx.MockTransport(lambda _: httpx.Response(200, content=body))
        monkeypatch.setattr(
            spoolman, "get_http_client", lambda: httpx.AsyncClient(transport=transport)
        )
        response = client.get("/api/v1/spoolman/spools", headers=auth_headers)

        assert response.status_code == 503, response.text
        assert response.json() == {
            "detail": {
                "code": "spoolman_unavailable",
                "reason": "malformed_inventory",
                "http_status": None,
            }
        }

    def test_inventory_recovers_after_a_malformed_read(
        self, client: TestClient, auth_headers, monkeypatch
    ):
        from app.modules.printing import spoolman

        client.put(
            "/api/v1/spoolman",
            json={"base_url": "http://s:7912", "enabled": True},
            headers=auth_headers,
        )
        bodies = iter([{"inventory": []}, [{"id": 7, "remaining_weight": 0.125}]])
        transport = httpx.MockTransport(
            lambda _: httpx.Response(200, json=next(bodies))
        )
        egress = httpx.AsyncClient(transport=transport)
        monkeypatch.setattr(spoolman, "get_http_client", lambda: egress)

        failed = client.get("/api/v1/spoolman/spools", headers=auth_headers)
        recovered = client.get("/api/v1/spoolman/spools", headers=auth_headers)

        assert failed.status_code == 503, failed.text
        assert recovered.status_code == 200, recovered.text
        [row] = recovered.json()
        assert (row["id"], row["remaining_weight"]) == (7, 0.125)

    @pytest.mark.parametrize(
        ("signed_in", "expected"),
        [(False, 401), (True, 403)],
        ids=["anonymous", "non-admin"],
    )
    def test_inventory_requires_an_administrator(
        self,
        client: TestClient,
        auth_headers,
        user_headers,
        monkeypatch,
        signed_in,
        expected,
    ):
        from app.modules.printing.spoolman import SpoolmanClient

        client.put(
            "/api/v1/spoolman",
            json={"base_url": "http://s:7912", "enabled": True},
            headers=auth_headers,
        )

        async def unexpected_read(self, *, include_archived=False):
            pytest.fail("Request without administrator access reached Spoolman")

        monkeypatch.setattr(SpoolmanClient, "list_spools", unexpected_read)
        response = client.get(
            "/api/v1/spoolman/spools", headers=user_headers() if signed_in else {}
        )
        assert response.status_code == expected

    def test_inventory_rows_keep_the_target_used_for_the_read(
        self, client: TestClient, auth_headers, db_session, monkeypatch
    ):
        from app.api.v1 import spoolman as mod
        from app.db.session import get_session_factory
        from app.modules.administration import runtime_config
        from app.modules.printing import spoolman_editing

        runtime_config.set_spoolman_config(db_session, base_url="http://first.invalid")
        runtime_config.set_spoolman_enabled(db_session, True)
        edit, config = spoolman_editing.read(db_session)
        first = spoolman_editing.inventory_target(edit, config)

        async def change_connection(self, *, include_archived=False):
            assert self.base_url == "http://first.invalid"
            with get_session_factory().session() as session:
                runtime_config.set_spoolman_config(
                    session, base_url="http://second.invalid"
                )
            return [{"id": 7}]

        monkeypatch.setattr(mod.SpoolmanClient, "list_spools", change_connection)
        response = client.get("/api/v1/spoolman/spools", headers=auth_headers)

        assert response.status_code == 200, response.text
        assert response.json()[0]["selection_target"] == first
        edit, config = spoolman_editing.read(db_session)
        assert spoolman_editing.inventory_target(edit, config) != first

    @pytest.mark.parametrize(
        "provider_error", [False, True], ids=["rows", "upstream-error"]
    )
    @pytest.mark.parametrize(
        ("change", "expected"),
        [("permission", 403), ("auth-version", 403), ("epoch", 412)],
    )
    def test_spool_inventory_checks_authority_after_remote_read(
        self,
        client: TestClient,
        auth_headers,
        db_session,
        monkeypatch,
        change,
        expected,
        provider_error,
    ):
        from uuid import uuid4

        from app.api.v1 import spoolman as mod
        from app.db.models import LibraryRevision, User
        from app.db.session import get_session_factory
        from app.modules.administration import runtime_config
        from app.modules.printing.spoolman import SpoolmanError, SpoolmanFailure

        runtime_config.set_spoolman_config(
            db_session, base_url="http://fixture.invalid"
        )
        runtime_config.set_spoolman_enabled(db_session, True)
        actor = db_session.exec(
            select(User).where(User.username == "test-writer")
        ).one()
        actor_id = actor.id

        async def revoke_during_read(self, *, include_archived=False):
            with get_session_factory().session() as session:
                if change == "permission":
                    session.get_one(User, actor_id).is_superuser = False
                elif change == "auth-version":
                    session.get_one(User, actor_id).auth_version += 1
                else:
                    session.get_one(LibraryRevision, 1).epoch = uuid4().hex
                session.commit()
            if provider_error:
                raise SpoolmanError(
                    "upstream refused", code=SpoolmanFailure.HTTP, http_status=401
                )
            return [{"id": 7}]

        monkeypatch.setattr(mod.SpoolmanClient, "list_spools", revoke_during_read)
        response = client.get("/api/v1/spoolman/spools", headers=auth_headers)

        assert response.status_code == expected, response.text
        assert "selection_target" not in response.json()

    @pytest.mark.parametrize("enabled", [True, False], ids=["active", "disabled"])
    def test_inventory_rejects_stale_status_before_remote_read(
        self, client: TestClient, auth_headers, monkeypatch, enabled
    ):
        from app.modules.printing.spoolman import SpoolmanClient

        initial = client.put(
            "/api/v1/spoolman",
            json={"base_url": "http://s:7912", "enabled": True},
            headers=auth_headers,
        )
        assert initial.status_code == 200, initial.text
        changed = client.put(
            "/api/v1/spoolman",
            json={"base_url": "http://new:7912"} if enabled else {"enabled": False},
            headers=auth_headers,
        )
        assert changed.status_code == 200, changed.text

        async def unexpected_read(self, *, include_archived=False):
            pytest.fail("A stale inventory request reached Spoolman")

        monkeypatch.setattr(SpoolmanClient, "list_spools", unexpected_read)
        response = client.get(
            "/api/v1/spoolman/spools",
            headers={**auth_headers, "If-Match": initial.headers["ETag"]},
        )

        assert (response.status_code, response.json()) == (
            412,
            {"detail": "edit_conflict"},
        )

    @pytest.mark.parametrize(
        "provider_error", [False, True], ids=["rows", "upstream-error"]
    )
    @pytest.mark.parametrize("change", ["url", "key", "toggle"])
    def test_inventory_refuses_changed_status_after_remote_read(
        self, client: TestClient, auth_headers, monkeypatch, change, provider_error
    ):
        from app.db.session import get_session_factory
        from app.modules.administration import runtime_config
        from app.modules.printing.spoolman import (
            SpoolmanClient,
            SpoolmanError,
            SpoolmanFailure,
        )

        saved = client.put(
            "/api/v1/spoolman",
            json={"base_url": "http://s:7912", "enabled": True},
            headers=auth_headers,
        )
        assert saved.status_code == 200, saved.text

        async def edit_during_read(self, *, include_archived=False):
            with get_session_factory().session() as session:
                if change == "url":
                    runtime_config.set_spoolman_config(
                        session, base_url="http://new:7912"
                    )
                elif change == "key":
                    runtime_config.set_spoolman_config(session, api_key="replacement")
                else:
                    runtime_config.set_spoolman_enabled(session, False)
            if provider_error:
                raise SpoolmanError(
                    "upstream refused", code=SpoolmanFailure.HTTP, http_status=401
                )
            return [{"id": 7}]

        monkeypatch.setattr(SpoolmanClient, "list_spools", edit_during_read)
        response = client.get(
            "/api/v1/spoolman/spools",
            headers={**auth_headers, "If-Match": saved.headers["ETag"]},
        )

        assert (response.status_code, response.json()) == (
            412,
            {"detail": "edit_conflict"},
        )

    @pytest.mark.parametrize("enabled", [True, False], ids=["active", "disabled"])
    def test_inventory_accepts_current_status(
        self, client: TestClient, auth_headers, monkeypatch, enabled
    ):
        from app.modules.printing.spoolman import SpoolmanClient

        client.put(
            "/api/v1/spoolman",
            json={"base_url": "http://s:7912", "enabled": enabled},
            headers=auth_headers,
        ).raise_for_status()
        current = client.get("/api/v1/spoolman", headers=auth_headers)

        async def read_spools(self, *, include_archived=False):
            assert enabled
            return [{"id": 7}]

        monkeypatch.setattr(SpoolmanClient, "list_spools", read_spools)
        response = client.get(
            "/api/v1/spoolman/spools",
            headers={
                **auth_headers,
                "If-Match": current.headers["ETag"],
                "X-PrintStash-Edit-Contract": "conditional-v1",
            },
        )

        assert response.status_code == 200, response.text
        assert [row["id"] for row in response.json()] == ([7] if enabled else [])

    def test_inventory_requires_a_tag_for_conditional_v1(
        self, client: TestClient, auth_headers
    ):
        response = client.get(
            "/api/v1/spoolman/spools",
            headers={**auth_headers, "X-PrintStash-Edit-Contract": "conditional-v1"},
        )

        assert (response.status_code, response.json()) == (
            428,
            {"detail": "edit_precondition_required"},
        )

    def test_reports_an_outage_instead_of_an_empty_inventory(
        self, client: TestClient, auth_headers, monkeypatch
    ):
        import app.api.v1.spoolman as mod
        from app.modules.printing.spoolman import SpoolmanError, SpoolmanFailure

        client.put(
            "/api/v1/spoolman",
            json={"base_url": "http://s:7912", "enabled": True},
            headers=auth_headers,
        )

        async def fake_list_spools(self, *, include_archived=False):
            raise SpoolmanError("timed out", code=SpoolmanFailure.TIMEOUT)

        monkeypatch.setattr(mod.SpoolmanClient, "list_spools", fake_list_spools)
        resp = client.get("/api/v1/spoolman/spools", headers=auth_headers)

        assert resp.status_code == 503
        assert resp.json()["detail"] == {
            "code": "spoolman_unavailable",
            "reason": "timeout",
            "http_status": None,
        }

    def test_spools_empty_when_disabled(self, client: TestClient, auth_headers):
        # Even with a base URL set, a disabled integration returns no inventory and
        # makes no network call.
        client.put(
            "/api/v1/spoolman",
            json={"base_url": "http://spoolman.local:7912"},
            headers=auth_headers,
        )
        resp = client.get("/api/v1/spoolman/spools", headers=auth_headers)
        assert resp.status_code == 200
        assert resp.json() == []


class TestConditionalSpoolmanEdits:
    def test_rejects_stale_spoolman_edits(self, client, auth_headers):
        initial = client.get("/api/v1/spoolman", headers=auth_headers)
        assert "etag" in initial.headers
        headers = {
            **auth_headers,
            "If-Match": initial.headers["etag"],
            "X-PrintStash-Edit-Contract": "conditional-v1",
        }
        first = client.put(
            "/api/v1/spoolman",
            headers=headers,
            json={"base_url": "http://first.test:7912"},
        )
        assert first.status_code == 200, first.text
        stale = client.put(
            "/api/v1/spoolman",
            headers=headers,
            json={"base_url": "http://stale.test:7912"},
        )
        assert stale.status_code == 412, stale.text
        assert (
            client.get("/api/v1/spoolman", headers=auth_headers).json()["base_url"]
            == "http://first.test:7912"
        )

    def test_requires_an_opted_in_edit_base(self, client, auth_headers):
        response = client.put(
            "/api/v1/spoolman",
            headers={**auth_headers, "X-PrintStash-Edit-Contract": "conditional-v1"},
            json={"write_force": True},
        )
        assert response.status_code == 428, response.text
        assert (
            client.get("/api/v1/spoolman", headers=auth_headers).json()["write_force"]
            is False
        )

    def test_preserves_legacy_spoolman_compatibility(self, client, auth_headers):
        original = client.get("/api/v1/spoolman", headers=auth_headers)
        assert "etag" in original.headers
        legacy = client.put(
            "/api/v1/spoolman", headers=auth_headers, json={"write_force": True}
        )
        assert legacy.status_code == 200
        assert legacy.json()["edit_version"] > original.json()["edit_version"]
        rejected = client.put(
            "/api/v1/spoolman",
            headers={**auth_headers, "If-Match": original.headers["etag"]},
            json={"write_force": False},
        )
        assert rejected.status_code == 412

    def test_rejects_old_database_history(self, client, auth_headers):
        base = client.get("/api/v1/spoolman", headers=auth_headers).json()
        assert "edit_version" in base
        response = client.put(
            "/api/v1/spoolman",
            headers={
                **auth_headers,
                "If-Match": f'"spoolman-settings-e{"0" * 32}-v{base["edit_version"]}"',
            },
            json={"write_force": True},
        )
        assert response.status_code == 412
        assert (
            client.get("/api/v1/spoolman", headers=auth_headers).json()["write_force"]
            is False
        )

    def test_keeps_configuration_aggregates_independent(self, client, auth_headers):
        initial = client.get("/api/v1/config", headers=auth_headers).json()
        response = client.put(
            "/api/v1/spoolman", headers=auth_headers, json={"write_force": True}
        )
        assert response.status_code == 200
        current = client.get("/api/v1/config", headers=auth_headers).json()
        assert current["edit_version"] == initial["edit_version"]


class TestSpoolmanWriteAuthority:
    def test_denies_an_unauthenticated_write(self, client):
        assert client.put("/api/v1/spoolman", json={"enabled": True}).status_code == 401

    def test_denies_a_non_administrator_write(self, client, user_headers):
        assert (
            client.put(
                "/api/v1/spoolman",
                headers=user_headers("operator"),
                json={"enabled": True},
            ).status_code
            == 403
        )
