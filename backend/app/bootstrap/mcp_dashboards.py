"""MCP tools for the signed-in account's Statistics dashboards and Home layout.

Dashboards are written directly: there can be many, and a change names the
version it started from. An account has one Home, so a layout for it is only
prepared, as a link that opens the arrangement for the person to accept.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from datetime import datetime
from typing import Annotated
from urllib.parse import urlencode

from httpx import Response
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations
from pydantic import Field

from app.modules.analytics.dashboards import (
    CATALOG_PANEL_METRICS,
    DashboardCreate,
    DashboardName,
    DashboardPanel,
    DashboardUpdate,
)
from app.modules.analytics.metric_catalog import (
    METRICS,
    MetricFilter,
    MetricPermission,
)
from app.modules.workshop_home.layout import (
    ADMIN_WIDGETS,
    COLUMNS,
    MIN_SIZE,
    HomeLayoutFile,
    HomeWidget,
    Placement,
)

DashboardId = Annotated[int, Field(gt=0, le=2**63 - 1)]
READS = ToolAnnotations(read_only_hint=True)
ADDS = ToolAnnotations(read_only_hint=False, destructive_hint=False)
REPLACES = ToolAnnotations(read_only_hint=False, destructive_hint=True)
_PANEL_FILTERS = (
    MetricFilter.PRINTER,
    MetricFilter.COLLECTION,
    MetricFilter.MATERIAL,
)


def home_layout_parameter(widgets: list[Placement]) -> str:
    """The layout as one short URL value: ``clock-0-0-3-2,inbox-3-0-4-3``."""
    return ",".join(f"{p.widget.value}-{p.x}-{p.y}-{p.w}-{p.h}" for p in widgets)


def register_dashboard_tools(
    server: MCPServer[object],
    request: Callable[..., Awaitable[Response]],
    issuer: str,
    account_id: Callable[[], int],
) -> None:
    def link(dashboard_id: int) -> str:
        return f"{issuer}/statistics?tab=dashboards&dashboard={dashboard_id}"

    @server.tool(annotations=READS)
    async def list_dashboard_metrics() -> dict[str, object]:
        """List the metrics a catalog panel can show, the filters each accepts, and which only administrators can read. The other panel kinds are described by create_dashboard."""
        return {
            "metrics": [
                {
                    "metric": kind.value,
                    "filters": [
                        name.value
                        for name in _PANEL_FILTERS
                        if name in METRICS[kind].filters
                    ],
                    "administrators_only": METRICS[kind].permission
                    == MetricPermission.SUPERUSER,
                }
                for kind in sorted(CATALOG_PANEL_METRICS)
            ]
        }

    @server.tool(annotations=READS)
    async def list_dashboards() -> dict[str, object]:
        """List the account's own Statistics dashboards. Read one with get_dashboard before changing it."""
        reply = await request("GET", "analytics/dashboards")
        return {
            "dashboards": [
                {
                    "id": row["id"],
                    "name": row["name"],
                    "panel_count": len(row["panels"]),
                    "updated_at": row["updated_at"],
                    "url": link(row["id"]),
                }
                for row in reply.json()
            ]
        }

    @server.tool(annotations=READS)
    async def get_dashboard(dashboard_id: DashboardId) -> dict[str, object]:
        """Read one of the account's Statistics dashboards with its panels and the updated_at that update_dashboard needs."""
        reply = await request("GET", "analytics/dashboards")
        for row in reply.json():
            if row["id"] == dashboard_id:
                return {**row, "url": link(dashboard_id)}
        raise ToolError("This account has no dashboard with that ID.")

    @server.tool(annotations=ADDS)
    async def create_dashboard(
        name: DashboardName, panels: list[DashboardPanel]
    ) -> dict[str, object]:
        """Create a Statistics dashboard for the account. Panels fill a three-column grid in order. Give each a distinct id. Take printer IDs from list_printers and collection IDs from search_collections."""
        payload = DashboardCreate(name=name, panels=panels)
        reply = await request(
            "POST", "analytics/dashboards", json=payload.model_dump(mode="json")
        )
        created = reply.json()
        return {**created, "url": link(created["id"])}

    @server.tool(annotations=REPLACES)
    async def update_dashboard(
        dashboard_id: DashboardId,
        expected_updated_at: datetime,
        name: DashboardName | None = None,
        panels: list[DashboardPanel] | None = None,
    ) -> dict[str, object]:
        """Rename a dashboard or replace its whole list of panels. Pass the updated_at from get_dashboard, and keep the panels that should stay. If the dashboard changed since, read it again."""
        if name is None and panels is None:
            raise ToolError("Pass a new name, a new list of panels, or both.")
        payload = DashboardUpdate(
            name=name, panels=panels, expected_updated_at=expected_updated_at
        )
        reply = await request(
            "PATCH",
            f"analytics/dashboards/{dashboard_id}",
            json=payload.model_dump(mode="json", exclude_none=True),
        )
        return {**reply.json(), "url": link(dashboard_id)}

    @server.tool(annotations=READS)
    async def get_home_layout() -> dict[str, object]:
        """Read the account's Home layout and every widget it can place, with its smallest size on the twelve-column grid."""
        reply = await request("GET", "home/layout")
        return {
            **reply.json(),
            "columns": COLUMNS,
            "available_widgets": [
                {
                    "widget": widget.value,
                    "min_w": MIN_SIZE[widget].w,
                    "min_h": MIN_SIZE[widget].h,
                    "administrators_only": widget in ADMIN_WIDGETS,
                }
                for widget in HomeWidget
            ],
        }

    @server.tool(annotations=READS)
    async def prepare_home_layout(
        widgets: Annotated[list[Placement], Field(min_length=1)],
    ) -> dict[str, object]:
        """Prepare a link that opens a Home layout for the account to review. The user saves it in PrintStash. This tool changes nothing. Widgets must not overlap, and the layout replaces the current one."""
        file = HomeLayoutFile(
            format="printstash.home-layout", version=1, widgets=widgets
        )
        reply = await request(
            "POST", "home/layout/preview", json=file.model_dump(mode="json")
        )
        preview = reply.json()
        placed = [Placement.model_validate(row) for row in preview["widgets"]]
        if not placed:
            raise ToolError("This account cannot place any of these widgets.")
        query = urlencode(
            {"layout": home_layout_parameter(placed), "account": account_id()},
            safe=",",
        )
        return {
            "url": f"{issuer}/home?{query}",
            "requires_confirmation": True,
            "unavailable_widgets": preview["unavailable"],
        }
