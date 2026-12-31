"""Original delivery, thumbnails and on-demand derived STL previews."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from typing import Literal

from fastapi import (
    APIRouter,
    Depends,
    HTTPException,
    Query,
    Request,
)
from fastapi.responses import (
    PlainTextResponse,
    Response,
)
from sqlmodel import Session, col, select

from app.api.artifact_responses import delivery_request, render_delivery
from app.api.edit_preconditions import edit_precondition
from app.core.config import settings
from app.core.errors import ErrorKind, OperationError
from app.core.http import get_or_404
from app.core.logging import get_logger
from app.core.security import (
    ApiKeyOperation,
    allow_scoped_api_key,
    get_current_user,
    require_auth,
    require_user,
)
from app.db.models import (
    ArtifactMaterialRequirement,
    CollectionRole,
    DerivativeKind,
    File,
    FileType,
    Model,
    User,
)
from app.db.scopes import live
from app.db.session import get_session
from app.db.transactions import begin_write, read_snapshot, rollback_on_failure
from app.modules.administration import runtime_config
from app.modules.derivatives.sliced_reads import meshless_archives, plate_metadata
from app.modules.identity import auth, rbac
from app.modules.library import edit_preconditions
from app.modules.media import thumbnail
from app.modules.media.preview_contracts import PreviewImageKind
from app.modules.media.sliced_archive import read_archive_image
from app.modules.media.sliced_gcode import is_container, plate_filament_rows
from app.modules.media.three_mf_preview import (
    EmbeddedGcodeError,
    list_embedded_gcode_plates,
    read_embedded_gcode_path,
)
from app.modules.media.three_mf_profile import ProjectSlicer
from app.modules.media.thumbnail_urls import thumbnail_version
from app.modules.printing.expenses import budgets
from app.modules.printing.production_costing import piece_costs
from app.modules.storage.artifact_content import (
    ArtifactContentError,
    ArtifactContentMissingError,
    resolve,
)
from app.modules.storage.artifact_delivery import (
    DeliveryPurpose,
    bytes_response_headers,
    plan_artifact,
    plan_stored_representation,
)
from app.modules.storage.delivery_contracts import content_disposition
from app.modules.storage.storage_backend.runtime import get_backend
from app.schemas.editing import EditingBase, EditPrecondition
from app.schemas.feed_assignments import PlateFilamentRead
from app.schemas.jobs import DerivativeRead
from app.schemas.plates import FilePlatesRead, GcodePlateIdentityRead, GcodePlatesRead
from app.schemas.production_costing import (
    ArtifactBudgetPreview,
    ArtifactBudgetPreviewRead,
    ArtifactCostingRead,
    ArtifactCostingUpdate,
    ProductionEstimate,
    VersionedProductionEstimate,
)
from app.schemas.project_conversion import ConversionReview
from app.schemas.project_profiles import FileProjectProfileRead
from app.schemas.slicer_links import SlicerLinkRead

logger = get_logger(__name__)

router = APIRouter(prefix="/files", tags=["files"])


def _live_file(session: Session, file_id: int) -> File:
    """Load a live file (its model and the file itself not deleted).

    No access control — callers must authorise via a user (``_accessible_file``)
    or a bearer capability such as a slicer download token.
    """
    f = get_or_404(session, File, file_id, "file_not_found")
    model = session.get(Model, f.model_id)
    if model is None or model.deleted_at is not None or f.deleted_at is not None:
        raise HTTPException(status_code=404, detail="file_not_found")
    return f


def _accessible_file(session: Session, file_id: int, user: User) -> File:
    # Authorization needs the live owner's collection, not its tags, collection
    # relationship or rich Model projection. Read it with the Artifact once.
    row = session.exec(
        select(File, Model.collection_id)
        .join(Model, col(Model.id) == col(File.model_id))
        .where(File.id == file_id, live(File), live(Model))
    ).one_or_none()
    if row is None:
        raise HTTPException(status_code=404, detail="file_not_found")
    artifact, collection_id = row
    rbac.require_model_collection_role(
        session, user, collection_id, CollectionRole.VIEW
    )
    return artifact


def serve_artifact(
    artifact: File,
    request: Request | None,
    filename: str,
    media_type: str = "application/octet-stream",
    purpose: DeliveryPurpose = DeliveryPurpose.DOWNLOAD,
):
    """Render an original after the caller has authorized its exact Artifact."""
    try:
        return render_delivery(
            plan_artifact(
                artifact, delivery_request(request, filename, media_type, purpose)
            )
        )
    except (ArtifactContentMissingError, FileNotFoundError) as exc:
        raise HTTPException(status_code=410, detail="file_blob_missing") from exc


def _serve_download(
    session: Session,
    file_id: int,
    slicer_token: str | None,
    current_user: User | None,
    request: Request,
):
    # A logged-in user goes through the normal RBAC check. Otherwise the request
    # must carry a valid slicer download token — a short-lived bearer capability
    # for this one file, used by "Open in slicer" so an external slicer process
    # (which has no login session) can fetch the file. See `slicer_download_url`.
    if current_user is not None:
        f = _accessible_file(session, file_id, current_user)
    elif slicer_token and auth.verify_file_download_token(
        session, slicer_token, file_id
    ):
        f = _live_file(session, file_id)
    else:
        raise HTTPException(status_code=401, detail="not_authenticated")
    purpose = (
        DeliveryPurpose.DOWNLOAD if current_user is not None else DeliveryPurpose.SLICER
    )
    return serve_artifact(f, request, f.original_filename, purpose=purpose)


@router.get(
    "/{file_id}/download",
    summary="Download the raw file blob",
    description="Streams the underlying artifact (G-code/STL/3MF/OBJ) from storage.",
)
@allow_scoped_api_key(ApiKeyOperation.READ)
def download_file(
    file_id: int,
    request: Request,
    slicer_token: str | None = None,
    current_user: User | None = Depends(get_current_user),
    session: Session = Depends(get_session),
):
    return _serve_download(session, file_id, slicer_token, current_user, request)


def _embedded_gcode_error(exc: EmbeddedGcodeError) -> HTTPException:
    status_code = (
        413
        if exc.code
        in {
            "embedded_gcode_too_large",
            "embedded_gcode_bomb",
            "embedded_gcode_archive_too_large",
            "embedded_gcode_too_many_entries",
            "embedded_gcode_too_many_plates",
            "embedded_gcode_central_directory_too_large",
        }
        else 429
        if exc.code == "embedded_gcode_busy"
        else 404
    )
    return HTTPException(status_code=status_code, detail=exc.code)


@router.get(
    "/{file_id}/gcode-plates",
    response_model=GcodePlatesRead,
    summary="List sliced plates in a 3MF archive",
    description=(
        "Lists up to 64 actual Metadata/plate_<N>.gcode members in numeric order. "
        "No mesh or slicer layout metadata is required; an unsliced project returns "
        "an empty list. Archive metadata and transfer limits apply."
    ),
)
def gcode_plates(
    file_id: int,
    current_user: User = Depends(require_user),
    session: Session = Depends(get_session),
) -> GcodePlatesRead:
    artifact = _accessible_file(session, file_id, current_user)
    if not is_container(artifact):
        raise HTTPException(status_code=404, detail="embedded_gcode_not_supported")
    if artifact.size_bytes > settings.three_mf_preview_max_archive_mb * 1024 * 1024:
        raise HTTPException(status_code=413, detail="embedded_gcode_archive_too_large")
    try:
        with resolve(artifact).materialize() as path:
            numbers = list_embedded_gcode_plates(path)
            from app.modules.media.sliced_plate_identity import (
                read_sliced_plate_identities,
            )

            identities = read_sliced_plate_identities(path)
    except EmbeddedGcodeError as exc:
        raise _embedded_gcode_error(exc) from exc
    except (FileNotFoundError, ArtifactContentError) as exc:
        raise HTTPException(status_code=410, detail="file_blob_missing") from exc
    filaments: dict[int, list[PlateFilamentRead]] = {}
    for _, number, row in plate_filament_rows(session, {file_id}):
        filaments.setdefault(number, []).append(PlateFilamentRead(**row.model_dump()))
    return GcodePlatesRead(
        plates=list(numbers),
        plate_metadata=plate_metadata(session, artifact),
        filaments_by_plate=filaments,
        identities=[
            GcodePlateIdentityRead(
                number=item.number, name=item.name, object_count=item.object_count
            )
            for item in identities
        ],
    )


@router.get(
    "/{file_id}/embedded-gcode",
    response_class=PlainTextResponse,
    responses={
        200: {
            "description": "Embedded G-code text",
            "content": {"text/plain": {"schema": {"type": "string"}}},
        },
        404: {"description": "Artifact is inaccessible or preview is unavailable"},
        410: {"description": "Artifact blob is missing from storage"},
        413: {"description": "Archive or embedded toolpath exceeds configured limits"},
        429: {"description": "Preview concurrency capacity is exhausted"},
    },
    summary="Serve a Bambu 3MF's embedded G-code preview",
    description=(
        "Reads Metadata/plate_<N>.gcode on demand from an authorized 3MF. "
        "The selected member is bounded and is never extracted or persisted."
    ),
)
def embedded_gcode(
    file_id: int,
    request: Request,
    plate_index: int | None = Query(default=None, ge=0),
    current_user: User = Depends(require_user),
    session: Session = Depends(get_session),
):
    artifact = _accessible_file(session, file_id, current_user)
    if not is_container(artifact):
        raise HTTPException(status_code=404, detail="embedded_gcode_not_supported")
    archive_cap = settings.three_mf_preview_max_archive_mb * 1024 * 1024
    if artifact.size_bytes > archive_cap:
        raise HTTPException(status_code=413, detail="embedded_gcode_archive_too_large")
    try:
        with resolve(artifact).materialize() as path:
            embedded = read_embedded_gcode_path(path, plate_index=plate_index)
    except EmbeddedGcodeError as exc:
        raise _embedded_gcode_error(exc) from exc
    except FileNotFoundError as exc:
        raise HTTPException(status_code=410, detail="file_blob_missing") from exc
    except ArtifactContentError as exc:
        raise HTTPException(status_code=410, detail="file_blob_missing") from exc
    payload = embedded.content
    status_code, headers = bytes_response_headers(
        payload,
        delivery_request(
            request, embedded.filename, "text/plain", DeliveryPurpose.TRANSFORMED
        ),
    )
    headers["Content-Disposition"] = content_disposition(embedded.filename, inline=True)
    return PlainTextResponse(
        content=embedded.content if status_code == 200 else "",
        status_code=status_code,
        headers=headers,
    )


@router.get("/{file_id}/archive-images/{index}", summary="Read a sliced archive image")
def archive_image(
    file_id: int,
    index: int,
    request: Request,
    framing: Literal["source", "photo"] = "source",
    current_user: User = Depends(require_user),
    session: Session = Depends(get_session),
):
    artifact = _accessible_file(session, file_id, current_user)
    entry = meshless_archives(session, [artifact.model_id]).get(file_id)
    if entry is None or not 0 <= index < len(entry[2]):
        raise HTTPException(status_code=404, detail="archive_image_not_found")
    image = entry[2][index]
    try:
        with resolve(artifact).materialize() as path:
            payload = read_archive_image(path, image)
    except EmbeddedGcodeError as exc:
        raise _embedded_gcode_error(exc) from exc
    except (FileNotFoundError, ArtifactContentError) as exc:
        raise HTTPException(status_code=410, detail="file_blob_missing") from exc
    media_type = image.media_type
    name = Path(image.member)
    if framing == "photo" and image.image_kind is PreviewImageKind.PHOTO:
        try:
            payload = thumbnail.to_photo_webp(
                payload, size=thumbnail.PhotoSize.ORIGINAL
            ).data
        except thumbnail.ThumbnailValidationError as exc:
            raise HTTPException(
                status_code=410, detail="archive_image_unavailable"
            ) from exc
        media_type = "image/webp"
        name = name.with_suffix(".webp")
    code, headers = bytes_response_headers(
        payload,
        delivery_request(request, name.name, media_type, DeliveryPurpose.THUMBNAIL),
    )
    return Response(
        content=payload if code == 200 else b"",
        status_code=code,
        media_type=media_type,
        headers=headers,
    )


def _costing_file(session: Session, file_id: int, user: User) -> tuple[File, Model]:
    row = session.exec(
        select(File, Model)
        .join(Model, col(Model.id) == col(File.model_id))
        .where(File.id == file_id, live(File), live(Model))
    ).one_or_none()
    if row is None:
        raise HTTPException(status_code=404, detail="file_not_found")
    artifact, model = row
    rbac.require_model_collection_role(
        session, user, model.collection_id, CollectionRole.VIEW
    )
    if artifact.file_type not in {FileType.STL, FileType.GCODE}:
        raise OperationError("artifact_costing_unsupported", kind=ErrorKind.INVALID)
    return artifact, model


def _costing_read(
    session: Session, artifact: File, model: Model, currency: str
) -> ArtifactCostingRead:
    estimate = budgets.saved_estimate(artifact.production_estimate)
    metadata = (
        artifact.file_metadata
        if estimate is None and artifact.file_type == FileType.GCODE
        else None
    )
    tools = (
        session.exec(
            select(ArtifactMaterialRequirement.tool_index)
            .where(ArtifactMaterialRequirement.file_id == artifact.id)
            .limit(2)
        ).all()
        if metadata is not None
        else []
    )
    return ArtifactCostingRead(
        slicer_filament_cost=metadata.filament_cost if metadata is not None else None,
        multiple_filaments=len(tools) > 1,
        other_estimate_file_ids=budgets.other_estimates(session, artifact),
        currency=currency,
        pricing_defaults=runtime_config.pricing_defaults(session),
        estimate=estimate,
        costs=piece_costs(estimate) if estimate is not None else None,
        edit_epoch=model.edit_epoch,
        edit_version=model.edit_version,
    )


@router.get(
    "/{file_id}/production-cost", summary="Read a per-piece production estimate"
)
@allow_scoped_api_key(ApiKeyOperation.READ)
def get_production_cost(
    file_id: int,
    user: User = Depends(require_user),
    session: Session = Depends(get_session),
) -> ArtifactCostingRead:
    artifact, model = _costing_file(session, file_id, user)
    return _costing_read(session, artifact, model, runtime_config.currency(session))


@router.post(
    "/{file_id}/production-cost/preview",
    summary="Preview an Artifact budget",
    dependencies=[Depends(require_auth)],
)
def preview_production_cost(
    file_id: int,
    payload: ArtifactBudgetPreview,
    user: User = Depends(require_user),
    session: Session = Depends(get_session),
) -> ArtifactBudgetPreviewRead:
    with read_snapshot(session):
        artifact, model = _costing_file(session, file_id, user)
        rbac.require_collection_role(
            session, user, model.collection_id, CollectionRole.EDIT
        )
        edit_base = EditingBase(
            edit_epoch=model.edit_epoch, edit_version=model.edit_version
        )
        estimate, token = budgets.prepare(
            session,
            user,
            file_id,
            payload.estimate,
            payload.budget,
            budgets.saved_estimate(artifact.production_estimate),
            runtime_config.currency(session),
            lock=False,
            edit_base=edit_base,
        )
        return ArtifactBudgetPreviewRead(
            estimate=estimate,
            costs=piece_costs(estimate),
            preview_hash=token,
            edit_epoch=model.edit_epoch,
            edit_version=model.edit_version,
        )


@router.put(
    "/{file_id}/production-cost",
    summary="Save a per-piece production estimate",
    dependencies=[Depends(require_auth)],
)
def put_production_cost(
    file_id: int,
    payload: ArtifactCostingUpdate,
    user: User = Depends(require_user),
    session: Session = Depends(get_session),
    precondition: EditPrecondition = Depends(edit_precondition),
) -> ArtifactCostingRead:
    artifact, model = _costing_file(session, file_id, user)
    edit_base = edit_preconditions.expected_base(
        edit_preconditions.EditKind.MODEL, artifact.model_id, precondition
    )
    if edit_base is None:
        raise OperationError(
            "edit_precondition_required", kind=ErrorKind.PRECONDITION_REQUIRED
        )
    with rollback_on_failure(session):
        begin_write(session, immediate=True)
        edit_preconditions.claim(session, user, model, precondition)
        session.refresh(artifact, with_for_update=True)
        if artifact.deleted_at is not None or artifact.model_id != model.id:
            raise OperationError("edit_conflict", kind=ErrorKind.PRECONDITION_FAILED)
        previous = budgets.saved_estimate(artifact.production_estimate)
        if (
            isinstance(previous, VersionedProductionEstimate)
            and payload.budget_version is None
        ):
            raise OperationError(
                "artifact_budget_version_required", kind=ErrorKind.PRECONDITION_FAILED
            )
        vault_currency = runtime_config.currency(session)
        if payload.estimate is None:
            artifact.production_estimate = None
        elif payload.budget is not None:
            estimate, token = budgets.prepare(
                session,
                user,
                file_id,
                payload.estimate,
                payload.budget,
                previous,
                vault_currency,
                lock=True,
                edit_base=edit_base,
            )
            if token != payload.preview_hash:
                raise OperationError(
                    "artifact_budget_preview_changed",
                    kind=ErrorKind.PRECONDITION_FAILED,
                )
            artifact.production_estimate = estimate.model_dump(mode="json")
        else:
            currency = previous.currency if previous is not None else vault_currency
            artifact.production_estimate = ProductionEstimate(
                **payload.estimate.model_dump(), currency=currency
            ).model_dump(mode="json")
        session.add(artifact)
        session.flush()
        session.refresh(model)
        receipt = _costing_read(session, artifact, model, vault_currency)
        session.commit()
        return receipt


@router.get(
    "/{file_id}/project-profile",
    response_model=FileProjectProfileRead,
    summary="Saved settings and per-plate estimates of a 3MF project",
)
def file_project_profile(
    file_id: int,
    current_user: User = Depends(require_user),
    session: Session = Depends(get_session),
) -> FileProjectProfileRead:
    from app.modules.derivatives import project_profiles

    artifact = _accessible_file(session, file_id, current_user)
    if artifact.file_type != FileType.THREE_MF:
        raise HTTPException(status_code=404, detail="project_profile_not_supported")
    return project_profiles.read(session, artifact)


@router.get(
    "/{file_id}/plates",
    response_model=FilePlatesRead,
    responses={404: {"description": "Artifact is inaccessible or not a 3MF"}},
    summary="The plates of a slicer project 3MF",
    description=(
        "Each plate's number, name, object count, preview and rectangle of the "
        "build, as Bambu Studio and its forks lay a project's plates out. The "
        "list is empty until the `plates` derivative is `ready`; `skipped` means "
        "the package is not a slicer project. When `placement_issue` is set the "
        "plates could not be tied to the build: every `region` is null and the "
        "names and previews are only what the slicer saved."
    ),
)
def file_plates(
    file_id: int,
    current_user: User = Depends(require_user),
    session: Session = Depends(get_session),
) -> FilePlatesRead:
    from app.modules.derivatives import plates

    artifact = _accessible_file(session, file_id, current_user)
    try:
        return plates.layout(session, artifact)
    except plates.NoPlates as exc:
        raise HTTPException(status_code=404, detail="plates_not_supported") from exc


@router.get(
    "/{file_id}/plates/{number}/image",
    response_class=Response,
    responses={
        200: {"description": "The plate's preview", "content": {"image/png": {}}},
        404: {"description": "Artifact is inaccessible or the plate has no preview"},
        410: {"description": "Artifact blob is missing from storage"},
    },
    summary="The preview a slicer saved for one plate of a 3MF",
)
def file_plate_image(
    file_id: int,
    number: int,
    request: Request,
    current_user: User = Depends(require_user),
    session: Session = Depends(get_session),
):
    from app.modules.derivatives import plates
    from app.modules.media import three_mf_plates

    artifact = _accessible_file(session, file_id, current_user)
    try:
        member = plates.image_member(session, artifact, number)
    except plates.NoPlates as exc:
        raise HTTPException(status_code=404, detail="plate_image_not_found") from exc
    try:
        with resolve(artifact).materialize() as path:
            image = three_mf_plates.read_image(path, member)
    except three_mf_plates.PlateLayoutError as exc:
        raise HTTPException(status_code=404, detail="plate_image_not_found") from exc
    except (ArtifactContentError, FileNotFoundError) as exc:
        raise HTTPException(status_code=410, detail="file_blob_missing") from exc
    filename = f"{file_id}-plate-{number}.png"
    status_code, headers = bytes_response_headers(
        image,
        delivery_request(request, filename, "image/png", DeliveryPurpose.THUMBNAIL),
    )
    return Response(
        content=image if status_code == 200 else b"",
        status_code=status_code,
        media_type="image/png",
        headers=headers,
    )


@router.get(
    "/{file_id}/slicer/{slicer_token}/{filename}",
    summary="Login-free download for opening in a slicer (token in path)",
    description=(
        "Streams the file blob for 'Open in slicer'. The token lives in the path "
        "and the original filename is the LAST path segment, so the URL ends in "
        "the file's extension. Slicers (OrcaSlicer, Bambu Studio, …) take the URL "
        "tail as the download name — if the extension isn't last (e.g. a "
        "?token=… query trailing it) they save the blob but won't open it. The "
        "filename is cosmetic; access is governed solely by the token."
    ),
)
def slicer_download(
    file_id: int,
    request: Request,
    slicer_token: str,
    filename: str,
    session: Session = Depends(get_session),
):
    return _serve_download(
        session, file_id, slicer_token, current_user=None, request=request
    )


@router.get(
    "/{file_id}/slicer/{slicer_token}/project-conversion/{filename}",
    summary="Login-free download of a converted project for opening in a slicer",
    description=(
        "Streams the OrcaSlicer or Bambu Studio project converted for the other "
        "slicer, as `slicer-url` hands it out. The token governs access as for "
        "the original; 404 means the conversion is not ready."
    ),
)
def slicer_project_conversion_download(
    file_id: int,
    request: Request,
    slicer_token: str,
    filename: str,
    session: Session = Depends(get_session),
):
    from app.api.project_conversion_response import slicer_conversion_response

    if not auth.verify_file_download_token(session, slicer_token, file_id):
        raise HTTPException(status_code=401, detail="not_authenticated")
    return slicer_conversion_response(
        session, _live_file(session, file_id), request, slicer_token
    )


@router.get(
    "/{file_id}/slicer-url",
    response_model=SlicerLinkRead | ConversionReview,
    summary="Signed, login-free download URL for opening in a slicer",
    description=(
        "Returns a short-lived download URL the slicer (OrcaSlicer, Bambu "
        "Studio, …) can fetch without the user's login session. The token is in "
        "the path and the original filename is last, so the URL ends in the "
        "file's extension and the slicer detects the format. With `slicer`, an "
        "OrcaSlicer project opened in Bambu Studio, or a Bambu Studio project "
        "opened in OrcaSlicer, is converted first: 202 while the conversion is "
        "prepared and 422 if refused. Once prepared it returns the conversion "
        "review. Send its digest as `acknowledged_report` for the short-lived "
        "URL bound to that report."
    ),
    responses={
        202: {"description": "The converted project is being prepared"},
        422: {"description": "The project could not be converted"},
    },
)
@allow_scoped_api_key(ApiKeyOperation.READ)
def slicer_download_url(
    file_id: int,
    slicer: ProjectSlicer | None = None,
    acknowledged_report: str | None = None,
    current_user: User = Depends(require_user),
    session: Session = Depends(get_session),
):
    from app.api.project_conversion_response import slicer_url

    return slicer_url(
        session,
        _accessible_file(session, file_id, current_user),
        slicer,
        acknowledged_report,
    )


@router.get(
    "/{file_id}/thumbnail",
    summary="Get the thumbnail extracted from the file (if any)",
)
@allow_scoped_api_key(ApiKeyOperation.READ)
def file_thumbnail(
    file_id: int,
    request: Request,
    current_user: User = Depends(require_user),
    session: Session = Depends(get_session),
):
    file_row = _accessible_file(session, file_id, current_user)
    version = thumbnail_version(file_id, file_row.thumbnail_path)
    return thumbnail_response(
        file_id,
        request,
        thumbnail_path=file_row.thumbnail_path,
        # Only the current content's URL, scoped to this account, may be kept
        # without revalidation. The browser cache is keyed by URL alone, so the
        # account keeps another account's cached bytes from answering this one.
        immutable=version is not None
        and request.query_params.get("v") == version
        and request.query_params.get("account") == str(current_user.id),
    )


def thumbnail_response(
    file_id: int,
    request: Request | None = None,
    *,
    thumbnail_path: str | None = None,
    purpose: DeliveryPurpose = DeliveryPurpose.THUMBNAIL,
    immutable: bool = False,
    stem: str | None = None,
):
    """Serve a file's thumbnail. No access checks — authorise the caller first.

    ``stem`` names the download for a reader who must not learn ``file_id``.
    """
    backend = get_backend()
    stem = stem or str(file_id)
    thumb_key = thumbnail_path or backend.thumbnail_key(file_id)
    filename, media_type = f"{stem}.webp", "image/webp"
    info = backend.object_info(thumb_key)
    if info is None and thumbnail_path is not None:
        thumb_key = backend.thumbnail_key(file_id)
        info = backend.object_info(thumb_key)
    if info is None:
        # Thumbnails written before the WebP switch are still PNG on disk.
        thumb_key = backend.legacy_thumbnail_key(file_id)
        filename, media_type = f"{stem}.png", "image/png"
        info = backend.object_info(thumb_key)
        if info is None:
            raise HTTPException(status_code=404, detail="thumbnail_not_found")
    return render_delivery(
        plan_stored_representation(
            backend,
            thumb_key,
            replace(
                delivery_request(request, filename, media_type, purpose),
                immutable=immutable,
            ),
            info=info,
        )
    )


@router.get(
    "/{file_id}/stl",
    summary="Serve any mesh file as STL for 3D preview",
    description=(
        "If the file is already STL it is served directly. 3MF and OBJ files are "
        "converted to binary STL by background Jobs on first viewer access. "
        "Pending previews return 202; failed previews return 422 with their reason."
    ),
)
def file_as_stl(
    file_id: int,
    request: Request,
    current_user: User = Depends(require_user),
    session: Session = Depends(get_session),
):
    f = _accessible_file(session, file_id, current_user)
    return stl_response(session, f, request)


def stl_response(
    session: Session,
    f: File,
    request: Request,
    purpose: DeliveryPurpose = DeliveryPurpose.TRANSFORMED,
):
    """Serve a mesh File as binary STL (cached). No access checks — callers
    are responsible for authorising access to *f* first."""
    stem = Path(f.original_filename).stem
    if Path(f.original_filename).suffix.lower() == ".stl":
        return serve_artifact(
            f,
            request,
            f"{stem}.stl",
            "application/sla",
            DeliveryPurpose.BROWSER_FETCH
            if purpose == DeliveryPurpose.TRANSFORMED
            else purpose,
        )

    from app.api.stl_response import derived_stl_response

    return derived_stl_response(session, f, request, purpose)


@router.get(
    "/{file_id}/viewer-mesh",
    summary="The compact mesh the 3D viewer reads",
    description=(
        "The meshoptimizer-encoded mesh derived for the 3D viewer "
        "(`backend/rust/src/viewer_mesh.rs` documents the layout). A Model's "
        "`files[].viewer_mesh_url` names it once it is derived; that versioned "
        "URL, requested for the signed-in account, may be cached without "
        "revalidation. 404 while none is ready: read `/files/{id}/stl` instead."
    ),
)
def file_viewer_mesh(
    file_id: int,
    request: Request,
    current_user: User = Depends(require_user),
    session: Session = Depends(get_session),
):
    f = _accessible_file(session, file_id, current_user)
    return viewer_mesh_response(session, f, request, account=current_user.id)


def viewer_mesh_response(
    session: Session,
    f: File,
    request: Request,
    purpose: DeliveryPurpose = DeliveryPurpose.TRANSFORMED,
    *,
    account: int | None = None,
):
    """Serve *f*'s compact viewer mesh, or 404 while none is ready.

    No access checks: authorise the caller first. Only the current version's
    URL, requested for ``account``, may be kept without revalidation; the
    browser cache is keyed by URL alone. A public share passes no account.
    """
    from app.api.derived_response import stored_output, stored_response
    from app.modules.library.model_views.viewer_meshes import viewer_mesh_version
    from app.modules.media.viewer_mesh import MEDIA_TYPE

    row = stored_output(session, f, DerivativeKind.VIEWER_MESH)
    if row is None:
        raise HTTPException(status_code=404, detail="viewer_mesh_not_ready")
    assert row.storage_key is not None
    return stored_response(
        row,
        request,
        purpose,
        filename=f"{Path(f.original_filename).stem}.psvm",
        media_type=MEDIA_TYPE,
        immutable=account is not None
        and request.query_params.get("v") == viewer_mesh_version(row.storage_key)
        and request.query_params.get("account") == str(account),
    )


@router.get(
    "/{file_id}/canonical-3mf",
    summary="Download an STL or 3MF Artifact as a compact canonical 3MF",
    description=(
        "A geometry-only, Deflate-compressed 3MF in millimetres: one object per "
        "unique mesh and one build item per placement, without slicer settings, "
        "thumbnails or metadata. The first request records demand and returns 202 "
        "while a background Job prepares it; later requests return the package, or "
        "422 with the reason it could not be made. The original stays unchanged. "
        "501 means this server was built without the native 3MF writer."
    ),
)
def file_as_canonical_3mf(
    file_id: int,
    request: Request,
    current_user: User = Depends(require_user),
    session: Session = Depends(get_session),
):
    from app.api.canonical_3mf_response import canonical_3mf_response

    f = _accessible_file(session, file_id, current_user)
    return canonical_3mf_response(session, f, request, DeliveryPurpose.DOWNLOAD)


@router.get(
    "/{file_id}/project-conversion",
    summary="Review or download a converted slicer project",
    description=(
        "Returns 202 while a background Job prepares the conversion, or 422 "
        "with its refusal reason. With `report=true` returns the report and "
        "digest once ready. To download a project whose report contains lost "
        "or unverified data, pass its digest as `acknowledged_report`; a missing "
        "or stale acknowledgement returns 409. 501 means the converter is unavailable."
    ),
    responses={
        200: {"model": ConversionReview, "description": "Conversion review or 3MF"}
    },
)
def file_as_project_conversion(
    file_id: int,
    request: Request,
    report: bool = False,
    acknowledged_report: str | None = None,
    current_user: User = Depends(require_user),
    session: Session = Depends(get_session),
):
    from app.api.project_conversion_response import project_conversion_response

    f = _accessible_file(session, file_id, current_user)
    return project_conversion_response(
        session, f, request, report=report, acknowledged_report=acknowledged_report
    )


@router.get(
    "/{file_id}/derivatives",
    response_model=list[DerivativeRead],
    summary="Derivative states of one Artifact at the current recipes",
    description=(
        "Every derivative kind that applies to the Artifact (metadata, thumbnail, "
        "toolpath, and requested viewer STL) with its state. `pending` means no attempt exists yet at the "
        "current recipe, so every value the kind supplies is still unknown."
    ),
)
def list_file_derivatives(
    file_id: int,
    current_user: User = Depends(require_user),
    session: Session = Depends(get_session),
) -> list[DerivativeRead]:
    from app.modules.derivatives import records

    file = _accessible_file(session, file_id, current_user)
    return records.read(session, file)


@router.post(
    "/{file_id}/derivatives/{kind}/retry",
    response_model=list[DerivativeRead],
    status_code=202,
    dependencies=[Depends(require_auth)],
    summary="Retry one failed or cancelled derivative of an Artifact",
)
def retry_file_derivative(
    file_id: int,
    kind: DerivativeKind,
    current_user: User = Depends(require_user),
    session: Session = Depends(get_session),
) -> list[DerivativeRead]:
    from app.modules.derivatives import records
    from app.modules.derivatives.kinds import definitions_for_kind, recipes_for
    from app.modules.work import nudge

    file = _accessible_file(session, file_id, current_user)
    rbac.require_model_collection_role(
        session,
        current_user,
        _model_collection_id(session, file),
        CollectionRole.EDIT,
    )
    recipes = recipes_for(file)
    if kind not in recipes:
        raise HTTPException(status_code=404, detail="derivative_kind_not_found")
    from app.modules.derivatives import policy
    from app.modules.derivatives.kinds import groups_for

    policy.lock(session)
    for group in groups_for(file):
        if kind in group.kinds:
            policy.require_enabled(session, group.definition)
    retryable = any(
        read.kind is kind and read.retryable for read in records.read(session, file)
    )
    if not retryable or not records.reset(session, file, {kind: recipes[kind]}):
        raise HTTPException(status_code=409, detail="derivative_not_retryable")
    session.commit()
    for definition in definitions_for_kind(kind):
        nudge(definition)
    return records.read(session, file)


def _model_collection_id(session: Session, file: File) -> int | None:
    model = session.get(Model, file.model_id)
    return model.collection_id if model is not None else None


@router.get(
    "/{file_id}/toolpath",
    summary="Bounded ASCII toolpath of a G-code Artifact",
    description=(
        "ASCII G-code is served from the Artifact itself. Binary G-code (.bgcode) "
        "is served from its toolpath derivative; while that is still being "
        "derived the response is 202 with the derivative's state, and a failed "
        "conversion answers 422 with its reason."
    ),
)
def get_toolpath(
    file_id: int,
    current_user: User = Depends(require_user),
    session: Session = Depends(get_session),
):
    from app.api.toolpath_response import toolpath_response

    file = _accessible_file(session, file_id, current_user)
    return toolpath_response(session, file)
