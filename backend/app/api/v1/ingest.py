"""Ingestion endpoints: accept bytes or a URL, record the intent, return a Job.

Every endpoint here does the same three things and nothing heavier: stage the
bytes (streamed and hashed on the way in), record an ``IngestRequest`` with its
queued Job and staging lease in one transaction, and dispatch the job's
definition. Hashing into the vault, deduplication, parsing and thumbnails all
happen in background Jobs; poll ``GET /api/v1/jobs/{job_id}`` or subscribe to
``/api/v1/events/ws`` for progress.

These commands use synchronous SQL, storage and JobEngine ports. FastAPI runs
whole synchronous handlers in its bounded thread pool, keeping the event loop
free during acceptance as well as staging. Do not offload individual statements
from an async handler while passing its Session across execution boundaries.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from fastapi import (
    APIRouter,
    Depends,
    Form,
    HTTPException,
    Request,
    UploadFile,
    status,
)
from fastapi import (
    File as UploadFileParam,
)
from sqlmodel import Session

from app.api.command_actor import (
    CommandActor,
    command_session,
    require_command_writer,
    upload_ticket_actor,
)
from app.api.command_execution import bounded_command
from app.api.upload_intake import accept_staged as _accept_staged
from app.api.upload_intake import stage_upload as _stage_upload
from app.api.v1.ingest_target import require_ingest_target
from app.core.config import settings
from app.core.errors import OperationError
from app.core.logging import get_logger
from app.core.security import ApiKeyOperation, allow_scoped_api_key, get_token_payload
from app.db.models import (
    SUFFIX_TO_FILE_TYPE,
    FileRevisionStatus,
    IngestRequestKind,
)
from app.db.stored_ids import stored_id
from app.modules.identity import mcp_upload
from app.modules.ingestion import (
    archive_formats,
    importer,
    known_files,
    orca,
    requests,
    staging_leases,
)
from app.modules.ingestion import background as ingest_background
from app.modules.library import design_versions
from app.modules.work import service as work_service
from app.schemas.ingest import (
    ArchiveSelectRequest,
    ArchiveTrashedFileRead,
    ArchiveTrashedFilesRead,
    CollectionSelectRequest,
    FileSelectRequest,
    KnownFilesRead,
    KnownFilesRequest,
    UrlIngestRequest,
)
from app.schemas.jobs import JobAccepted

logger = get_logger(__name__)

router = APIRouter(prefix="/ingest", tags=["ingest"])


@dataclass(frozen=True)
class ModelUploadActor:
    actor: CommandActor
    collection_id: int | None = None


def authorize_model_upload(
    request: Request,
    payload: dict | None = Depends(get_token_payload),
) -> ModelUploadActor:
    credential = request.headers.get(mcp_upload.UPLOAD_TICKET_HEADER)
    if credential is None:
        return ModelUploadActor(require_command_writer(payload))
    resource = settings.mcp_public_url
    grant = mcp_upload.verify_upload_ticket(credential, resource) if resource else None
    if grant is None:
        raise HTTPException(status_code=401, detail="invalid_mcp_upload_ticket")
    return ModelUploadActor(upload_ticket_actor(grant), grant.collection_id)


def _resolve_name(model_name: Optional[str], original_filename: str) -> str:
    """Return a non-empty display name, falling back to the file stem."""
    stem = Path(original_filename).stem
    return (model_name or stem).strip() or stem


def _sliced_design_version(
    session: Session, resolution: orca.SourceResolution, source_hash: str | None
) -> int:
    """The Design Version sliced G-code belongs to, proven or refused.

    A verified source digest names its version exactly. Without one, the
    source filename must occur in a single version: two versions with the same
    filename are never told apart by guessing, and neither is the active one
    nor the newest assumed.
    """
    assert resolution.model is not None
    if source_hash:
        model_id, digest = stored_id(resolution.model), source_hash.lower()
        owner = design_versions.source_owner(session, digest)
        if owner is None or owner[0] != model_id:
            held = known_files.version_holding(session, model_id, digest)
            if held is None:
                raise HTTPException(
                    status_code=422, detail="orca_source_identity_conflict"
                )
            return held
        if owner[1] is not None:
            return owner[1]
    if len(resolution.design_version_ids) > 1:
        raise HTTPException(status_code=409, detail="orca_source_version_ambiguous")
    if not resolution.design_version_ids:
        raise HTTPException(status_code=404, detail="orca_source_not_found")
    return resolution.design_version_ids[0]


def _orca_suffix(original_filename: str) -> str:
    """Preserve Orca's compound G-code container extension."""
    if original_filename.lower().endswith(".gcode.3mf"):
        return ".gcode.3mf"
    return Path(original_filename).suffix.lower() or ".gcode"


@router.post(
    "/orca",
    response_model=JobAccepted,
    status_code=status.HTTP_202_ACCEPTED,
    summary="Ingest a sliced G-code file from OrcaSlicer",
    description=(
        "Multipart upload from the OrcaSlicer post-processing hook. The G-code is "
        "attached as a Revision when native_context names one exact existing "
        "source Model. Unknown or ambiguous single-object sources are rejected; "
        "multi-object or unidentified exports remain standalone unless strict "
        "mapping is requested. Its slicer metadata and thumbnail follow as "
        "derivatives. Returns a job_id to poll via GET /api/v1/jobs/{job_id}."
    ),
)
@bounded_command
def ingest_orca(
    file: UploadFile = UploadFileParam(..., description="The .gcode file"),
    model_name: Optional[str] = Form(None, description="Display name for the model"),
    collection: Optional[str] = Form(
        None, description="Optional collection, e.g. 'Functional/Brackets'"
    ),
    tags: Optional[str] = Form(None, description="Comma-separated tag list"),
    source_hash: Optional[str] = Form(
        None,
        description=(
            "Legacy source-mesh sha256. New hooks send native_context instead."
        ),
    ),
    native_context: Optional[str] = Form(
        None,
        description="Versioned normalized native OrcaSlicer context as JSON",
    ),
    strict_mapping: bool = Form(
        False,
        description="Reject exports that cannot attach to exactly one source Model",
    ),
    submission_id: Optional[str] = Form(
        None,
        description="Deterministic sha256 retry identity generated by the hook",
    ),
    revision_label: Optional[str] = Form(None, max_length=128),
    revision_status: Optional[FileRevisionStatus] = Form(None),
    revision_notes: Optional[str] = Form(None, max_length=4096),
    is_recommended: bool = Form(False),
    target_library_id: Optional[int] = Form(
        None,
        description="Write the blob into this external (NAS) library instead of vault",
    ),
    actor: CommandActor = Depends(require_command_writer),
) -> JobAccepted:
    with command_session(actor) as (session, current_user):
        if not file.filename:
            raise HTTPException(status_code=400, detail="filename_required")

        original_filename = Path(file.filename).name
        suffix = _orca_suffix(original_filename)
        if suffix not in {*ingest_background.GCODE_SUFFIXES, ".gcode.3mf"}:
            raise HTTPException(status_code=400, detail="unsupported_file_type")
        if source_hash and (
            len(source_hash) != 64
            or any(
                character not in "0123456789abcdefABCDEF" for character in source_hash
            )
        ):
            raise HTTPException(status_code=422, detail="source_hash_invalid")
        try:
            context = orca.parse_native_context(native_context)
        except orca.OrcaContextError as exc:
            raise HTTPException(status_code=422, detail=exc.code) from exc

        resolved_source_hash = source_hash
        attached_to_source = False
        if context is None:
            if strict_mapping:
                raise HTTPException(
                    status_code=422, detail="orca_source_metadata_required"
                )
            selection: dict[str, object] = {}
        else:
            resolution = orca.resolve_source_model(session, current_user, context)
            if resolution.status == "matched":
                assert resolution.model is not None
                design_version_id = _sliced_design_version(
                    session, resolution, source_hash
                )
                resolved_source_hash = resolution.model.hash
                attached_to_source = True
            elif (
                resolution.status == "not_found"
                and context.classification == "single_object"
            ):
                raise HTTPException(status_code=404, detail="orca_source_not_found")
            elif resolution.status == "ambiguous":
                raise HTTPException(status_code=409, detail="orca_source_ambiguous")
            elif strict_mapping:
                detail = (
                    "orca_multi_object_not_attachable"
                    if context.classification == "multi_object"
                    else "orca_source_metadata_required"
                )
                raise HTTPException(status_code=422, detail=detail)
            if source_hash and not attached_to_source:
                raise HTTPException(
                    status_code=422, detail="orca_source_identity_conflict"
                )
            selection = {"native_context": orca.stored_context(context)}
            if attached_to_source:
                selection["design_version_id"] = design_version_id
            if submission_id is not None:
                assert current_user.id is not None
                try:
                    selection["ingestion_key"] = orca.ingestion_key(
                        current_user.id, submission_id, context
                    )
                except orca.OrcaContextError as exc:
                    raise HTTPException(status_code=422, detail=exc.code) from exc
        if submission_id is not None and context is None:
            raise HTTPException(status_code=422, detail="orca_native_context_required")
        selection.update(
            {
                "trashed_match": known_files.TrashedMatch.IGNORE.value,
                "revision_label": revision_label,
                "revision_status": (
                    revision_status.value
                    if revision_status is not None
                    else FileRevisionStatus.NEEDS_TEST.value
                    if attached_to_source
                    else None
                ),
                "revision_notes": revision_notes,
                "is_recommended": is_recommended,
            }
        )
        require_ingest_target(
            session, current_user, collection, target_library_id=target_library_id
        )

        staged, staged_size, staged_hash = _stage_upload(file, suffix)
        return _accept_staged(
            session,
            kind=IngestRequestKind.UPLOAD,
            user=current_user,
            staged=staged,
            size=staged_size,
            sha256=staged_hash,
            original_filename=original_filename,
            model_name=orca.display_name(context, model_name, original_filename),
            collection=collection,
            tags=tags,
            source_hash=resolved_source_hash,
            file_type="gcode",
            target_library_id=target_library_id,
            selection=selection,
        )


@router.post(
    "/model",
    response_model=JobAccepted,
    status_code=status.HTTP_202_ACCEPTED,
    summary="Ingest a source file or resin slice",
    description=(
        "Multipart upload of a source file. The file is staged and committed as "
        "an Artifact by a background Job; geometry and a rendered thumbnail follow "
        "as derivatives where supported. Returns a job_id you can poll via "
        "GET /api/v1/jobs/{job_id}."
    ),
)
@bounded_command
@allow_scoped_api_key(ApiKeyOperation.UPLOAD)
def ingest_model(
    file: UploadFile = UploadFileParam(
        ...,
        description=(
            "A .stl, .3mf, .obj, .glb, .gltf, .ply, .3dm, .fbx, .step, .stp, .dxf, .ctb, or .goo file"
        ),
    ),
    model_name: Optional[str] = Form(None, description="Display name for the model"),
    collection: Optional[str] = Form(
        None, description="Optional collection, e.g. 'Functional/Brackets'"
    ),
    tags: Optional[str] = Form(None, description="Comma-separated tag list"),
    target_library_id: Optional[int] = Form(
        None,
        description="Write the blob into this external (NAS) library instead of vault",
    ),
    existing_model_id: Optional[int] = Form(
        None,
        ge=1,
        description=(
            "Use this Model, which already holds the same bytes, instead of leaving "
            "it untouched. Ask POST /ingest/known-files for it first."
        ),
    ),
    restore_existing: bool = Form(
        False, description="Restore the confirmed Model or file from the Trash"
    ),
    authorization: ModelUploadActor = Depends(authorize_model_upload),
) -> JobAccepted:
    with command_session(authorization.actor) as (session, current_user):
        if not file.filename:
            raise HTTPException(status_code=400, detail="filename_required")

        original_filename = Path(file.filename).name
        suffix = Path(original_filename).suffix.lower()
        if suffix not in ingest_background.SOURCE_SUFFIXES:
            raise HTTPException(status_code=400, detail="unsupported_file_type")
        require_ingest_target(
            session,
            current_user,
            collection,
            target_library_id=target_library_id,
            expected_collection_id=authorization.collection_id,
        )

        staged, staged_size, staged_hash = _stage_upload(file, suffix)
        return _accept_staged(
            session,
            kind=IngestRequestKind.UPLOAD,
            user=current_user,
            staged=staged,
            size=staged_size,
            sha256=staged_hash,
            original_filename=original_filename,
            model_name=_resolve_name(model_name, original_filename),
            collection=collection,
            tags=tags,
            file_type=SUFFIX_TO_FILE_TYPE[suffix].value,
            target_library_id=target_library_id,
            selection={
                "existing_model_id": existing_model_id,
                "restore_existing": restore_existing,
            }
            if existing_model_id is not None
            else None,
        )


@router.post(
    "/known-files",
    response_model=KnownFilesRead,
    summary="Which files about to be uploaded the library already holds",
    description=(
        "Answers for each digest the Model that already holds those bytes, live or "
        "in the Trash, so the person can confirm it before anything is uploaded. A "
        "match the caller may not edit is left out, as if it did not exist."
    ),
)
@bounded_command
@allow_scoped_api_key(ApiKeyOperation.UPLOAD)
def find_known_files(
    body: KnownFilesRequest,
    actor: CommandActor = Depends(require_command_writer),
) -> KnownFilesRead:
    with command_session(actor) as (session, current_user):
        return KnownFilesRead(
            matches=known_files.describe(
                session, current_user, [digest.lower() for digest in body.sha256]
            )
        )


@router.post(
    "/url",
    response_model=JobAccepted,
    status_code=status.HTTP_202_ACCEPTED,
    summary="Import a model from a direct file, a model page, a collection or a .zip URL",
    description=(
        "Records the URL for a background Job that downloads it server-side "
        "(SSRF-guarded). A direct mesh/G-code URL is imported; a .zip, a multi-file "
        "model page or a collection in review mode ends the Job with a manifest "
        "whose token (the Job id) selects what to import."
    ),
)
@bounded_command
def ingest_url(
    req: UrlIngestRequest,
    actor: CommandActor = Depends(require_command_writer),
) -> JobAccepted:
    with command_session(actor) as (session, current_user):
        if not req.url or not req.url.strip():
            raise HTTPException(status_code=400, detail="url_required")
        try:
            importer.validate_public_url(req.url.strip())
        except importer.ImportError_ as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        require_ingest_target(session, current_user, req.collection)

        assert current_user.id is not None
        request = requests.create(
            session,
            kind=IngestRequestKind.URL,
            owner_user_id=current_user.id,
            selection={"review": req.review},
            credential=req.thingiverse_cookie,
            source_url=req.url.strip(),
            collection=req.collection,
            tags=req.tags,
        )
        session.commit()
        work_service.dispatch(
            request.job_id, requests.DEFINITIONS[IngestRequestKind.URL]
        )
        return JobAccepted(job_id=request.job_id)


@router.post(
    "/archive/inspect",
    response_model=JobAccepted,
    status_code=status.HTTP_202_ACCEPTED,
    summary="Stage an archive and list its importable entries in the background",
    description=(
        "The archive is staged under a lease owned by the returned Job, which "
        "inspects it (zip-slip/zip-bomb guarded) and ends with an archive manifest. "
        "Select entries with POST /ingest/archive/{archive_id}/select, where "
        "archive_id is the manifest's archive_id (the Job id)."
    ),
)
@bounded_command
def inspect_archive_background(
    file: UploadFile = UploadFileParam(
        ..., description="A .zip, .7z, .rar, .tar, .tar.gz or .tgz archive"
    ),
    actor: CommandActor = Depends(require_command_writer),
) -> JobAccepted:
    with command_session(actor) as (session, current_user):
        if not file.filename:
            raise HTTPException(status_code=400, detail="filename_required")
        original_filename = Path(file.filename).name
        named = archive_formats.named_format(original_filename)
        suffix = archive_formats.archive_suffix(original_filename)
        if named is None or suffix is None:
            raise HTTPException(status_code=400, detail="unsupported_file_type")
        staged, staged_size, staged_hash = _stage_upload(file, suffix)
        # Only the leading bytes are read here; the Job reads the whole archive.
        if archive_formats.sniff_format(staged) is not named:
            staged.unlink(missing_ok=True)
            raise HTTPException(status_code=400, detail="archive_invalid")
        accepted = _accept_staged(
            session,
            kind=IngestRequestKind.ARCHIVE_INSPECT,
            user=current_user,
            staged=staged,
            size=staged_size,
            sha256=staged_hash,
            original_filename=original_filename,
        )
        accepted.message = "archive inspection queued"
        return accepted


@router.get(
    "/archive/{archive_id}/trashed-files",
    response_model=ArchiveTrashedFilesRead,
    summary="Which entries of an inspected archive are in the Trash",
    description=(
        "Lists the reviewed 3D entries whose bytes belong to a Model or file in the "
        "Trash that the caller may edit. Importing one without its confirmation "
        "fails; a match the caller may not edit is left out, as if it did not exist."
    ),
)
@bounded_command
def list_trashed_archive_entries(
    archive_id: str, actor: CommandActor = Depends(require_command_writer)
) -> ArchiveTrashedFilesRead:
    with command_session(actor) as (session, current_user):
        _request, manifest = requests.manifest_for(
            session, archive_id, kind="archive", user=current_user
        )
        digests: dict[str, str] = manifest.get("digests", {})
        trashed = {
            match.sha256: match
            for match in known_files.trashed(
                session, current_user, list(digests.values())
            )
        }
        return ArchiveTrashedFilesRead(
            matches=[
                ArchiveTrashedFileRead(entry_name=name, **trashed[digest].model_dump())
                for name, digest in digests.items()
                if digest in trashed
            ]
        )


@router.post(
    "/archive/{archive_id}/select",
    response_model=JobAccepted,
    status_code=status.HTTP_202_ACCEPTED,
    summary="Import selected entries from an inspected archive",
    description=(
        "Hands the inspected archive to a new Job that extracts the chosen entries "
        "and ingests each 3D file as its own Model, grouped under an auto-created "
        "Collection named after the archive."
    ),
)
@bounded_command
def select_archive_entries(
    archive_id: str,
    req: ArchiveSelectRequest,
    actor: CommandActor = Depends(require_command_writer),
) -> JobAccepted:
    with command_session(actor) as (session, current_user):
        manifest_request, manifest = requests.manifest_for(
            session, archive_id, kind="archive", user=current_user
        )
        documents = req.intake.documents if req.intake is not None else []
        if not req.names and not req.entry_ids and not documents:
            raise HTTPException(status_code=400, detail="no_entries_selected")
        require_ingest_target(session, current_user, req.collection)
        entries = list(manifest.get("entries", []))
        selected_names = list(req.names)
        if req.entry_ids:
            by_id = {entry["entry_id"]: entry["name"] for entry in entries}
            try:
                selected_names.extend(by_id[entry_id] for entry_id in req.entry_ids)
            except KeyError as exc:
                raise HTTPException(
                    status_code=400, detail="archive_entry_not_found"
                ) from exc
        known = {entry["name"] for entry in entries if entry.get("file_type")}
        chosen = [name for name in dict.fromkeys(selected_names) if name in known]
        if not chosen and (selected_names or not documents):
            raise HTTPException(status_code=400, detail="no_importable_files")

        if req.intake is not None:
            from app.modules.ingestion.archive_plan import validate_selection
            from app.schemas.ingest import ArchiveEntryRead

            validate_selection(
                req.intake,
                [ArchiveEntryRead.model_validate(entry) for entry in entries],
                chosen,
            )
        restore = {item.entry_name: item.model_id for item in req.restore}
        if not restore.keys() <= set(chosen):
            raise HTTPException(status_code=400, detail="archive_entry_not_found")
        assert current_user.id is not None
        request = requests.create(
            session,
            kind=IngestRequestKind.ARCHIVE_SELECTION,
            owner_user_id=current_user.id,
            selection={
                "names": chosen,
                "archive_name": manifest.get("archive_name"),
                # A manifest reviewed before nested archives opened only the
                # uploaded archive and recorded neither field.
                "archive_layers": manifest["archive_layers"]
                if "archive_layers" in manifest
                else 1,
                "archive_folders": [
                    archive["path"] for archive in manifest["expanded_archives"]
                ]
                if "expanded_archives" in manifest
                else [],
                **(
                    {"intake": req.intake.model_dump()}
                    if req.intake is not None
                    else {}
                ),
                **({"restore": restore} if restore else {}),
            },
            collection=req.collection,
            tags=req.tags,
            source_url=manifest.get("source_url"),
        )
        try:
            staging_leases.transfer_job_leases(
                session, from_job_id=manifest_request.job_id, to_job_id=request.job_id
            )
        except staging_leases.StagingLeaseError as exc:
            session.rollback()
            raise HTTPException(status_code=410, detail="archive_expired") from exc
        requests.claim_manifest(session, manifest_request)
        session.commit()
        work_service.dispatch(
            request.job_id, requests.DEFINITIONS[IngestRequestKind.ARCHIVE_SELECTION]
        )
        return JobAccepted(job_id=request.job_id)


@router.post(
    "/url/files/{files_token}/select",
    response_model=JobAccepted,
    status_code=status.HTTP_202_ACCEPTED,
    summary="Import selected files from a multi-file model page",
    description=(
        "Downloads only the chosen files from a previously listed model page "
        "(see the model_files_manifest job result) and ingests each as its own Model."
    ),
)
@bounded_command
def select_model_files(
    files_token: str,
    req: FileSelectRequest,
    actor: CommandActor = Depends(require_command_writer),
) -> JobAccepted:
    with command_session(actor) as (session, current_user):
        try:
            _source, manifest = requests.manifest_for(
                session, files_token, kind="model_files", user=current_user
            )
        except OperationError as exc:
            raise HTTPException(status_code=404, detail="files_not_found") from exc
        if not req.file_ids:
            raise HTTPException(status_code=400, detail="no_files_selected")
        wanted = set(req.file_ids)
        chosen = [f for f in manifest.get("files", []) if f.get("file_id") in wanted]
        if not chosen:
            raise HTTPException(status_code=400, detail="no_files_selected")
        require_ingest_target(session, current_user, req.collection)

        assert current_user.id is not None
        request = requests.create(
            session,
            kind=IngestRequestKind.URL_SELECTION,
            owner_user_id=current_user.id,
            selection={"files": chosen},
            source_url=manifest.get("page_url"),
            collection=req.collection,
            tags=req.tags,
        )
        requests.claim_manifest(session, _source)
        session.commit()
        work_service.dispatch(
            request.job_id, requests.DEFINITIONS[IngestRequestKind.URL_SELECTION]
        )
        return JobAccepted(job_id=request.job_id)


@router.post(
    "/collection/{collection_token}/select",
    response_model=JobAccepted,
    status_code=status.HTTP_202_ACCEPTED,
    summary="Import selected members from a reviewed collection",
    description=(
        "Imports the chosen members of a previously resolved collection (see the "
        "collection_manifest job result) into the target collection."
    ),
)
@bounded_command
def select_collection_members(
    collection_token: str,
    req: CollectionSelectRequest,
    actor: CommandActor = Depends(require_command_writer),
) -> JobAccepted:
    with command_session(actor) as (session, current_user):
        try:
            source, manifest = requests.manifest_for(
                session, collection_token, kind="collection", user=current_user
            )
        except OperationError as exc:
            raise HTTPException(status_code=404, detail="collection_not_found") from exc
        if not req.member_ids:
            raise HTTPException(status_code=400, detail="no_members_selected")
        wanted = set(req.member_ids)
        chosen = [
            m for m in manifest.get("members", []) if m.get("source_id") in wanted
        ]
        if not chosen:
            raise HTTPException(status_code=400, detail="no_members_selected")
        # The user cleared the parent collection when the manifest was created;
        # re-check in case permissions changed, and allow an override parent.
        target = (
            ingest_background.collection_target(
                req.collection, manifest.get("title", "")
            )
            if req.collection
            else str(manifest.get("target_collection") or "")
        )
        require_ingest_target(session, current_user, req.collection)

        assert current_user.id is not None
        request = requests.create(
            session,
            kind=IngestRequestKind.COLLECTION,
            owner_user_id=current_user.id,
            selection={"members": chosen, "target_collection": target},
            tags=req.tags,
        )
        requests.claim_manifest(session, source)
        session.commit()
        work_service.dispatch(
            request.job_id, requests.DEFINITIONS[IngestRequestKind.COLLECTION]
        )
        return JobAccepted(job_id=request.job_id)
