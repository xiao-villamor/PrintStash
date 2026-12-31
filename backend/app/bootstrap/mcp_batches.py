"""MCP tools that plan a production batch and queue it once agreed."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Annotated
from uuid import UUID

from httpx import Response
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations
from pydantic import Field

from app.db.models import JobPriority, RoutingStrategy
from app.schemas.batch_preview import BatchPreviewRequest
from app.schemas.feed_assignments import FeedSelection
from app.schemas.fleet import BatchCreate
from app.schemas.print_start import StartAsap, StartRequest

_RecordId = Annotated[int, Field(gt=0, le=2**63 - 1)]
_Quantity = Annotated[int, Field(gt=0, le=2**31 - 1)]
_Plate = Annotated[int, Field(ge=0, le=2**31 - 1)]
_Group = Annotated[str, Field(min_length=1, max_length=128)]
_BATCH_FIELDS = ("id", "file_id", "model_id", "quantity", "priority", "target_group")
_COPY_FIELDS = (
    "id",
    "copy_index",
    "printer_id",
    "state",
    "blocked_reason",
    "scheduled_start_at",
    "latest_start_at",
    "updated_at",
)


def _routing(printer_id: int | None, target_group: str | None) -> RoutingStrategy:
    if printer_id is None:
        return RoutingStrategy.LEAST_BUSY
    if target_group is not None:
        raise ToolError("Choose a printer or a printer group, not both.")
    return RoutingStrategy.MANUAL


def register_batch_print_tools(
    server: MCPServer[object], request: Callable[..., Awaitable[Response]]
) -> None:
    @server.tool(annotations=ToolAnnotations(read_only_hint=True))
    async def plan_print_batch(
        file_id: _RecordId,
        quantity: _Quantity,
        printer_id: _RecordId | None = None,
        target_group: _Group | None = None,
        plate_index: _Plate | None = None,
        feed_assignment: list[FeedSelection] | None = None,
        start: StartRequest | None = None,
    ) -> dict[str, object]:
        """Preview several copies of a sliced revision without queueing them: start, slicer print time, filament and what blocks the first copy now. quantity counts runs of the file, not parts, so ask how many parts one run makes if it is unknown. Null means unknown or not promised: say so instead of guessing. With bed_release_between_copies, only the first copy can finish unattended. Give start times with the user's UTC offset. Only an administrator can omit printer_id, which lets PrintStash spread the copies."""
        payload = BatchPreviewRequest(
            file_id=file_id,
            quantity=quantity,
            strategy=_routing(printer_id, target_group),
            printer_id=printer_id,
            target_group=target_group,
            plate_index=plate_index,
            feed_assignment=feed_assignment or [],
            start=start or StartAsap(),
        )
        reply = await request(
            "POST", "fleet/batches/preview", json=payload.model_dump(mode="json")
        )
        return reply.json()

    @server.tool(
        annotations=ToolAnnotations(
            read_only_hint=False, destructive_hint=True, idempotent_hint=True
        )
    )
    async def queue_print_batch(
        file_id: _RecordId,
        quantity: _Quantity,
        request_id: UUID,
        printer_id: _RecordId | None = None,
        target_group: _Group | None = None,
        plate_index: _Plate | None = None,
        feed_assignment: list[FeedSelection] | None = None,
        priority: JobPriority = JobPriority.NORMAL,
        start: StartRequest | None = None,
    ) -> dict[str, object]:
        """Queue several copies of a sliced revision, all or none. Copies may start printing on their own with nobody there, at once when start is omitted. First call plan_print_batch with the same arguments, show the user the file, printer, copies, start and any bed release, and call this only after they explicitly confirm. Reuse the same request UUID on retry, and a new one only for a new batch."""
        payload = BatchCreate(
            file_id=file_id,
            quantity=quantity,
            strategy=_routing(printer_id, target_group),
            printer_id=printer_id,
            target_group=target_group,
            plate_index=plate_index,
            feed_assignment=feed_assignment or [],
            priority=priority,
            start=start or StartAsap(),
        )
        reply = await request(
            "POST",
            "fleet/batches",
            json=payload.model_dump(mode="json"),
            headers={"Idempotency-Key": str(request_id)},
        )
        batch = reply.json()
        return {
            **{key: batch[key] for key in _BATCH_FIELDS},
            "copies": [
                {key: job[key] for key in _COPY_FIELDS} for job in batch["jobs"]
            ],
        }
