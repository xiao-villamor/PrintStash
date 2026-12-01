"""Remote MCP serves protocol discovery and scoped library tools over HTTP."""

import struct
import time
from contextlib import asynccontextmanager
from uuid import uuid4

import httpx
import pytest

from app.bootstrap.mcp import MCPSettings, build_remote_mcp
from app.core.config import _overlay
from app.db.models import JobKind
from app.main import app
from app.modules.identity.auth import create_access_token
from tests.factories import (
    build_collection,
    build_job,
    build_model,
    build_similarity_run,
    build_user,
)

RESOURCE = "https://vault.example.test/mcp"
ISSUER = "https://identity.example.test"
HEADERS = {
    "Accept": "application/json, text/event-stream",
    "MCP-Protocol-Version": "2026-07-28",
}


@pytest.fixture
def remote(api, e2e_db, monkeypatch):
    build_user(
        e2e_db, "remote-mcp", superuser=True, oidc_issuer=ISSUER, oidc_subject="owner"
    )
    monkeypatch.setitem(_overlay, "mcp_public_url", RESOURCE)
    config = MCPSettings(
        RESOURCE, ISSUER, ISSUER + "/introspect", "resource", "fixture"
    )

    def introspect(request):
        form = request.content.decode()
        return httpx.Response(
            200,
            json={
                "active": "token=revoked" not in form,
                "sub": "unlinked" if "token=unlinked" in form else "owner",
                "aud": "https://other.example.test/mcp"
                if "token=wrong-audience" in form
                else RESOURCE,
                "client_id": "mcp-test",
                "scope": "printstash:read"
                if "token=read-only" in form
                else "printstash:read printstash:edit printstash:upload",
                "exp": int(time.time()) + 600,
            },
        )

    @asynccontextmanager
    async def connect():
        async with httpx.AsyncClient(
            transport=httpx.MockTransport(introspect)
        ) as issuer:
            monkeypatch.setattr("app.bootstrap.mcp.get_http_client", lambda: issuer)
            mcp = build_remote_mcp(app, config)
            async with mcp.router.lifespan_context(mcp):
                async with httpx.AsyncClient(
                    transport=httpx.ASGITransport(app=mcp),
                    base_url=RESOURCE.removesuffix("/mcp"),
                ) as client:
                    yield client

    return connect


async def call(remote, method, params=None, bearer=None):
    headers = {**HEADERS, "MCP-Method": method}
    if method == "tools/call":
        headers["MCP-Name"] = params["name"]
    if bearer is not None:
        headers["Authorization"] = f"Bearer {bearer}"
    async with remote() as client:
        return await client.post(
            "/mcp",
            headers=headers,
            json={
                "jsonrpc": "2.0",
                "id": 1,
                "method": method,
                "params": {
                    **(params or {}),
                    "_meta": {
                        "io.modelcontextprotocol/protocolVersion": "2026-07-28",
                        "io.modelcontextprotocol/clientCapabilities": {},
                        "io.modelcontextprotocol/clientInfo": {
                            "name": "tests",
                            "version": "1",
                        },
                    },
                },
            },
        )


@pytest.mark.asyncio
class TestRemoteMcp:
    async def test_publishes_oauth_protected_resource_metadata(self, remote):
        challenged = await call(remote, "server/discover")

        assert challenged.status_code == 401
        assert "resource_metadata" in challenged.headers["WWW-Authenticate"]
        async with remote() as client:
            response = await client.get("/.well-known/oauth-protected-resource/mcp")
        assert response.json()["resource"] == RESOURCE
        assert ISSUER in response.json()["authorization_servers"]
        assert set(response.json()["scopes_supported"]) == {
            "printstash:read",
            "printstash:upload",
            "printstash:edit",
        }

    async def test_lists_native_protocol_tools(self, remote):
        response = await call(remote, "server/discover", bearer="valid")

        assert response.status_code == 200, response.text
        assert "result" in response.json(), response.text
        listed = await call(remote, "tools/list", bearer="valid")
        assert listed.status_code == 200, listed.text
        assert {tool["name"] for tool in listed.json()["result"]["tools"]} >= {
            "search_models",
            "find_models",
            "get_download_link",
            "upload_model",
            "update_model",
            "preview_batch_change",
            "apply_batch_change",
            "link_variants",
            "create_project",
        }

    @pytest.mark.parametrize("bearer", ["revoked", "wrong-audience"])
    async def test_rejects_unusable_tokens(self, remote, bearer):
        response = await call(remote, "server/discover", bearer=bearer)

        assert response.status_code == 401

    async def test_executes_library_reads_with_delegated_identity(self, remote):
        response = await call(
            remote,
            "tools/call",
            {
                "name": "search_models",
                "arguments": {},
            },
            bearer="read-only",
        )

        assert response.status_code == 200, response.text
        assert not response.json()["result"].get("isError"), response.text
        assert response.json()["result"]["structuredContent"]["items"] == []

    async def test_read_scope_cannot_write(self, remote):
        response = await call(
            remote,
            "tools/call",
            {
                "name": "update_model",
                "arguments": {"model_id": 1, "etag": "test", "name": "changed"},
            },
            bearer="read-only",
        )

        assert response.status_code == 200, response.text
        assert response.json()["result"]["isError"]
        assert "403" in response.json()["result"]["content"][0]["text"]

    async def test_unlinked_oauth_account_cannot_read_the_library(self, remote):
        result = await call(
            remote, "tools/call", {"name": "search_models"}, bearer="unlinked"
        )
        assert result.json()["result"]["isError"]
        assert "Sign in to PrintStash" in result.json()["result"]["content"][0]["text"]

    async def test_oauth_edit_uses_conditional_version(self, remote, e2e_db):
        model = build_model(e2e_db, "Router mount")
        arguments = {"model_id": model.id}
        found = await call(
            remote,
            "tools/call",
            {"name": "get_model", "arguments": arguments},
            bearer="valid",
        )
        assert not found.json()["result"].get("isError"), found.text
        etag = found.json()["result"]["structuredContent"]["etag"]
        update = {
            "name": "update_model",
            "arguments": {
                **arguments,
                "etag": etag,
                "description": "Workshop prototype",
            },
        }
        updated = await call(remote, "tools/call", update, bearer="valid")
        assert not updated.json()["result"].get("isError"), updated.text
        assert (
            updated.json()["result"]["structuredContent"]["description"]
            == "Workshop prototype"
        )
        stale = await call(remote, "tools/call", update, bearer="valid")
        assert stale.json()["result"]["isError"]
        reread = await call(
            remote,
            "tools/call",
            {"name": "get_model", "arguments": arguments},
            bearer="read-only",
        )
        assert (
            reread.json()["result"]["structuredContent"]["description"]
            == "Workshop prototype"
        )

    async def test_batch_previews_can_be_confirmed_across_requests(
        self, remote, e2e_db
    ):
        model = build_model(e2e_db, "Router mount")
        preview = await call(
            remote,
            "tools/call",
            {
                "name": "preview_batch_change",
                "arguments": {
                    "change": {
                        "action": "tags",
                        "model_ids": [model.id],
                        "add": ["router"],
                    }
                },
            },
            bearer="valid",
        )
        assert not preview.json()["result"].get("isError"), preview.text
        plan = preview.json()["result"]["structuredContent"]["plan_id"]
        e2e_db.refresh(model)
        assert not model.tags

        def apply(plan_id):
            return {"name": "apply_batch_change", "arguments": {"plan_id": plan_id}}

        tampered = await call(remote, "tools/call", apply("invalid"), bearer="valid")
        assert tampered.json()["result"]["isError"]
        updated = await call(remote, "tools/call", apply(plan), bearer="valid")
        assert not updated.json()["result"].get("isError"), updated.text
        found = await call(
            remote,
            "tools/call",
            {"name": "get_model", "arguments": {"model_id": model.id}},
            bearer="read-only",
        )
        assert found.json()["result"]["structuredContent"]["tags"] == ["router"]

    async def test_accepts_client_file_over_inline_size_limit(
        self, remote, api, e2e_db
    ):
        destination = build_collection(e2e_db, "Workshop")
        prepared = await call(
            remote,
            "tools/call",
            {
                "name": "prepare_model_upload",
                "arguments": {"collection": destination.path},
            },
            bearer="valid",
        )
        assert not prepared.json()["result"].get("isError"), prepared.text
        target = prepared.json()["result"]["structuredContent"]
        triangle = struct.pack("<12fH", 0, 0, 1, 0, 0, 0, 0, 1, 0, 1, 0, 0, 0)
        content = (
            b"PrintStash remote MCP".ljust(80, b" ")
            + struct.pack("<I", 45_000)
            + triangle * 45_000
        )
        accepted = await api.post(
            target["url"],
            headers=target["headers"],
            data={"collection": target["collection"], "model_name": "Wall bracket"},
            files={"file": ("bracket.stl", content)},
        )
        assert accepted.status_code == 202, accepted.text
        status = await call(
            remote,
            "tools/call",
            {
                "name": "get_upload_status",
                "arguments": {"job_id": accepted.json()["job_id"]},
            },
            bearer="valid",
        )
        assert not status.json()["result"].get("isError"), status.text

    async def test_upload_ticket_is_bound_to_the_selected_collection(
        self, remote, api, e2e_db
    ):
        destination = build_collection(e2e_db, "Workshop")
        other = build_collection(e2e_db, "Private")
        prepared = await call(
            remote,
            "tools/call",
            {
                "name": "prepare_model_upload",
                "arguments": {"collection": destination.path},
            },
            bearer="valid",
        )
        target = prepared.json()["result"]["structuredContent"]
        rejected = await api.post(
            target["url"],
            headers=target["headers"],
            data={"collection": other.path},
            files={"file": ("bracket.stl", b"fixture")},
        )
        assert rejected.status_code == 403
        assert rejected.json()["detail"] == "collection_permission_denied"

    async def test_rejects_invalid_upload_ticket(self, remote, api):
        rejected = await api.post(
            "/api/v1/ingest/model",
            headers={"X-PrintStash-MCP-Upload": "invalid"},
            data={"collection": "workshop"},
            files={"file": ("bracket.stl", b"fixture")},
        )
        assert rejected.status_code == 401

    async def test_upload_scope_cannot_read_another_accounts_job(self, remote, e2e_db):
        owner = build_user(e2e_db, "other-upload-owner")
        job = build_job(
            e2e_db, kind=JobKind.INGESTION_UPLOAD, owner=owner, id=uuid4().hex
        )
        result = await call(
            remote,
            "tools/call",
            {"name": "get_upload_status", "arguments": {"job_id": job.id}},
            bearer="valid",
        )
        assert result.json()["result"]["isError"]
        assert "404" in result.json()["result"]["content"][0]["text"]

    async def test_read_scope_cannot_read_another_accounts_similarity_run(
        self, remote, e2e_db
    ):
        owner = build_user(e2e_db, "other-similarity-owner")
        run = build_similarity_run(e2e_db, owner)
        result = await call(
            remote,
            "tools/call",
            {"name": "get_similarity_status", "arguments": {"run_id": run.id}},
            bearer="read-only",
        )
        assert result.json()["result"]["isError"]
        assert "404" in result.json()["result"]["content"][0]["text"]

    async def test_config_reports_remote_endpoint_to_signed_in_member(
        self, remote, api, e2e_db
    ):
        user = build_user(e2e_db, "remote-settings-member")
        token = create_access_token(user.id, user.username, scope="read")
        result = await api.get(
            "/api/v1/config/mcp", headers={"Authorization": f"Bearer {token}"}
        )
        assert result.status_code == 200
        assert result.json() == {"url": RESOURCE}

    async def test_config_requires_authentication(self, api):
        result = await api.get("/api/v1/config/mcp")
        assert result.status_code == 401
