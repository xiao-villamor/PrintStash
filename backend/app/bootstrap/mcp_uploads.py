"""MCP tools that send Models and G-code revisions to the upload routes."""

from __future__ import annotations

import base64
import binascii
import hashlib
from collections.abc import Awaitable, Callable
from typing import Annotated, Any, TypedDict

from httpx import Response
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations
from pydantic import Field

from app.core.security import ApiKeyOperation, DelegatedMCPIdentity
from app.db.models import InboxImportIntent
from app.modules.identity.mcp_upload import (
    UPLOAD_TICKET_HEADER,
    issue_revision_ticket,
    issue_upload_ticket,
)

READS = ToolAnnotations(read_only_hint=True)
ADDS = ToolAnnotations(read_only_hint=False, destructive_hint=False)
ModelId = Annotated[int, Field(gt=0, le=2**63 - 1)]
ModelName = Annotated[str, Field(min_length=1, max_length=255)]
InlineContent = Annotated[str, Field(min_length=4, max_length=2_800_000)]
INLINE_UPLOAD_BYTES = 2 * 1024 * 1024


class CollectionDestination(TypedDict):
    id: int
    path: str
    effective_role: str


class RevisionUploadRequest(TypedDict):
    url: str
    method: str
    headers: dict[str, str]


class ModelUploadRequest(RevisionUploadRequest):
    collection: str


class AddedRevision(TypedDict):
    model_id: int
    file_id: int
    gcode_revision_number: int | None
    revision_label: str | None
    revision_status: str | None
    revision_notes: str | None
    is_recommended: bool


def _inline_file(filename: str, content_base64: str) -> bytes:
    if "/" in filename or "\\" in filename:
        raise ToolError("Provide a filename without directories.")
    try:
        data = base64.b64decode(content_base64, validate=True)
    except binascii.Error, ValueError:
        raise ToolError("The file content must be valid base64.") from None
    if len(data) > INLINE_UPLOAD_BYTES:
        raise ToolError("The remote tool accepts files up to 2 MiB.")
    return data


def register_upload_tools(
    server: MCPServer[Any],
    request: Callable[..., Awaitable[Response]],
    identity: Callable[[], DelegatedMCPIdentity],
    lookup_collection: Callable[[str], Awaitable[CollectionDestination]],
    resource: str,
) -> None:
    def uploader() -> DelegatedMCPIdentity:
        principal = identity()
        if ApiKeyOperation.UPLOAD not in principal.operations:
            raise ToolError("The OAuth connection requires printstash:upload.")
        return principal

    _register_url_imports(server, request)

    @server.tool(annotations=ADDS)
    async def upload_model(
        filename: ModelName,
        content_base64: InlineContent,
        collection: Annotated[str, Field(min_length=1, max_length=512)],
        name: ModelName,
    ) -> dict[str, object]:
        """Queue a small exported model (up to 2 MiB). Supply bytes from the client."""
        data = _inline_file(filename, content_base64)
        response = await request(
            "POST",
            "ingest/model",
            data={"collection": collection, "model_name": name},
            files={"file": (filename, data, "application/octet-stream")},
        )
        return response.json()

    @server.tool(annotations=ADDS)
    async def prepare_model_upload(
        collection: Annotated[str, Field(min_length=1, max_length=512)],
    ) -> ModelUploadRequest:
        """Get a two-minute credential for multipart upload from the client's file system.

        POST multipart/form-data with the returned headers, the file in the
        file field, and the returned collection. An optional model_name field
        sets the title. Keep the upload credential out of chat and command logs.
        """
        principal = uploader()
        destination = await lookup_collection(collection)
        if destination["effective_role"] not in {"edit", "admin"}:
            raise ToolError("The destination collection is read-only.")
        ticket = issue_upload_ticket(
            principal.user_id,
            principal.auth_version,
            destination["id"],
            principal.expires_at,
            resource,
        )
        return {
            "url": resource.removesuffix("/mcp") + "/api/v1/ingest/model",
            "method": "POST",
            "headers": {UPLOAD_TICKET_HEADER: ticket},
            "collection": destination["path"],
        }

    @server.tool(annotations=ADDS)
    async def upload_revision(
        model_id: ModelId,
        filename: ModelName,
        content_base64: InlineContent,
        label: Annotated[str, Field(max_length=128)] | None = None,
        notes: Annotated[str, Field(max_length=4096)] | None = None,
        design_version_id: ModelId | None = None,
    ) -> AddedRevision:
        """Add sliced G-code (up to 2 MiB) to a Model as a revision that needs a test.

        Use notes for settings the G-code header does not report. A Model with
        several Design Versions needs design_version_id, the version the G-code
        was sliced from; list_design_versions names them. If the reply is lost,
        check get_model for the file before sending it again.
        """
        data = _inline_file(filename, content_base64)
        fields = {
            "revision_label": label,
            "revision_notes": notes,
            "design_version_id": design_version_id,
        }
        response = await request(
            "POST",
            f"models/{model_id}/gcode-revisions",
            data={field: value for field, value in fields.items() if value},
            files={"file": (filename, data, "application/octet-stream")},
        )
        digest = hashlib.sha256(data).hexdigest()
        added = max(
            (file for file in response.json()["files"] if file["sha256"] == digest),
            key=lambda file: file["id"],
        )
        return {
            "model_id": model_id,
            "file_id": added["id"],
            "gcode_revision_number": added["gcode_revision_number"],
            "revision_label": added["revision_label"],
            "revision_status": added["revision_status"],
            "revision_notes": added["revision_notes"],
            "is_recommended": added["is_recommended"],
        }

    @server.tool(annotations=ADDS)
    async def prepare_revision_upload(model_id: ModelId) -> RevisionUploadRequest:
        """Get a two-minute credential to send larger G-code to one Model.

        POST multipart/form-data with the returned headers and the G-code in the
        file field. Optional revision_label and revision_notes fields describe the
        slice. A Model with several Design Versions also needs the design_version_id
        field. Keep the upload credential out of chat and command logs.
        """
        principal = uploader()
        model = (await request("GET", f"models/{model_id}")).json()
        if model["effective_role"] not in {"edit", "admin"}:
            raise ToolError(f"Model {model_id} is read-only.")
        ticket = issue_revision_ticket(
            principal.user_id,
            principal.auth_version,
            model_id,
            principal.expires_at,
            resource,
        )
        return {
            "url": resource.removesuffix("/mcp")
            + f"/api/v1/models/{model_id}/gcode-revisions",
            "method": "POST",
            "headers": {UPLOAD_TICKET_HEADER: ticket},
        }

    @server.tool(annotations=READS)
    async def get_upload_status(
        job_id: Annotated[str, Field(pattern=r"^[a-f0-9]{32}$")],
    ) -> dict[str, object]:
        """Check the result of an upload from the current account."""
        return (await request("GET", f"jobs/{job_id}")).json()


def _register_url_imports(
    server: MCPServer[object], request: Callable[..., Awaitable[Response]]
) -> None:
    def import_status(response: Response) -> dict[str, object]:
        item = response.json()
        return {
            key: item[key]
            for key in (
                "id",
                "state",
                "on_ready",
                "review_reason",
                "target_collection_id",
                "resulting_model_id",
                "resulting_multipart_model_id",
                "error_code",
                "completion",
            )
        }

    @server.tool(annotations=ADDS)
    async def import_model_url(
        url: Annotated[str, Field(min_length=1, max_length=2048)],
        on_ready: InboxImportIntent = InboxImportIntent.REVIEW,
        collection_id: ModelId | None = None,
    ) -> dict[str, object]:
        """Save a public model URL to Pending Imports. Default review leaves selection to a person. For an explicit import, pass on_ready='import' and a destination ID from search_collections. Never send credentials. Authenticated downloads may need the browser extension. Check get_import_status before claiming success."""
        if on_ready == InboxImportIntent.IMPORT and collection_id is None:
            raise ToolError("Choose a destination collection before importing.")
        response = await request(
            "POST",
            "inbox",
            json={
                "url": url,
                "on_ready": on_ready.value,
                "collection_id": collection_id,
            },
        )
        return import_status(response)

    @server.tool(annotations=READS)
    async def get_import_status(item_id: ModelId) -> dict[str, object]:
        """Read the current account's Pending Import by id. Review items in PrintStash."""
        return import_status(await request("GET", f"inbox/{item_id}"))
