"""Sync and correlate remote printer G-code inventory."""

from __future__ import annotations

import re
from datetime import datetime, timezone
from itertools import batched
from pathlib import PurePosixPath
from typing import Any

from sqlalchemy import Select, func
from sqlmodel import Session, col, select

from app.core.errors import ErrorKind, OperationError
from app.core.time import utcnow
from app.db.models import File, FileType, Printer, PrinterFile, PrintJob
from app.db.scopes import live
from app.db.transactions import begin_write
from app.modules.administration.audit import insert_audited_rows

# The vault marker is appended by build_traceable_remote_filename as the LAST
# "__"-delimited segment, right before the extension:
#   <stem>__vault-f<id>-<sha><ext>
# Anchoring the match to the end (optionally followed by a single extension)
# means a decoy "vault-f..." embedded earlier in a user-chosen stem can't be
# matched ahead of the genuine trailing marker. The sha check in
# The digest prefix remains the authority, but this stops the wrong file id
# from ever being consulted.
_VAULT_MARKER_RE = re.compile(
    r"__vault-f(?P<file_id>\d+)-(?P<sha>[a-fA-F0-9]{8,64})(?=\.[^.]+$|$)",
    re.IGNORECASE,
)


def _remote_name(raw: dict[str, Any]) -> str | None:
    value = raw.get("path") or raw.get("filename") or raw.get("name")
    if not value:
        return None
    return str(value).strip().lstrip("/")


def _remote_size(raw: dict[str, Any]) -> int | None:
    value = raw.get("size") if raw.get("size") is not None else raw.get("size_bytes")
    try:
        return int(value) if value is not None else None
    except TypeError, ValueError:
        return None


def _remote_modified(raw: dict[str, Any]) -> datetime | None:
    value = raw.get("modified") or raw.get("modified_at")
    if value is None:
        return None
    try:
        # Moonraker reports a UTC Unix timestamp. Pin the tz so we don't get a
        # server-local naive time (off by the host's UTC offset), matching the
        # aware-UTC convention used everywhere else.
        return datetime.fromtimestamp(float(value), tz=timezone.utc)
    except TypeError, ValueError, OSError:
        return None


def build_traceable_remote_filename(
    file: File, *, plate_index: int | None = None, native_project: bool = False
) -> str:
    """Return the delivery filename with its Vault revision and selected plate."""
    filename = PurePosixPath(file.original_filename)
    recognized_suffixes = {".gcode", ".bgcode", ".g", ".gco"}
    extension_only_suffix = "." + filename.name.lstrip(".")
    if (
        filename.name.startswith(".")
        and extension_only_suffix.lower() in recognized_suffixes
    ):
        # A recognized extension with no named stem uses the display fallback,
        # independently of pathlib's treatment of leading dots.
        suffix = extension_only_suffix
        stem = "print"
    else:
        suffix = filename.suffix
        if suffix.lower() not in recognized_suffixes:
            suffix = ".gcode"
        stem = filename.stem or "print"
    if native_project:
        suffix = ".3mf"
    safe_stem = re.sub(r"[^A-Za-z0-9._-]+", "-", stem).strip(".-_") or "print"
    plate_suffix = f"-plate-{plate_index}" if plate_index is not None else ""
    marker = f"vault-f{file.id}-{file.sha256[:12]}"
    max_stem_len = max(1, 512 - len(marker) - len(suffix) - len(plate_suffix) - 2)
    return f"{safe_stem[:max_stem_len]}{plate_suffix}__{marker}{suffix}"


def _latest_per_key(session: Session, ranked: Select) -> dict:
    candidates = ranked.subquery()
    return dict(
        session.execute(
            select(candidates.c.key, candidates.c.file_id).where(
                candidates.c.position == 1
            )
        ).all()
    )


def _marker_matches_digest(marker: re.Match[str], digest: str) -> bool:
    return digest.lower().startswith(marker.group("sha").lower())


def confirmed_revision_id(session: Session, remote: PrinterFile) -> int | None:
    if remote.matched_by in {"upload_history", "vault_marker"}:
        if remote.file_id is None:
            raise OperationError("file_not_found", kind=ErrorKind.NOT_FOUND)
        return remote.file_id
    if remote.matched_by != "vault_marker_mismatch":
        return None

    marker = _VAULT_MARKER_RE.search(PurePosixPath(remote.remote_filename).name)
    if marker is None:
        return None
    file_id = int(marker.group("file_id"))
    revision = session.get(File, file_id)
    if (
        revision is None
        or revision.file_type != FileType.GCODE
        or not _marker_matches_digest(marker, revision.sha256)
    ):
        return None
    return file_id


def _inventory_matches(
    session: Session, printer_id: int, reports: list[tuple[str, int | None]]
) -> dict[tuple[str, int | None], tuple[int | None, str]]:
    """Apply the matching ladder in order, querying only keys still unresolved."""
    matches: dict[tuple[str, int | None], tuple[int | None, str]] = {}
    markers = {
        key: marker
        for key in reports
        if (marker := _VAULT_MARKER_RE.search(PurePosixPath(key[0]).name))
    }
    if markers:
        ids = {int(m.group("file_id")) for m in markers.values()}
        digests = dict(
            session.exec(
                select(col(File.id), col(File.sha256)).where(
                    col(File.id).in_(ids), File.file_type == FileType.GCODE, live(File)
                )
            ).all()
        )
        for key, marker in markers.items():
            file_id = int(marker.group("file_id"))
            digest = digests.get(file_id)
            matches[key] = (
                (file_id, "vault_marker")
                if digest and _marker_matches_digest(marker, digest)
                else (None, "vault_marker_mismatch")
            )

    remaining = set(reports).difference(matches)
    if remaining:
        name = col(PrintJob.remote_filename)
        history = _latest_per_key(
            session,
            select(
                name.label("key"),
                col(PrintJob.file_id).label("file_id"),
                func.row_number()
                .over(
                    partition_by=name,
                    order_by=(col(PrintJob.created_at).desc(), col(PrintJob.id)),
                )
                .label("position"),
            ).where(
                PrintJob.printer_id == printer_id,
                PrintJob.source == "vault",
                name.in_({key[0] for key in remaining}),
            ),
        )
        matches.update(
            {
                key: (history[key[0]], "upload_history")
                for key in remaining
                if key[0] in history
            }
        )

    for reason, column in (
        ("filename", col(File.original_filename)),
        ("size", col(File.size_bytes)),
    ):
        keys = {
            key: PurePosixPath(key[0]).name if reason == "filename" else key[1]
            for key in set(reports).difference(matches)
        }
        values = {value for value in keys.values() if value is not None}
        if values:
            found = _latest_per_key(
                session,
                select(
                    column.label("key"),
                    col(File.id).label("file_id"),
                    func.row_number()
                    .over(
                        partition_by=column,
                        order_by=(col(File.uploaded_at).desc(), col(File.id)),
                    )
                    .label("position"),
                ).where(
                    File.file_type == FileType.GCODE, live(File), column.in_(values)
                ),
            )
            matches.update(
                {
                    key: (found[value], reason)
                    for key, value in keys.items()
                    if value in found
                }
            )
    return matches


def _lock_inventory(session: Session, printer_id: int) -> None:
    begin_write(session, immediate=True)
    session.exec(
        select(col(Printer.id)).where(Printer.id == printer_id).with_for_update()
    ).one()


def _update_inventory_row(
    row: PrinterFile,
    file_id: int | None,
    matched_by: str,
    size_bytes: int | None,
    sha256: str | None,
    modified_at: datetime | None,
    *,
    refresh: bool,
    plate_index: int | None = None,
) -> None:
    if refresh:
        # Keep a known plate only while the same Artifact is still on the printer.
        if (
            row.file_id != file_id
            or row.missing_since is not None
            or (
                size_bytes is not None
                and row.size_bytes is not None
                and size_bytes != row.size_bytes
            )
            or (sha256 and row.sha256 and sha256 != row.sha256)
        ):
            row.plate_index = None
    else:
        row.plate_index = plate_index
    row.file_id = file_id
    row.size_bytes = size_bytes
    row.sha256 = sha256
    row.matched_by = matched_by
    row.modified_at = modified_at
    row.last_seen_at = row.updated_at = utcnow()
    row.missing_since = None


def upsert_printer_file(
    session: Session,
    *,
    printer_id: int,
    remote_filename: str,
    file_id: int | None = None,
    size_bytes: int | None = None,
    sha256: str | None = None,
    matched_by: str | None = None,
    modified_at: datetime | None = None,
    plate_index: int | None = None,
) -> PrinterFile:
    _lock_inventory(session, printer_id)
    row = session.exec(
        select(PrinterFile).where(
            PrinterFile.printer_id == printer_id,
            PrinterFile.remote_filename == remote_filename,
        )
    ).first()
    if row is None:
        row = PrinterFile(printer_id=printer_id, remote_filename=remote_filename)

    refresh = file_id is None and matched_by is None
    if refresh:
        key = (remote_filename, size_bytes)
        file_id, matched_by = _inventory_matches(session, printer_id, [key]).get(
            key, (None, "external")
        )
    _update_inventory_row(
        row,
        file_id,
        matched_by or ("upload_history" if file_id else "external"),
        size_bytes,
        sha256,
        modified_at,
        refresh=refresh,
        plate_index=plate_index,
    )
    session.add(row)
    session.commit()
    session.refresh(row)
    return row


def sync_printer_files(
    session: Session,
    *,
    printer_id: int,
    remote_files: list[dict[str, Any]],
) -> list[PrinterFile]:
    _lock_inventory(session, printer_id)
    existing = session.exec(
        select(PrinterFile).where(PrinterFile.printer_id == printer_id)
    ).all()
    by_name: dict[str, PrinterFile] = {}
    for row in existing:
        by_name.setdefault(row.remote_filename, row)
    seen: set[str] = set()
    added: list[PrinterFile] = []
    for batch in batched(remote_files, 256, strict=False):
        reported = [
            ((name, _remote_size(raw)), raw)
            for raw in batch
            if (name := _remote_name(raw))
        ]
        matches = _inventory_matches(session, printer_id, [key for key, _ in reported])
        for key, raw in reported:
            name, size = key
            row = by_name.get(name)
            if row is None:
                row = PrinterFile(printer_id=printer_id, remote_filename=name)
                by_name[name] = row
                added.append(row)
            file_id, matched_by = matches.get(key, (None, "external"))
            _update_inventory_row(
                row,
                file_id,
                matched_by,
                size,
                raw.get("sha256") or raw.get("hash"),
                _remote_modified(raw),
                refresh=True,
            )
            seen.add(name)

    insert_audited_rows(session, added, PrinterFile.remote_filename)
    now = utcnow()
    for row in existing:
        if row.remote_filename in seen:
            continue
        if row.file_id is not None:
            # Vault-linked revisions are kept and flagged so the disappearance
            # of a known print stays visible in history.
            if row.missing_since is None:
                row.missing_since = now
                row.updated_at = now
                session.add(row)
        else:
            # External/unmatched files that vanish carry no history worth
            # keeping, so drop them outright.
            session.delete(row)
    session.commit()
    return list(
        session.exec(
            select(PrinterFile)
            .where(PrinterFile.printer_id == printer_id)
            .order_by(PrinterFile.remote_filename.asc())  # type: ignore[attr-defined]
        ).all()
    )


def list_printer_files(session: Session, *, printer_id: int) -> list[PrinterFile]:
    return list(
        session.exec(
            select(PrinterFile)
            .where(
                PrinterFile.printer_id == printer_id,
                PrinterFile.missing_since.is_(None),  # type: ignore[union-attr]
            )
            .order_by(PrinterFile.remote_filename.asc())  # type: ignore[attr-defined]
        ).all()
    )
