"""Recognize a Library revision by the name its file has on a printer.

A name can carry the marker PrintStash adds to its uploads, repeat a stored
filename, or be the ``<stem>.gcode`` a slicer sends for the ``<stem>.gcode.3mf``
kept in the Library. Only the marker, checked against the digest, proves which
revision it is. The others are likely matches, so callers must refuse a name
that fits more than one.
"""

from __future__ import annotations

import re
from collections.abc import Collection, Sequence
from dataclasses import dataclass
from pathlib import PurePosixPath

from printstash_core.printers.history import SliceFacts
from sqlalchemy import NotNullable
from sqlalchemy import select as sa_select
from sqlmodel import Session, col

from app.db.integer_range import fits
from app.db.models import File, FileType
from app.db.scopes import live

_VAULT_MARKER_RE = re.compile(
    r"__vault-f(?P<file_id>\d+)-(?P<sha>[a-fA-F0-9]{8,64})(?=(?:\.gcode)?\.[^.]+$|$)",
    re.IGNORECASE,
)


@dataclass(frozen=True, slots=True)
class VaultMarker:
    """The revision a name claims to be; ``file_id`` is None beyond any stored ID.

    ``build_traceable_remote_filename`` appends the marker as the last segment,
    ``<stem>__vault-f<id>-<sha><ext>``. A sliced project can end in both of its
    extensions, ``.gcode.3mf``. Reading only that place keeps a lookalike
    earlier in a user's own stem from being consulted. The digest still decides.
    """

    file_id: int | None
    digest_prefix: str

    @classmethod
    def read(cls, remote_name: str) -> VaultMarker | None:
        found = _VAULT_MARKER_RE.search(basename(remote_name))
        if found is None:
            return None
        file_id = int(found["file_id"])
        return cls(file_id if fits(file_id) else None, found["sha"].lower())

    def names(self, digest: str) -> bool:
        return digest.lower().startswith(self.digest_prefix)


@dataclass(frozen=True, slots=True)
class LibraryRevision:
    file_id: int
    model_id: int
    filename: str
    size_bytes: int
    sliced: SliceFacts = SliceFacts()


def closest_slice(
    revisions: Sequence[LibraryRevision], sliced: SliceFacts
) -> LibraryRevision | None:
    """The revision that agrees most with the printed file, the last one on a tie."""
    return max(
        (row for row in reversed(revisions) if not sliced.contradicts(row.sliced)),
        key=lambda row: sliced.agreement(row.sliced),
        default=None,
    )


def basename(remote_name: str) -> str:
    return PurePosixPath(remote_name).name


def delivered_stem(remote_name: str) -> str:
    """The part of a delivery name before its marker, or the whole stem."""
    name = basename(remote_name)
    found = _VAULT_MARKER_RE.search(name)
    return name[: found.start()] if found is not None else PurePosixPath(name).stem


def delivered_suffix(remote_name: str) -> str:
    """The extension after a delivery name's marker, or the last one."""
    name = basename(remote_name)
    found = _VAULT_MARKER_RE.search(name)
    return name[found.end() :] if found is not None else PurePosixPath(name).suffix


def sliced_archive_name(remote_name: str) -> str | None:
    """The sliced archive a plain G-code name may have been extracted from."""
    name = basename(remote_name)
    return f"{name}.3mf" if name.lower().endswith(".gcode") else None


def marked_revisions(
    session: Session, remote_names: Collection[str]
) -> dict[str, LibraryRevision | None]:
    """The live revision behind each marked name, or None if the marker is unproven.

    A name without a marker is absent from the result.
    """
    markers = {
        name: marker
        for name in remote_names
        if (marker := VaultMarker.read(name)) is not None
    }
    ids = {marker.file_id for marker in markers.values() if marker.file_id is not None}
    if not ids:
        return dict.fromkeys(markers)
    stored = {
        file_id: (LibraryRevision(file_id, model_id, filename, size), digest)
        for file_id, model_id, filename, size, digest in session.execute(
            sa_select(
                NotNullable(col(File.id)),
                col(File.model_id),
                col(File.original_filename),
                col(File.size_bytes),
                col(File.sha256),
            ).where(
                col(File.id).in_(ids), col(File.file_type) == FileType.GCODE, live(File)
            )
        )
    }
    revisions: dict[str, LibraryRevision | None] = {}
    for name, marker in markers.items():
        known = None if marker.file_id is None else stored.get(marker.file_id)
        revisions[name] = (
            known[0] if known is not None and marker.names(known[1]) else None
        )
    return revisions
