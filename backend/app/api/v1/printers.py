"""Printer management, send-to-print, live WS status, and farm dashboard (Stage 3 / The Hub)."""

from __future__ import annotations

import asyncio
import time
from collections.abc import Mapping
from itertools import batched
from typing import Annotated, Awaitable, Callable, List, Optional

from fastapi import (
    APIRouter,
    Depends,
    HTTPException,
    Query,
    Request,
    Response,
    WebSocket,
)
from printstash_core.printers import (
    Capability,
    MachineControlClient,
    MachineControlError,
    MotionAxis,
    ProviderError,
)
from sqlalchemy import func
from sqlalchemy.orm import lazyload
from sqlmodel import Session, col, select

from app.api.command_actor import CommandActor, command_session, require_command_user
from app.api.command_execution import run_command
from app.api.edit_preconditions import edit_precondition
from app.api.live_access import SocketAccess, until_disconnect
from app.bootstrap.dependencies import get_hub, get_hub_from_ws
from app.core.http import get_or_404
from app.core.logging import get_logger
from app.core.security import (
    McpPrinterOperation,
    allow_mcp_printer_operation,
    get_token_payload,
    is_library_credential,
    require_auth,
    require_superuser,
    require_user,
)
from app.core.time import utcnow
from app.db.models import (
    CollectionRole,
    File,
    JobKind,
    Model,
    Printer,
    PrinterFile,
    PrinterPermission,
    PrinterProfile,
    PrinterProvider,
    PrinterRole,
    PrintJob,
    PrintJobState,
    User,
)
from app.db.models.printing import ACTIVE_PRINT_STATE_PREDICATE
from app.db.models.types import MONITORING_PROVIDERS
from app.db.scopes import live
from app.db.session import get_session, get_session_factory
from app.db.stored_ids import stored_id
from app.db.transactions import begin_write
from app.modules.identity import printer_rbac, rbac, ws_tickets
from app.modules.identity.auth import (
    SessionIdentity,
    resolve_session,
    verify_access_token,
)
from app.modules.printing import (
    dispatch,
    dispatch_leases,
    feed_assignments,
    job_names,
    materials,
    observations,
    octoprint_keys,
    printer_address,
    printer_edits,
    printer_inspection,
    production_attempts,
    production_costing,
    remote_start,
)
from app.modules.printing.native_dispatch import effective_capabilities
from app.modules.printing.printer_files import (
    deletion_etag,
    list_printer_files,
    refresh_printer_files,
    require_deletion_tag,
    retire_inventory,
)
from app.modules.printing.printer_hub import PrinterHub
from app.modules.printing.printer_jobs import (
    reproducibility_payload,
)
from app.modules.printing.printer_provider import (
    PrinterProviderRegistry,
    can_schedule_printer,
    detect_printer_model,
    get_provider_client,
    provider_diagnostic_summary,
)
from app.modules.storage.storage_backend.runtime import get_backend
from app.modules.work import nudge
from app.schemas.editing import EditPrecondition
from app.schemas.feed_assignments import FeedAssignmentRead
from app.schemas.materials import ManualMaterialStateUpdate, PrinterMaterialStateRead
from app.schemas.printer_send_errors import SendDomainError, SendValidationError
from app.schemas.printers import (
    ExtrudeFilament,
    HomeAxes,
    JogPrinter,
    MoonrakerConfigRead,
    PrinterAccess,
    PrinterCapabilities,
    PrinterConnectionFields,
    PrinterConnectionTest,
    PrinterCreate,
    PrinterFileRead,
    PrinterPermissionRead,
    PrinterPermissionUpdate,
    PrinterRead,
    PrinterUpdate,
    PrintJobRead,
    SendToPrinter,
    SetTemperature,
    StartPrinterFile,
    TunePrinter,
    printer_connection_error,
)

logger = get_logger(__name__)

router = APIRouter(prefix="/printers", tags=["printers"])

_DIAGNOSTIC_CHECK_TIMEOUT_SECONDS = 5.0

_PRINTER_CONNECTION_FIELDS = frozenset(
    {"provider", *PrinterConnectionFields.model_fields}
)


def _require_superuser_for_connection_update(
    payload: PrinterUpdate, current_user: User
) -> None:
    """Keep delegated printer admins inside the configured printer boundary."""
    if current_user.is_superuser:
        return
    if payload.model_fields_set & _PRINTER_CONNECTION_FIELDS:
        raise HTTPException(status_code=403, detail="admin_required")


def _provider_client(request: Request, printer: Printer):
    """Build a provider using this application's explicitly composed registry."""
    registry: PrinterProviderRegistry = request.app.state.printer_provider_registry
    return get_provider_client(printer, registry=registry)


def _provider_action_code(exc: ProviderError) -> str:
    """Return the precise persisted reason when a provider supplies one."""

    return str(getattr(exc, "action_code", None) or exc.code)


def _new_printer(payload: PrinterCreate) -> Printer:
    return Printer(
        name=payload.name.strip(),
        provider=payload.provider,
        moonraker_url=(payload.moonraker_url or "").strip().rstrip("/"),
        api_key=payload.api_key or None,
        provider_variant=payload.provider_variant,
        bambu_host=payload.bambu_host,
        bambu_serial=payload.bambu_serial,
        bambu_access_code=payload.bambu_access_code,
        prusalink_url=(payload.prusalink_url or "").strip().rstrip("/") or None,
        prusalink_auth_mode=payload.prusalink_auth_mode,
        prusalink_username=payload.prusalink_username or None,
        prusalink_password=payload.prusalink_password or None,
        prusalink_api_key=payload.prusalink_api_key or None,
        elegoo_centauri_host=(payload.elegoo_centauri_host or "").strip() or None,
        elegoo_centauri_access_code=payload.elegoo_centauri_access_code or None,
        elegoo_centauri_mainboard_id=payload.elegoo_centauri_mainboard_id or None,
        octoprint_url=(payload.octoprint_url or "").strip().rstrip("/") or None,
        octoprint_api_key=payload.octoprint_api_key or None,
        creality_url=payload.creality_url,
        ultimaker_url=payload.ultimaker_url,
        raise3d_url=payload.raise3d_url,
        raise3d_password=payload.raise3d_password,
        duet_url=payload.duet_url,
        duet_password=payload.duet_password,
        flashforge_url=payload.flashforge_url,
        flashforge_serial=payload.flashforge_serial,
        flashforge_check_code=payload.flashforge_check_code,
        model_name=payload.model_name.strip() if payload.model_name else None,
        notes=payload.notes,
        group=payload.group.strip() if payload.group else None,
        provider_material_sync_enabled=payload.provider_material_sync_enabled,
        operator_release_required=payload.operator_release_required,
        cost_profile_id=payload.cost_profile_id,
    )


def _validate_provider_config(p: Printer) -> None:
    if error := printer_connection_error(p):
        raise HTTPException(status_code=400, detail=error)


def _apply_connection_update(p: Printer, payload: PrinterUpdate) -> None:
    if payload.moonraker_url is not None:
        p.moonraker_url = payload.moonraker_url.strip().rstrip("/")
    if payload.api_key is not None:
        p.api_key = payload.api_key or None
    if "provider_variant" in payload.model_fields_set:
        p.provider_variant = payload.provider_variant
    if payload.bambu_host is not None:
        p.bambu_host = payload.bambu_host or None
    if payload.bambu_serial is not None:
        p.bambu_serial = payload.bambu_serial or None
    if payload.bambu_access_code is not None:
        p.bambu_access_code = payload.bambu_access_code or None
    if payload.prusalink_url is not None:
        p.prusalink_url = payload.prusalink_url.strip().rstrip("/") or None
    if payload.prusalink_auth_mode is not None:
        p.prusalink_auth_mode = payload.prusalink_auth_mode
    if payload.prusalink_username is not None:
        p.prusalink_username = payload.prusalink_username or None
    if payload.prusalink_password is not None:
        p.prusalink_password = payload.prusalink_password or None
    if payload.prusalink_api_key is not None:
        p.prusalink_api_key = payload.prusalink_api_key or None
    if payload.elegoo_centauri_host is not None:
        p.elegoo_centauri_host = payload.elegoo_centauri_host.strip() or None
    if payload.elegoo_centauri_access_code is not None:
        p.elegoo_centauri_access_code = payload.elegoo_centauri_access_code or None
    if payload.elegoo_centauri_mainboard_id is not None:
        p.elegoo_centauri_mainboard_id = (
            payload.elegoo_centauri_mainboard_id.strip() or None
        )
    if payload.creality_url is not None:
        p.creality_url = payload.creality_url
    if payload.ultimaker_url is not None:
        p.ultimaker_url = payload.ultimaker_url
    if payload.raise3d_url is not None:
        p.raise3d_url = payload.raise3d_url
    if payload.raise3d_password is not None:
        p.raise3d_password = payload.raise3d_password
    if payload.duet_url is not None:
        p.duet_url = payload.duet_url
    if "duet_password" in payload.model_fields_set:
        p.duet_password = payload.duet_password
    if payload.flashforge_url is not None:
        p.flashforge_url = payload.flashforge_url
    if payload.flashforge_serial is not None:
        p.flashforge_serial = payload.flashforge_serial
    if payload.flashforge_check_code is not None:
        p.flashforge_check_code = payload.flashforge_check_code
    if payload.octoprint_url is not None:
        p.octoprint_url = payload.octoprint_url.strip().rstrip("/") or None
    if payload.octoprint_api_key is not None:
        p.octoprint_api_key = payload.octoprint_api_key or None


def _to_read(
    request: Request, p: Printer, role: PrinterRole = PrinterRole.ADMIN
) -> PrinterRead:
    registry: PrinterProviderRegistry = request.app.state.printer_provider_registry
    caps = effective_capabilities(p, registry.capabilities(p.provider.value))
    can_admin = printer_rbac.role_allows(role, PrinterRole.ADMIN)
    return PrinterRead(
        id=stored_id(p),
        name=p.name,
        edit_version=p.edit_version,
        edit_epoch=p.edit_epoch,
        provider=p.provider,
        moonraker_url=p.moonraker_url if can_admin else "",
        has_api_key=bool(p.api_key) if can_admin else False,
        provider_variant=p.provider_variant,
        bambu_host=p.bambu_host if can_admin else None,
        bambu_serial=p.bambu_serial,
        has_bambu_access_code=bool(p.bambu_access_code) if can_admin else False,
        prusalink_url=p.prusalink_url if can_admin else None,
        prusalink_auth_mode=p.prusalink_auth_mode,
        prusalink_username=p.prusalink_username if can_admin else None,
        has_prusalink_password=bool(p.prusalink_password) if can_admin else False,
        has_prusalink_api_key=bool(p.prusalink_api_key) if can_admin else False,
        elegoo_centauri_host=p.elegoo_centauri_host if can_admin else None,
        elegoo_centauri_mainboard_id=p.elegoo_centauri_mainboard_id,
        has_elegoo_centauri_access_code=(
            bool(p.elegoo_centauri_access_code) if can_admin else False
        ),
        creality_url=p.creality_url if can_admin else None,
        ultimaker_url=p.ultimaker_url if can_admin else None,
        raise3d_url=p.raise3d_url if can_admin else None,
        has_raise3d_password=can_admin and bool(p.raise3d_password),
        duet_url=p.duet_url if can_admin else None,
        has_duet_password=can_admin and bool(p.duet_password),
        flashforge_url=p.flashforge_url if can_admin else None,
        flashforge_serial=p.flashforge_serial if can_admin else None,
        has_flashforge_check_code=can_admin and bool(p.flashforge_check_code),
        octoprint_url=p.octoprint_url if can_admin else None,
        has_octoprint_api_key=bool(p.octoprint_api_key) if can_admin else False,
        model_name=p.model_name,
        detected_model=p.detected_model,
        cost_profile_id=p.cost_profile_id,
        capabilities=PrinterCapabilities.model_validate(caps.as_api_dict()),
        access=PrinterAccess(
            role=role,
            can_view=True,
            can_print=printer_rbac.role_allows(role, PrinterRole.PRINT),
            can_control=printer_rbac.role_allows(role, PrinterRole.CONTROL),
            can_admin=can_admin,
        ),
        notes=p.notes,
        group=p.group,
        is_default=p.is_default,
        drain_mode=p.drain_mode,
        drain_reason=p.drain_reason,
        drain_updated_at=p.drain_updated_at,
        provider_material_sync_enabled=p.provider_material_sync_enabled,
        operator_release_required=p.operator_release_required
        or (p.provider in MONITORING_PROVIDERS and can_schedule_printer(caps)),
        status=p.status,
        last_seen_at=p.last_seen_at,
        last_error=p.last_error,
        created_at=p.created_at,
        updated_at=p.updated_at,
    )


def _to_printer_file_read(
    row: PrinterFile,
    *,
    printer: Printer,
    file_row: File | None = None,
    model_row: Model | None = None,
) -> PrinterFileRead:
    return PrinterFileRead(
        id=stored_id(row),
        delete_etag=deletion_etag(row, printer),
        printer_id=row.printer_id,
        printer_name=printer.name,
        file_id=row.file_id,
        model_id=file_row.model_id if file_row else None,
        model_name=model_row.name if model_row else None,
        original_filename=file_row.original_filename if file_row else None,
        plate_index=row.plate_index if file_row else None,
        remote_filename=row.name_on_storage,
        size_bytes=row.size_bytes,
        sha256=row.sha256,
        matched_by=row.matched_by,
        modified_at=row.modified_at,
        last_seen_at=row.last_seen_at,
        missing_since=row.missing_since,
        created_at=row.created_at,
        updated_at=row.updated_at,
    )


def _printer_file_reads(
    session: Session,
    rows: list[PrinterFile],
    *,
    printer: Printer,
    user: User,
) -> list[PrinterFileRead]:
    """Resolve the same Collection grants for the inventory in bounded batches."""
    file_ids = {row.file_id for row in rows if row.file_id is not None}
    files_by_id: dict[int, tuple[File, Model]] = {}
    for batch in batched(file_ids, 500, strict=False):
        linked = session.exec(
            select(File, Model)
            .join(Model, col(Model.id) == col(File.model_id))
            .where(col(File.id).in_(batch), live(Model))
            .options(lazyload("*"))
        ).all()
        roles = rbac.effective_roles_for_collections(
            session, user, (model.collection_id for _, model in linked)
        )
        for file, model in linked:
            if rbac.role_allows(roles[model.collection_id], CollectionRole.VIEW):
                assert file.id is not None
                files_by_id[file.id] = (file, model)
    out: list[PrinterFileRead] = []
    for row in rows:
        file_row, model_row = files_by_id.get(row.file_id or 0, (None, None))
        out.append(
            _to_printer_file_read(
                row,
                printer=printer,
                file_row=file_row,
                model_row=model_row,
            )
        )
    return out


async def _diagnostic_check(
    name: str,
    action: Callable[[], Awaitable[object]],
    *,
    timeout: float | None = None,
) -> dict[str, object]:
    timeout = timeout or _DIAGNOSTIC_CHECK_TIMEOUT_SECONDS
    try:
        await asyncio.wait_for(action(), timeout=timeout)
        return {"name": name, "ok": True}
    except asyncio.TimeoutError:
        return {
            "name": name,
            "ok": False,
            "code": "provider_timeout",
            "detail": f"timed out after {timeout:.0f}s",
        }
    except ProviderError as exc:
        return {
            "name": name,
            "ok": False,
            "code": exc.code,
            "detail": exc.detail,
        }


async def _connection_checks(request: Request, p: Printer) -> list[dict[str, object]]:
    """Try a connection step by step, stopping where a later step says nothing more.

    An address that does not resolve fails every later check with a generic transport
    error, so the operator would not see the reason they can act on.
    """
    try:
        provider = _provider_client(request, p)
    except ProviderError as exc:
        return [
            {
                "name": "configuration",
                "ok": False,
                "code": exc.code,
                "detail": exc.detail,
            }
        ]
    address = await _diagnostic_check(
        "address", lambda: printer_address.check_printer_address(p)
    )
    checks: list[dict[str, object]] = [{"name": "configuration", "ok": True}, address]
    if address["ok"]:
        checks.append(await _diagnostic_check("provider_info", provider.info))
        checks.append(await _diagnostic_check("live_status", provider.query_status))
    return checks


# ---------------------------------------------------------------------------
# Printer CRUD
# ---------------------------------------------------------------------------


@router.get("", response_model=List[PrinterRead], summary="List printers")
@allow_mcp_printer_operation(McpPrinterOperation.READ)
def list_printers(
    request: Request,
    group: Optional[str] = Query(default=None, description="Filter by printer group"),
    current_user: User = Depends(require_user),
    session: Session = Depends(get_session),
) -> List[PrinterRead]:
    stmt = (
        select(Printer)
        .where(live(Printer))
        .order_by(col(Printer.name), col(Printer.id))
    )
    if group is not None:
        stmt = stmt.where(Printer.group == group)
    printers = list(session.exec(stmt).all())
    roles = printer_rbac.effective_roles_for_printers(
        session, current_user, [stored_id(p) for p in printers]
    )
    return [
        _to_read(request, p, role)
        for p in printers
        if (role := roles.get(stored_id(p))) is not None
    ]


@router.get(
    "/dashboard",
    summary="Aggregated farm health summary",
    description=(
        "Returns counts per PrinterStatus plus total printers, active print jobs, "
        "and a per-group breakdown."
    ),
)
def farm_dashboard(
    current_user: User = Depends(require_user),
    session: Session = Depends(get_session),
) -> dict:
    visible_ids = printer_rbac.accessible_printer_ids(session, current_user)
    printers = (
        session.exec(
            select(Printer).where(col(Printer.id).in_(visible_ids), live(Printer))
        ).all()
        if visible_ids
        else []
    )
    status_counts: dict[str, int] = {}
    group_counts: dict[str, dict[str, int]] = {}

    for p in printers:
        s = p.status.value
        status_counts[s] = status_counts.get(s, 0) + 1
        g = p.group or "__ungrouped"
        if g not in group_counts:
            group_counts[g] = {}
        group_counts[g][s] = group_counts[g].get(s, 0) + 1

    active_jobs = session.exec(
        select(func.count(col(PrintJob.id))).where(
            col(PrintJob.printer_id).in_(visible_ids),
            live(PrintJob),
            ACTIVE_PRINT_STATE_PREDICATE,
        )
    ).one()

    return {
        "total_printers": len(printers),
        "status_counts": status_counts,
        "active_jobs": active_jobs,
        "groups": [
            {"name": name, "count": sum(counts.values()), "status_counts": counts}
            for name, counts in sorted(group_counts.items())
        ],
    }


@router.get(
    "/{printer_id}/diagnostics",
    summary="Check provider configuration and connectivity",
    description=(
        "Returns the provider's capabilities, unsupported actions and notes, and "
        "live configuration/connectivity checks without exposing stored secrets."
    ),
)
async def printer_diagnostics(
    printer_id: int,
    request: Request,
    current_user: User = Depends(require_user),
    session: Session = Depends(get_session),
) -> dict:
    printer_rbac.require_printer_role(
        session, current_user, printer_id, PrinterRole.ADMIN
    )
    # `require_printer_role` above selects `live(Printer)` and raises the same 404,
    # so a trashed printer never reaches here. It owns that check; repeating it
    # here only produced a statement no request could execute.
    p = get_or_404(session, Printer, printer_id, "printer_not_found")

    summary = provider_diagnostic_summary(
        p.provider, registry=request.app.state.printer_provider_registry, printer=p
    )
    checks = await _connection_checks(request, p)
    return {
        "printer_id": p.id,
        "provider": p.provider.value,
        "capabilities": summary["capabilities"],
        "unsupported_actions": summary["unsupported_actions"],
        "notes": summary["notes"],
        "checks": checks,
        "ok": all(bool(check["ok"]) for check in checks),
    }


@router.post(
    "/connection-test",
    response_model=PrinterConnectionTest,
    summary="Try a printer's connection before adding it",
)
async def test_new_printer_connection(
    request: Request,
    payload: PrinterCreate,
    current_user: User = Depends(require_superuser),
) -> PrinterConnectionTest:
    printer = _new_printer(payload)
    if payload.octoprint_key_request is not None:
        with get_session_factory().scoped_session() as session:
            printer.octoprint_api_key = octoprint_keys.key_for(
                session,
                stored_id(current_user),
                payload.octoprint_key_request,
                payload.octoprint_url or "",
            )
    checks = await _connection_checks(request, printer)
    failed = next((check for check in checks if not check["ok"]), None)
    if failed is None:
        return PrinterConnectionTest(ok=True, code=None)
    return PrinterConnectionTest(ok=False, code=str(failed["code"]))


@router.get(
    "/{printer_id}/config",
    response_model=MoonrakerConfigRead,
    summary="Get Moonraker and Klipper configuration",
)
async def printer_config(
    printer_id: int,
    request: Request,
    current_user: User = Depends(require_user),
    session: Session = Depends(get_session),
) -> MoonrakerConfigRead:
    printer_rbac.require_printer_role(
        session, current_user, printer_id, PrinterRole.ADMIN
    )
    p = get_or_404(session, Printer, printer_id, "printer_not_found")
    if p.provider != PrinterProvider.MOONRAKER:
        raise HTTPException(
            status_code=409,
            detail="operation_not_supported_for_provider",
        )

    try:
        provider = _provider_client(request, p)
        server_info, printer_info, server_config, klipper_config = await asyncio.gather(
            provider.server_info(),
            provider.info(),
            provider.server_config(),
            provider.printer_config(),
        )
        return printer_inspection.read_configuration(
            printer_id,
            server_info=server_info,
            printer_info=printer_info,
            server_config=server_config,
            printer_config=klipper_config,
        )
    except ProviderError as exc:
        raise HTTPException(status_code=502, detail=exc.code) from exc
    except printer_inspection.InvalidInspectionResponse as exc:
        raise HTTPException(
            status_code=502, detail="provider_invalid_response"
        ) from exc


@router.get("/{printer_id}", response_model=PrinterRead, summary="Get a printer")
def get_printer(
    request: Request,
    printer_id: int,
    current_user: User = Depends(require_user),
    session: Session = Depends(get_session),
) -> PrinterRead:
    role = printer_rbac.require_printer_role(
        session, current_user, printer_id, PrinterRole.VIEW
    )
    p = get_or_404(session, Printer, printer_id, "printer_not_found")
    return _to_read(request, p, role)


@router.get(
    "/{printer_id}/material-state",
    response_model=PrinterMaterialStateRead,
    summary="Read effective tools and loaded material slots",
)
def get_printer_material_state(
    printer_id: int,
    current_user: User = Depends(require_user),
    session: Session = Depends(get_session),
) -> PrinterMaterialStateRead:
    printer_rbac.require_printer_role(
        session, current_user, printer_id, PrinterRole.VIEW
    )
    try:
        return materials.read_material_state(session, printer_id)
    except materials.MaterialStateError as exc:
        raise HTTPException(status_code=404, detail=exc.code) from exc


@router.put(
    "/{printer_id}/material-state/manual",
    response_model=PrinterMaterialStateRead,
    summary="Replace operator-maintained tools and loaded material slots",
)
def put_printer_manual_material_state(
    printer_id: int,
    payload: ManualMaterialStateUpdate,
    current_user: User = Depends(require_user),
    session: Session = Depends(get_session),
) -> PrinterMaterialStateRead:
    printer_rbac.require_printer_role(
        session, current_user, printer_id, PrinterRole.PRINT
    )
    try:
        return materials.replace_manual_state(
            session, printer_id, payload, current_user
        )
    except materials.MaterialStateError as exc:
        status_code = 409 if exc.code == "material_state_changed" else 400
        if exc.code == "printer_not_found":
            status_code = 404
        raise HTTPException(status_code=status_code, detail=exc.code) from exc


@router.post(
    "",
    response_model=PrinterRead,
    status_code=201,
    summary="Register a new printer",
)
async def create_printer(
    request: Request,
    payload: PrinterCreate,
    current_user: User = Depends(require_superuser),
    session: Session = Depends(get_session),
    hub: PrinterHub = Depends(get_hub),
) -> PrinterRead:
    if payload.cost_profile_id is not None:
        get_or_404(
            session,
            PrinterProfile,
            payload.cost_profile_id,
            "printer_profile_not_found",
        )
    p = _new_printer(payload)
    if payload.octoprint_key_request is not None:
        owner_id = stored_id(current_user)
        p.octoprint_api_key = octoprint_keys.key_for(
            session, owner_id, payload.octoprint_key_request, p.octoprint_url or ""
        )
        octoprint_keys.forget(session, owner_id, payload.octoprint_key_request)
    _validate_provider_config(p)
    p.detected_model = detect_printer_model(p)
    session.add(p)
    session.commit()
    session.refresh(p)
    assert p.id is not None
    await hub.add_printer(p.id)
    # The first printer moves telemetry from hourly retention to sampling.
    nudge(JobKind.ANALYTICS_TELEMETRY)
    return _to_read(request, p)


@router.patch(
    "/{printer_id}",
    response_model=PrinterRead,
    summary="Update a printer",
)
async def update_printer(
    request: Request,
    printer_id: int,
    payload: PrinterUpdate,
    precondition: EditPrecondition = Depends(edit_precondition),
    current_user: User = Depends(require_user),
    session: Session = Depends(get_session),
    hub: PrinterHub = Depends(get_hub),
) -> PrinterRead:
    printer_rbac.require_printer_role(
        session, current_user, printer_id, PrinterRole.ADMIN
    )
    _require_superuser_for_connection_update(payload, current_user)
    p = get_or_404(session, Printer, printer_id, "printer_not_found")
    printer_edits.claim(session, current_user, p, precondition)
    _require_superuser_for_connection_update(payload, current_user)
    connection = {
        name: getattr(p, name)
        for name in payload.model_fields_set & _PRINTER_CONNECTION_FIELDS
    }
    if payload.provider is not None and payload.provider != p.provider:
        p.provider_variant = None
        p.provider = payload.provider
        if p.is_default and not can_schedule_printer(
            request.app.state.printer_provider_registry.capabilities(p.provider)
        ):
            p.is_default = False
    if payload.name is not None:
        p.name = payload.name.strip() or p.name
    _apply_connection_update(p, payload)
    if payload.model_name is not None:
        p.model_name = payload.model_name.strip() or None
    if payload.notes is not None:
        p.notes = payload.notes
    if payload.group is not None:
        p.group = payload.group.strip() or None
    if payload.provider_material_sync_enabled is not None:
        p.provider_material_sync_enabled = payload.provider_material_sync_enabled
    if payload.operator_release_required is not None:
        p.operator_release_required = payload.operator_release_required
    if "cost_profile_id" in payload.model_fields_set:
        if payload.cost_profile_id is not None:
            get_or_404(
                session,
                PrinterProfile,
                payload.cost_profile_id,
                "printer_profile_not_found",
            )
        p.cost_profile_id = payload.cost_profile_id
    if connection:
        _validate_provider_config(p)
    if any(getattr(p, name) != old for name, old in connection.items()):
        retire_inventory(session, printer_id)
    p.detected_model = detect_printer_model(p)
    p.updated_at = utcnow()
    session.add(p)
    session.flush()
    session.refresh(p)
    # Capture this write while its lock is held, before another editor can save.
    receipt = _to_read(request, p)
    session.commit()
    if payload.model_fields_set != {"cost_profile_id"}:
        await hub.restart_printer(printer_id)
    return receipt


def _record_printer_deletion(actor: CommandActor, printer_id: int) -> None:
    with command_session(actor) as (session, current_user):
        begin_write(session, immediate=True)
        printer_rbac.require_printer_role(
            session, current_user, printer_id, PrinterRole.ADMIN
        )
        printer = get_or_404(session, Printer, printer_id, "printer_not_found")
        printer.deleted_at = utcnow()
        session.add(printer)
        session.commit()


@router.delete(
    "/{printer_id}",
    status_code=204,
    response_class=Response,
    summary="Remove a printer",
)
async def delete_printer(
    printer_id: int,
    actor: CommandActor = Depends(require_command_user),
    hub: PrinterHub = Depends(get_hub),
) -> Response:
    await run_command(_record_printer_deletion, actor, printer_id)
    await hub.remove_printer(printer_id)
    return Response(status_code=204)


@router.get(
    "/{printer_id}/permissions",
    response_model=List[PrinterPermissionRead],
    summary="List direct permissions for a printer",
)
def list_printer_permissions(
    printer_id: int,
    current_user: User = Depends(require_superuser),
    session: Session = Depends(get_session),
) -> List[PrinterPermissionRead]:
    printer_rbac.require_printer_role(
        session, current_user, printer_id, PrinterRole.ADMIN
    )
    rows = session.exec(
        select(PrinterPermission, User)
        .join(User, col(User.id) == col(PrinterPermission.user_id))
        .where(PrinterPermission.printer_id == printer_id)
        .order_by(User.username)
    ).all()
    return [
        PrinterPermissionRead(
            id=stored_id(permission),
            user_id=permission.user_id,
            username=user.username,
            printer_id=permission.printer_id,
            role=permission.role,
            created_at=permission.created_at,
            updated_at=permission.updated_at,
        )
        for permission, user in rows
    ]


@router.put(
    "/{printer_id}/permissions/{user_id}",
    response_model=PrinterPermissionRead,
    summary="Grant or update a printer permission",
)
def upsert_printer_permission(
    printer_id: int,
    user_id: int,
    payload: PrinterPermissionUpdate,
    current_user: User = Depends(require_superuser),
    session: Session = Depends(get_session),
) -> PrinterPermissionRead:
    printer_rbac.require_printer_role(
        session, current_user, printer_id, PrinterRole.ADMIN
    )
    target = session.get(User, user_id)
    if target is None or target.deleted_at is not None:
        raise HTTPException(status_code=404, detail="user_not_found")
    permission = session.exec(
        select(PrinterPermission).where(
            PrinterPermission.printer_id == printer_id,
            PrinterPermission.user_id == user_id,
        )
    ).first()
    if permission is None:
        permission = PrinterPermission(
            printer_id=printer_id, user_id=user_id, role=payload.role
        )
    else:
        permission.role = payload.role
        permission.updated_at = utcnow()
    session.add(permission)
    session.commit()
    session.refresh(permission)
    return PrinterPermissionRead(
        id=stored_id(permission),
        user_id=permission.user_id,
        username=target.username,
        printer_id=permission.printer_id,
        role=permission.role,
        created_at=permission.created_at,
        updated_at=permission.updated_at,
    )


@router.delete(
    "/{printer_id}/permissions/{user_id}",
    status_code=204,
    response_class=Response,
    summary="Remove a printer permission",
)
def delete_printer_permission(
    printer_id: int,
    user_id: int,
    current_user: User = Depends(require_superuser),
    session: Session = Depends(get_session),
) -> Response:
    printer_rbac.require_printer_role(
        session, current_user, printer_id, PrinterRole.ADMIN
    )
    permission = session.exec(
        select(PrinterPermission).where(
            PrinterPermission.printer_id == printer_id,
            PrinterPermission.user_id == user_id,
        )
    ).first()
    if permission is None:
        raise HTTPException(status_code=404, detail="permission_not_found")
    session.delete(permission)
    session.commit()
    return Response(status_code=204)


# ---------------------------------------------------------------------------
# Send-to-print + control
# ---------------------------------------------------------------------------


@router.post(
    "/{printer_id}/send",
    responses={422: {"model": SendDomainError | SendValidationError}},
    response_model=PrintJobRead,
    summary="Upload a vault file to the printer (optionally start the print)",
    description=(
        "Streams the chosen vault File to the configured provider. The File must "
        "be a printable G-code artifact accepted by the provider. If start_print "
        "is true, the provider is asked to "
        "start the print immediately after upload."
    ),
)
async def send_to_printer(
    printer_id: int,
    payload: SendToPrinter,
    request: Request,
    current_user: User = Depends(require_user),
    session: Session = Depends(get_session),
    authorization: dict | None = Depends(get_token_payload),
) -> PrintJobRead:
    if payload.spool_selection_target is not None and is_library_credential(
        authorization
    ):
        payload = payload.model_copy(update={"spool_selection_target": None})
    return await dispatch.send_to_printer(
        printer_id,
        payload,
        current_user,
        session,
        provider_builder=lambda printer: _provider_client(request, printer),
        backend_provider=get_backend,
    )


@router.post(
    "/{printer_id}/start",
    response_model=PrintJobRead,
    summary="Start a G-code file already present on the printer",
    description=(
        "Asks the provider to start a remote G-code file already in the printer's "
        "file store. When the remote file is matched to a vault File, the job is "
        "linked to that model; otherwise it is recorded as an external job."
    ),
)
async def start_printer_file(
    printer_id: int,
    payload: StartPrinterFile,
    request: Request,
    current_user: User = Depends(require_user),
    session: Session = Depends(get_session),
) -> PrintJobRead:
    return await remote_start.start_printer_file(
        printer_id,
        payload,
        current_user,
        session,
        provider_builder=lambda printer: _provider_client(request, printer),
    )


async def _printer_control(
    request: Request,
    printer_id: int,
    session: Session,
    action: str,
    expected_job_id: int | None = None,
) -> dict:
    p = get_or_404(session, Printer, printer_id, "printer_not_found")
    client = _provider_client(request, p)
    cap_map = {
        "start": client.capabilities.can_start,
        "pause": client.capabilities.can_pause,
        "resume": client.capabilities.can_resume,
        "cancel": client.capabilities.can_cancel,
    }
    if action in cap_map and not cap_map[action]:
        raise HTTPException(
            status_code=409,
            detail="operation_not_supported_for_provider",
        )
    active = (
        col(PrintJob.printer_id) == printer_id,
        live(PrintJob),
        col(PrintJob.state).in_(
            (PrintJobState.STARTED, PrintJobState.PRINTING, PrintJobState.PAUSED)
        ),
    )
    if expected_job_id is not None:
        active_ids = session.exec(
            select(col(PrintJob.id)).where(*active).limit(2)
        ).all()
        if list(active_ids) != [expected_job_id]:
            raise HTTPException(status_code=409, detail="active_print_changed")
    try:
        await getattr(client, action)()
    except ProviderError as exc:
        raise HTTPException(status_code=502, detail=exc.code) from exc
    except Exception as exc:
        logger.error("printer control failed action=%s printer=%s", action, printer_id)
        raise HTTPException(status_code=502, detail="provider_error") from exc
    if action == "cancel":
        now = utcnow()
        begin_write(session, immediate=True)
        stmt = (
            select(PrintJob)
            .where(*active)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        if expected_job_id is not None:
            stmt = stmt.where(col(PrintJob.id) == expected_job_id)
        active_jobs = session.exec(stmt).all()
        for job in active_jobs:
            job.state = PrintJobState.CANCELLED
            job.finished_at = now
            job.updated_at = now
            production_costing.finish_job_cost(job)
            production_attempts.record(session, job, observed=True, end_observed=True)
            dispatch_leases.hold_bed(job, session.get(Printer, printer_id))
            session.add(job)
            assert job.id is not None
            dispatch_leases.release(session, job.id)
        if active_jobs:
            session.commit()
    return {"ok": True}


@router.post(
    "/{printer_id}/pause",
    summary="Pause the current print",
)
@allow_mcp_printer_operation(McpPrinterOperation.CONTROL)
async def pause_printer(
    printer_id: int,
    request: Request,
    current_user: User = Depends(require_user),
    session: Session = Depends(get_session),
    expected_job_id: Annotated[int | None, Query(gt=0)] = None,
) -> dict:
    printer_rbac.require_printer_role(
        session, current_user, printer_id, PrinterRole.CONTROL
    )
    return await _printer_control(
        request, printer_id, session, "pause", expected_job_id
    )


@router.post(
    "/{printer_id}/resume",
    summary="Resume the paused print",
)
@allow_mcp_printer_operation(McpPrinterOperation.CONTROL)
async def resume_printer(
    printer_id: int,
    request: Request,
    current_user: User = Depends(require_user),
    session: Session = Depends(get_session),
    expected_job_id: Annotated[int | None, Query(gt=0)] = None,
) -> dict:
    printer_rbac.require_printer_role(
        session, current_user, printer_id, PrinterRole.CONTROL
    )
    return await _printer_control(
        request, printer_id, session, "resume", expected_job_id
    )


@router.post(
    "/{printer_id}/cancel",
    summary="Cancel the current print",
)
@allow_mcp_printer_operation(McpPrinterOperation.CONTROL)
async def cancel_printer(
    printer_id: int,
    request: Request,
    current_user: User = Depends(require_user),
    session: Session = Depends(get_session),
    expected_job_id: Annotated[int | None, Query(gt=0)] = None,
) -> dict:
    printer_rbac.require_printer_role(
        session, current_user, printer_id, PrinterRole.CONTROL
    )
    return await _printer_control(
        request, printer_id, session, "cancel", expected_job_id
    )


def _require_gcode_provider(request: Request, session: Session, printer_id: int):
    # Every caller runs `require_printer_role` first, which selects `live(Printer)`
    # and raises this same 404 for a trashed printer, so the liveness check has one
    # owner rather than two and this helper cannot hold a branch nothing reaches.
    p = get_or_404(session, Printer, printer_id, "printer_not_found")
    provider = _provider_client(request, p)
    if not provider.capabilities.can_send_gcode:
        raise HTTPException(
            status_code=409, detail="operation_not_supported_for_provider"
        )
    return provider


async def _run_gcode(provider, script: str) -> dict:
    try:
        await provider.run_gcode(script)
    except ProviderError as exc:
        raise HTTPException(status_code=502, detail=exc.code) from exc
    except Exception as exc:
        logger.error("printer gcode failed script=%s", script)
        raise HTTPException(status_code=502, detail="provider_error") from exc
    return {"ok": True}


@router.post(
    "/{printer_id}/temperature",
    summary="Set a heater target temperature",
)
async def set_printer_temperature(
    printer_id: int,
    payload: SetTemperature,
    request: Request,
    current_user: User = Depends(require_user),
    session: Session = Depends(get_session),
) -> dict:
    printer_rbac.require_printer_role(
        session, current_user, printer_id, PrinterRole.CONTROL
    )
    provider = _require_gcode_provider(request, session, printer_id)
    code = "M104" if payload.heater == "extruder" else "M140"
    return await _run_gcode(provider, f"{code} S{payload.target:g}")


@router.post(
    "/{printer_id}/home",
    summary="Home the toolhead (all axes, or a subset)",
    dependencies=[Depends(require_auth)],
)
async def home_printer(
    printer_id: int,
    payload: HomeAxes,
    request: Request,
    current_user: User = Depends(require_user),
    session: Session = Depends(get_session),
) -> dict:
    axes = tuple(MotionAxis(axis) for axis in payload.axes) if payload.axes else ()
    return await _machine_control(
        request, printer_id, current_user, session, lambda provider: provider.home(axes)
    )


async def _machine_control(
    request: Request,
    printer_id: int,
    current_user: User,
    session: Session,
    command: Callable[[MachineControlClient], Awaitable[Mapping[str, object]]],
) -> dict:
    printer_rbac.require_printer_role(
        session, current_user, printer_id, PrinterRole.CONTROL
    )
    try:
        provider = _require_gcode_provider(request, session, printer_id)
        if not isinstance(provider, MachineControlClient):
            raise HTTPException(409, detail="operation_not_supported_for_provider")
        await command(provider)
    except MachineControlError as exc:
        raise HTTPException(409, detail=exc.reason.value) from exc
    except ProviderError as exc:
        raise HTTPException(502, detail=exc.code) from exc
    return {"ok": True}


@router.post(
    "/{printer_id}/jog",
    summary="Jog a homed axis by a signed distance",
    dependencies=[Depends(require_auth)],
)
async def jog_printer(
    printer_id: int,
    payload: JogPrinter,
    request: Request,
    current_user: User = Depends(require_user),
    session: Session = Depends(get_session),
) -> dict:
    return await _machine_control(
        request,
        printer_id,
        current_user,
        session,
        lambda provider: provider.jog(payload.axis, payload.distance),
    )


@router.post(
    "/{printer_id}/extrude",
    summary="Feed or retract filament",
    dependencies=[Depends(require_auth)],
)
async def extrude_filament(
    printer_id: int,
    payload: ExtrudeFilament,
    request: Request,
    current_user: User = Depends(require_user),
    session: Session = Depends(get_session),
) -> dict:
    return await _machine_control(
        request,
        printer_id,
        current_user,
        session,
        lambda provider: provider.extrude(payload.distance),
    )


@router.post(
    "/{printer_id}/tune",
    summary="Set a fan, speed, or flow percentage",
    dependencies=[Depends(require_auth)],
)
async def tune_printer(
    printer_id: int,
    payload: TunePrinter,
    request: Request,
    current_user: User = Depends(require_user),
    session: Session = Depends(get_session),
) -> dict:
    return await _machine_control(
        request,
        printer_id,
        current_user,
        session,
        lambda provider: provider.tune(payload.control, payload.percent),
    )


@router.post(
    "/{printer_id}/emergency_stop",
    summary="Immediately halt the printer (Klipper emergency stop)",
)
async def emergency_stop_printer(
    printer_id: int,
    request: Request,
    current_user: User = Depends(require_user),
    session: Session = Depends(get_session),
) -> dict:
    printer_rbac.require_printer_role(
        session, current_user, printer_id, PrinterRole.CONTROL
    )
    provider = _require_gcode_provider(request, session, printer_id)
    try:
        await provider.emergency_stop()
    except ProviderError as exc:
        raise HTTPException(status_code=502, detail=exc.code) from exc
    except Exception as exc:
        logger.error("printer emergency_stop failed printer=%s", printer_id)
        raise HTTPException(status_code=502, detail="provider_error") from exc
    return {"ok": True}


# ---------------------------------------------------------------------------
# Live snapshots & print history
# ---------------------------------------------------------------------------


@router.get(
    "/{printer_id}/status",
    summary="One-shot snapshot of cached printer state",
)
@allow_mcp_printer_operation(McpPrinterOperation.READ)
def printer_status(
    request: Request,
    printer_id: int,
    current_user: User = Depends(require_user),
    session: Session = Depends(get_session),
) -> dict:
    role = printer_rbac.require_printer_role(
        session, current_user, printer_id, PrinterRole.VIEW
    )
    p = get_or_404(session, Printer, printer_id, "printer_not_found")
    return {
        "printer": _to_read(request, p, role).model_dump(mode="json"),
        "snapshot": observations.snapshots(session, {printer_id}).get(printer_id, {}),
    }


@router.get(
    "/{printer_id}/files",
    response_model=List[PrinterFileRead],
    summary="List files known to exist on a printer",
)
def list_files_on_printer(
    printer_id: int,
    current_user: User = Depends(require_user),
    session: Session = Depends(get_session),
) -> List[PrinterFileRead]:
    printer_rbac.require_printer_role(
        session, current_user, printer_id, PrinterRole.VIEW
    )
    p = get_or_404(session, Printer, printer_id, "printer_not_found")
    rows = list(list_printer_files(session, printer_id=printer_id))
    return _printer_file_reads(session, rows, printer=p, user=current_user)


@router.post(
    "/{printer_id}/files/sync",
    response_model=List[PrinterFileRead],
    summary="Sync the printer's remote G-code file inventory",
)
async def sync_files_on_printer(
    printer_id: int,
    request: Request,
    current_user: User = Depends(require_user),
    session: Session = Depends(get_session),
) -> List[PrinterFileRead]:
    printer_rbac.require_printer_role(
        session, current_user, printer_id, PrinterRole.ADMIN
    )
    p = get_or_404(session, Printer, printer_id, "printer_not_found")
    provider = _provider_client(request, p)
    if not provider.capabilities.can_list_files:
        raise HTTPException(
            status_code=409,
            detail="operation_not_supported_for_provider",
        )
    try:
        rows = await refresh_printer_files(
            session,
            printer=p,
            actor=current_user,
            provider=provider,
            registry=request.app.state.printer_provider_registry,
        )
    except ProviderError as exc:
        raise HTTPException(status_code=502, detail=exc.code) from exc

    return _printer_file_reads(session, list(rows), printer=p, user=current_user)


@router.delete(
    "/{printer_id}/files/{printer_file_id}",
    response_model=List[PrinterFileRead],
    summary="Delete a remote G-code file from the printer",
    openapi_extra={
        "parameters": [
            {
                "name": "If-Match",
                "in": "header",
                "description": "Exact delete_etag from the selected printer file.",
                "required": True,
                "schema": {"type": "string"},
            }
        ]
    },
    responses={
        412: {"description": "The selected file has changed. Refresh the selection."},
        428: {"description": "The If-Match header is required."},
    },
)
async def delete_file_on_printer(
    printer_id: int,
    printer_file_id: int,
    request: Request,
    current_user: User = Depends(require_user),
    session: Session = Depends(get_session),
) -> List[PrinterFileRead]:
    printer_rbac.require_printer_role(
        session, current_user, printer_id, PrinterRole.ADMIN
    )
    p = get_or_404(session, Printer, printer_id, "printer_not_found")
    provider = _provider_client(request, p)
    if not provider.capabilities.supports(Capability.DELETE_FILE):
        raise HTTPException(
            status_code=409,
            detail="operation_not_supported_for_provider",
        )
    row = session.exec(
        select(PrinterFile).where(
            PrinterFile.id == printer_file_id,
            PrinterFile.printer_id == printer_id,
            col(PrinterFile.missing_since).is_(None),
        )
    ).first()
    if row is None:
        raise HTTPException(status_code=404, detail="printer_file_not_found")

    require_deletion_tag(row, p, request.headers.get("If-Match"))
    try:
        rows = await refresh_printer_files(
            session,
            printer=p,
            actor=current_user,
            provider=provider,
            registry=request.app.state.printer_provider_registry,
            remove=row,
        )
    except ProviderError as exc:
        raise HTTPException(status_code=502, detail=exc.code) from exc
    return _printer_file_reads(session, list(rows), printer=p, user=current_user)


@router.get(
    "/{printer_id}/jobs",
    response_model=List[PrintJobRead],
    summary="List recent print jobs for a printer",
)
@allow_mcp_printer_operation(McpPrinterOperation.READ)
def list_jobs(
    printer_id: int,
    limit: int = 50,
    current_user: User = Depends(require_user),
    session: Session = Depends(get_session),
    *,
    offset: Annotated[int, Query(ge=0, le=2**31 - 1)] = 0,
    job_id: Annotated[int | None, Query(gt=0, le=2**63 - 1)] = None,
) -> List[PrintJobRead]:
    printer_rbac.require_printer_role(
        session, current_user, printer_id, PrinterRole.VIEW
    )
    stmt = select(PrintJob).where(
        PrintJob.printer_id == printer_id,
        live(PrintJob),
    )
    if job_id is not None:
        stmt = stmt.where(PrintJob.id == job_id)
    rows = session.exec(
        stmt.order_by(col(PrintJob.created_at).desc(), col(PrintJob.id))
        .offset(offset)
        .limit(limit)
    ).all()
    files = job_names.job_files(session, current_user, rows)
    assignments = feed_assignments.selections_for_jobs(
        session, {stored_id(job) for job in rows if job.plate_index is not None}
    )
    return [
        PrintJobRead(
            display_name=job_names.display_name(j, file),
            feed_assignment=[
                FeedAssignmentRead(**row.model_dump())
                for row in assignments.get(stored_id(j), [])
            ],
            **j.model_dump(
                exclude={
                    "artifact_capture_error_code",
                    *(() if current_user.is_superuser else ("production_cost",)),
                    "artifact_capture_error_message",
                }
            ),
            **reproducibility_payload(
                j,
                file_type=file.file_type if file is not None else None,
                download_url=(
                    f"/api/v1/files/{j.file_id}/download"
                    if j.source == "vault" or j.artifact_evidence.endswith("_archived")
                    else None
                ),
            ),
        )
        for j, file in ((row, files.get(row.file_id)) for row in rows)
    ]


@router.post("/{printer_id}/ws-ticket")
def create_ws_ticket(
    printer_id: int,
    current_user: User = Depends(require_user),
    session: Session = Depends(get_session),
) -> dict[str, str | int]:
    printer_rbac.require_printer_role(
        session, current_user, printer_id, PrinterRole.VIEW
    )
    return {
        "ticket": ws_tickets.issue(
            session, current_user, ws_tickets.printer_scope(printer_id)
        ),
        "expires_in": ws_tickets.TTL_SECONDS,
    }


@router.websocket("/{printer_id}/ws")
async def printer_ws(
    websocket: WebSocket,
    printer_id: int,
    hub: PrinterHub = Depends(get_hub_from_ws),
) -> None:
    """Live status stream for a single printer.

    Pushes JSON messages of the form::

        {"type": "snapshot", "printer_id": <id>, "data": {...full snapshot...}}
        {"type": "update",   "printer_id": <id>, "data": {...changed objects...}}
        {"type": "offline",  "printer_id": <id>}
        {"type": "alive",    "printer_id": <id>}

    A printer can be quiet for hours. ``alive`` tells that from a dead link.
    """
    identity = await _printer_ws_identity(websocket, printer_id)
    confirmed_at = time.monotonic()
    if identity is None or not await asyncio.to_thread(
        _may_watch, identity, printer_id
    ):
        await websocket.close(code=1008)
        return

    await websocket.accept()
    access = SocketAccess(
        websocket,
        lambda: asyncio.to_thread(_may_watch, identity, printer_id),
        confirmed_at=confirmed_at,
    )
    try:
        await hub.attach(printer_id, access.send)
        await access.serve(until_disconnect(websocket, access, printer_id))
    finally:
        await hub.detach(printer_id, access.send)


async def _printer_ws_identity(
    websocket: WebSocket, printer_id: int
) -> SessionIdentity | None:
    """The session behind a one-use ticket, or else behind a bearer header."""
    ticket = websocket.query_params.get("ticket")
    if ticket:
        identity = await asyncio.to_thread(
            ws_tickets.consume, ticket, ws_tickets.printer_scope(printer_id)
        )
        if identity is not None:
            return identity
    auth_header = websocket.headers.get("authorization")
    if auth_header is None or not auth_header.lower().startswith("bearer "):
        return None
    payload = verify_access_token(auth_header.split(" ", 1)[1].strip())
    if payload is None:
        return None
    try:
        return SessionIdentity(int(payload["sub"]), int(payload["auth_version"]))
    except KeyError, TypeError, ValueError:
        return None


def _may_watch(identity: SessionIdentity, printer_id: int) -> bool:
    """Whether the session is current and may still view this live printer."""
    with get_session_factory().scoped_session() as session:
        user = resolve_session(session, identity)
        return user is not None and printer_id in printer_rbac.accessible_printer_ids(
            session, user
        )
