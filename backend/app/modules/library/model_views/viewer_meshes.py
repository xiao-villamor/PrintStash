"""Versioned references to the compact meshes the 3D viewer downloads.

A ready viewer mesh is an immutable stored object whose key names its recipe
and attempt, so the key's hash versions the URL. The browser keeps a versioned
URL without revalidation; a re-derived mesh gets a new URL.
"""

from __future__ import annotations

import hashlib

from sqlmodel import Session, col, select

from app.db.models import ArtifactDerivative, DerivativeKind, DerivativeState, File
from app.db.scopes import live
from app.modules.derivatives.kinds import VIEWER_MESH_RECIPE


def viewer_mesh_version(storage_key: str) -> str:
    return hashlib.sha256(storage_key.encode()).hexdigest()[:12]


def viewer_mesh_versions(session: Session, model_id: int) -> dict[int, str]:
    """The version of the ready viewer mesh of each live Artifact of one Model."""
    rows = session.exec(
        select(ArtifactDerivative.file_id, ArtifactDerivative.storage_key)
        .join(File, col(File.id) == ArtifactDerivative.file_id)
        .where(
            File.model_id == model_id,
            live(File),
            ArtifactDerivative.kind == DerivativeKind.VIEWER_MESH,
            ArtifactDerivative.recipe_version == VIEWER_MESH_RECIPE,
            ArtifactDerivative.state == DerivativeState.READY,
        )
    ).all()
    versions: dict[int, str] = {}
    for file_id, storage_key in rows:
        if storage_key is None:
            raise RuntimeError("ready_viewer_mesh_without_storage_key")
        versions[file_id] = viewer_mesh_version(storage_key)
    return versions


def viewer_mesh_urls(
    session: Session, model_id: int, *, root: str = "/api/v1"
) -> dict[int, str]:
    """The ready viewer mesh of each live Artifact of one Model, in one read.

    ``root`` is the API path the reader uses, such as a share link's.
    """
    return {
        file_id: f"{root}/files/{file_id}/viewer-mesh?v={version}"
        for file_id, version in viewer_mesh_versions(session, model_id).items()
    }
