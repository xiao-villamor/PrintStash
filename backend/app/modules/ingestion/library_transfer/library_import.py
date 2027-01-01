"""Merging a portable archive into the library.

Owns the order of an import. The whole archive is validated before the first write.
Then come the Models with their Artifacts, the compositions, the part groups, the Print
Jobs with the source images in one commit, and the Saved Views. Each step commits on its
own, so an interrupted import keeps what it finished. A retry finds those rows and skips
them.
"""

from __future__ import annotations

import tempfile
import uuid
import zipfile
from datetime import datetime
from pathlib import Path
from typing import Any

from sqlmodel import Session, select

from app.core.config import settings
from app.db.models import File, Model, PrintJob, User
from app.db.session import get_session_factory
from app.db.transactions import rollback_on_failure
from app.modules.ingestion.library_transfer import (
    import_compositions,
    import_covers,
    import_models,
    import_part_groups,
    import_preflight,
    saved_views,
)
from app.modules.storage import capacity_estimates
from app.modules.storage.capacity import CapacityManager


def import_archive(
    session: Session,
    archive_path: Path,
    user: User,
    *,
    progress: import_models.Progress | None = None,
) -> dict[str, int]:
    """Import the archive and return how many rows were created and skipped.

    ``provenance_conflicts`` is present only when an imported override or link lost to
    one the library already had. Files are extracted under staging, on the library's
    mount, so each one is published by hard link.

    A failure ends the transaction before the space held for the import is released,
    because the release writes on another connection.
    """
    assert user.id is not None
    with zipfile.ZipFile(archive_path) as archive:
        validated = import_preflight.validate_archive(archive)
        manifest = validated.manifest
        if progress is not None:
            progress(0, validated.artifact_count, 0, 0, None)
        with (
            CapacityManager(get_session_factory()).hold(
                f"archive-import:{uuid.uuid4().hex}",
                capacity_estimates.archive_import(validated.uncompressed_size),
            ),
            tempfile.TemporaryDirectory(
                prefix="printstash-import-", dir=settings.staging_dir
            ) as tempdir,
            rollback_on_failure(session),
        ):
            imported = import_models.import_models(
                session,
                archive,
                validated,
                user,
                staging_dir=Path(tempdir),
                progress=progress,
            )
            import_compositions.import_compositions(
                session,
                manifest.multipart_models,
                user,
                imported.models,
                imported.files,
            )
            if not validated.has_standalone_compositions:
                import_part_groups.restore_legacy_compositions(
                    session, manifest.models, user, imported.models, imported.files
                )
            import_part_groups.restore_part_groups(
                session, manifest.models, imported.models, imported.files
            )

        with import_covers.committed_with_covers(
            session, archive, validated.sidecar, imported.models, user
        ):
            imported_jobs = _import_print_jobs(
                session, manifest.print_jobs, imported.models, imported.files
            )
        result = {
            "created_models": imported.created_models,
            "created_files": imported.created_files,
            "skipped_files": imported.skipped_files,
            "imported_jobs": imported_jobs,
        }
        if imported.provenance_conflicts:
            result["provenance_conflicts"] = imported.provenance_conflicts
        saved_views.import_saved_views(session, user, manifest.saved_views)
        return result


def _import_print_jobs(
    session: Session,
    jobs: list[dict[str, Any]],
    source_models: dict[int, Model],
    source_files: dict[int | None, File],
) -> int:
    """Stage the Print Jobs the library does not have, and return how many.

    A Print Job whose Model or file did not travel is left out.
    """
    imported_jobs = 0
    for job_data in jobs:
        model_source_id = job_data.get("model_source_id")
        if model_source_id is None:
            continue
        model = source_models.get(model_source_id)
        file_row = source_files.get(job_data.get("file_source_id"))
        if model is None or file_row is None:
            continue
        assert model.id is not None and file_row.id is not None
        started_at = (
            datetime.fromisoformat(job_data["started_at"])
            if job_data.get("started_at")
            else None
        )
        duplicate = session.exec(
            select(PrintJob).where(
                PrintJob.model_id == model.id,
                PrintJob.file_id == file_row.id,
                PrintJob.remote_filename == job_data["remote_filename"],
                PrintJob.started_at == started_at,
            )
        ).first()
        if duplicate:
            continue
        session.add(
            PrintJob(
                model_id=model.id,
                file_id=file_row.id,
                remote_filename=job_data["remote_filename"],
                printer_name=job_data.get("printer_name"),
                state=job_data["state"],
                source=job_data.get("source") or "archive",
                filament_used_g=job_data.get("filament_used_g"),
                actual_duration_s=job_data.get("actual_duration_s"),
                cost=job_data.get("cost"),
                filament_g_effective=job_data.get("filament_g_effective"),
                start_requested_at=(
                    datetime.fromisoformat(job_data["start_requested_at"])
                    if job_data.get("start_requested_at")
                    else None
                ),
                started_at=started_at,
                finished_at=(
                    datetime.fromisoformat(job_data["finished_at"])
                    if job_data.get("finished_at")
                    else None
                ),
                start_time_known=job_data.get("start_time_known") is True,
                finish_time_known=job_data.get("finish_time_known") is True,
            )
        )
        imported_jobs += 1
    return imported_jobs
