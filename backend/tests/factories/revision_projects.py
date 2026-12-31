"""Builders for the slicer project kept with a sliced Revision.

`build_revision_project` writes only the record, for readers that count or list;
`build_stored_revision_project` also owns readable bytes behind it.
"""

from __future__ import annotations

import hashlib
import io
import zipfile
from typing import Any

from sqlmodel import Session

from app.db.models import File, RevisionProject
from app.modules.storage.storage_backend.contracts import StorageBackend
from tests.factories._support import save, unique_hash
from tests.factories.storage import store_owned_bytes


def project_bytes(note: str = "plate") -> bytes:
    """A small 3MF package, as a slicer saves its project.

    Equal notes give equal bytes: a ZIP entry carries its date.
    """
    parts = {
        "[Content_Types].xml": "<Types/>",
        "_rels/.rels": "<Relationships/>",
        "3D/3dmodel.model": "<model/>",
        "Metadata/project_settings.config": note,
    }
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, "w") as archive:
        for name, content in parts.items():
            entry = zipfile.ZipInfo(name, date_time=(2020, 1, 1, 0, 0, 0))
            archive.writestr(entry, content)
    return stream.getvalue()


def build_revision_project(
    session: Session, revision: File, **overrides: Any
) -> RevisionProject:
    digest = unique_hash("revision-project")
    overrides.setdefault("filename", f"{digest[-32:]}.3mf")
    overrides.setdefault("size_bytes", 128)
    overrides.setdefault("sha256", digest)
    return save(session, RevisionProject(file_id=revision.id, **overrides))


def build_stored_revision_project(
    session: Session,
    backend: StorageBackend,
    revision: File,
    *,
    data: bytes | None = None,
    **overrides: Any,
) -> RevisionProject:
    content = project_bytes() if data is None else data
    project = build_revision_project(
        session,
        revision,
        size_bytes=len(content),
        sha256=hashlib.sha256(content).hexdigest(),
        **overrides,
    )
    store_owned_bytes(
        session,
        backend,
        backend.revision_project_key(project.file_id, project.filename),
        content,
        object_kind="revision_project",
    )
    return project
