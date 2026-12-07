"""Remote MCP serves protocol discovery and scoped library tools over HTTP."""

import base64
import hashlib
import json
import struct
import time
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4

import httpx
import pytest
import pytest_asyncio
from pydantic import SecretStr

from app.bootstrap.mcp import MCPSettings, build_remote_mcp
from app.core.config import _overlay
from app.core.url_safety import PinnedTarget
from app.db.models import (
    CollectionRole,
    DerivativeKind,
    FailureCategory,
    FileRevisionStatus,
    FileType,
    Job,
    JobKind,
    Model,
    PrinterProvider,
    PrinterRole,
    PrinterStatus,
    PrintFailure,
    PrintJob,
    PrintJobState,
    StorageConnectionPurpose,
)
from app.main import app
from app.modules.identity import mcp_oauth
from app.modules.identity.auth import create_access_token, get_user_by_username
from app.modules.identity.mcp_oauth import PrintStashOAuth
from app.modules.work import nudge
from tests.factories import (
    build_collection,
    build_derivative,
    build_file,
    build_job,
    build_material_requirement,
    build_material_slot,
    build_metadata,
    build_model,
    build_print_job,
    build_printer,
    build_printer_tool,
    build_similarity_run,
    build_storage_connection,
    build_user,
    grant_collection_role,
    grant_printer_role,
)

RESOURCE = "https://vault.example.test/mcp"
ISSUER = "https://vault.example.test"
HEADERS = {
    "Accept": "application/json, text/event-stream",
    "MCP-Protocol-Version": "2026-07-28",
}


@pytest.fixture
def remote(api, e2e_db, monkeypatch):
    user = build_user(e2e_db, "remote-mcp", superuser=True, password="Password123")
    other = build_user(e2e_db, "revoked-mcp")
    printer_user = build_user(e2e_db, "mcp-printer-operator")
    monkeypatch.setitem(_overlay, "mcp_public_url", RESOURCE)
    config = MCPSettings(RESOURCE)
    provider = PrintStashOAuth(RESOURCE)

    def issue(owner, scopes, target=provider):
        return target._issue(
            e2e_db,
            owner,
            "test-client",
            scopes,
            uuid4().hex,
            int(time.time()) + 600,
        ).access_token

    capabilities = ["printstash:read", "printstash:upload", "printstash:edit"]
    tokens = {
        "valid": issue(user, capabilities),
        "admin": issue(user, [*capabilities, "printstash:admin"]),
        "read-only": issue(user, ["printstash:read"]),
        "library-editor": issue(printer_user, capabilities),
        "wrong-audience": issue(
            user, capabilities, PrintStashOAuth("https://other.example.test/mcp")
        ),
        "unlinked": issue(other, ["printstash:read"]),
        "fleet-reader": issue(user, ["printstash:read", "printstash:printers:read"]),
        "fleet-admin": issue(
            user, ["printstash:read", "printstash:printers:read", "printstash:admin"]
        ),
        "printer-reader": issue(
            printer_user, ["printstash:read", "printstash:printers:read"]
        ),
        "printer-operator": issue(
            printer_user,
            [
                "printstash:read",
                "printstash:printers:read",
                "printstash:printers:queue",
                "printstash:printers:control",
            ],
        ),
    }
    other.is_active = False
    e2e_db.commit()

    @asynccontextmanager
    async def connect():
        mcp = build_remote_mcp(app, config)
        async with mcp.router.lifespan_context(mcp):
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=mcp),
                base_url=ISSUER,
            ) as client:
                client.fixture_tokens = tokens
                yield client

    return connect


async def call(remote, method, params=None, bearer=None):
    headers = {**HEADERS, "MCP-Method": method}
    if method in {"tools/call", "prompts/get"}:
        headers["MCP-Name"] = params["name"]
    async with remote() as client:
        if bearer is not None:
            token = client.fixture_tokens.get(bearer, bearer)
            headers["Authorization"] = f"Bearer {token}"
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


async def printer_tool(remote, name, *, bearer="printer-operator", **arguments):
    response = await call(
        remote, "tools/call", {"name": name, "arguments": arguments}, bearer=bearer
    )
    assert response.status_code == 200, response.text
    return response.json()["result"]


@pytest.fixture
def library_tool(remote):
    async def execute(tool_name, *, bearer="valid", **arguments):
        reply = await call(
            remote,
            "tools/call",
            {"name": tool_name, "arguments": arguments},
            bearer=bearer,
        )
        assert reply.status_code == 200, reply.text
        return reply.json()["result"]

    return execute


@pytest.fixture
def printer_workflow(remote, e2e_db):
    actor = get_user_by_username(e2e_db, "mcp-printer-operator")
    assert actor is not None
    printer = build_printer(e2e_db, "Queue printer", status=PrinterStatus.OFFLINE)
    collection = build_collection(e2e_db, "Queue models")
    model = build_model(e2e_db, "A bracket", collection=collection)
    artifact = build_file(e2e_db, model, file_type=FileType.GCODE)
    grant_collection_role(e2e_db, actor, collection, CollectionRole.EDIT)
    grant_printer_role(e2e_db, actor, printer, PrinterRole.CONTROL)
    return actor, printer, artifact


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
            "printstash:admin",
            "printstash:printers:read",
            "printstash:printers:queue",
            "printstash:printers:control",
        }

    async def test_printer_list_obeys_oauth_scopes(self, remote):
        response = await call(
            remote,
            "tools/call",
            {"name": "list_printers", "arguments": {}},
            bearer="admin",
        )
        assert response.json()["result"]["isError"]
        assert "403" in response.json()["result"]["content"][0]["text"]

    async def test_finds_cheapest_printable_gcode_for_a_model(
        self, remote, printer_workflow, e2e_db
    ):
        _, printer, artifact = printer_workflow
        model = e2e_db.get(Model, artifact.model_id)
        assert model is not None
        build_printer_tool(e2e_db, printer)
        build_material_slot(e2e_db, printer, tool_key="tool0")
        for cost in (4, 2):
            candidate = build_file(
                e2e_db,
                model,
                file_type=FileType.GCODE,
                status=FileRevisionStatus.KNOWN_GOOD,
                metadata={"filament_cost": cost, "nozzle_diameter_mm": 0.4},
            )
            build_material_requirement(e2e_db, candidate)

        result = await printer_tool(
            remote,
            "get_print_options",
            bearer="printer-reader",
            model_id=model.id,
            printer_id=printer.id,
        )
        options = result["structuredContent"]["options"]
        assert [row["estimated_cost_per_run"] for row in options] == [2, 4]
        assert options[0]["file_id"] == candidate.id

    async def test_print_statistics_requires_admin_grant(self, remote):
        response = await printer_tool(remote, "get_print_statistics", bearer="valid")
        assert response["isError"]
        assert "403" in response["content"][0]["text"]

    async def test_print_statistics_reports_completed_job_cost(
        self, remote, printer_workflow, e2e_db
    ):
        _, printer, artifact = printer_workflow
        build_print_job(
            e2e_db,
            artifact,
            printer=printer,
            state=PrintJobState.COMPLETED,
            cost=2.5,
        )
        response = await printer_tool(remote, "get_print_statistics", bearer="admin")
        assert response["structuredContent"]["total_cost"] == 2.5

    async def test_reads_slicer_cost_for_accessible_artifact(
        self, remote, printer_workflow, e2e_db
    ):
        _, _, artifact = printer_workflow
        build_metadata(e2e_db, artifact, filament_cost=1.25)
        response = await printer_tool(remote, "get_artifact_cost", file_id=artifact.id)
        assert response["structuredContent"]["slicer_filament_cost"] == 1.25

    async def test_printer_list_obeys_printer_grants(self, remote, e2e_db):
        actor = get_user_by_username(e2e_db, "mcp-printer-operator")
        assert actor is not None
        allowed = build_printer(e2e_db, "Member printer")
        build_printer(e2e_db, "Private printer")
        grant_printer_role(e2e_db, actor, allowed, PrinterRole.VIEW)
        response = await call(
            remote,
            "tools/call",
            {"name": "list_printers", "arguments": {}},
            bearer="printer-reader",
        )
        printers = response.json()["result"]["structuredContent"]["printers"]
        assert [printer["id"] for printer in printers] == [allowed.id]
        assert "moonraker_url" not in printers[0]

    async def test_reads_printer_status_with_grant(self, remote, printer_workflow):
        _, printer, _ = printer_workflow
        reply = await printer_tool(remote, "get_printer_status", printer_id=printer.id)
        assert reply["structuredContent"]["printer"]["id"] == printer.id

    async def test_queue_lists_only_accessible_printer_jobs(
        self, remote, printer_workflow, e2e_db
    ):
        _, printer, artifact = printer_workflow
        queued = build_print_job(e2e_db, artifact, printer=printer)
        build_print_job(e2e_db, artifact, printer=build_printer(e2e_db, "Hidden"))
        reply = await printer_tool(remote, "list_print_queue", bearer="printer-reader")
        assert [job["id"] for job in reply["structuredContent"]["jobs"]] == [queued.id]

    async def test_enqueue_retry_reuses_one_print_job(self, remote, printer_workflow):
        _, printer, artifact = printer_workflow
        args = {
            "printer_id": printer.id,
            "file_id": artifact.id,
            "request_id": str(uuid4()),
        }
        first = await printer_tool(remote, "enqueue_print", **args)
        replay = await printer_tool(remote, "enqueue_print", **args)
        assert first["structuredContent"]["id"] == replay["structuredContent"]["id"]
        queued = await printer_tool(remote, "list_print_queue")
        assert [job["id"] for job in queued["structuredContent"]["jobs"]] == [
            first["structuredContent"]["id"]
        ]

    async def test_enqueue_rejects_reuse_with_changed_payload(
        self, remote, printer_workflow
    ):
        _, printer, artifact = printer_workflow
        args = {
            "printer_id": printer.id,
            "file_id": artifact.id,
            "request_id": str(uuid4()),
        }
        first = await printer_tool(remote, "enqueue_print", **args)
        assert first["structuredContent"]["id"]
        changed = await printer_tool(remote, "enqueue_print", priority="rush", **args)
        assert changed["isError"]
        assert "409" in changed["content"][0]["text"]

    async def test_queue_writes_require_oauth_grant(self, remote, printer_workflow):
        _, printer, artifact = printer_workflow
        reply = await printer_tool(
            remote,
            "enqueue_print",
            bearer="printer-reader",
            printer_id=printer.id,
            file_id=artifact.id,
            request_id=str(uuid4()),
        )
        assert reply["isError"]
        assert "403" in reply["content"][0]["text"]

    async def test_queue_update_rejects_stale_version(
        self, remote, printer_workflow, e2e_db
    ):
        _, printer, artifact = printer_workflow
        job = build_print_job(e2e_db, artifact, printer=printer)
        old_version = job.updated_at.isoformat()
        changed = await printer_tool(
            remote,
            "update_queued_print",
            job_id=job.id,
            expected_updated_at=old_version,
            priority="rush",
        )
        assert changed["structuredContent"]["priority"] == "rush"
        stale = await printer_tool(
            remote,
            "update_queued_print",
            job_id=job.id,
            expected_updated_at=old_version,
            queue_position=1,
        )
        assert stale["isError"]
        assert "409" in stale["content"][0]["text"]

    async def test_removes_a_queued_print(self, remote, printer_workflow, e2e_db):
        _, printer, artifact = printer_workflow
        job = build_print_job(e2e_db, artifact, printer=printer)
        removed = await printer_tool(remote, "remove_queued_print", job_id=job.id)
        assert removed["structuredContent"]["state"] == "cancelled"
        e2e_db.expire_all()
        assert e2e_db.get(PrintJob, job.id).deleted_at is not None

    async def test_retries_a_failed_print(self, remote, printer_workflow, e2e_db):
        _, printer, artifact = printer_workflow
        job = build_print_job(
            e2e_db,
            artifact,
            printer=printer,
            state=PrintJobState.FAILED,
            retryable=True,
        )
        retried = await printer_tool(remote, "retry_print", job_id=job.id)
        assert retried["structuredContent"]["id"] == job.id
        assert retried["structuredContent"]["state"] == "queued"

    @pytest.mark.parametrize(
        ("action", "state"),
        [
            ("pause", PrintJobState.PRINTING),
            ("resume", PrintJobState.PAUSED),
            ("cancel", PrintJobState.PRINTING),
        ],
    )
    async def test_controls_the_selected_active_print(
        self, remote, printer_workflow, e2e_db, action, state
    ):
        _, printer, artifact = printer_workflow
        job = build_print_job(e2e_db, artifact, printer=printer, state=state)
        with patch(
            f"app.modules.printing.printer_provider.MoonrakerProvider.{action}",
            new_callable=AsyncMock,
        ) as command:
            response = await printer_tool(
                remote,
                "control_print",
                printer_id=printer.id,
                job_id=job.id,
                action=action,
            )
            assert response["structuredContent"] == {"ok": True}
            command.assert_awaited_once()

    async def test_control_rejects_a_replaced_active_print(
        self, remote, printer_workflow, e2e_db
    ):
        _, printer, artifact = printer_workflow
        stale = build_print_job(
            e2e_db, artifact, printer=printer, state=PrintJobState.COMPLETED
        )
        build_print_job(e2e_db, artifact, printer=printer, state=PrintJobState.PRINTING)
        with patch(
            "app.modules.printing.printer_provider.MoonrakerProvider.cancel",
            new_callable=AsyncMock,
        ) as command:
            reply = await printer_tool(
                remote,
                "control_print",
                printer_id=printer.id,
                job_id=stale.id,
                action="cancel",
            )
            assert reply["isError"]
            assert "409" in reply["content"][0]["text"]
            command.assert_not_awaited()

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
            "list_printers",
            "list_print_queue",
            "enqueue_print",
            "control_print",
            "get_print_options",
            "get_artifact_cost",
            "get_print_statistics",
            "get_statistic",
            "get_statistic_series",
            "list_insights",
            "get_failure_breakdown",
            "get_printer_print_history",
            "list_printer_print_jobs",
        }

    async def test_discovery_includes_workflow_instructions(self, remote):
        response = await call(remote, "server/discover", bearer="read-only")

        assert response.status_code == 200, response.text
        instructions = response.json()["result"]["instructions"]
        assert (
            "https://github.com/xiao-villamor/PrintStash/blob/main/docs/mcp.md"
            in instructions
        )
        assert "preview_batch_change" in instructions
        assert "apply_batch_change" in instructions
        assert "check_printstash_update" in instructions
        assert "get_print_options" in instructions
        assert "get_failure_breakdown" in instructions

    async def test_legacy_initialize_includes_workflow_guide(self, remote):
        async with remote() as client:
            response = await client.post(
                "/mcp",
                headers={
                    "Accept": HEADERS["Accept"],
                    "Authorization": f"Bearer {client.fixture_tokens['read-only']}",
                },
                json={
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "initialize",
                    "params": {
                        "protocolVersion": "2025-11-25",
                        "capabilities": {},
                        "clientInfo": {"name": "tests", "version": "1"},
                    },
                },
            )

        assert response.status_code == 200, response.text
        assert (
            "https://github.com/xiao-villamor/PrintStash/blob/main/docs/mcp.md"
            in response.json()["result"]["instructions"]
        )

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

    async def test_deactivated_account_loses_mcp_access(self, remote):
        result = await call(remote, "tools/list", bearer="unlinked")
        assert result.status_code == 401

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

    @pytest.mark.parametrize("registration", ["dynamic", "metadata"])
    async def test_local_password_sign_in_completes_standard_oauth(
        self, remote, api, monkeypatch, registration
    ):
        uses_metadata = registration == "metadata"
        loopback = "localhost" if uses_metadata else "127.0.0.1"
        redirect_uri = f"http://{loopback}:8123/callback"
        scopes = "printstash:read printstash:edit"
        verifier = "A" * 64
        challenge = (
            base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest())
            .decode()
            .rstrip("=")
        )
        async with remote() as client:
            metadata = await client.get("/.well-known/oauth-authorization-server")
            assert metadata.json()["client_id_metadata_document_supported"] is True
            if uses_metadata:
                client_id = "https://client.example.test/client-metadata.json"
                document = {
                    "client_id": client_id,
                    "redirect_uris": ["http://localhost/callback"],
                    "client_name": "OAuth fixture",
                    "token_endpoint_auth_method": "none",
                }
                transport = httpx.MockTransport(
                    lambda _: httpx.Response(200, json=document)
                )
                monkeypatch.setattr(
                    mcp_oauth,
                    "resolve_public_target",
                    lambda url: PinnedTarget(
                        url, "client.example.test", 443, "192.0.2.1"
                    ),
                )
                monkeypatch.setattr(mcp_oauth, "pinned_transport", lambda _: transport)
            else:
                created = await client.post(
                    "/register",
                    json={
                        "redirect_uris": [redirect_uri],
                        "client_name": "OAuth fixture",
                        "token_endpoint_auth_method": "none",
                        "scope": scopes,
                    },
                )
                assert created.status_code == 201, created.text
                client_id = created.json()["client_id"]
            authorization = {
                "client_id": client_id,
                "response_type": "code",
                "redirect_uri": redirect_uri,
                "resource": RESOURCE,
                "scope": scopes,
                "state": "oauth-test-state",
                "code_challenge": challenge,
                "code_challenge_method": "S256",
            }
            if uses_metadata:
                wrong_callback = await client.get(
                    "/authorize",
                    params={
                        **authorization,
                        "redirect_uri": f"http://{loopback}:8123/other",
                    },
                )
                assert wrong_callback.status_code == 400
                assert "location" not in wrong_callback.headers
            pending = await client.get("/authorize", params=authorization)
            assert pending.status_code == 302, pending.text
            consent_url = pending.headers["location"]
            sign_in = await client.get(consent_url)
            assert sign_in.status_code == 303
            assert sign_in.headers["location"].startswith(
                ISSUER + "/login?mcp_request="
            )
            login = await api.post(
                "/api/v1/auth/login",
                json={"username": "remote-mcp", "password": "Password123"},
            )
            assert login.status_code == 200, login.text
            client.cookies.set(
                "printstash_session", login.cookies["printstash_session"]
            )
            review = await client.get(consent_url)
            assert "OAuth fixture" in review.text
            assert "move models" in review.text
            denied = await client.post(
                consent_url,
                params={"decision": "allow"},
                headers={"Origin": "https://other.example.test"},
            )
            assert denied.status_code == 403
            consent = await client.post(
                consent_url, params={"decision": "allow"}, headers={"Origin": ISSUER}
            )
            assert consent.status_code == 303, consent.text
            params = parse_qs(urlsplit(consent.headers["location"]).query)
            assert params["state"] == ["oauth-test-state"]
            assert params["iss"] == [ISSUER]
            data = {
                "grant_type": "authorization_code",
                "client_id": client_id,
                "code": params["code"][0],
                "code_verifier": verifier,
                "redirect_uri": redirect_uri,
                "resource": RESOURCE,
            }
            if uses_metadata:
                other_port = await client.post(
                    "/token",
                    data={**data, "redirect_uri": f"http://{loopback}:8124/callback"},
                )
                assert other_port.status_code == 400
            exchanged = await client.post("/token", data=data)
            assert exchanged.status_code == 200, exchanged.text
            tokens = exchanged.json()
            repeated = await client.post("/token", data=data)
            assert repeated.status_code == 400
            active = await call(remote, "tools/list", bearer=tokens["access_token"])
            assert active.status_code == 200
            revoked = await client.post(
                "/revoke",
                data={"client_id": client_id, "token": tokens["refresh_token"]},
            )
            assert revoked.status_code == 200, revoked.text
            inactive = await call(remote, "tools/list", bearer=tokens["access_token"])
            assert inactive.status_code == 401

    async def test_admin_tools_require_explicit_administration_scope(self, remote):
        denied = await call(
            remote, "tools/call", {"name": "get_vault_settings"}, bearer="valid"
        )
        assert denied.json()["result"]["isError"]
        assert "403" in denied.json()["result"]["content"][0]["text"]
        allowed = await call(
            remote, "tools/call", {"name": "get_vault_settings"}, bearer="admin"
        )
        assert not allowed.json()["result"].get("isError"), allowed.text
        assert "etag" in allowed.json()["result"]["structuredContent"]

    async def test_reuses_exported_models_across_library_tools(
        self, remote, api, e2e_db, superuser_headers
    ):
        from tests.e2e._jobs import settle
        from tests.factories.geometry import tetrahedron

        source = build_collection(e2e_db, "Workshop")
        archive = build_collection(e2e_db, "Archive")

        async def tool(tool_name, **arguments):
            reply = await call(
                remote,
                "tools/call",
                {"name": tool_name, "arguments": arguments},
                bearer="valid",
            )
            assert reply.status_code == 200 and not reply.json()["result"].get(
                "isError"
            ), reply.text
            return reply.json()["result"]["structuredContent"]

        models = []
        for label, scale in (("Mount", 1), ("Mount reinforced", 2)):
            mesh = tetrahedron()
            mesh.apply_scale(scale)
            content = mesh.export(file_type="stl")
            accepted = await tool(
                "upload_model",
                filename="mount.stl",
                content_base64=base64.b64encode(content).decode(),
                collection=source.path,
                name=label,
            )
            settle()
            upload = await tool("get_upload_status", job_id=accepted["job_id"])
            assert upload["state"] == "completed", upload
            models.append(upload["model_id"])
            link = await tool("get_download_link", file_id=upload["file_id"])
            result = await api.get(link["url"])
            assert result.status_code == 200
            assert result.content == content

        alternatives = await tool(
            "link_variants",
            name="Mount choices",
            collection=source.path,
            original_model_id=models[0],
            variant_model_ids=models[1:],
        )
        assert [model["id"] for model in alternatives["parts"][0]["models"]] == models

        multipart = await tool(
            "create_project",
            name="Mount assembly",
            collection=source.path,
            parts=[
                {"name": "Base", "model_id": models[0]},
                {"name": "Mount", "model_id": models[1]},
            ],
            guide={"name": "Assembly", "body": "Seat the mount on the base."},
        )
        guide = await api.get(
            f"/api/v1/documents/{multipart['guides'][0]['id']}",
            headers=superuser_headers,
        )
        assert guide.json()["body"] == "Seat the mount on the base."

        preview = await tool(
            "preview_batch_change",
            change={"action": "move", "collection": archive.path, "model_ids": models},
        )
        await tool("apply_batch_change", plan_id=preview["plan_id"])
        for model_id in models:
            model = await tool("get_model", model_id=model_id)
            assert model["collection"] == archive.path

    async def test_admin_can_attach_an_existing_remote_library(self, remote, e2e_db):
        from app.modules.administration.runtime_config import (
            set_external_libraries_enabled,
        )

        set_external_libraries_enabled(e2e_db, True)
        connection = build_storage_connection(
            e2e_db, "Archive NAS", purpose=StorageConnectionPurpose.LIBRARY
        )
        created = await call(
            remote,
            "tools/call",
            {
                "name": "connect_external_library",
                "arguments": {
                    "library": {
                        "name": "Archive",
                        "source_kind": "s3",
                        "connection_id": connection.id,
                        "source_prefix": "Archive",
                        "scan_schedule": "",
                    },
                },
            },
            bearer="admin",
        )
        assert not created.json()["result"].get("isError"), created.text
        attached = created.json()["result"]["structuredContent"]
        assert attached["root_path"] == f"source://{connection.id}/Archive"

        listed = await call(
            remote, "tools/call", {"name": "list_external_libraries"}, bearer="admin"
        )
        assert any(
            row["id"] == attached["id"]
            for row in listed.json()["result"]["structuredContent"]["items"]
        )

    async def test_native_prompt_catalog_discoverable(self, remote):
        discovery = await call(remote, "server/discover", bearer="read-only")
        assert "prompts" in discovery.json()["result"]["capabilities"]
        listed = await call(remote, "prompts/list", bearer="read-only")
        assert listed.status_code == 200, listed.text
        assert {item["name"] for item in listed.json()["result"]["prompts"]} == {
            "reorganize_library",
            "find_a_part",
            "reuse_design",
            "assemble_project",
            "connect_library",
            "update_printstash",
        }

    async def test_reorganization_prompt_resolves_its_collection_argument(self, remote):
        resolved = await call(
            remote,
            "prompts/get",
            {
                "name": "reorganize_library",
                "arguments": {"collection": "Workshop/Network"},
            },
            bearer="read-only",
        )
        assert resolved.status_code == 200, resolved.text
        prompt = resolved.json()["result"]["messages"][0]
        assert prompt["role"] == "user"
        assert "Workshop/Network" in prompt["content"]["text"]
        assert "preview_batch_change" in prompt["content"]["text"]

    async def test_prompt_rejects_missing_required_argument(self, remote):
        resolved = await call(
            remote, "prompts/get", {"name": "find_a_part"}, bearer="read-only"
        )
        assert resolved.json()["error"]["code"] == -32602

    async def test_update_prompt_uses_release_check(self, remote):
        resolved = await call(
            remote, "prompts/get", {"name": "update_printstash"}, bearer="admin"
        )
        assert resolved.status_code == 200, resolved.text
        prompt = resolved.json()["result"]["messages"][0]["content"]["text"]
        assert "check_printstash_update" in prompt
        assert "backup and migration" in prompt
        assert "verified upgrade steps" in prompt

    async def test_update_tool_reports_version_comparison(self, remote, monkeypatch):
        async def release_status(_version, *, force=False):
            return {
                "status": "update_available",
                "current_version": "0.16.0",
                "latest_version": "0.17.0",
            }

        monkeypatch.setattr("app.api.v1.health.get_release_status", release_status)
        denied = await call(
            remote,
            "tools/call",
            {"name": "check_printstash_update"},
            bearer="read-only",
        )
        assert denied.json()["result"]["isError"]
        authorized = await call(
            remote, "tools/call", {"name": "check_printstash_update"}, bearer="admin"
        )
        result = authorized.json()["result"]["structuredContent"]
        assert result["current_version"] == "0.16.0"
        assert result["latest_version"] == "0.17.0"


@pytest.mark.asyncio
class TestRemoteLibraryTools:
    @pytest.mark.parametrize(
        "name", ["search_models", "find_models", "search_collections"]
    )
    async def test_resumes_search_on_the_next_page(self, library_tool, e2e_db, name):
        workshop = build_collection(e2e_db, "Workshop")
        build_collection(e2e_db, "Workshop fixtures", parent=workshop)
        for title in ("Magnetic bracket", "Corner bracket"):
            model = build_model(e2e_db, title, collection=workshop)
            build_file(
                e2e_db,
                model,
                file_type=FileType.STL,
                metadata={"bbox_x_mm": 25, "bbox_y_mm": 30, "bbox_z_mm": 5},
            )
        args = {
            "query": "Workshop" if name == "search_collections" else "bracket",
            "limit": 1,
        }
        if name != "search_collections":
            args["collection"] = workshop.path
        if name == "find_models":
            args["query"] = ""
            args["extent_x"] = {"min_mm": 25, "max_mm": 25}
        first = (await library_tool(name, **args))["structuredContent"]
        second = (await library_tool(name, **args, cursor=first["next_cursor"]))[
            "structuredContent"
        ]

        assert len(first["items"]) == len(second["items"]) == 1
        assert first["items"][0] != second["items"][0]

    @pytest.mark.parametrize(
        ("name", "args", "message"),
        [
            pytest.param(
                "update_model",
                {"model_id": 1, "etag": "unused"},
                "Provide at least one field",
                id="empty-edit",
            ),
            pytest.param(
                "upload_model",
                {
                    "filename": "folder/part.stl",
                    "content_base64": "AAAA",
                    "collection": "workshop",
                    "name": "Part",
                },
                "filename without directories",
                id="upload-filename",
            ),
            pytest.param(
                "upload_model",
                {
                    "filename": "part.stl",
                    "content_base64": "????",
                    "collection": "workshop",
                    "name": "Part",
                },
                "valid base64",
                id="upload-format",
            ),
            pytest.param(
                "preview_batch_change",
                {"change": {"action": "tags", "model_ids": [1, 1], "add": ["test"]}},
                "unique Model IDs",
                id="duplicate-batch-model",
            ),
            pytest.param(
                "preview_batch_change",
                {"change": {"action": "tags", "model_ids": [1]}},
                "Provide tags to add or remove",
                id="empty-tags",
            ),
            pytest.param(
                "link_variants",
                {
                    "name": "Bracket",
                    "collection": "workshop",
                    "original_model_id": 1,
                    "variant_model_ids": [1],
                },
                "must be different Models",
                id="duplicate-variant",
            ),
        ],
    )
    async def test_rejects_an_invalid_tool_request(
        self, library_tool, name, args, message
    ):
        result = await library_tool(name, **args)

        assert result["isError"]
        assert message in result["content"][0]["text"]

    async def test_enforces_the_inline_upload_size_limit(self, library_tool):
        result = await library_tool(
            "upload_model",
            filename="part.stl",
            name="Part",
            collection="workshop",
            content_base64=base64.b64encode(bytes(2 * 1024 * 1024 + 1)).decode(),
        )

        assert result["isError"]
        assert "up to 2 MiB" in result["content"][0]["text"]

    @pytest.mark.parametrize(
        ("bearer", "message"),
        [
            pytest.param("read-only", "requires printstash:upload", id="read-scope"),
            pytest.param(
                "library-editor", "collection is read-only", id="read-only-collection"
            ),
        ],
    )
    async def test_refuses_upload_tickets_without_collection_write_authority(
        self, library_tool, e2e_db, bearer, message
    ):
        workshop = build_collection(e2e_db, "Workshop")
        reader = get_user_by_username(e2e_db, "mcp-printer-operator")
        grant_collection_role(e2e_db, reader, workshop, CollectionRole.VIEW)

        result = await library_tool(
            "prepare_model_upload", bearer=bearer, collection=workshop.path
        )

        assert result["isError"]
        assert message in result["content"][0]["text"]

    @pytest.mark.parametrize(
        ("action", "message"),
        [
            pytest.param("move", "destination collection is read-only", id="move"),
            pytest.param("tags", "is read-only", id="tags"),
        ],
    )
    async def test_refuses_previews_for_read_only_resources(
        self, library_tool, e2e_db, action, message
    ):
        workspace = build_collection(e2e_db, "Workshop")
        model = build_model(e2e_db, "Bracket", collection=workspace)
        reader = get_user_by_username(e2e_db, "mcp-printer-operator")
        grant_collection_role(e2e_db, reader, workspace, CollectionRole.VIEW)
        change = {"action": action, "model_ids": [model.id]}
        if action == "move":
            change["collection"] = workspace.path
        else:
            change["add"] = ["wall mount"]

        result = await library_tool(
            "preview_batch_change", bearer="library-editor", change=change
        )

        assert result["isError"]
        assert message in result["content"][0]["text"]

    async def test_refuses_batch_previews_without_edit_scope(self, library_tool):
        result = await library_tool(
            "preview_batch_change",
            bearer="read-only",
            change={"action": "tags", "model_ids": [1], "add": ["mount"]},
        )

        assert result["isError"]
        assert "requires printstash:edit" in result["content"][0]["text"]


@pytest.mark.asyncio
class TestRemoteAdministrationTools:
    async def test_updates_vault_settings_using_the_read_etag(self, library_tool):
        current = (await library_tool("get_vault_settings", bearer="admin"))[
            "structuredContent"
        ]
        saved = await library_tool(
            "update_vault_settings",
            bearer="admin",
            etag=current["etag"],
            settings={"currency": "EUR"},
        )

        assert saved["structuredContent"]["currency"] == "EUR"
        assert saved["structuredContent"]["etag"] != current["etag"]

    async def test_lists_vault_storage_connections(self, library_tool, e2e_db):
        connection = build_storage_connection(e2e_db, "Backup profile")

        result = await library_tool("list_storage_connections", bearer="admin")

        assert [
            (row["id"], row["name"]) for row in result["structuredContent"]["items"]
        ] == [
            (connection.id, "Backup profile"),
        ]

    @pytest.fixture
    def sftp_connection(self):
        return {
            "name": "Model archive",
            "kind": "sftp",
            "configuration": {
                "host": "nas.example.test",
                "username": "reader",
                "host_key": "/fixtures/known_hosts",
                "private_key_path": "/fixtures/vault_sftp_key",
            },
        }

    async def test_creates_a_storage_connection_without_credentials(
        self, library_tool, sftp_connection
    ):
        result = await library_tool(
            "create_storage_connection", bearer="admin", connection=sftp_connection
        )

        assert result["structuredContent"]["name"] == sftp_connection["name"]
        assert result["structuredContent"]["secret_fields_set"] == []

    async def test_updates_a_storage_connection_using_the_read_etag(
        self, library_tool, sftp_connection
    ):
        created = (
            await library_tool(
                "create_storage_connection", bearer="admin", connection=sftp_connection
            )
        )["structuredContent"]
        result = await library_tool(
            "update_storage_connection",
            bearer="admin",
            connection_id=created["id"],
            changes={"name": "Archive NAS"},
            etag=created["etag"],
        )

        assert result["structuredContent"]["name"] == "Archive NAS"
        assert result["structuredContent"]["etag"] != created["etag"]

    async def test_reports_the_storage_connection_probe_result(
        self, library_tool, e2e_db, monkeypatch
    ):
        connection = build_storage_connection(
            e2e_db, "Probe profile", purpose=StorageConnectionPurpose.LIBRARY
        )
        monkeypatch.setattr(
            "app.api.v1.storage_connections.source_from_connection",
            lambda *args, **kwargs: SimpleNamespace(probe=lambda: 2),
        )

        result = await library_tool(
            "probe_storage_connection", bearer="admin", connection_id=connection.id
        )

        assert result["structuredContent"] == {
            "ok": True,
            "sample_count": 2,
            "endpoint_proven": {"listing": True, "read": False},
        }

    @pytest.mark.parametrize(
        ("name", "arguments"),
        [
            pytest.param(
                "update_vault_settings",
                {"settings": {"s3_secret_key": "fixture"}, "etag": "unused"},
                id="vault",
            ),
            pytest.param(
                "create_storage_connection",
                {
                    "connection": {
                        "name": "Archive",
                        "kind": "s3",
                        "configuration": {"bucket": "models"},
                        "secrets": {"secret_key": "fixture"},
                    }
                },
                id="create",
            ),
            pytest.param(
                "update_storage_connection",
                {
                    "connection_id": 1,
                    "changes": {"secrets": {"secret_key": "fixture"}},
                    "etag": "unused",
                },
                id="update",
            ),
        ],
    )
    async def test_refuses_credentials_in_an_mcp_tool(
        self, library_tool, name, arguments
    ):
        result = await library_tool(name, bearer="admin", **arguments)

        assert result["isError"]
        assert (
            "Enter credentials directly in PrintStash Settings"
            in result["content"][0]["text"]
        )

    async def test_lists_mounted_library_locations(
        self, library_tool, tmp_path, monkeypatch
    ):
        mount = tmp_path / "model-archive"
        mount.mkdir()
        monkeypatch.setattr(
            "app.modules.sources.library_locations.mounted_directories", lambda: [mount]
        )

        result = await library_tool("list_library_locations", bearer="admin")

        assert result["structuredContent"]["locations"] == [str(mount)]

    @pytest_asyncio.fixture
    async def remote_library(self, library_tool, e2e_db):
        from app.modules.administration.runtime_config import (
            set_external_libraries_enabled,
        )

        set_external_libraries_enabled(e2e_db, True)
        connection = build_storage_connection(
            e2e_db, purpose=StorageConnectionPurpose.LIBRARY
        )
        result = await library_tool(
            "connect_external_library",
            bearer="admin",
            library={
                "name": "Archive",
                "source_kind": "s3",
                "connection_id": connection.id,
                "source_prefix": "Archive",
                "scan_schedule": "",
            },
        )
        return result["structuredContent"]

    async def test_renames_an_external_library_using_its_etag(
        self, library_tool, remote_library
    ):
        result = await library_tool(
            "update_external_library",
            bearer="admin",
            library_id=remote_library["id"],
            changes={"name": "Model Archive"},
            etag=remote_library["etag"],
        )

        assert result["structuredContent"]["name"] == "Model Archive"
        assert result["structuredContent"]["etag"] != remote_library["etag"]

    async def test_queues_an_external_library_scan(
        self, library_tool, remote_library, e2e_db
    ):
        result = await library_tool(
            "scan_external_library", bearer="admin", library_id=remote_library["id"]
        )

        job = e2e_db.get(Job, result["structuredContent"]["job_id"])
        assert job is not None
        assert job.kind is JobKind.SOURCES_SCAN


@pytest.mark.asyncio
class TestRemotePromptArguments:
    @pytest.mark.parametrize(
        ("name", "arguments", "expected"),
        [
            pytest.param(
                "reorganize_library", {}, "the library I can access", id="whole-library"
            ),
            pytest.param(
                "find_a_part", {"need": "a bracket"}, "a bracket", id="part-search"
            ),
            pytest.param(
                "reuse_design", {"model": "A vase"}, "A vase", id="reuse-design"
            ),
            pytest.param(
                "reuse_design",
                {"model": "A vase", "collection": "Decor"},
                "Decor",
                id="reuse-in-collection",
            ),
            pytest.param(
                "assemble_project",
                {"name": "Organizer"},
                "Organizer",
                id="assemble-project",
            ),
            pytest.param(
                "assemble_project",
                {"name": "Organizer", "collection": "Home"},
                "Home",
                id="assemble-in-collection",
            ),
            pytest.param(
                "connect_library",
                {"folder": "NAS/Workshop"},
                "NAS/Workshop",
                id="attach-library",
            ),
        ],
    )
    async def test_resolves_workflow_prompt(self, remote, name, arguments, expected):
        result = await call(
            remote,
            "prompts/get",
            {"name": name, "arguments": arguments},
            bearer="read-only",
        )

        assert expected in result.json()["result"]["messages"][0]["content"]["text"]


@pytest.mark.asyncio
class TestRemoteConsent:
    @pytest_asyncio.fixture
    async def registration(self, remote):
        redirect = "http://127.0.0.1:8123/callback"
        async with remote() as client:
            registered = await client.post(
                "/register",
                json={
                    "redirect_uris": [redirect],
                    "client_name": "OAuth fixture",
                    "token_endpoint_auth_method": "none",
                },
            )
            assert registered.status_code == 201, registered.text
            client_id = registered.json()["client_id"]
            pending = await client.get(
                "/authorize",
                params={
                    "client_id": client_id,
                    "response_type": "code",
                    "redirect_uri": redirect,
                    "resource": RESOURCE,
                    "scope": "printstash:read",
                    "state": "fixture-state",
                    "code_challenge": "A" * 43,
                    "code_challenge_method": "S256",
                },
            )
        assert pending.status_code == 302, pending.text
        return client_id, pending.headers["location"]

    async def test_expired_consent_links_show_an_error(self, remote):
        async with remote() as client:
            denied = await client.get(f"/mcp/consent/{'A' * 43}")

        assert denied.status_code == 400
        assert "authorization request has expired" in denied.text

    async def test_consent_post_requires_a_browser_session(self, remote, registration):
        _, url = registration
        async with remote() as client:
            denied = await client.post(
                url, params={"decision": "allow"}, headers={"Origin": ISSUER}
            )

        assert denied.status_code == 401
        assert "Sign in again" in denied.text

    async def test_denial_returns_access_denied_to_the_client(
        self, remote, registration, api
    ):
        _, url = registration
        login = await api.post(
            "/api/v1/auth/login",
            json={"username": "remote-mcp", "password": "Password123"},
        )
        assert login.status_code == 200
        async with remote() as client:
            client.cookies.set(
                "printstash_session", login.cookies["printstash_session"]
            )
            denied = await client.post(
                url, params={"decision": "deny"}, headers={"Origin": ISSUER}
            )
            assert denied.status_code == 303
            replayed = await client.get(url)
        params = parse_qs(urlsplit(denied.headers["location"]).query)

        assert params["error"] == ["access_denied"]
        assert params["state"] == ["fixture-state"]
        assert "code" not in params
        assert replayed.status_code == 400

    async def test_revocation_requires_a_registered_client(self, remote):
        async with remote() as client:
            rejected = await client.post(
                "/revoke", data={"client_id": "unregistered", "token": "test"}
            )

        assert rejected.status_code == 401
        assert rejected.json() == {"error": "unauthorized_client"}

    async def test_revocation_requires_a_token(self, remote, registration):
        client_id, _ = registration
        async with remote() as client:
            rejected = await client.post("/revoke", data={"client_id": client_id})

        assert rejected.status_code == 400
        assert rejected.json() == {"error": "invalid_request"}


@pytest.mark.asyncio
class TestRemotePrintOptions:
    async def test_excludes_a_compatible_revision_without_a_cost_estimate(
        self, remote, printer_workflow, e2e_db
    ):
        _, printer, artifact = printer_workflow
        model = e2e_db.get(Model, artifact.model_id)
        build_printer_tool(e2e_db, printer)
        build_material_slot(e2e_db, printer, tool_key="tool0")
        candidate = build_file(
            e2e_db,
            model,
            file_type=FileType.GCODE,
            status=FileRevisionStatus.KNOWN_GOOD,
            metadata={"nozzle_diameter_mm": 0.4},
        )
        build_material_requirement(e2e_db, candidate)

        result = await printer_tool(
            remote,
            "get_print_options",
            bearer="printer-reader",
            model_id=model.id,
            printer_id=printer.id,
        )

        assert result["structuredContent"]["options"] == []
        assert result["structuredContent"]["excluded"] == {"cost_unknown": 1}

    @pytest.mark.parametrize(
        "plates",
        [(), (2,), (1, 2)],
        ids=["no-plate", "single-plate", "multiple-plates"],
    )
    async def test_uses_the_sliced_container_plate_estimates(
        self, remote, printer_workflow, e2e_db, plates
    ):
        _, _, original = printer_workflow
        model = e2e_db.get(Model, original.model_id)
        actor = get_user_by_username(e2e_db, "mcp-printer-operator")
        printer = build_printer(
            e2e_db, "Bambu printer", provider=PrinterProvider.BAMBU_LAN
        )
        grant_printer_role(e2e_db, actor, printer, PrinterRole.PRINT)
        build_printer_tool(e2e_db, printer)
        build_material_slot(e2e_db, printer, tool_key="tool0")
        file = build_file(
            e2e_db,
            model,
            filename="bracket.gcode.3mf",
            file_type=FileType.GCODE,
            status=FileRevisionStatus.KNOWN_GOOD,
        )
        build_material_requirement(e2e_db, file)
        if plates:
            build_derivative(
                e2e_db,
                file,
                DerivativeKind.METADATA,
                output_json=json.dumps(
                    {
                        "plate_metadata": [
                            {
                                "number": number,
                                "metadata": {
                                    "nozzle_diameter_mm": 0.4,
                                    "filament_cost": 2.5,
                                },
                            }
                            for number in plates
                        ],
                    }
                ),
            )

        result = await printer_tool(
            remote,
            "get_print_options",
            bearer="printer-reader",
            model_id=model.id,
            printer_id=printer.id,
        )

        ranked = result["structuredContent"]
        if len(plates) == 1:
            assert [
                (option["plate_index"], option["estimated_cost_per_run"])
                for option in ranked["options"]
            ] == [(2, 2.5)]
        else:
            assert ranked["options"] == []
            assert ranked["excluded"] == {"plate_selection_required": 1}


@pytest.fixture
def print_outcomes(e2e_db, monkeypatch, tmp_path, work_engine):
    """One printer whose 0.28 mm prints fail and whose 0.2 mm prints succeed."""
    monkeypatch.setitem(_overlay, "data_root", tmp_path)
    monkeypatch.setitem(
        _overlay, "analytics_url", SecretStr("duckdb:///analytics/prints.duckdb")
    )
    printer = build_printer(e2e_db, "Voron")
    collection = build_collection(e2e_db, "Brackets")
    model = build_model(e2e_db, "Bracket", collection=collection)
    fine, coarse = (
        build_file(
            e2e_db,
            model,
            file_type=FileType.GCODE,
            metadata={"material_type": "PETG", "layer_height_mm": layer},
        )
        for layer in (0.2, 0.28)
    )
    for state in (PrintJobState.COMPLETED, PrintJobState.COMPLETED):
        build_print_job(e2e_db, fine, printer=printer, state=state)
    for cause in (
        FailureCategory.ADHESION,
        FailureCategory.ADHESION,
        FailureCategory.CLOG,
    ):
        job = build_print_job(
            e2e_db, coarse, printer=printer, state=PrintJobState.FAILED
        )
        e2e_db.add(PrintFailure(job_id=job.id, category=cause))
    e2e_db.commit()

    def project():
        nudge(JobKind.ANALYTICS_PROJECT)
        work_engine.drain()

    return SimpleNamespace(printer=printer, coarse=coarse, project=project)


@pytest.mark.asyncio
class TestRemoteStatisticsTools:
    async def test_breakdown_ranks_setting_values_by_failure_rate(
        self, remote, print_outcomes
    ):
        print_outcomes.project()

        result = await printer_tool(
            remote,
            "get_failure_breakdown",
            bearer="fleet-reader",
            printer_id=print_outcomes.printer.id,
            min_prints=2,
        )

        breakdown = result["structuredContent"]
        assert (breakdown["printer_name"], breakdown["prints"]) == ("Voron", 5)
        assert breakdown["failure_rate"] == 0.6
        assert [
            (row["setting"], row["value"], row["failure_rate"])
            for row in breakdown["settings"]
        ] == [
            ("layer_height_mm", "0.28", 1.0),
            ("material", "PETG", 0.6),
            ("layer_height_mm", "0.2", 0.0),
        ]
        assert breakdown["causes"] == [
            {"cause": "adhesion", "failed": 2},
            {"cause": "clog", "failed": 1},
        ]

    async def test_breakdown_leaves_out_small_samples(self, remote, print_outcomes):
        print_outcomes.project()

        result = await printer_tool(
            remote,
            "get_failure_breakdown",
            bearer="fleet-reader",
            printer_id=print_outcomes.printer.id,
            min_prints=3,
        )

        assert [
            (row["setting"], row["value"])
            for row in result["structuredContent"]["settings"]
        ] == [("layer_height_mm", "0.28"), ("material", "PETG")]

    async def test_breakdown_counts_only_visible_prints(self, remote, print_outcomes):
        """The printer reader holds no role on the Brackets collection."""
        print_outcomes.project()

        result = await printer_tool(
            remote,
            "get_failure_breakdown",
            bearer="printer-reader",
            printer_id=print_outcomes.printer.id,
        )

        breakdown = result["structuredContent"]
        assert (breakdown["prints"], breakdown["settings"]) == (0, [])

    async def test_reads_a_catalog_metric_with_names(self, remote, print_outcomes):
        print_outcomes.project()

        result = await printer_tool(
            remote,
            "get_statistic",
            bearer="fleet-reader",
            metric_name="failures_by_printer",
        )

        report = result["structuredContent"]
        assert sorted(
            (row["keys"]["failure_category"], row["values"]["failed"]["value"])
            for row in report["rows"]
        ) == [("adhesion", 2), ("clog", 1)]
        assert report["labels"]["printers"] == {
            str(print_outcomes.printer.id): "Voron"
        }

    async def test_reads_a_metric_as_a_calendar_series(self, remote, print_outcomes):
        print_outcomes.project()

        result = await printer_tool(
            remote,
            "get_statistic_series",
            bearer="fleet-reader",
            metric_name="print_outcomes",
            step="month",
        )

        rows = result["structuredContent"]["rows"]
        assert sum(row["values"]["failed"]["value"] for row in rows) == 3

    async def test_lists_insights_for_a_printer(self, remote, print_outcomes):
        print_outcomes.project()

        result = await printer_tool(
            remote,
            "list_insights",
            bearer="fleet-reader",
            printer_id=print_outcomes.printer.id,
        )

        assert result["structuredContent"] == {"insights": []}

    @pytest.mark.parametrize(
        "tool", ["get_statistic", "get_failure_breakdown", "list_insights"]
    )
    async def test_statistics_require_the_printer_read_grant(
        self, remote, print_outcomes, tool
    ):
        arguments = {
            "get_statistic": {"metric_name": "success_rate"},
            "get_failure_breakdown": {"printer_id": print_outcomes.printer.id},
            "list_insights": {},
        }[tool]

        result = await printer_tool(remote, tool, bearer="valid", **arguments)

        assert result["isError"]
        assert "403" in result["content"][0]["text"]

    async def test_reports_statistics_before_the_first_projection(
        self, remote, print_outcomes
    ):
        result = await printer_tool(
            remote,
            "get_statistic",
            bearer="fleet-reader",
            metric_name="success_rate",
        )

        assert result["isError"]
        assert "not available yet" in result["content"][0]["text"]

    async def test_lists_a_printers_failed_prints_with_causes(
        self, remote, print_outcomes
    ):
        result = await printer_tool(
            remote,
            "list_printer_print_jobs",
            bearer="fleet-admin",
            printer_id=print_outcomes.printer.id,
            state="failed",
        )

        jobs = result["structuredContent"]["items"]
        assert sorted(job["failure_category"] for job in jobs) == [
            "adhesion",
            "adhesion",
            "clog",
        ]

    async def test_reads_a_printers_history_by_revision(self, remote, print_outcomes):
        result = await printer_tool(
            remote,
            "get_printer_print_history",
            bearer="fleet-admin",
            printer_id=print_outcomes.printer.id,
        )

        history = result["structuredContent"]
        assert (history["totals"]["completed"], history["totals"]["failed"]) == (2, 3)

    @pytest.mark.parametrize(
        "tool", ["get_printer_print_history", "list_printer_print_jobs"]
    )
    async def test_print_history_requires_the_admin_grant(
        self, remote, print_outcomes, tool
    ):
        result = await printer_tool(
            remote,
            tool,
            bearer="fleet-reader",
            printer_id=print_outcomes.printer.id,
        )

        assert result["isError"]
        assert "403" in result["content"][0]["text"]
