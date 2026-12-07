"""MCP tools over the Statistics catalog, its insights and printer history."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from typing import Annotated, Any

from httpx import Response
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations
from pydantic import AwareDatetime, Field

from app.modules.analytics.metric_catalog import CalendarGrain, MetricKind
from app.schemas.print_history_statistics import FinishedPrintState, StatsPeriod

RecordId = Annotated[int, Field(gt=0, le=2**63 - 1)]
ReadOnly = ToolAnnotations(readOnlyHint=True)
Since = Annotated[
    AwareDatetime | None, Field(description="Period start, inclusive (ISO 8601)")
]
Until = Annotated[
    AwareDatetime | None, Field(description="Period end, exclusive (ISO 8601)")
]
Material = Annotated[str | None, Field(min_length=1, max_length=64)]
MinimumPrints = Annotated[
    int,
    Field(
        ge=1,
        le=1000,
        description="Leave out setting values with fewer decided prints",
    ),
]


def _filters(**values: Any) -> dict[str, Any]:
    names = {"start_at": "from", "end_at": "to"}
    return {
        names.get(key, key): value.isoformat() if isinstance(value, datetime) else value
        for key, value in values.items()
        if value is not None
    }


def _report(reply: Response) -> dict[str, Any]:
    body = reply.json()
    if body.get("status") == "unavailable":
        raise ToolError(
            f"Statistics are not available yet ({body['reason']}). Try again later."
        )
    return body


def _rate(numerator: float, denominator: float) -> float | None:
    return round(numerator / denominator, 4) if denominator else None


def _failure_rate(rate: dict[str, Any]) -> dict[str, Any]:
    decided, failed = rate["denominator"], rate["numerator"]
    return {"prints": decided, "failed": failed, "failure_rate": _rate(failed, decided)}


def register_statistics_tools(
    server: MCPServer[Any], request: Callable[..., Awaitable[Response]]
) -> None:
    async def metric(name: MetricKind, **filters: Any) -> dict[str, Any]:
        reply = await request(
            "GET", f"analytics/metrics/{name}", params=_filters(**filters)
        )
        return _report(reply)

    @server.tool(annotations=ReadOnly)
    async def get_statistic(
        metric_name: MetricKind,
        start_at: Since = None,
        end_at: Until = None,
        printer_id: RecordId | None = None,
        collection_id: RecordId | None = None,
        material_type: Material = None,
        model_id: RecordId | None = None,
    ) -> dict[str, Any]:
        """Read one Statistics catalog metric over a period, grouped by its keys.

        Rows carry `keys`, the print count `n` and `values`; a measurement is
        `{value, n}` and a rate is `{numerator, denominator, n}`. `labels` names
        the printers, Models and collections the keys refer to. Fleet metrics
        (queue_wait, dispatch_retries, between_failures, since_maintenance) need
        an administrator, and a metric rejects filters it does not support.
        """
        return await metric(
            metric_name,
            start_at=start_at,
            end_at=end_at,
            printer_id=printer_id,
            collection_id=collection_id,
            material_type=material_type,
            model_id=model_id,
        )

    @server.tool(annotations=ReadOnly)
    async def get_statistic_series(
        metric_name: MetricKind,
        step: CalendarGrain = CalendarGrain.DAY,
        timezone: Annotated[str, Field(min_length=1, max_length=100)] = "UTC",
        start_at: Since = None,
        end_at: Until = None,
        printer_id: RecordId | None = None,
        collection_id: RecordId | None = None,
        material_type: Material = None,
        model_id: RecordId | None = None,
    ) -> dict[str, Any]:
        """Read a metric as a calendar series (day, week or month buckets in the given IANA timezone), for trends over time."""
        reply = await request(
            "GET",
            f"analytics/metrics/{metric_name}/series",
            params=_filters(
                step=step,
                tz=timezone,
                start_at=start_at,
                end_at=end_at,
                printer_id=printer_id,
                collection_id=collection_id,
                material_type=material_type,
                model_id=model_id,
            ),
        )
        return _report(reply)

    @server.tool(annotations=ReadOnly)
    async def list_insights(
        printer_id: RecordId | None = None,
        model_id: RecordId | None = None,
        limit: Annotated[int, Field(ge=1, le=100)] = 50,
    ) -> dict[str, Any]:
        """List the statistically significant findings the caller can see, such as a printer, setting, temperature or Model that fails more than its peers.

        `cohort` is the flagged subject's rate and `reference` the rate it is
        compared with; `q_value` is the false-discovery-adjusted significance.
        """
        reply = await request(
            "GET",
            "analytics/insights",
            params=_filters(printer_id=printer_id, model_id=model_id, limit=limit),
        )
        return {"insights": reply.json()}

    @server.tool(annotations=ReadOnly)
    async def get_failure_breakdown(
        printer_id: RecordId,
        start_at: Since = None,
        end_at: Until = None,
        min_prints: MinimumPrints = 3,
    ) -> dict[str, Any]:
        """Explain why a printer fails: its failure rate for each recorded setting value (material, brand, filament profile, slicer, nozzle, layer height, infill, walls, supports, temperatures), its failure causes, and its significant insights.

        Settings are ordered by failure rate, worst first; compare each with the
        printer's overall rate and treat small samples as hints, not proof.
        """
        window = {"start_at": start_at, "end_at": end_at, "printer_id": printer_id}
        overall = await metric(MetricKind.SUCCESS_RATE, **window)
        settings = await metric(MetricKind.FAILURES_BY_SETTING, **window)
        causes = await metric(MetricKind.FAILURES_BY_PRINTER, **window)
        insights = await request(
            "GET", "analytics/insights", params={"printer_id": printer_id}
        )
        [summary] = overall["rows"]
        success = summary["values"]["success_rate"]
        decided = success["denominator"]
        failed = decided - success["numerator"]
        rows = [
            {
                "setting": row["keys"]["setting"],
                "value": row["keys"]["value"],
                **_failure_rate(row["values"]["failure_rate"]),
            }
            for row in settings["rows"]
            if row["values"]["failure_rate"]["denominator"] >= min_prints
        ]
        rows.sort(key=lambda row: (-(row["failure_rate"] or 0), -row["prints"]))
        return {
            "printer_id": printer_id,
            "printer_name": settings["labels"]["printers"].get(str(printer_id)),
            "from": overall.get("from"),
            "to": overall.get("to"),
            "prints": decided,
            "failed": failed,
            "failure_rate": _rate(failed, decided),
            "settings": rows,
            "causes": sorted(
                (
                    {
                        "cause": row["keys"]["failure_category"],
                        "failed": row["values"]["failed"]["value"],
                    }
                    for row in causes["rows"]
                ),
                key=lambda cause: -cause["failed"],
            ),
            "insights": insights.json(),
        }

    @server.tool(annotations=ReadOnly)
    async def get_printer_print_history(
        printer_id: RecordId,
        period: StatsPeriod = "30d",
        limit: Annotated[int, Field(ge=1, le=100)] = 20,
        offset: Annotated[int, Field(ge=0, le=100_000)] = 0,
    ) -> dict[str, Any]:
        """Read a printer's completed, failed and cancelled prints by G-code revision, with frozen costs. Requires admin approval."""
        reply = await request(
            "GET",
            f"models/stats/prints/printers/{printer_id}",
            params={"period": period, "limit": limit, "offset": offset},
        )
        return reply.json()

    @server.tool(annotations=ReadOnly)
    async def list_printer_print_jobs(
        printer_id: RecordId,
        period: StatsPeriod = "30d",
        state: FinishedPrintState | None = None,
        revision_id: RecordId | None = None,
        limit: Annotated[int, Field(ge=1, le=100)] = 20,
        offset: Annotated[int, Field(ge=0, le=100_000)] = 0,
    ) -> dict[str, Any]:
        """List a printer's finished prints, newest first, optionally only one outcome or G-code revision, with each failure's recorded cause. Requires admin approval."""
        reply = await request(
            "GET",
            f"models/stats/prints/printers/{printer_id}/jobs",
            params={
                "end_at": datetime.now(UTC).isoformat(),
                **_filters(
                    period=period,
                    state=state,
                    revision=revision_id,
                    limit=limit,
                    offset=offset,
                ),
            },
        )
        return reply.json()
