from pathlib import PurePosixPath
from unicodedata import normalize
from uuid import uuid4

from sqlalchemy.exc import IntegrityError
from sqlmodel import Session

from app.core.config import settings
from app.core.errors import ErrorKind, OperationError
from app.core.time import utcnow
from app.db.models import (
    File,
    FileRevisionStatus,
    FileType,
    Model,
    SliceRequest,
    SliceStage,
    User,
)
from app.db.revision_choices import lock_live_model
from app.db.session import get_session_factory
from app.db.stored_ids import stored_id
from app.modules.ingestion import ingestion, known_files, staging_leases
from app.modules.library import design_versions
from app.modules.storage import storage
from app.modules.storage.capacity import CapacityManager, CapacityResource
from app.modules.work import events
from app.schemas.slicing import SlicePlan, SliceResult, SliceStatus

from . import access, repository, staging


def _filename(original: str, slice_id: str) -> str:
    leaf = PurePosixPath(normalize("NFKC", original).replace("\\", "/")).name
    basename = leaf.rsplit(".", 1)[0]
    readable = "".join(c if c.isalnum() or c in "_-" else " " for c in basename)
    stem = " ".join(readable.split())[:56].strip(" -_") or "slice"
    return storage.validate_leaf_name(f"{stem}-{slice_id[:10]}.gcode")


def _metadata(plan: SlicePlan, result: SliceResult) -> dict[str, object]:
    selected = plan.configuration.settings
    return {
        "slicer_name": plan.engine.name[:64],
        "slicer_version": plan.engine.version,
        "printer_model": plan.profile.machine_model,
        "nozzle_diameter_mm": plan.profile.nozzle_mm,
        "material_type": plan.profile.material,
        "estimated_time_s": round(result.seconds),
        "layer_count": result.layers,
        "filament_weight_g": result.grams,
        "filament_cost": result.filament_cost,
        "layer_height_mm": selected.layer_height,
        "first_layer_height_mm": (selected.expert or {}).get(
            "initial_layer_print_height", plan.profile.initial_layer_height_mm
        ),
        "infill_percent": selected.sparse_infill_density,
        "wall_loops": selected.wall_loops,
        "top_shell_layers": selected.top_shell_layers,
        "bottom_shell_layers": selected.bottom_shell_layers,
        "support_material": selected.enable_support,
        "material_requirements": [
            {
                "tool_index": index,
                "material_type": plan.profile.material,
                "color_hex": plan.configuration.filaments[index].color,
            }
            for index, grams in enumerate(result.filament_grams)
            if grams > 0
        ]
        if result.filament_grams
        else [{"tool_index": 0, "material_type": plan.profile.material}],
    }


def save(
    session: Session, user: User, slice_id: str, revision_label: str | None = None
) -> SliceStatus:
    actor_id, auth_version = stored_id(user), user.auth_version
    status = repository.status(repository.owned(session, user, slice_id))
    if status.stage == SliceStage.SAVED:
        return status
    if status.plan.extras:
        raise OperationError("slicing_mixed_sources", kind=ErrorKind.CONFLICT)
    lease = staging.draft(session, user, status)
    result, job_id = status.result, status.job_id
    assert result is not None and job_id is not None
    model = session.get(Model, status.model_id)
    source = session.get(File, status.source_file_id)
    if model is None or source is None:
        raise OperationError("slicing_stale", kind=ErrorKind.CONFLICT)
    filename = _filename(source.original_filename, slice_id)

    def pending(transaction: Session) -> SliceRequest:
        actor = access.account(transaction, actor_id, auth_version)
        row = repository.owned(transaction, actor, slice_id, lock=True)
        if (
            repository.stage_of(row) != SliceStage.COMPLETED
            or row.job_id != job_id
            or row.design_version_id != status.design_version_id
            or repository.plan_of(row) != status.plan
            or repository.summary(row).result != result
        ):
            raise OperationError("slicing_stale", kind=ErrorKind.CONFLICT)
        return row

    def before_writeback() -> None:
        pending(session)

    def record(transaction: Session, revision: File) -> None:
        locked = lock_live_model(transaction, status.model_id)
        if locked is None:
            raise OperationError("model_not_found", kind=ErrorKind.NOT_FOUND)
        row = pending(transaction)
        if row.design_version_id != revision.design_version_id:
            raise OperationError("slicing_stale", kind=ErrorKind.CONFLICT)
        row.stage = SliceStage.SAVED
        row.revision_file_id = stored_id(revision)
        row.expires_at = None
        locked.updated_at = utcnow()
        lease.expires_at = utcnow()

    manager = CapacityManager(get_session_factory())
    allocation = CapacityResource.for_path(
        settings.incoming_dir, lease.size_bytes, role="slice save"
    )
    try:
        custody = staging_leases.open_job_input(session, job_id)
        session.commit()
        with (
            manager.hold(f"save-slice:{uuid4().hex}", [allocation], transient=True),
            custody as path,
            staging.gcode(path, result.sha256) as copy,
        ):
            destination = ingestion.resolve_write_target(
                session,
                model=model,
                original_filename=filename,
                collection=None,
                target_library_id=None,
            )
            command = ingestion.ArtifactCommand(
                model=model,
                original_filename=filename,
                staged_path=copy.path,
                file_type=FileType.GCODE,
                blob_hash=result.sha256,
                design=design_versions.ExistingDesign(status.design_version_id),
                destination=destination,
                revision=ingestion.Revision(
                    label=revision_label,
                    status=FileRevisionStatus.NEEDS_TEST,
                    auto_recommend_first_gcode=False,
                    manual_promotion_only=True,
                ),
                meta=_metadata(status.plan, result),
                ingestion_key=f"slice:{slice_id}",
                distinct_within=known_files.DistinctWithin.DESIGN_VERSION,
                on_reserved=before_writeback
                if isinstance(destination, ingestion.ExternalWriteback)
                else None,
                on_recorded=record,
            )
            ingestion.persist_artifact(session, command)
    except staging_leases.StagingLeaseError as exc:
        current = repository.status(repository.owned(session, user, slice_id))
        if current.stage == SliceStage.SAVED:
            return current
        raise OperationError("slicing_expired", kind=ErrorKind.GONE) from exc
    except FileExistsError as exc:
        raise OperationError("slicing_stale", kind=ErrorKind.CONFLICT) from exc
    except IntegrityError, known_files.BytesAlreadyPresent:
        session.rollback()
        replay = repository.status(repository.owned(session, user, slice_id))
        if replay.stage != SliceStage.SAVED:
            raise
        return replay
    current = repository.status(repository.owned(session, user, slice_id))
    if current.stage != SliceStage.SAVED:
        raise OperationError("slicing_stale", kind=ErrorKind.CONFLICT)
    events.model_changed(status.model_id)
    return current
