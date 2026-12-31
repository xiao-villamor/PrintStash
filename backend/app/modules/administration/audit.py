from __future__ import annotations

import json
from collections.abc import Hashable, Sequence
from contextvars import ContextVar
from datetime import datetime
from typing import Any, TypedDict, cast

from sqlalchemy import event, insert, inspect
from sqlalchemy.orm import QueryableAttribute
from sqlalchemy.orm import Session as SASession
from sqlmodel import SQLModel

from app.core.time import utcnow
from app.db.models import AuditLog

_actor_id_ctx: ContextVar[int | None] = ContextVar("audit_actor_id", default=None)
_ip_ctx: ContextVar[str | None] = ContextVar("audit_ip", default=None)
_installed = False


def set_audit_context(*, actor_id: int | None, ip: str | None) -> None:
    _actor_id_ctx.set(actor_id)
    _ip_ctx.set(ip)


def clear_audit_context() -> None:
    _actor_id_ctx.set(None)
    _ip_ctx.set(None)


def current_audit_context() -> tuple[int | None, str | None]:
    return _actor_id_ctx.get(), _ip_ctx.get()


_UNSET = object()

# Column names that must never appear in an audit diff, regardless of which
# table they belong to — printer/API credentials, password/token hashes, and
# opaque config blobs that embed secrets (e.g. NotificationChannel.config_json
# holds a Telegram bot token; see that model's docstring).
_REDACTED_FIELDS = {
    "api_key",
    "bambu_access_code",
    "prusalink_password",
    "prusalink_api_key",
    "elegoo_centauri_access_code",
    "octoprint_api_key",
    "flashforge_check_code",
    "duet_password",
    "raise3d_password",
    "password_secret",
    "hashed_password",
    "key_hash",
    "token_hash",
    "jwt_secret",
    "spoolman_api_key",
    "makerworld_token",
    "s3_secret_key",
    "s3_access_key",
    "backup_s3_secret_key",
    "backup_s3_access_key",
    "config_json",
    "access_token",
    "refresh_token",
    "credential_secret",
    "state_hash",
    "code_hash",
    "credential_hash",
}
_PROVENANCE_REDACTED_FIELDS = {
    "canonical_url",
    "source_item_id",
    "source_revision",
    "snapshot_json",
    "captured_value_json",
    "user_value_json",
    "source_file_id",
    "source_filename",
    "container_entry_path",
}
_REDACTED = "[redacted]"


def record(
    session: SASession,
    *,
    action: str,
    resource_type: str,
    resource_id: int | None = None,
    diff: dict[str, Any] | None = None,
    actor_id: Any = _UNSET,
    ip: Any = _UNSET,
) -> None:
    """Write one ``AuditLog`` row directly and commit it.

    For actions that don't go through the ORM ``after_flush`` hook — e.g.
    backup/restore, which mutate the filesystem and swap the database file
    rather than changing tracked rows. Defaults to the ambient actor/IP
    context set by the request middleware; pass ``actor_id``/``ip`` explicitly
    to override (e.g. after a restore, where the pre-restore actor id may not
    exist in the restored database).
    """
    resolved_actor = _actor_id_ctx.get() if actor_id is _UNSET else actor_id
    resolved_ip = _ip_ctx.get() if ip is _UNSET else ip
    session.add(
        AuditLog(
            actor_id=resolved_actor,
            action=action,
            resource_type=resource_type,
            resource_id=resource_id,
            diff_json=json.dumps(diff or {}, default=str),
            ip=resolved_ip,
        )
    )
    session.commit()


def _resource_id(obj: Any) -> int | None:
    val = getattr(obj, "id", None)
    return int(val) if isinstance(val, int) else None


class _Change(TypedDict):
    before: object
    after: object


class _Entry(TypedDict):
    actor_id: int | None
    action: str
    resource_type: str
    resource_id: int | None
    diff_json: str
    ip: str | None
    created_at: datetime


def _diff_for_obj(obj: Any) -> dict[str, _Change]:
    state = inspect(obj)
    out: dict[str, _Change] = {}
    unmodified = state.unmodified
    for attr in state.attrs:
        if attr.key in unmodified:
            continue
        hist = attr.history
        if not hist.has_changes():
            continue
        if attr.key in _REDACTED_FIELDS or (
            getattr(obj, "__tablename__", "")
            in {
                "model_provenance_sources",
                "model_provenance_fields",
                "provenance_captures",
                "artifact_provenance_links",
            }
            and attr.key in _PROVENANCE_REDACTED_FIELDS
        ):
            out[attr.key] = {"before": _REDACTED, "after": _REDACTED}
            continue
        out[attr.key] = {
            "before": hist.deleted[0] if hist.deleted else None,
            "after": hist.added[0] if hist.added else getattr(obj, attr.key, None),
        }
    return out


def _entry(
    action: str, resource_type: str, resource_id: int | None, diff: dict[str, _Change]
) -> _Entry:
    actor_id, ip = current_audit_context()
    return {
        "actor_id": actor_id,
        "action": action,
        "resource_type": resource_type,
        "resource_id": resource_id,
        "diff_json": json.dumps(diff, default=str),
        "ip": ip,
        "created_at": utcnow(),
    }


def _write_entries(session: SASession, entries: list[_Entry]) -> None:
    if entries:
        # The generated audit IDs are never consumed. Execute one batch in
        # the caller's transaction, including during the ORM after_flush hook.
        session.connection().execute(insert(AuditLog), entries)


def insert_audited_rows(
    session: SASession,
    rows: Sequence[SQLModel],
    correlation_key: Hashable,
    *,
    log_identity: bool = False,
) -> dict[Hashable, int]:
    """Insert one type of new row; the caller's key is unique within this batch.

    RETURNING order varies by dialect. Use the returned business key to tie
    each create diff to its database-assigned identity without reloading it.
    Returns that key-to-ID mapping so callers can stage dependent rows.
    ``log_identity`` puts the assigned ID in each diff, as an ORM insert does.
    """
    if not rows:
        return {}
    columns = cast(
        "tuple[QueryableAttribute[Hashable], ...]",
        correlation_key if isinstance(correlation_key, tuple) else (correlation_key,),
    )
    table = columns[0].parent.class_

    def key_for(values: tuple[Hashable, ...]) -> Hashable:
        return values[0] if len(values) == 1 else values

    identities: dict[Hashable, int] = {
        key_for(tuple(values)): identity
        for *values, identity in session.execute(
            insert(table)
            .returning(*columns, table.id)
            .execution_options(render_nulls=True),
            [row.model_dump(exclude={"id"}) for row in rows],
        ).all()
    }
    if len(identities) != len(rows):
        raise ValueError("bulk create requires distinct correlation keys")
    if _installed and not getattr(table, "__audit_exclude__", False):
        entries: list[_Entry] = []
        for row in rows:
            identity = identities[
                key_for(tuple(getattr(row, column.key) for column in columns))
            ]
            diff = _diff_for_obj(row)
            if log_identity:
                diff["id"] = {"before": None, "after": identity}
            entries.append(_entry("create", table.__tablename__, identity, diff))
        _write_entries(session, entries)
    return identities


def install_audit_listeners() -> None:
    global _installed
    if _installed:
        return

    @event.listens_for(SASession, "after_flush")
    def _after_flush(session: SASession, _ctx) -> None:
        entries: list[_Entry] = []
        for obj in session.new:
            if (
                isinstance(obj, AuditLog)
                or not hasattr(obj, "__tablename__")
                or getattr(type(obj), "__audit_exclude__", False)
            ):
                continue
            entries.append(
                _entry(
                    "create", obj.__tablename__, _resource_id(obj), _diff_for_obj(obj)
                )
            )
        for obj in session.dirty:
            if (
                isinstance(obj, AuditLog)
                or not hasattr(obj, "__tablename__")
                or getattr(type(obj), "__audit_exclude__", False)
            ):
                continue
            diff = _diff_for_obj(obj)
            if not diff:
                continue
            action = "update"
            if "deleted_at" in diff and diff["deleted_at"].get("after") is not None:
                action = "soft_delete"
            elif "deleted_at" in diff and diff["deleted_at"].get("after") is None:
                action = "restore"
            entries.append(_entry(action, obj.__tablename__, _resource_id(obj), diff))
        for obj in session.deleted:
            if (
                isinstance(obj, AuditLog)
                or not hasattr(obj, "__tablename__")
                or getattr(type(obj), "__audit_exclude__", False)
            ):
                continue
            entries.append(
                _entry("hard_delete", obj.__tablename__, _resource_id(obj), {})
            )
        _write_entries(session, entries)

    _installed = True
