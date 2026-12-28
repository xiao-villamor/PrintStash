"""Builders for the camera photos kept with a print attempt.

A photo row and its bytes are published together, so a test that reads, copies
or deletes the image needs both. `build_print_photo` writes only the row, for
the readers that count and page; `build_stored_print_photo` also owns the bytes.
"""

from __future__ import annotations

import hashlib
import io
from typing import Any

from PIL import Image
from sqlmodel import Session

from app.core.time import utcnow
from app.db.models import PrintJob, PrintPhoto, PrintPhotoKind, PrintPhotoType
from app.modules.storage.storage_backend.contracts import StorageBackend
from tests.factories._support import save, unique_hash
from tests.factories.storage import store_owned_bytes


def jpeg_bytes(
    color: str = "orange", size: tuple[int, int] = (640, 360), image: str = "JPEG"
) -> bytes:
    """A readable camera image, as a printer's camera sends it."""
    buffer = io.BytesIO()
    Image.new("RGB", size, color).save(buffer, image)
    return buffer.getvalue()


def build_print_photo(
    session: Session,
    job: PrintJob,
    *,
    kind: PrintPhotoKind = PrintPhotoKind.FINISH,
    **overrides: Any,
) -> PrintPhoto:
    """The record of one photo, without bytes behind it."""
    digest = unique_hash("print-photo")
    overrides.setdefault("captured_at", utcnow())
    overrides.setdefault("filename", f"{digest[-32:]}.jpg")
    overrides.setdefault("content_type", PrintPhotoType.JPEG)
    overrides.setdefault("size_bytes", 128)
    overrides.setdefault("sha256", digest)
    overrides.setdefault("width", 640)
    overrides.setdefault("height", 360)
    return save(session, PrintPhoto(job_id=job.id, kind=kind, **overrides))


def build_stored_print_photo(
    session: Session,
    backend: StorageBackend,
    job: PrintJob,
    *,
    kind: PrintPhotoKind = PrintPhotoKind.FINISH,
    data: bytes | None = None,
    **overrides: Any,
) -> PrintPhoto:
    """A photo whose bytes PrintStash owns and can prove it wrote."""
    content = jpeg_bytes() if data is None else data
    photo = build_print_photo(
        session,
        job,
        kind=kind,
        size_bytes=len(content),
        sha256=hashlib.sha256(content).hexdigest(),
        **overrides,
    )
    store_owned_bytes(
        session,
        backend,
        backend.print_photo_key(photo.job_id, photo.filename),
        content,
        object_kind="print_photo",
    )
    return photo
