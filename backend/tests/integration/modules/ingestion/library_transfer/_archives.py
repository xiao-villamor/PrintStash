"""Seeding a small library and altering its exported archive.

Shared by the tests of the library transfer modules. An archive has no edit in place, so
the rewriters copy every entry and change one document on the way.
"""

from __future__ import annotations

import hashlib
import json
import zipfile
from collections.abc import Callable
from pathlib import Path

from sqlmodel import Session, select

from app.db.models import (
    File,
    FileType,
    Metadata,
    Model,
    User,
)
from app.modules.ingestion.library_transfer import (
    provenance_sidecar,
)
from tests._env import use_local_storage
from tests.factories import (
    build_file,
    build_model,
)


def seed_library(db: Session, tmp_path: Path) -> tuple[User, Model, File]:
    use_local_storage(tmp_path)
    user = db.exec(select(User)).first()
    assert user is not None
    model = build_model(
        db, name="Calibration cube", slug="calibration-cube", hash="a" * 64
    )
    db.refresh(model)
    blob = tmp_path / "files" / "calibration-cube" / "v1" / "cube.stl"
    blob.parent.mkdir(parents=True)
    blob.write_bytes(b"solid cube\nendsolid cube\n")
    file_row = build_file(
        db,
        model,
        path=str(blob),
        filename="cube.stl",
        file_type=FileType.STL,
        size_bytes=blob.stat().st_size,
        sha256=hashlib.sha256(blob.read_bytes()).hexdigest(),
    )
    db.refresh(file_row)
    db.add(Metadata(file_id=file_row.id, bbox_x_mm=20, bbox_y_mm=20, bbox_z_mm=20))
    db.commit()
    return user, model, file_row


def rewrite_manifest(
    archive_path: Path, mutate, *, strip_provenance: bool = True
) -> Path:
    """Rewrite an archive's manifest.json via ``mutate(manifest_dict)`` in place.

    ``ZipFile`` has no in-place edit, so this reads every entry into a new
    zip, letting the caller change model identity (hash/slug) etc. without
    needing a genuinely separate target database — the identity change alone
    is what routes ``import_archive`` down the "model not found" branch.
    """
    rewritten = archive_path.with_suffix(".rewritten.zip")
    with (
        zipfile.ZipFile(archive_path) as src,
        zipfile.ZipFile(rewritten, "w", compression=zipfile.ZIP_DEFLATED) as dst,
    ):
        for info in src.infolist():
            data = src.read(info.filename)
            if info.filename == "manifest.json":
                manifest = json.loads(data)
                mutate(manifest)
                data = json.dumps(manifest).encode("utf-8")
            elif info.filename == "provenance.json" and strip_provenance:
                data = json.dumps(
                    {"format": provenance_sidecar.PROVENANCE_FORMAT, "models": []}
                ).encode("utf-8")
            dst.writestr(info, data)
    archive_path.unlink()
    rewritten.rename(archive_path)
    return archive_path


def rewrite_members(archive_path: Path, change: Callable[[str, bytes], bytes]) -> None:
    rewritten = archive_path.with_suffix(".rewritten.zip")
    with (
        zipfile.ZipFile(archive_path) as src,
        zipfile.ZipFile(rewritten, "w", compression=zipfile.ZIP_DEFLATED) as dst,
    ):
        for info in src.infolist():
            dst.writestr(info, change(info.filename, src.read(info)))
    rewritten.replace(archive_path)


def rewrite_sidecar(archive_path: Path, mutate) -> Path:
    def change(name: str, data: bytes) -> bytes:
        if name != "provenance.json":
            return data
        sidecar = json.loads(data)
        mutate(sidecar)
        return json.dumps(sidecar).encode("utf-8")

    rewrite_members(archive_path, change)
    return archive_path
