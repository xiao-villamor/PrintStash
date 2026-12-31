"""Read-only monitoring across authorized printers and their private cameras."""

import base64
from collections.abc import Awaitable, Callable
from typing import Annotated
from uuid import UUID

from httpx import Response
from mcp.server.mcpserver import MCPServer
from mcp.types import CallToolResult, ImageContent, TextContent, ToolAnnotations
from pydantic import Field

from app.schemas.print_alerts import AlertInstant, PrintAlertPage

PrinterId = Annotated[int, Field(gt=0, le=2**63 - 1)]
READ = ToolAnnotations(read_only_hint=True)


def register_monitoring_tools(
    server: MCPServer[object], request: Callable[..., Awaitable[Response]]
) -> None:
    @server.tool(annotations=READ)
    async def list_print_alerts(
        after: AlertInstant,
        after_job_id: Annotated[int, Field(ge=0, le=2**63 - 1)] = 0,
        limit: Annotated[int, Field(ge=1, le=100)] = 50,
    ) -> PrintAlertPage:
        """Check finished prints for a scheduled alert. Start with a timestamp including UTC offset. Resume with the last finished_at and job_id as after and after_job_id. Continue while has_more. If outcome_unknown is true, ask a person to check the printer instead of reporting failure."""
        response = await request(
            "GET",
            "fleet/print-alerts",
            params={
                "after": after.isoformat(),
                "after_job_id": after_job_id,
                "limit": limit,
            },
        )
        return PrintAlertPage.model_validate_json(response.content)

    @server.tool(annotations=READ)
    async def list_printer_cameras(printer_id: PrinterId) -> dict[str, object]:
        """List enabled cameras for this printer. Requires printstash:printers:camera and camera access."""
        result = await request("GET", f"printers/{printer_id}/cameras")
        return {
            "cameras": [
                {key: row[key] for key in ("id", "name", "is_primary")}
                for row in result.json()["cameras"]
                if row["enabled"]
            ]
        }

    @server.tool(annotations=READ)
    async def get_camera_snapshot(
        printer_id: PrinterId, camera_id: UUID
    ) -> CallToolResult:
        """Inspect one private image only when requested. Use a camera ID from list_printer_cameras. State the capture time and any uncertainty. Do not control the printer based on the image alone."""
        frame = await request(
            "GET", f"printers/{printer_id}/cameras/{camera_id}/snapshot"
        )
        return CallToolResult(
            content=[
                TextContent(
                    type="text", text=f"Captured at {frame.headers['X-Captured-At']}"
                ),
                ImageContent(
                    type="image",
                    mime_type=frame.headers["content-type"],
                    data=base64.b64encode(frame.content).decode("ascii"),
                ),
            ]
        )
