"""Sync and correlate remote printer G-code inventory."""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
from itertools import batched
from pathlib import PurePosixPath

from printstash_core.printers import ProviderError
from sqlalchemy import Select, func
from sqlmodel import Session, col, select

from app.core.errors import ErrorKind, OperationError
from app.core.time import utcnow
from app.db.integer_range import MAX_INTEGER, fits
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


def _reported_value(raw: Mapping[str, object], *fields: str) -> object:
    for field in fields:
        if (value := raw.get(field)) is not None:
            return value
    return None


def _remote_name(raw: Mapping[str, object]) -> str | None:
    value = _reported_value(raw, "path", "filename", "name")
    if not isinstance(value, str) or not value:
        return None
    return value.strip().lstrip("/")


def _remote_size(raw: Mapping[str, object]) -> int | None:
    value = _reported_value(raw, "size", "size_bytes")
    if isinstance(value, bool) or not isinstance(value, (str, int, float)):
        return None
    if isinstance(value, float) and not value.is_integer():
        return None
    try:
        return int(value)
    except ValueError:
        return None


def _remote_modified(raw: Mapping[str, object]) -> datetime | None:
    value = _reported_value(raw, "modified", "modified_at")
    if isinstance(value, bool) or not isinstance(value, (str, int, float)):
        return None
    try:
        # Moonraker reports a UTC Unix timestamp. Pin the tz so we don't get a
        # server-local naive time (off by the host's UTC offset), matching the
        # aware-UTC convention used everywhere else.
        return datetime.fromtimestamp(float(value), tz=timezone.utc)
    except ValueError, OSError, OverflowError:
        return None


@dataclass(frozen=True, slots=True)
class _ReportedFile:
    name: str
    size: int | None
    digest: str | None
    modified: datetime | None


def _read_inventory(remote_files: object, *, max_size: int) -> dict[str, _ReportedFile]:
    """Validate the complete listing before absence can retire a stored file."""
    invalid = "provider_invalid_response"
    if not isinstance(remote_files, Sequence) or isinstance(remote_files, (str, bytes)):
        raise ProviderError(invalid, code=invalid)
    inventory: dict[str, _ReportedFile] = {}
    for raw in remote_files:
        if not isinstance(raw, Mapping):
            raise ProviderError(invalid, code=invalid)
        name = _remote_name(raw)
        digest = _reported_value(raw, "sha256", "hash")
        size = _remote_size(raw)
        modified = _remote_modified(raw)
        if (
            not name
            or not name.strip()
            or len(name) > 4096
            or "\0" in name
            or (size is None and _reported_value(raw, "size", "size_bytes") is not None)
            or (
                modified is None
                and _reported_value(raw, "modified", "modified_at") is not None
            )
            or (size is not None and not 0 <= size <= max_size)
            or (
                digest is not None
                and (not isinstance(digest, str) or len(digest) > 64 or "\0" in digest)
            )
        ):
            raise ProviderError(invalid, code=invalid)
        report = _ReportedFile(name, size, digest, modified)
        if inventory.setdefault(name, report) != report:
            raise ProviderError(invalid, code=invalid)
    return inventory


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
        session.exec(
            select(candidates.c.key, candidates.c.file_id).where(
                candidates.c.position == 1
            )
        ).all()
    )


def _marker_matches_digest(marker: re.Match[str], digest: str) -> bool:
    return digest.lower().startswith(marker.group("sha").lower())


def _marker_id(marker: re.Match[str]) -> int | None:
    value = int(marker.group("file_id"))
    return value if fits(value) else None


def confirmed_revision_id(session: Session, remote: PrinterFile) -> int | None:
    if remote.matched_by in {"upload_history", "vault_marker"}:
        if remote.file_id is None:
            raise OperationError("file_not_found", kind=ErrorKind.NOT_FOUND)
        return remote.file_id
    if remote.matched_by != "vault_marker_mismatch":
        return None

    marker = _VAULT_MARKER_RE.search(PurePosixPath(remote.remote_filename).name)
    if marker is None or (file_id := _marker_id(marker)) is None:
        return None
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
        ids = {
            value
            for marker in markers.values()
            if (value := _marker_id(marker)) is not None
        }
        digests = dict(
            session.exec(
                select(col(File.id), col(File.sha256)).where(
                    col(File.id).in_(ids), File.file_type == FileType.GCODE, live(File)
                )
            ).all()
        )
        for key, marker in markers.items():
            file_id = _marker_id(marker)
            digest = digests.get(file_id) if file_id is not None else None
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
    remote_files: Sequence[Mapping[str, object]],
) -> list[PrinterFile]:
    max_size = (
        2**31 - 1 if session.get_bind().dialect.name == "postgresql" else MAX_INTEGER
    )
    inventory = _read_inventory(remote_files, max_size=max_size)
    _lock_inventory(session, printer_id)
    existing = session.exec(
        select(PrinterFile).where(PrinterFile.printer_id == printer_id)
    ).all()
    by_name: dict[str, PrinterFile] = {}
    for row in existing:
        by_name.setdefault(row.remote_filename, row)
    added: list[PrinterFile] = []
    for batch in batched(inventory.values(), 256, strict=False):
        matches = _inventory_matches(
            session, printer_id, [(file.name, file.size) for file in batch]
        )
        for file in batch:
            name, size = file.name, file.size
            row = by_name.get(name)
            if row is None:
                row = PrinterFile(printer_id=printer_id, remote_filename=name)
                added.append(row)
            file_id, matched_by = matches.get((name, size), (None, "external"))
            _update_inventory_row(
                row,
                file_id,
                matched_by,
                size,
                file.digest,
                file.modified,
                refresh=True,
            )

    insert_audited_rows(session, added, PrinterFile.remote_filename)
    now = utcnow()
    for row in existing:
        if row.remote_filename in inventory:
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
            .order_by(col(PrinterFile.remote_filename).asc())
        ).all()
    )


def list_printer_files(session: Session, *, printer_id: int) -> list[PrinterFile]:
    return list(
        session.exec(
            select(PrinterFile)
            .where(
                PrinterFile.printer_id == printer_id,
                col(PrinterFile.missing_since).is_(None),
            )
            .order_by(col(PrinterFile.remote_filename).asc())
        ).all()
    )
