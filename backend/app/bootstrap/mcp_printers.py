"""MCP tools for the existing Fleet and printer command routes."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from datetime import datetime
from typing import Annotated, Any, Literal
from uuid import UUID

from httpx import Response
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations
from pydantic import Field

from app.bootstrap.mcp_batches import register_batch_print_tools
from app.bootstrap.mcp_filament import register_filament_tools
from app.db.models import JobPriority, RoutingStrategy
from app.schemas.feed_assignments import FeedSelection
from app.schemas.fleet import QueueJobCreate, QueueJobUpdate
from app.schemas.print_options import PrintCostBasis
from app.schemas.print_start import StartAsap, StartRequest
from app.schemas.printable import PrintableGroup

RecordId = Annotated[int, Field(gt=0, le=2**63 - 1)]
ReadOnly = ToolAnnotations(read_only_hint=True)
Write = ToolAnnotations(read_only_hint=False, destructive_hint=True)
PRINTER_FIELDS = (
    "id",
    "name",
    "group",
    "provider",
    "provider_variant",
    "status",
    "last_seen_at",
    "capabilities",
    "access",
)


def register_printer_tools(
    server: MCPServer[Any], request: Callable[..., Awaitable[Response]]
) -> None:
    @server.tool(annotations=ReadOnly)
    async def list_printers() -> dict[str, Any]:
        """List accessible printers, their status, and supported actions."""
        reply = await request("GET", "printers")
        printers = [{key: row[key] for key in PRINTER_FIELDS} for row in reply.json()]
        return {"printers": printers}

    @server.tool(annotations=ReadOnly)
    async def get_fleet_overview() -> dict[str, object]:
        """Read what is printing now and what needs a person across the accessible printers. Each list holds at most six entries, most urgent first, so it is not a full inventory: use list_printers or list_print_queue for that. A null progress or finish time is unknown."""
        overview = (await request("GET", "fleet/overview")).json()
        for row in [*overview["attention"], *overview["running"]]:
            for key in ("job", "current_job", "next_job"):
                if (job := row.get(key)) and job["model"]:
                    del job["model"]["thumbnail_url"]
        return overview

    @server.tool(annotations=ReadOnly)
    async def get_printer_status(printer_id: RecordId) -> dict[str, Any]:
        """Read the latest cached status and telemetry for a printer."""
        reply = await request("GET", f"printers/{printer_id}/status")
        result = reply.json()
        return {
            "printer": {key: result["printer"][key] for key in PRINTER_FIELDS},
            "snapshot": result["snapshot"],
        }

    @server.tool(annotations=ReadOnly)
    async def get_print_statistics(
        period: Literal["7d", "30d", "90d", "1y", "all"] = "30d",
    ) -> dict[str, Any]:
        """Read vault-wide print outcomes, estimated and measured usage coverage, historical cost and top printers. Requires admin approval."""
        reply = await request("GET", "models/stats/prints", params={"period": period})
        return reply.json()

    @server.tool(annotations=ReadOnly)
    async def get_artifact_cost(file_id: RecordId) -> dict[str, Any]:
        """Read the saved per-piece production and pricing estimate for a G-code or STL artifact."""
        reply = await request("GET", f"files/{file_id}/production-cost")
        return reply.json()

    @server.tool(annotations=ReadOnly)
    async def get_print_options(
        model_id: RecordId,
        printer_id: RecordId,
        cost_basis: PrintCostBasis = "material",
        limit: Annotated[int, Field(ge=1, le=50)] = 5,
        plate_index: Annotated[int, Field(ge=1)] | None = None,
        design_version_id: RecordId | None = None,
    ) -> dict[str, Any]:
        """Rank compatible known-good revisions of the Model's active Design Version by estimated run cost. Pass design_version_id to rank another version's revisions, and plate_index to inspect a selected plate and its logical filaments."""
        reply = await request(
            "GET",
            f"fleet/models/{model_id}/print-options",
            params={
                "printer_id": printer_id,
                "cost_basis": cost_basis,
                "limit": limit,
                **({"plate_index": plate_index} if plate_index is not None else {}),
                **(
                    {"design_version_id": design_version_id}
                    if design_version_id is not None
                    else {}
                ),
            },
        )
        return reply.json()

    _register_print_job_reads(server, request)

    _register_printable_search(server, request)
    _register_queue_writes(server, request)
    register_batch_print_tools(server, request)
    register_filament_tools(server, request)

    @server.tool(annotations=Write)
    async def control_print(
        printer_id: RecordId,
        job_id: RecordId,
        action: Literal["pause", "resume", "cancel"],
    ) -> dict[str, Any]:
        """Control a specific active print Job. Refresh the queue before acting."""
        return (
            await request(
                "POST",
                f"printers/{printer_id}/{action}",
                params={"expected_job_id": job_id},
            )
        ).json()


def _register_printable_search(
    server: MCPServer[object], request: Callable[..., Awaitable[Response]]
) -> None:
    @server.tool(annotations=ReadOnly)
    async def find_printable_now(
        printer_id: RecordId | None = None,
        within_minutes: Annotated[int, Field(ge=1, le=100_000)] | None = None,
        query: Annotated[str, Field(max_length=512)] = "",
        collection: Annotated[str, Field(max_length=512)] | None = None,
        group: PrintableGroup = PrintableGroup.READY,
        limit: Annotated[int, Field(ge=1, le=50)] = 10,
        cursor: Annotated[str, Field(max_length=4096)] | None = None,
    ) -> dict[str, object]:
        """Find Models a free printer can start now with its loaded filament. An item with an empty reasons list is ready; otherwise reasons lists what a person must check. Use group='check' for Models with missing facts. Pass next_cursor back to continue, even after an empty page."""
        params: dict[str, str | int] = {
            "q": query,
            "group": group.value,
            "limit": limit,
        }
        if printer_id is not None:
            params["ready_printer_id"] = printer_id
        if within_minutes is not None:
            params["ready_within_s"] = within_minutes * 60
        if collection is not None:
            params["collection"] = collection
        if cursor is not None:
            params["cursor"] = cursor
        page = (await request("GET", "models/browse/printable", params=params)).json()
        return {
            **page,
            "items": [
                {
                    **item,
                    "model": {
                        key: item["model"][key] for key in ("id", "name", "collection")
                    },
                }
                for item in page["items"]
            ],
        }


def _register_queue_writes(
    server: MCPServer[object], request: Callable[..., Awaitable[Response]]
) -> None:
    @server.tool(
        annotations=ToolAnnotations(
            read_only_hint=False, destructive_hint=True, idempotent_hint=True
        )
    )
    async def enqueue_print(
        file_id: RecordId,
        printer_id: RecordId,
        request_id: UUID,
        priority: JobPriority = JobPriority.NORMAL,
        plate_index: Annotated[int, Field(ge=0)] | None = None,
        feed_assignment: list[FeedSelection] | None = None,
        start: StartRequest | None = None,
    ) -> dict[str, Any]:
        """Queue a sliced revision on a printer. It may start automatically, and nobody may be there at a time set in start. Omit start to print as soon as possible. Bambu multicolor plates on AMS printers require feed_assignment. Reuse the same request UUID on retry."""
        payload = QueueJobCreate(
            file_id=file_id,
            printer_id=printer_id,
            priority=priority,
            plate_index=plate_index,
            feed_assignment=feed_assignment or [],
            start=start or StartAsap(),
        )
        reply = await request(
            "POST",
            "fleet/queue",
            json=payload.model_dump(mode="json"),
            headers={"Idempotency-Key": str(request_id)},
        )
        return reply.json()

    @server.tool(annotations=Write)
    async def update_queued_print(
        job_id: RecordId,
        expected_updated_at: datetime,
        printer_id: RecordId | None = None,
        queue_position: Annotated[int, Field(ge=1)] | None = None,
        priority: JobPriority | None = None,
        feed_assignment: list[FeedSelection] | None = None,
        start: StartRequest | None = None,
    ) -> dict[str, Any]:
        """Edit routing, priority, queue position, start time or Bambu feed assignments. A start covers every waiting copy of a batch, and mode asap removes a scheduled one. Use the Job's latest updated_at value."""
        if (
            printer_id is None
            and queue_position is None
            and priority is None
            and feed_assignment is None
            and start is None
        ):
            raise ToolError(
                "Provide a printer, priority, queue position, start or feed assignment."
            )
        payload = QueueJobUpdate(
            printer_id=printer_id,
            strategy=RoutingStrategy.MANUAL if printer_id is not None else None,
            queue_position=queue_position,
            priority=priority,
            expected_updated_at=expected_updated_at,
            feed_assignment=feed_assignment,
            start=start,
        )
        reply = await request(
            "PATCH",
            f"fleet/queue/{job_id}",
            json=payload.model_dump(mode="json", exclude_none=True),
        )
        return reply.json()

    @server.tool(annotations=Write)
    async def remove_queued_print(job_id: RecordId) -> dict[str, Any]:
        """Remove a Job that has not been dispatched."""
        return (await request("DELETE", f"fleet/queue/{job_id}")).json()

    @server.tool(annotations=Write)
    async def retry_print(job_id: RecordId) -> dict[str, Any]:
        """Requeue an existing failed, retryable print Job. It may start automatically."""
        return (await request("POST", f"fleet/queue/{job_id}/retry")).json()


def _register_print_job_reads(
    server: MCPServer[object], request: Callable[..., Awaitable[Response]]
) -> None:
    @server.tool(annotations=ReadOnly)
    async def list_print_queue(
        history_limit: Annotated[int, Field(ge=0, le=100)] = 0,
        history_offset: Annotated[int, Field(ge=0)] = 0,
    ) -> dict[str, list[dict[str, object]]]:
        """List accessible queued and active print Jobs, with optional history.

        The first page also lists every ended Job whose bed awaits release.
        """
        reply = await request(
            "GET",
            "fleet/queue",
            params={"history_limit": history_limit, "history_offset": history_offset},
        )
        return {"jobs": reply.json()}

    @server.tool(annotations=ReadOnly)
    async def list_printer_jobs(
        printer_id: RecordId,
        limit: Annotated[int, Field(ge=1, le=100)] = 20,
        offset: Annotated[int, Field(ge=0, le=2**31 - 1)] = 0,
    ) -> dict[str, list[dict[str, object]]]:
        """Page through one printer's queued, active and ended Jobs by creation time, newest first."""
        reply = await request(
            "GET",
            f"printers/{printer_id}/jobs",
            params={"limit": limit, "offset": offset},
        )
        return {"jobs": reply.json()}

    @server.tool(annotations=ReadOnly)
    async def get_print_job(
        printer_id: RecordId, job_id: RecordId
    ) -> dict[str, object]:
        """Read one queued, active or historical Job on its printer, including progress and outcome."""
        reply = await request(
            "GET", f"printers/{printer_id}/jobs", params={"job_id": job_id, "limit": 1}
        )
        rows = reply.json()
        if not rows:
            raise ToolError("Print Job not found on this printer.")
        return rows[0]

    @server.tool(annotations=ReadOnly)
    async def get_print_job_spools(job_id: RecordId) -> dict[str, object]:
        """Compare planned spools with those reported by the printer for one Job from list_print_queue."""
        reply = await request("GET", f"fleet/queue/{job_id}/spools")
        return reply.json()
