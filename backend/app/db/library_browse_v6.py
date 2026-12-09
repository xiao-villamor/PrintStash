"""Printer telemetry stays out of the browse revision, contract v6.

Library contract v1 advances ``revision`` on every UPDATE of the printing and
identity tables a listing joins. Their live bookkeeping rewrote those rows
without changing any listing:

* a printer heartbeat writes ``status``, ``last_seen_at`` and ``last_error``
  every status interval (about 30 s), even when nothing changed;
* a printer file sync marks each present file seen again;
* an active print writes its progress, layer and running material counters;
* an OIDC sign-in touches the user's ``updated_at``.

Each such write told every open library view that its pages were stale, so the
view re-read every loaded page while the reader was scrolling. v6 replaces only
those four tables' UPDATE triggers: an update advances ``revision`` when it
changes a watched column, and inserts and deletes keep their v1 triggers. The
columns a listing reads (a printer's name and deletion, a file's presence on a
printer, a job's state, finish time, duration and cost) stay watched, and so
does every other column not listed as telemetry. Like v1, this module is a
historical contract: add a new version instead of changing installed DDL after
release.

The column lists are frozen. ``tests/repo`` fails when a column is added to one
of these tables without being placed in one of them.
"""

from __future__ import annotations

from sqlalchemy import DDL, Connection, event, inspect, text
from sqlalchemy.engine.mock import MockConnection
from sqlmodel import SQLModel

# Imported for its after_create listener, which must run before this one's.
from app.db import library_contracts_v1  # noqa: F401

# Rewritten by status polling, file sync, print progress or sign-in, and read by
# no listing.
TELEMETRY_FIELDS = {
    "printers": ("status", "last_seen_at", "last_error", "updated_at"),
    "printer_files": ("last_seen_at", "updated_at"),
    "print_jobs": (
        "progress",
        "external_current_layer",
        "external_total_layers",
        "filament_used_mm",
        "filament_used_g",
        "energy_kwh",
        "production_cost",
        "dispatch_claimed_at",
        "dispatch_attempts",
        "updated_at",
    ),
    "users": ("updated_at",),
}
# Every other column of those tables, frozen at v6.
WATCHED_FIELDS = {
    "printers": (
        "id",
        "edit_version",
        "name",
        "provider",
        "moonraker_url",
        "api_key",
        "provider_variant",
        "bambu_host",
        "bambu_serial",
        "bambu_access_code",
        "prusalink_url",
        "prusalink_auth_mode",
        "prusalink_username",
        "prusalink_password",
        "prusalink_api_key",
        "elegoo_centauri_host",
        "elegoo_centauri_access_code",
        "elegoo_centauri_mainboard_id",
        "octoprint_url",
        "octoprint_api_key",
        "model_name",
        "detected_model",
        "cost_profile_id",
        "notes",
        "group",
        "is_default",
        "drain_mode",
        "drain_reason",
        "drain_updated_at",
        "provider_material_sync_enabled",
        "operator_release_required",
        "deleted_at",
        "deleted_by",
        "created_by",
        "updated_by",
        "created_at",
    ),
    "printer_files": (
        "id",
        "printer_id",
        "file_id",
        "plate_index",
        "remote_filename",
        "size_bytes",
        "sha256",
        "matched_by",
        "modified_at",
        "missing_since",
        "created_at",
    ),
    "print_jobs": (
        "id",
        "printer_id",
        "printer_name",
        "file_id",
        "model_id",
        "batch_id",
        "copy_index",
        "remote_filename",
        "state",
        "error",
        "routing_strategy",
        "queue_position",
        "priority",
        "target_group",
        "compatibility_policy",
        "material_override_by",
        "material_override_at",
        "operator_gate_state",
        "operator_decided_by",
        "operator_decided_at",
        "provider_job_id",
        "provider_started_at",
        "blocked_reason",
        "retryable",
        "requested_by",
        "enqueue_request_key",
        "enqueue_request_fingerprint",
        "source",
        "external_display_name",
        "external_task_id",
        "external_subtask_id",
        "external_project_id",
        "external_profile_id",
        "external_gcode_file",
        "external_plate_index",
        "plate_index",
        "external_nozzle_diameter",
        "artifact_evidence",
        "artifact_capture_error",
        "artifact_capture_error_code",
        "artifact_capture_error_message",
        "dedupe_absorbed_at",
        "dedupe_survivor_id",
        "actual_duration_s",
        "cost",
        "filament_g_effective",
        "production_rates",
        "spool_id",
        "spool_name",
        "spool_filament_id",
        "deleted_at",
        "deleted_by",
        "created_by",
        "updated_by",
        "started_at",
        "finished_at",
        "created_at",
    ),
    "users": (
        "id",
        "username",
        "email",
        "hashed_password",
        "is_superuser",
        "is_active",
        "auth_version",
        "oidc_issuer",
        "oidc_subject",
        "oidc_managed",
        "deleted_at",
        "deleted_by",
        "created_at",
    ),
}

# PostgreSQL's json type has no equality operator, so a watched json column is
# compared by its text: any rewrite of the value counts as a change. Frozen at v6.
PG_TEXT_COMPARED = {"print_jobs": frozenset({"production_rates"})}

# One SQLite trigger and one PostgreSQL trigger only v6 creates.
MARKER = "ps_browse_printers_update_v6"
PG_MARKER = "ps_browse_v6"

_SQLITE_BUMP = (
    "INSERT INTO library_revision (id,epoch,revision) VALUES (1,lower(hex(randomblob(16))),1) "
    "ON CONFLICT (id) DO UPDATE SET revision = revision + 1;"
)


def _execute(connection: Connection | MockConnection, statement: str) -> None:
    connection.execute(DDL(statement))


def _dialect(connection: Connection | MockConnection) -> str:
    dialect = connection.dialect.name
    if dialect not in {"sqlite", "postgresql"}:
        raise ValueError("library_contract_dialect_unsupported")
    return dialect


def _changed(
    fields: tuple[str, ...],
    operator: str,
    quote,
    as_text: frozenset[str] = frozenset(),
) -> str:
    def value(row: str, field: str) -> str:
        column = f"{row}.{quote(field)}"
        return f"{column}::text" if field in as_text else column

    return " OR ".join(
        f"{value('NEW', field)} {operator} {value('OLD', field)}" for field in fields
    )


def install(connection: Connection | MockConnection) -> None:
    """Replace v1's UPDATE triggers with ones that ignore telemetry columns."""
    quote = connection.dialect.identifier_preparer.quote
    if _dialect(connection) == "postgresql":
        for table, fields in WATCHED_FIELDS.items():
            # v1 is one statement trigger for all three actions; keep it for the
            # two that change a listing's rows and add a row trigger for UPDATE.
            _execute(connection, f"DROP TRIGGER IF EXISTS ps_browse_v1 ON {table}")
            _execute(
                connection,
                f"CREATE TRIGGER ps_browse_v1 AFTER INSERT OR DELETE ON {table} "
                f"FOR EACH STATEMENT EXECUTE FUNCTION ps_browse_{table}_v1()",
            )
            _execute(connection, f"DROP TRIGGER IF EXISTS {PG_MARKER} ON {table}")
            as_text = PG_TEXT_COMPARED.get(table, frozenset())
            _execute(
                connection,
                f"CREATE TRIGGER {PG_MARKER} AFTER UPDATE ON {table} FOR EACH ROW "
                f"WHEN ({_changed(fields, 'IS DISTINCT FROM', quote, as_text)}) "
                f"EXECUTE FUNCTION ps_browse_{table}_v1()",
            )
        return
    for table, fields in WATCHED_FIELDS.items():
        _execute(connection, f"DROP TRIGGER IF EXISTS ps_browse_{table}_update_v1")
        _execute(
            connection,
            f"""CREATE TRIGGER IF NOT EXISTS ps_browse_{table}_update_v6 AFTER UPDATE ON {table}
                WHEN {_changed(fields, "IS NOT", quote)}
                BEGIN
                    {_SQLITE_BUMP}
                END""",
        )


def uninstall(connection: Connection | MockConnection) -> None:
    """Put v1's UPDATE browse triggers back."""
    if _dialect(connection) == "postgresql":
        for table in WATCHED_FIELDS:
            _execute(connection, f"DROP TRIGGER IF EXISTS {PG_MARKER} ON {table}")
            _execute(connection, f"DROP TRIGGER IF EXISTS ps_browse_v1 ON {table}")
            _execute(
                connection,
                f"CREATE TRIGGER ps_browse_v1 AFTER INSERT OR UPDATE OR DELETE ON {table} "
                f"FOR EACH STATEMENT EXECUTE FUNCTION ps_browse_{table}_v1()",
            )
        return
    for table in WATCHED_FIELDS:
        _execute(connection, f"DROP TRIGGER IF EXISTS ps_browse_{table}_update_v6")
        _execute(
            connection,
            f"""CREATE TRIGGER IF NOT EXISTS ps_browse_{table}_update_v1 AFTER UPDATE ON {table}
                BEGIN
                    {_SQLITE_BUMP}
                END""",
        )


def installed(connection: Connection) -> bool:
    if _dialect(connection) == "postgresql":
        statement = (
            "SELECT 1 FROM pg_trigger WHERE tgname=:name "
            "AND tgrelid=to_regclass('printers')"
        )
        name = PG_MARKER
    else:
        statement = "SELECT 1 FROM sqlite_master WHERE type='trigger' AND name=:name"
        name = MARKER
    return connection.execute(text(statement), {"name": name}).first() is not None


def _fresh_contract(metadata, connection: Connection, **_kwargs) -> None:
    # Registered after v1's listener (this module imports v1), so v1's
    # triggers exist to be replaced.
    if (
        isinstance(connection, Connection)
        and "library_revision" in inspect(connection).get_table_names()
    ):
        install(connection)


event.listen(SQLModel.metadata, "after_create", _fresh_contract)
