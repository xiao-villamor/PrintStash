"""Share-link endpoints.

Two routers with very different trust levels:

* ``router`` (prefix ``/share``) — **unauthenticated**, **GET-only**. The entire
  public surface. Every handler resolves the token, re-scopes file access to the
  shared model, and is rate-limited per IP.
* ``admin_router`` — authenticated management (create/list/revoke), guarded by
  the model's collection RBAC.
"""

from __future__ import annotations

from dataclasses import dataclass

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from sqlmodel import Session

from app.api.admission import RequestLimit
from app.api.v1.files import (
    serve_artifact,
    stl_response,
    thumbnail_response,
    viewer_mesh_response,
)
from app.core.security import require_user
from app.db.models import CollectionRole, FileType, Model, ShareLink, SystemConfig, User
from app.db.session import get_session
from app.modules.identity import rbac, share
from app.modules.library import model_covers
from app.modules.media.preview_contracts import PreviewSize, ViewId
from app.modules.storage.artifact_delivery import DeliveryPurpose
from app.schemas.share import (
    PublicModelRead,
    ShareLinkCreate,
    ShareLinkCreated,
    ShareLinkRead,
)

_MESH_TYPES = {
    FileType.STL,
    FileType.THREE_MF,
    FileType.OBJ,
    FileType.GLB,
    FileType.PLY,
    FileType.GLTF,
    FileType.THREE_DM,
    FileType.FBX,
    FileType.STEP,
}


# ---------------------------------------------------------------------------
# Public router — unauthenticated, GET only. Rate-limited per IP as
# defense-in-depth against token enumeration.
# ---------------------------------------------------------------------------

router = APIRouter(
    prefix="/share",
    tags=["share"],
    dependencies=[Depends(RequestLimit("share", 120))],
)


@dataclass(frozen=True)
class _PinnedCover:
    """The cover columns of a shared Model, seen through its link's version."""

    id: int | None
    cover_filename: str | None
    thumbnail_file_id: int | None
    thumbnail_path: str | None
    active_design_version_id: int | None


@router.get(
    "/{token}",
    response_model=PublicModelRead,
    summary="Public read-only view of a shared model",
)
def get_shared_model(
    token: str, session: Session = Depends(get_session)
) -> PublicModelRead:
    link = share.resolve_share(session, token)
    share.record_access(session, link)
    from app.modules.library.model_views import previews
    from app.modules.library.model_views.viewer_meshes import viewer_mesh_urls

    model = session.get(Model, link.model_id)
    if model is None:
        raise HTTPException(status_code=404, detail="not_found")
    root = f"/api/v1/share/{token}"
    shared_thumbnail = share.shared_thumbnail_file_id(session, link, model)
    pinned = _PinnedCover(
        id=model.id,
        cover_filename=model.cover_filename,
        thumbnail_file_id=shared_thumbnail,
        thumbnail_path=None if shared_thumbnail is None else model.thumbnail_path,
        active_design_version_id=link.design_version_id,
    )
    preview = previews.summaries(session, [pinned], root=root)[
        share.shared_model_id(link)
    ]
    if preview.kind == "artifact":
        share.share_file_or_404(session, link, preview.file_id)
    from app.modules.derivatives.policy import render_appearance

    look = render_appearance(session.get(SystemConfig, 1)).look
    return share.public_detail(
        session,
        link,
        preview,
        look,
        viewer_mesh_urls(session, share.shared_model_id(link), root=root),
    )


@router.get("/{token}/thumbnail", summary="Thumbnail of a shared model")
def get_shared_thumbnail(
    token: str,
    request: Request,
    session: Session = Depends(get_session),
):
    link = share.resolve_share(session, token)
    model = session.get(Model, link.model_id)
    if model is not None and model.cover_filename is not None:
        from app.modules.media.thumbnail import PhotoSize, to_photo_webp

        return Response(
            content=to_photo_webp(
                model_covers.content(model), size=PhotoSize.THUMBNAIL
            ).data,
            media_type="image/webp",
            headers={
                "Cache-Control": "private, no-store",
                "X-Content-Type-Options": "nosniff",
            },
        )
    thumbnail_file_id = (
        None if model is None else share.shared_thumbnail_file_id(session, link, model)
    )
    if model is None or thumbnail_file_id is None:
        raise HTTPException(status_code=404, detail="not_found")
    return thumbnail_response(
        thumbnail_file_id,
        request,
        thumbnail_path=model.thumbnail_path,
        purpose=DeliveryPurpose.PUBLIC_SHARE,
    )


@router.get(
    "/{token}/files/{file_id}/stl",
    summary="Serve a shared mesh file as STL for the public viewer",
)
def get_shared_stl(
    token: str,
    file_id: int,
    request: Request,
    session: Session = Depends(get_session),
):
    link = share.resolve_share(session, token)
    f = share.share_file_or_404(session, link, file_id)
    if f.file_type not in _MESH_TYPES:
        raise HTTPException(status_code=404, detail="not_found")
    return stl_response(session, f, request, DeliveryPurpose.PUBLIC_SHARE)


@router.get(
    "/{token}/files/{file_id}/viewer-mesh",
    summary="Serve a shared mesh file's compact viewer mesh",
    description=(
        "The public viewer's counterpart of `/files/{id}/viewer-mesh`, named by "
        "`files[].viewer_mesh_url`; never stored by the browser. 404 while none "
        "is ready: read `/share/{token}/files/{id}/stl` instead."
    ),
)
def get_shared_viewer_mesh(
    token: str,
    file_id: int,
    request: Request,
    session: Session = Depends(get_session),
):
    link = share.resolve_share(session, token)
    f = share.share_file_or_404(session, link, file_id)
    return viewer_mesh_response(session, f, request, DeliveryPurpose.PUBLIC_SHARE)


@router.get(
    "/{token}/files/{file_id}/download",
    summary="Download a shared original file (only when the link allows it)",
)
def download_shared_file(
    token: str,
    request: Request,
    file_id: int,
    session: Session = Depends(get_session),
):
    link = share.resolve_share(session, token)
    if not link.allow_download:
        raise HTTPException(status_code=403, detail="download_disabled")
    f = share.share_file_or_404(session, link, file_id)
    return serve_artifact(
        f, request, f.original_filename, purpose=DeliveryPurpose.PUBLIC_SHARE
    )


@router.get(
    "/{token}/files/{file_id}/gcode",
    summary="Serve a shared G-code file for the public toolpath preview",
)
def get_shared_gcode(
    token: str,
    request: Request,
    file_id: int,
    session: Session = Depends(get_session),
):
    link = share.resolve_share(session, token)
    f = share.share_file_or_404(session, link, file_id)
    if f.file_type != FileType.GCODE:
        raise HTTPException(status_code=404, detail="not_found")
    if not link.allow_download:
        raise HTTPException(status_code=403, detail="download_disabled")
    return serve_artifact(
        f, request, f.original_filename, "text/plain", DeliveryPurpose.PUBLIC_SHARE
    )


# ---------------------------------------------------------------------------
# Admin router — authenticated share management.
# ---------------------------------------------------------------------------

admin_router = APIRouter(tags=["share"])


def _require_model(
    session: Session, user: User, model_id: int, role: CollectionRole
) -> Model:
    model = session.get(Model, model_id)
    if model is None or model.deleted_at is not None:
        raise HTTPException(status_code=404, detail="model_not_found")
    rbac.require_model_collection_role(session, user, model.collection_id, role)
    return model


@admin_router.post(
    "/models/{model_id}/shares",
    response_model=ShareLinkCreated,
    summary="Create a public share link for a model",
)
def create_model_share(
    model_id: int,
    body: ShareLinkCreate,
    current_user: User = Depends(require_user),
    session: Session = Depends(get_session),
) -> ShareLinkCreated:
    _require_model(session, current_user, model_id, CollectionRole.EDIT)
    link, raw_token = share.create_share(
        session,
        model_id=model_id,
        expires_in_days=body.expires_in_days,
        allow_download=body.allow_download,
        revision_file_ids=body.revision_file_ids,
        design_version_id=body.design_version_id,
        created_by=current_user.id,
    )
    read = share.to_read(link)
    return ShareLinkCreated(
        **read.model_dump(), token=raw_token, url=f"/share/{raw_token}"
    )


@admin_router.get(
    "/models/{model_id}/shares",
    response_model=list[ShareLinkRead],
    summary="List a model's share links",
)
def list_model_shares(
    model_id: int,
    limit: int = Query(share.DEFAULT_SHARE_LIMIT, ge=1, le=200),
    before_id: int | None = Query(None, ge=1, le=2**63 - 1),
    current_user: User = Depends(require_user),
    session: Session = Depends(get_session),
) -> list[ShareLinkRead]:
    _require_model(session, current_user, model_id, CollectionRole.VIEW)
    links = share.list_shares(session, model_id, limit=limit, before_id=before_id)
    return [share.to_read(link) for link in links]


@admin_router.delete(
    "/shares/{share_id}",
    response_model=ShareLinkRead,
    summary="Revoke a share link",
)
def revoke_model_share(
    share_id: int,
    current_user: User = Depends(require_user),
    session: Session = Depends(get_session),
) -> ShareLinkRead:
    link = session.get(ShareLink, share_id)
    if link is None or link.model_id is None:
        raise HTTPException(status_code=404, detail="share_not_found")
    _require_model(session, current_user, link.model_id, CollectionRole.EDIT)
    return share.to_read(share.revoke_share(session, link))


@router.get(
    "/{token}/files/{file_id}/toolpath",
    summary="Toolpath only for download-authorized shares",
)
def get_shared_toolpath(
    token: str,
    file_id: int,
    session: Session = Depends(get_session),
):
    from app.api.toolpath_response import toolpath_response

    link = share.resolve_share(session, token)
    if not link.allow_download:
        raise HTTPException(status_code=403, detail="download_disabled")
    file = share.share_file_or_404(session, link, file_id)
    return toolpath_response(session, file)


@router.get("/{token}/previews/{generation}")
def get_shared_preview_manifest(
    token: str, generation: str, session: Session = Depends(get_session)
):
    from app.modules.library.model_views import previews

    link = share.resolve_share(session, token)
    _, manifest = previews.resolve(session, share.shared_model_id(link), generation)
    share.share_file_or_404(session, link, manifest.file_id)
    return manifest


@router.get("/{token}/previews/{generation}/{view_id}")
def get_shared_preview_image(
    token: str,
    generation: str,
    view_id: ViewId,
    size: PreviewSize = PreviewSize.FULL,
    session: Session = Depends(get_session),
):
    from app.api.preview_response import preview_response
    from app.modules.library.model_views import previews

    link = share.resolve_share(session, token)
    row, manifest = previews.resolve(session, share.shared_model_id(link), generation)
    share.share_file_or_404(session, link, manifest.file_id)
    return preview_response(row, manifest, view_id, shared=True, size=size)
