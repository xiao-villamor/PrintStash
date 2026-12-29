"""Public share-link service.

The trust boundary: a share token is a bearer capability for *one* model. Every
public request funnels through :func:`resolve_share`, which returns the link
only when it exists, is not revoked, and has not expired — and raises a uniform
404 otherwise so tokens/models cannot be probed for existence. File access is
always re-scoped to ``share.model_id`` by the caller.
"""

from __future__ import annotations

import json
import secrets
from datetime import timedelta
from typing import Annotated

from printstash_core.mesh.preview_profile import PreviewLook
from pydantic import Field, PositiveInt, TypeAdapter, ValidationError
from sqlalchemy import BigInteger, NotNullable, literal, tuple_
from sqlmodel import Session, col, select, update

from app.core.errors import ErrorKind, OperationError
from app.core.opaque_tokens import token_digest
from app.core.time import ensure_utc, utcnow
from app.db.models import DesignVersion, File, FileType, Metadata, Model, ShareLink
from app.db.scopes import live
from app.db.stored_ids import stored_id
from app.schemas.previews import ModelPreviewRead
from app.schemas.share import PublicFileRead, PublicModelRead, ShareLinkRead

_TOKEN_BYTES = 32
DEFAULT_SHARE_LIMIT = 100
_REVISION_SELECTION = TypeAdapter(Annotated[list[PositiveInt], Field(min_length=1)])


class _UnreadableSelection(OperationError):
    def __init__(self) -> None:
        super().__init__("not_found", kind=ErrorKind.NOT_FOUND)


def _selected_file_ids(link: ShareLink) -> list[int] | None:
    if link.selected_file_ids_json is None:
        return None
    try:
        return _REVISION_SELECTION.validate_json(
            link.selected_file_ids_json, strict=True
        )
    except ValidationError:
        raise _UnreadableSelection() from None


def is_active(link: ShareLink) -> bool:
    # expires_at comes back naive from SQLite; normalise before comparing.
    return link.revoked_at is None and ensure_utc(link.expires_at) > utcnow()


def shared_model_id(link: ShareLink) -> int:
    """The Model of a Model link. A Collection link must not get this far."""
    if link.model_id is None:
        raise RuntimeError("share_link_without_model")
    return link.model_id


def to_read(link: ShareLink) -> ShareLinkRead:
    try:
        selected_ids = _selected_file_ids(link)
        active = is_active(link)
    except _UnreadableSelection:
        selected_ids = []
        active = False
    return ShareLinkRead(
        id=stored_id(link),
        model_id=shared_model_id(link),
        expires_at=link.expires_at,
        revoked_at=link.revoked_at,
        allow_download=link.allow_download,
        revision_file_ids=selected_ids,
        design_version_id=link.design_version_id,
        access_count=link.access_count,
        created_at=link.created_at,
        is_active=active,
    )


def create_share(
    session: Session,
    *,
    model_id: int,
    expires_in_days: int,
    allow_download: bool,
    revision_file_ids: list[int] | None = None,
    design_version_id: int | None = None,
    created_by: int | None,
) -> tuple[ShareLink, str]:
    """Create a share link, returning (row, raw_token). Only the hash is stored.

    The link is pinned to one Design Version, the active one unless another
    is named, so publishing or activating a later version never changes what
    an existing link shows.
    """
    model = session.get(Model, model_id)
    if model is None:
        raise OperationError("model_not_found", kind=ErrorKind.NOT_FOUND)
    if design_version_id is None:
        design_version_id = model.active_design_version_id
    else:
        version = session.get(DesignVersion, design_version_id)
        if version is None or version.model_id != model_id:
            raise OperationError("design_version_not_found", kind=ErrorKind.NOT_FOUND)
    raw_token = secrets.token_urlsafe(_TOKEN_BYTES)
    days = max(1, min(expires_in_days, 365))
    selected_ids: list[int] | None = None
    if revision_file_ids is not None:
        deduped_ids = list(dict.fromkeys(revision_file_ids))
        if not deduped_ids:
            raise OperationError("no_revisions_selected", kind=ErrorKind.INVALID)
        selected = session.exec(
            select(NotNullable(col(File.id)))
            .where(File.model_id == model_id)
            .where(File.design_version_id == design_version_id)
            .where(File.file_type == FileType.GCODE)
            .where(live(File))
            .where(col(File.id).in_(deduped_ids))
        ).all()
        selected_ids = [int(file_id) for file_id in selected]
        if len(selected_ids) != len(deduped_ids):
            raise OperationError("invalid_revision_file_id", kind=ErrorKind.INVALID)
    link = ShareLink(
        model_id=model_id,
        token_hash=token_digest(raw_token),
        expires_at=utcnow() + timedelta(days=days),
        allow_download=allow_download,
        selected_file_ids_json=json.dumps(selected_ids) if selected_ids else None,
        design_version_id=design_version_id,
        created_by=created_by,
    )
    session.add(link)
    session.commit()
    session.refresh(link)
    return link, raw_token


def list_shares(
    session: Session,
    model_id: int,
    *,
    limit: int = DEFAULT_SHARE_LIMIT,
    before_id: int | None = None,
) -> list[ShareLink]:
    # Revoked links are hidden from the management list. The row is kept (not
    # hard-deleted) so the token stays permanently invalid — the public lookup
    # still finds it, sees it's revoked, and returns the uniform 404.
    query = select(ShareLink).where(
        ShareLink.model_id == model_id,
        col(ShareLink.revoked_at).is_(None),
    )
    if before_id is not None:
        pivot = (
            select(ShareLink.created_at, ShareLink.id)
            .where(
                ShareLink.model_id == model_id,
                col(ShareLink.id) == literal(before_id, BigInteger),
            )
            .scalar_subquery()
        )
        query = query.where(
            tuple_(col(ShareLink.created_at), col(ShareLink.id)) < pivot
        )
    page = query.order_by(
        col(ShareLink.created_at).desc(), col(ShareLink.id).desc()
    ).limit(limit)
    return list(session.exec(page).all())


def revoke_share(session: Session, link: ShareLink) -> ShareLink:
    if link.revoked_at is None:
        link.revoked_at = utcnow()
        session.add(link)
        session.commit()
        session.refresh(link)
    return link


def resolve_share(session: Session, token: str) -> ShareLink:
    """Return the active link for *token*, or raise a uniform 404.

    The model must also still be live; otherwise the link is dead. All failure
    modes collapse to 404 to avoid leaking which tokens/models exist.
    """
    if not token:
        raise OperationError("not_found", kind=ErrorKind.NOT_FOUND)
    link = session.exec(
        select(ShareLink).where(ShareLink.token_hash == token_digest(token))
    ).first()
    if link is None or link.model_id is None or not is_active(link):
        raise OperationError("not_found", kind=ErrorKind.NOT_FOUND)
    _selected_file_ids(link)
    model = session.get(Model, link.model_id)
    if model is None or model.deleted_at is not None:
        raise OperationError("not_found", kind=ErrorKind.NOT_FOUND)
    return link


def record_access(session: Session, link: ShareLink) -> None:
    session.exec(
        update(ShareLink)
        .where(col(ShareLink.id) == stored_id(link))
        .values(access_count=col(ShareLink.access_count) + 1)
    )
    session.commit()


def public_detail(
    session: Session,
    link: ShareLink,
    previews: ModelPreviewRead,
    preview_look: PreviewLook,
    viewer_meshes: dict[int, str],
) -> PublicModelRead:
    """Build the read-only projection for the model behind *link*.

    ``viewer_meshes`` names each Artifact's compact viewer mesh by share URL.
    """
    model = session.get(Model, link.model_id)
    assert model is not None  # resolve_share already validated liveness
    selected_ids = _selected_file_ids(link)
    gcode_revision_numbers = _gcode_revision_numbers(session, link)
    rows = session.exec(
        select(File, Metadata)
        .where(File.model_id == link.model_id)
        .where(live(File))
        .outerjoin(Metadata, col(Metadata.file_id) == File.id)
        .order_by(col(File.version).asc())
    ).all()
    files: list[PublicFileRead] = []
    for f, md in rows:
        if not _file_allowed(link, f, selected_ids):
            continue
        assert f.id is not None
        files.append(
            PublicFileRead(
                id=f.id,
                original_filename=f.original_filename,
                file_type=f.file_type.value,
                size_bytes=f.size_bytes,
                version=f.version,
                gcode_revision_number=gcode_revision_numbers.get(f.id),
                revision_label=f.revision_label,
                revision_status=f.revision_status,
                revision_notes=f.revision_notes,
                is_recommended=f.is_recommended,
                bbox_x_mm=md.bbox_x_mm if md else None,
                bbox_y_mm=md.bbox_y_mm if md else None,
                bbox_z_mm=md.bbox_z_mm if md else None,
                triangle_count=md.triangle_count if md else None,
                slicer_name=md.slicer_name if md else None,
                slicer_version=md.slicer_version if md else None,
                printer_model=md.printer_model if md else None,
                nozzle_diameter_mm=md.nozzle_diameter_mm if md else None,
                layer_height_mm=md.layer_height_mm if md else None,
                first_layer_height_mm=md.first_layer_height_mm if md else None,
                infill_percent=md.infill_percent if md else None,
                wall_loops=md.wall_loops if md else None,
                support_material=md.support_material if md else None,
                nozzle_temperature_c=md.nozzle_temperature_c if md else None,
                bed_temperature_c=md.bed_temperature_c if md else None,
                estimated_time_s=md.estimated_time_s if md else None,
                filament_weight_g=md.filament_weight_g if md else None,
                filament_length_mm=md.filament_length_mm if md else None,
                filament_cost=md.filament_cost if md else None,
                material_type=md.material_type if md else None,
                material_brand=md.material_brand if md else None,
                viewer_mesh_url=viewer_meshes.get(f.id),
            )
        )
    return PublicModelRead(
        previews=previews,
        name=model.name,
        description=model.description,
        has_thumbnail=bool(model.cover_filename)
        or shared_thumbnail_file_id(session, link, model) is not None,
        allow_download=link.allow_download,
        files=files,
        preview_look=preview_look,
    )


def share_file_or_404(session: Session, link: ShareLink, file_id: int) -> File:
    """Return *file_id* only if it belongs to the shared model — else 404.

    This is the isolation check that stops a share holder from enumerating
    file ids across the rest of the vault.
    """
    f = session.get(File, file_id)
    if (
        f is None
        or f.deleted_at is not None
        or f.model_id != link.model_id
        or not _file_allowed(link, f)
    ):
        raise OperationError("not_found", kind=ErrorKind.NOT_FOUND)
    return f


def shared_thumbnail_file_id(
    session: Session, link: ShareLink, model: Model
) -> int | None:
    """The Model's automatic thumbnail, when its Artifact is shared by *link*."""
    if model.thumbnail_file_id is None:
        return None
    thumbnail = session.get(File, model.thumbnail_file_id)
    if thumbnail is None or thumbnail.deleted_at is not None:
        return None
    return thumbnail.id if _file_allowed(link, thumbnail) else None


def _file_allowed(
    link: ShareLink, file_row: File, selected_ids: list[int] | None = None
) -> bool:
    if (
        link.design_version_id is None
        or file_row.design_version_id != link.design_version_id
    ):
        return False
    selected_ids = (
        selected_ids if selected_ids is not None else _selected_file_ids(link)
    )
    if selected_ids is None:
        return True
    return file_row.file_type != FileType.GCODE or file_row.id in selected_ids


def _gcode_revision_numbers(session: Session, link: ShareLink) -> dict[int, int]:
    """Number Revisions within the shared Design Version, as the owner sees them."""
    rows = session.exec(
        select(File)
        .where(File.model_id == link.model_id)
        .where(File.design_version_id == link.design_version_id)
        .where(File.file_type == FileType.GCODE)
        .where(live(File))
        .order_by(col(File.version).asc())
    ).all()
    return {f.id: i for i, f in enumerate(rows, start=1) if f.id is not None}
