"""Collection share links.

``router`` is unauthenticated and rate-limited per address: every handler
resolves the link first and reads only inside it. ``admin_router`` manages the
links of a Collection under its access rules.
"""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, status
from sqlmodel import Session

from app.api.admission import RequestLimit
from app.api.artifact_responses import serve_stored_file
from app.api.v1.files import (
    serve_artifact,
    stl_response,
    thumbnail_response,
    viewer_mesh_response,
)
from app.core.security import require_user
from app.db.models import User
from app.db.session import get_session
from app.db.stored_ids import stored_id
from app.modules.identity import share
from app.modules.library import model_covers
from app.modules.sharing import collection_links, print_requests, public_collections
from app.modules.sharing.public_collections import SharedCollection
from app.modules.storage.artifact_delivery import PRIVATE_NO_STORE, DeliveryPurpose
from app.modules.storage.storage_backend.runtime import get_backend
from app.schemas.sharing import (
    CollectionShareCreate,
    CollectionShareCreated,
    CollectionShareRead,
    PrintRequestCreate,
    PrintRequestReceipt,
    SharedCollectionRead,
    SharedModelPage,
    SharedModelRead,
)

_IMAGE_TYPES = {
    "png": "image/png",
    "jpg": "image/jpeg",
    "jpeg": "image/jpeg",
    "gif": "image/gif",
    "webp": "image/webp",
}
_PAGE_SIZE = 24
_MAX_PAGE_SIZE = 60

router = APIRouter(
    prefix="/shared-collections/{token}",
    tags=["share"],
    dependencies=[Depends(RequestLimit("shared-collection", 600))],
)
admin_router = APIRouter(prefix="/collections/{collection_id}/shares", tags=["share"])


def _shared(token: str, session: Session = Depends(get_session)) -> SharedCollection:
    return public_collections.resolve(session, token)


Shared = Annotated[SharedCollection, Depends(_shared)]


@router.get("", summary="Public view of a shared collection")
def get_shared_collection(
    token: str, shared: Shared, session: Session = Depends(get_session)
) -> SharedCollectionRead:
    share.record_access(session, shared.link)
    return public_collections.describe(
        session, shared, root=f"/api/v1/shared-collections/{token}"
    )


@router.get("/models", summary="List or search the Models of a shared collection")
def list_shared_models(
    shared: Shared,
    q: Annotated[str | None, Query(max_length=200)] = None,
    cursor: Annotated[str | None, Query(max_length=4096)] = None,
    limit: Annotated[int, Query(ge=1, le=_MAX_PAGE_SIZE)] = _PAGE_SIZE,
    session: Session = Depends(get_session),
) -> SharedModelPage:
    return public_collections.list_models(
        session, shared, search=q and q.strip(), cursor=cursor, limit=limit
    )


@router.get("/models/{model_ref}", summary="Public view of one shared Model")
def get_shared_collection_model(
    model_ref: str, shared: Shared, session: Session = Depends(get_session)
) -> SharedModelRead:
    return public_collections.model_detail(session, shared, model_ref)


@router.get("/models/{model_ref}/thumbnail", summary="Thumbnail of a shared Model")
def get_shared_collection_thumbnail(
    model_ref: str,
    shared: Shared,
    request: Request,
    session: Session = Depends(get_session),
) -> Response:
    found = public_collections.thumbnail(
        session, public_collections.model(session, shared, model_ref)
    )
    if found is None:
        raise HTTPException(status_code=404, detail="not_found")
    if found.file_id is None:
        from app.modules.media.thumbnail import PhotoSize, to_photo_webp

        return Response(
            content=to_photo_webp(
                model_covers.content(found.model), size=PhotoSize.THUMBNAIL
            ).data,
            media_type="image/webp",
            headers={
                "Cache-Control": PRIVATE_NO_STORE,
                "X-Content-Type-Options": "nosniff",
            },
        )
    return thumbnail_response(
        found.file_id,
        request,
        thumbnail_path=found.model.thumbnail_path,
        purpose=DeliveryPurpose.PUBLIC_SHARE,
        stem="thumbnail",
    )


@router.get("/images/{name}", summary="An image of a shared collection's page")
def get_shared_collection_image(name: str, shared: Shared) -> Response:
    image = public_collections.image_name(shared, name)
    backend = get_backend()
    key = backend.collection_image_key(stored_id(shared.collection), image)
    if not backend.exists(key):
        raise HTTPException(status_code=404, detail="not_found")
    return serve_stored_file(
        key,
        image,
        _IMAGE_TYPES[image.rsplit(".", 1)[-1]],
        headers={
            "Cache-Control": PRIVATE_NO_STORE,
            "X-Content-Type-Options": "nosniff",
        },
    )


@router.get("/files/{file_ref}/stl", summary="A shared mesh file as STL")
def get_shared_collection_stl(
    file_ref: str,
    shared: Shared,
    request: Request,
    session: Session = Depends(get_session),
) -> Response:
    file = public_collections.file(session, shared, file_ref)
    return stl_response(session, file, request, DeliveryPurpose.PUBLIC_SHARE)


@router.get("/files/{file_ref}/viewer-mesh", summary="A shared file's viewer mesh")
def get_shared_collection_viewer_mesh(
    file_ref: str,
    shared: Shared,
    request: Request,
    session: Session = Depends(get_session),
) -> Response:
    file = public_collections.file(session, shared, file_ref)
    return viewer_mesh_response(session, file, request, DeliveryPurpose.PUBLIC_SHARE)


@router.get(
    "/files/{file_ref}/download",
    summary="Download a shared original file (only when the link allows it)",
)
def download_shared_collection_file(
    file_ref: str,
    shared: Shared,
    request: Request,
    session: Session = Depends(get_session),
) -> Response:
    if not shared.link.allow_download:
        raise HTTPException(status_code=403, detail="download_disabled")
    file = public_collections.file(session, shared, file_ref)
    return serve_artifact(
        file, request, file.original_filename, purpose=DeliveryPurpose.PUBLIC_SHARE
    )


@router.post(
    "/models/{model_ref}/requests",
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(RequestLimit("print-request", 20, 3600))],
    summary="Ask the owner to print a shared Model",
)
def create_print_request(
    model_ref: str,
    body: PrintRequestCreate,
    shared: Shared,
    session: Session = Depends(get_session),
) -> PrintRequestReceipt:
    token = print_requests.submit(session, shared, model_ref, body)
    return PrintRequestReceipt(token=token, url=f"/share/request/{token}")


@admin_router.post("", summary="Create a public link to a collection")
def create_collection_share(
    collection_id: int,
    body: CollectionShareCreate,
    current_user: User = Depends(require_user),
    session: Session = Depends(get_session),
) -> CollectionShareCreated:
    link, token = collection_links.create(session, current_user, collection_id, body)
    return CollectionShareCreated(
        **collection_links.to_read(link).model_dump(),
        token=token,
        url=f"/share/collection/{token}",
    )


@admin_router.get("", summary="List a collection's share links")
def list_collection_shares(
    collection_id: int,
    limit: Annotated[int, Query(ge=1, le=200)] = 100,
    current_user: User = Depends(require_user),
    session: Session = Depends(get_session),
) -> list[CollectionShareRead]:
    return [
        collection_links.to_read(link)
        for link in collection_links.list_links(
            session, current_user, collection_id, limit=limit
        )
    ]


@admin_router.delete("/{share_id}", summary="Revoke a collection's share link")
def revoke_collection_share(
    collection_id: int,
    share_id: int,
    current_user: User = Depends(require_user),
    session: Session = Depends(get_session),
) -> CollectionShareRead:
    return collection_links.to_read(
        collection_links.revoke(session, current_user, collection_id, share_id)
    )
