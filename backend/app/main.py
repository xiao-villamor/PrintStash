from __future__ import annotations

import hmac
import math
import time
import uuid
from contextlib import asynccontextmanager
from datetime import datetime
from enum import Enum

from fastapi import FastAPI, Request, Response
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest
from sqlmodel import col, select
from starlette import status

from app.api.errors import (
    external_root_binding_response,
    operation_error_response,
    storage_access_response,
)
from app.api.session_cookie import extract_access_token
from app.api.v1 import api_router, stateless_router
from app.api.vault_generation import VaultGenerationMiddleware
from app.bootstrap.lifecycle import (
    lifespan,
)
from app.bootstrap.mcp import MCPSettings, build_remote_mcp
from app.core.body_limit import RequestBodyLimitMiddleware
from app.core.config import settings
from app.core.errors import OperationError
from app.core.logging import get_logger
from app.core.metrics import (
    fleet_blocked_jobs,
    fleet_jobs,
    fleet_scheduler_last_tick,
    fleet_scheduler_running,
    job_depth,
    observe_request,
    printer_status,
    staging_bytes,
    storage_delete_intents,
)
from app.core.metrics import registry as _metrics_registry
from app.core.request_timing import capture_sql_timing
from app.db.session import get_session_factory
from app.modules.administration.audit import (
    clear_audit_context,
    set_audit_context,
)
from app.modules.printing.camera_media.capture import CameraCapture
from app.modules.sources.root_binding import ExternalRootBindingError
from app.modules.storage.access_errors import StorageAccessError

logger = get_logger(__name__)


def _metric_enum_value(value: object) -> str:
    """Render SQL enum values consistently for Prometheus labels."""
    return str(value.value) if isinstance(value, Enum) else str(value)


@asynccontextmanager
async def app_lifespan(application: FastAPI):
    async with lifespan(application):
        if remote_mcp is None:
            yield
        else:
            async with remote_mcp.router.lifespan_context(remote_mcp):
                yield


app = FastAPI(
    title=settings.app_name,
    version=settings.app_version,
    description=(
        "Self-hosted 3D printing workspace, from model library to printer: "
        "Models and Revisions, slicer ingestion, printers, filament, and print "
        "history."
    ),
    lifespan=app_lifespan,
)


app.state.camera_capture = CameraCapture()
app.add_exception_handler(OperationError, operation_error_response)
app.add_exception_handler(ExternalRootBindingError, external_root_binding_response)
app.add_exception_handler(StorageAccessError, storage_access_response)


def _parse_cors_origins(value: object) -> list[str]:
    if isinstance(value, str):
        return [item.strip() for item in value.split(",") if item.strip()]
    if isinstance(value, list):
        return [str(item).strip() for item in value if str(item).strip()]
    return []


_cors_origins = _parse_cors_origins(settings.cors_origins) or [
    "http://localhost:3000",
    "http://127.0.0.1:3000",
]
_allow_all_cors = "*" in _cors_origins

app.add_middleware(
    CORSMiddleware,
    allow_origins=_cors_origins,
    allow_credentials=not _allow_all_cors,
    allow_methods=["*"],
    allow_headers=["*"],
)
app.add_middleware(RequestBodyLimitMiddleware)
if settings.api_surface == "stateless":
    from app.api.replica import ReplicaAdmission

    app.add_middleware(ReplicaAdmission)
else:
    app.add_middleware(VaultGenerationMiddleware)


@app.exception_handler(RequestValidationError)
async def validation_exception_handler(
    _request: Request, exc: RequestValidationError
) -> JSONResponse:
    errors = exc.errors()
    path = _request.url.path
    if path.startswith(("/api/v1/config/ai-search", "/api/v1/energy/")) or (
        path.startswith("/api/v1/printers/") and path.split("/")[5:6] == ["cameras"]
    ):
        # Pydantic includes the entire submitted object for a model validator.
        # This boundary accepts credentials, so even invalid inputs stay secret.
        errors = [{"type": error["type"], "loc": error["loc"]} for error in errors]
    return JSONResponse(
        status_code=422,
        content=jsonable_encoder(
            {"detail": "request_validation_failed", "errors": errors},
            custom_encoder={
                float: lambda value: value if math.isfinite(value) else None
            },
        ),
    )


def _internal_error(request_id: str) -> JSONResponse:
    """The 500 body: a stable code plus the reference that finds its log entry."""
    return JSONResponse(
        status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
        content={"detail": "internal_server_error", "request_id": request_id},
        headers={"X-Request-ID": request_id},
    )


def _request_id(request: Request) -> str:
    return getattr(request.state, "request_id", None) or uuid.uuid4().hex[:12]


@app.exception_handler(Exception)
async def unhandled_exception_handler(request: Request, exc: Exception) -> JSONResponse:
    # The traceback is what turns a reported failure into a fix. The response
    # carries only the request id, which finds this entry in the log.
    request_id = _request_id(request)
    logger.error(
        "unhandled request error method=%s path=%s request_id=%s",
        request.method,
        request.url.path,
        request_id,
        exc_info=exc,
    )
    return _internal_error(request_id)


@app.middleware("http")
async def protect_search_error_details(request: Request, call_next):
    # Starlette re-raises unexpected exceptions after its 500 handler; uvicorn
    # would then format the original traceback, including SQL/query arguments.
    # Terminate that path here even in DEBUG. Provider prompts are never logged.
    sensitive = (
        request.url.path.startswith("/api/v1/search") or "q" in request.query_params
    )
    if not sensitive:
        return await call_next(request)
    try:
        return await call_next(request)
    except Exception as exc:
        request_id = _request_id(request)
        logger.error(
            "search request failed method=%s path=%s request_id=%s error=%s",
            request.method,
            request.url.path,
            request_id,
            type(exc).__name__,
        )
        return _internal_error(request_id)


@app.middleware("http")
async def bind_audit_context(request: Request, call_next):
    actor_id = None
    from app.modules.identity.auth import (  # deferred: avoids cycle
        verify_access_token,
    )

    token = extract_access_token(request)
    if token:
        payload = verify_access_token(token)
        if payload and payload.get("sub"):
            try:
                actor_id = int(payload["sub"])
            except TypeError, ValueError:
                actor_id = None
    set_audit_context(
        actor_id=actor_id, ip=request.client.host if request.client else None
    )
    try:
        return await call_next(request)
    finally:
        clear_audit_context()


@app.middleware("http")
async def log_requests(request: Request, call_next):
    request_id = request.headers.get("x-request-id") or uuid.uuid4().hex[:12]
    request.state.request_id = request_id
    started = time.perf_counter()
    status_code = 500
    duration_ms = None
    with capture_sql_timing() as sql_stats:
        try:
            response = await call_next(request)
            status_code = response.status_code
            duration_ms = (time.perf_counter() - started) * 1000
            response.headers["X-Request-ID"] = request_id
            response.headers["Server-Timing"] = (
                f"app;dur={duration_ms:.1f}, "
                f'sql;dur={sql_stats.duration_ms:.1f};desc="{sql_stats.statement_count} statements"'
            )
            return response
        finally:
            if duration_ms is None:
                duration_ms = (time.perf_counter() - started) * 1000
            # Record latency under the matched route template to bound label
            # cardinality. Skip /metrics to avoid self-noise.
            if request.url.path != "/metrics":
                route = request.scope.get("route")
                path_label = getattr(route, "path", None) or "unmatched"
                observe_request(
                    request.method, path_label, status_code, duration_ms / 1000.0
                )
            if request.url.path == "/api/v1/health" and status_code < 500:
                log_fn = logger.debug
            elif status_code >= 500:
                log_fn = logger.error
            elif status_code >= 400:
                log_fn = logger.warning
            else:
                log_fn = logger.info
            log_fn(
                "request method=%s path=%s status=%s duration_ms=%.1f request_id=%s",
                request.method,
                request.url.path,
                status_code,
                duration_ms,
                request_id,
            )
            if duration_ms >= settings.slow_request_ms:
                logger.warning(
                    "slow request method=%s path=%s status=%s duration_ms=%.1f "
                    "sql_count=%s sql_ms=%.1f request_id=%s",
                    request.method,
                    request.url.path,
                    status_code,
                    duration_ms,
                    sql_stats.statement_count,
                    sql_stats.duration_ms,
                    request_id,
                )


app.include_router(
    stateless_router if settings.api_surface == "stateless" else api_router
)


def _refresh_printer_gauge() -> None:
    """Repopulate the printer-status gauge from current DB state (pull-style).

    Cleared and rebuilt each scrape so printers removed since the last scrape do
    not linger as stale series.
    """
    from app.db.models import Printer
    from app.db.scopes import live

    try:
        with get_session_factory().session() as session:
            rows = session.exec(
                select(Printer.provider, Printer.status).where(live(Printer))
            ).all()
    except Exception:
        logger.exception("metrics: failed to refresh printer gauge")
        return
    printer_status.clear()
    for provider, prn_status in rows:
        printer_status.labels(
            provider=_metric_enum_value(provider),
            status=_metric_enum_value(prn_status),
        ).inc()


def _refresh_fleet_gauges() -> None:
    from sqlalchemy import func

    from app.db.models import PrintJob
    from app.modules.printing.jobs import scheduler_snapshot

    try:
        with get_session_factory().session() as session:
            rows = session.exec(
                select(col(PrintJob.state), func.count(col(PrintJob.id))).group_by(
                    col(PrintJob.state)
                )
            ).all()
            blocked = session.exec(
                select(func.count(col(PrintJob.id))).where(
                    PrintJob.blocked_reason.is_not(None)  # type: ignore[union-attr]
                )
            ).one()
    except Exception:
        logger.exception("metrics: failed to refresh fleet gauges")
        return
    fleet_jobs.clear()
    for state, count in rows:
        fleet_jobs.labels(state=_metric_enum_value(state)).set(count)
    fleet_blocked_jobs.set(blocked)
    snapshot = scheduler_snapshot()
    fleet_scheduler_running.set(1 if snapshot["running"] else 0)
    last_tick = snapshot["last_tick_at"]
    fleet_scheduler_last_tick.set(
        last_tick.timestamp() if isinstance(last_tick, datetime) else 0
    )


def _refresh_persistence_gauges() -> None:
    from sqlalchemy import func

    from app.db.models import Job, StagingLease, StorageDeleteIntent

    try:
        with get_session_factory().session() as session:
            jobs = session.exec(
                select(col(Job.state), func.count(col(Job.id))).group_by(col(Job.state))
            ).all()
            staged = session.exec(
                select(func.coalesce(func.sum(StagingLease.size_bytes), 0))
            ).one()
            intents = session.exec(
                select(
                    StorageDeleteIntent.status,
                    func.count(col(StorageDeleteIntent.id)),
                ).group_by(StorageDeleteIntent.status)
            ).all()
    except Exception:
        logger.exception("metrics: failed to refresh persistence gauges")
        return
    job_depth.clear()
    for state, count in jobs:
        job_depth.labels(state=str(state)).set(count)
    staging_bytes.set(int(staged))
    storage_delete_intents.clear()
    for intent_state, count in intents:
        storage_delete_intents.labels(state=intent_state).set(count)


@app.get("/metrics", include_in_schema=False)
def metrics_endpoint(request: Request) -> Response:
    """Prometheus exposition endpoint.

    Open by default; set ``VAULT_METRICS_TOKEN`` to require a static bearer
    token. Defined as a sync handler so the DB query + render run off the event
    loop in FastAPI's threadpool.
    """
    token = settings.metrics_token
    if token:
        auth = request.headers.get("authorization", "")
        provided = auth.split(" ", 1)[1] if auth.lower().startswith("bearer ") else ""
        if not hmac.compare_digest(provided, token):
            return Response(
                status_code=status.HTTP_401_UNAUTHORIZED, content="unauthorized"
            )
    _refresh_printer_gauge()
    _refresh_fleet_gauges()
    _refresh_persistence_gauges()
    return Response(
        content=generate_latest(_metrics_registry), media_type=CONTENT_TYPE_LATEST
    )


# Mount last so the SDK's discovery routes share the public site origin without
# shadowing PrintStash API routes.
mcp_config = MCPSettings.load() if settings.api_surface == "full" else None
remote_mcp = build_remote_mcp(app, mcp_config) if mcp_config is not None else None
if remote_mcp is not None:
    app.mount("/", remote_mcp)
