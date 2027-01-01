"""Builders for the fleet: printers, their remote files, and print jobs.

`Printer` is the most-built row in the suite and the easiest to build *wrongly*.
One table carries the credentials for all providers, and every field is
nullable, so a printer with `provider="bambu_lan"` and no `bambu_host` inserts
happily and then fails somewhere far away — inside a dispatch, or as a
`provider_config_mismatch` from a factory three layers down. That is a whole
class of confusing test failure, and it is what `build_printer(provider=...)`
exists to prevent: name the provider and the credential set that provider needs
is filled in.

The values are obviously-fake placeholders. A printer access code is a real
credential — nothing here may resemble one.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

from printstash_core.printers.discovery import DiscoveryMethod
from sqlmodel import Session

from app.core.opaque_tokens import token_digest
from app.core.time import utcnow
from app.db.models import (
    ArtifactMaterialRequirement,
    BedLabelAccess,
    BedPhotoAccess,
    DiscoveredPrinter,
    File,
    MaterialSource,
    NotificationChannel,
    NotificationDelivery,
    NotificationEventType,
    OctoPrintKeyRequest,
    Printer,
    PrinterBedLabel,
    PrinterDispatchGrant,
    PrinterFile,
    PrinterHistorySync,
    PrinterMaintenanceLog,
    PrinterMaintenanceWindow,
    PrinterMaterialSlot,
    PrinterProvider,
    PrinterStatus,
    PrinterTool,
    PrintJob,
    PrintJobState,
    User,
)
from app.db.stored_ids import stored_id
from app.modules.printing import native_dispatch
from tests.factories._support import nth, reject_aliases, save

# Per-provider connection details. Keyed by the same enum the app dispatches on,
# so adding a provider to `PrinterProvider` without adding it here is a KeyError
# in the builder rather than a printer row that silently cannot connect.
_ENDED = frozenset(
    {PrintJobState.COMPLETED, PrintJobState.FAILED, PrintJobState.CANCELLED}
)

_PROVIDER_FIELDS: dict[PrinterProvider, dict[str, Any]] = {
    PrinterProvider.MOONRAKER: {
        "moonraker_url": "http://printer.invalid:7125",
        "api_key": "not-a-real-api-key",
    },
    PrinterProvider.BAMBU_LAN: {
        "bambu_host": "printer.invalid",
        "bambu_serial": "01P00A000000001",
        "bambu_access_code": "00000000",
    },
    PrinterProvider.PRUSALINK: {
        "prusalink_url": "http://printer.invalid",
        "prusalink_auth_mode": "digest",
        "prusalink_username": "maker",
        "prusalink_password": "not-a-real-password",
    },
    # The variant is part of the credential set here, not cosmetic: the client
    # factory only accepts a variant it has an implementation for, and the
    # second-generation one additionally requires an access code.
    PrinterProvider.ELEGOO_CENTAURI: {
        "elegoo_centauri_host": "printer.invalid",
        "provider_variant": "elegoo_centauri_carbon",
    },
    PrinterProvider.OCTOPRINT: {
        "octoprint_url": "http://printer.invalid",
        "octoprint_api_key": "not-a-real-api-key",
    },
    PrinterProvider.CREALITY_LAN: {"creality_url": "ws://k1.invalid:9999"},
    PrinterProvider.RAISE3D: {
        "raise3d_url": "http://pro2.invalid:10800",
        "raise3d_password": "developer-example",
    },
    PrinterProvider.ULTIMAKER: {"ultimaker_url": "http://um.invalid"},
    PrinterProvider.DUET: {"duet_url": "http://duet.invalid"},
    PrinterProvider.FLASHFORGE: {
        "flashforge_url": "http://printer.invalid:8898",
        "flashforge_serial": "TEST-5M",
        "flashforge_check_code": "not-a-real-check-code",
    },
}


def printer_config(
    name: str | None = None,
    *,
    provider: PrinterProvider = PrinterProvider.MOONRAKER,
    status: PrinterStatus = PrinterStatus.READY,
    credentials: bool = True,
    **overrides: Any,
) -> Printer:
    """A configured `Printer` that is deliberately *not* saved.

    The contract tier has no database session — it builds a printer only to hand
    to a provider client — and a printer under test for "this row is gone" must
    never reach a session either. Both still need the per-provider credential set
    filled in, which is the whole reason `build_printer` exists, so the
    configuration and the persistence are separate here and `build_printer` is
    this plus `save`.

    Pass a credential field as `None` to build a deliberately misconfigured
    printer, the same way `build_printer` accepts it. `credentials=False` omits
    the whole set at once, which is the shape the conformance pack asserts on:
    every provider must refuse to build a client from a row that carries none of
    its own credentials, and naming each field as `None` per provider would put
    the credential list in two places.
    """
    fields = dict(_PROVIDER_FIELDS[provider]) if credentials else {}
    fields["edit_version"] = 1
    fields.update(overrides)
    return Printer(
        name=name or f"Printer {nth('printer')}",
        provider=provider,
        status=status,
        **fields,
    )


def build_printer(
    session: Session,
    name: str | None = None,
    *,
    provider: PrinterProvider = PrinterProvider.MOONRAKER,
    status: PrinterStatus = PrinterStatus.READY,
    trashed: bool | datetime = False,
    **overrides: Any,
) -> Printer:
    """A configured printer of *provider*, ready to accept a job.

    The credentials that provider requires are filled in unless the test names
    them. To test a *mis*configured printer, pass the field explicitly as `None`
    — that reads as the deliberate omission it is:

        build_printer(session, provider=PrinterProvider.BAMBU_LAN,
                      bambu_access_code=None)

    `status` defaults to `READY` because an offline printer is skipped by
    dispatch, so a test that forgets it ends up asserting against a fleet with
    nothing in it.
    """
    reject_aliases(overrides, {"deleted_at": "trashed"} if trashed else {})
    if trashed:
        overrides.setdefault(
            "deleted_at", trashed if isinstance(trashed, datetime) else utcnow()
        )
    return save(
        session,
        printer_config(name, provider=provider, status=status, **overrides),
    )


def build_printer_dispatch_grant(
    session: Session, printer: Printer, **overrides: Any
) -> PrinterDispatchGrant:
    """Permission to send to *printer* at the connection it has now.

    Change the printer's address or credential afterwards for a grant that no
    longer applies.
    """
    overrides.setdefault("printer_id", printer.id)
    overrides.setdefault("address", native_dispatch.connection_address(printer))
    overrides.setdefault(
        "connection_digest", native_dispatch.connection_digest(printer)
    )
    grant = save(session, PrinterDispatchGrant(**overrides))
    session.refresh(printer)
    return grant


def build_discovered_printer(
    session: Session,
    host: str = "192.168.1.40",
    *,
    provider: PrinterProvider = PrinterProvider.MOONRAKER,
    dismissed: bool = False,
    **overrides: Any,
) -> DiscoveredPrinter:
    """A printer seen on the network and not added.

    `dismissed` hides it the way the panel does; it stays listed as hidden.
    """
    reject_aliases(overrides, {"dismissed_at": "dismissed"})
    port = overrides.setdefault("port", 7125)
    overrides.setdefault("method", DiscoveryMethod.NETWORK_PROBE)
    overrides.setdefault("identity", f"{host}:{port}")
    overrides.setdefault("address", f"http://{host}:{port}")
    now = utcnow()
    overrides.setdefault("first_seen_at", now)
    overrides.setdefault("last_seen_at", now)
    return save(
        session,
        DiscoveredPrinter(
            provider=provider,
            host=host,
            dismissed_at=now if dismissed else None,
            **overrides,
        ),
    )


def build_octoprint_key_request(
    session: Session,
    owner: User,
    address: str = "http://192.168.1.41:5000",
    *,
    allowed: bool = False,
    expired: bool = False,
    **overrides: Any,
) -> OctoPrintKeyRequest:
    """A key somebody asked OctoPrint for in Add printer.

    `allowed` is the state after Allow was pressed there: the key has arrived.
    """
    reject_aliases(overrides, {"api_key": "allowed", "expires_at": "expired"})
    index = nth("octoprint_key_request")
    now = utcnow()
    overrides.setdefault("id", f"key-request-{index}")
    overrides.setdefault("app_token", f"app-token-{index}")
    overrides.setdefault("answered_at", now)
    return save(
        session,
        OctoPrintKeyRequest(
            owner_user_id=owner.id,
            address=address,
            api_key=f"granted-key-{index}" if allowed else None,
            expires_at=now + timedelta(minutes=-1 if expired else 5),
            **overrides,
        ),
    )


def build_printer_bed_label(
    session: Session,
    printer: Printer,
    *,
    token: str | None = None,
    photo_access: BedPhotoAccess = BedPhotoAccess.HIDDEN,
    **overrides: Any,
) -> PrinterBedLabel:
    """The label that works on *printer*. `token` is what its QR code carries."""
    reject_aliases(overrides, {"token_hash": "token"})
    token = token or f"bed-label-{nth('printer_bed_label')}"
    overrides.setdefault("created_by", None)
    overrides.setdefault("access", BedLabelAccess.LABEL)
    return save(
        session,
        PrinterBedLabel(
            printer_id=printer.id,
            token=token,
            token_hash=token_digest(token),
            photo_access=photo_access,
            **overrides,
        ),
    )


def build_printer_file(
    session: Session,
    printer: Printer,
    *,
    file: File | None = None,
    remote_filename: str | None = None,
    **overrides: Any,
) -> PrinterFile:
    """A file the printer reports having on its own storage.

    `file` links it to a library artifact; leaving it `None` is the real and
    interesting case of a file somebody put on the printer by SD card, which the
    library knows about but does not own.
    """
    overrides.setdefault("plate_index", None)
    index = nth("printer_file")
    if file is not None:
        overrides.setdefault("file_id", file.id)
        overrides.setdefault("sha256", file.sha256)
        overrides.setdefault("matched_by", "sha256")
    return save(
        session,
        PrinterFile(
            printer_id=printer.id,
            remote_filename=remote_filename or f"remote-{index}.gcode",
            **overrides,
        ),
    )


def build_history_sync(
    session: Session, printer: Printer, **overrides: Any
) -> PrinterHistorySync:
    """How far the history of *printer* was read: to its end just now, by default.

    That is what PrintStash has of a printer it keeps watching. Without the row the
    printer is one PrintStash has never read.
    """
    now = utcnow()
    for field in ("requested_at", "attempted_at", "synced_at"):
        overrides.setdefault(field, now)
    return save(session, PrinterHistorySync(printer_id=stored_id(printer), **overrides))


def _ask_to_start(state: PrintJobState, overrides: dict[str, Any]) -> None:
    overrides.setdefault("start_time_known", overrides.get("started_at") is not None)
    overrides.setdefault("finish_time_known", overrides.get("finished_at") is not None)
    if state in _ENDED and overrides.get("source", "vault") == "vault":
        overrides.setdefault("start_requested_at", utcnow())


def print_job_config(
    file: File | None = None,
    *,
    state: PrintJobState = PrintJobState.QUEUED,
    printer: Printer | None = None,
    **overrides: Any,
) -> PrintJob:
    """A `PrintJob` that is deliberately *not* saved.

    A handful of services take a job row and return a decision about it —
    filament usage to record, a notification to render — without touching the
    database. Giving those a session would invent persistence they do not use,
    while the row still has to be shaped the way a real one is.
    """
    _ask_to_start(state, overrides)
    if printer is not None:
        overrides.setdefault("printer_id", printer.id)
        overrides.setdefault("printer_name", printer.name)
    if file is not None:
        overrides.setdefault("file_id", file.id)
        overrides.setdefault("model_id", file.model_id)
        overrides.setdefault("remote_filename", file.original_filename)
    overrides.setdefault("plate_index", None)
    return PrintJob(state=state, **overrides)


def build_print_job(
    session: Session,
    file: File,
    *,
    printer: Printer | None = None,
    state: PrintJobState = PrintJobState.QUEUED,
    **overrides: Any,
) -> PrintJob:
    """A print job for *file*.

    `model_id` is derived from the artifact rather than asked for: a job whose
    model does not own its file is a state the app cannot produce, and a test that
    accidentally builds one gets confusing results from every read path that
    joins the two.

    One that ended was asked to start, so it counts as a print. Pass
    ``start_requested_at=None`` for a file that was only sent, or could not be.
    """
    _ask_to_start(state, overrides)
    if printer is not None:
        overrides.setdefault("printer_id", printer.id)
        overrides.setdefault("printer_name", printer.name)
    overrides.setdefault("plate_index", None)
    overrides.setdefault("remote_filename", file.original_filename)
    return save(
        session,
        PrintJob(
            file_id=file.id,
            model_id=file.model_id,
            state=state,
            **overrides,
        ),
    )


def build_printer_tool(
    session: Session,
    printer: Printer,
    *,
    tool_key: str = "tool0",
    nozzle_diameter_mm: float | None = 0.4,
    source: MaterialSource = MaterialSource.MANUAL,
    **overrides: Any,
) -> PrinterTool:
    """One extruder on *printer*, as the material state sees it.

    `observed_at` defaults to the printer's own `updated_at` because staleness is
    computed by comparing the two: a provider-reported row observed before the
    printer's last update reads as stale, and a test that left the field null
    gets "unknown" from every compatibility check without saying why.
    """
    overrides.setdefault("label", f"Tool {tool_key.removeprefix('tool')}")
    overrides.setdefault("observed_at", printer.updated_at)
    return save(
        session,
        PrinterTool(
            printer_id=printer.id,
            tool_key=tool_key,
            nozzle_diameter_mm=nozzle_diameter_mm,
            source=source,
            **overrides,
        ),
    )


def build_material_slot(
    session: Session,
    printer: Printer,
    *,
    slot_key: str = "slot0",
    material_type: str | None = "PLA",
    state: str = "loaded",
    source: MaterialSource = MaterialSource.MANUAL,
    **overrides: Any,
) -> PrinterMaterialSlot:
    """One filament position on *printer*, loaded with *material_type*.

    A slot with `state="loaded"` and no `material_type` is the "tracked but
    unresolved" shape — the spool id is known, what is on it is not — and the
    whole three-way verdict turns on it, so it is reachable by passing
    `material_type=None` rather than by omitting a field.
    """
    overrides.setdefault("label", slot_key)
    overrides.setdefault("observed_at", printer.updated_at)
    return save(
        session,
        PrinterMaterialSlot(
            printer_id=printer.id,
            slot_key=slot_key,
            material_type=material_type,
            state=state,
            source=source,
            **overrides,
        ),
    )


def build_material_requirement(
    session: Session,
    file: File,
    *,
    tool_index: int = 0,
    material_type: str = "PLA",
    color_hex: str | None = "#FF0000",
    **overrides: Any,
) -> ArtifactMaterialRequirement:
    """What *file* asks of one extruder.

    A multi-tool artifact carries one of these per `tool_index`, and the count is
    load-bearing: a printer that cannot map every required index to a loaded slot
    is `unknown`, not compatible, so a test asserting the multi-tool path needs
    two of these rather than one with two materials in it.
    """
    return save(
        session,
        ArtifactMaterialRequirement(
            file_id=file.id,
            tool_index=tool_index,
            material_type=material_type,
            color_hex=color_hex,
            **overrides,
        ),
    )


def build_printer_maintenance_window(
    session: Session, printer: Printer, **overrides: Any
) -> PrinterMaintenanceWindow:
    """A maintenance window owned by one printer."""
    overrides.setdefault("starts_at", utcnow())
    overrides.setdefault("ends_at", overrides["starts_at"] + timedelta(hours=1))
    return save(session, PrinterMaintenanceWindow(printer_id=printer.id, **overrides))


def build_printer_maintenance_log(
    session: Session, printer: Printer, **overrides: Any
) -> PrinterMaintenanceLog:
    """A printer-owned maintenance record."""
    overrides.setdefault("category", "service")
    overrides.setdefault("note", "Test maintenance")
    return save(session, PrinterMaintenanceLog(printer_id=printer.id, **overrides))


def build_notification_delivery(
    session: Session,
    channel: NotificationChannel,
    *,
    printer: Printer | None = None,
    **overrides: Any,
) -> NotificationDelivery:
    """A notification with its channel and optional printer reference."""
    overrides.setdefault("event_type", NotificationEventType.PRINT_COMPLETED)
    return save(
        session,
        NotificationDelivery(
            channel_id=channel.id,
            printer_id=printer.id if printer is not None else None,
            **overrides,
        ),
    )


def record_observation(
    session: Session, printer: Printer, snapshot: dict, *, active=None, received=None
) -> None:
    from app.modules.printing.observations import record

    assert printer.id is not None
    record(
        session,
        printer.id,
        snapshot,
        active,
        received=received or utcnow(),
        version=printer.edit_version,
        epoch=printer.edit_epoch,
    )
