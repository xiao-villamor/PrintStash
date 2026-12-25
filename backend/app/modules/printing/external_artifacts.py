"""Keep the file behind a print that somebody started on the printer itself.

A Bambu printer keeps the running project in its cache for a limited time.
Capture is best effort: when the file cannot be fetched the job stays a
metadata-only record that says why.
"""

from __future__ import annotations

import asyncio
import tempfile
from pathlib import Path
from urllib.parse import unquote, urlparse

from printstash_core.printers import ArtifactCaptureClient

from app.core.config import settings
from app.core.logging import get_logger
from app.core.time import utcnow
from app.db.models import FileType, PrintJob
from app.db.session import SessionFactory
from app.db.transactions import begin_write
from app.modules.ingestion import ingestion
from app.modules.printing import production_attempts
from app.modules.printing.printer_jobs import UNCLASSIFIED_CAPTURE_FAILURE
from app.modules.storage.hashing import sha256_file

logger = get_logger("app.modules.printing.printer_hub")


async def capture_external_artifact(
    session_factory: SessionFactory,
    printer_id: int,
    job_id: int,
    remote_path: str,
    client: ArtifactCaptureClient,
) -> None:
    """Best-effort Bambu cache recovery, outside the MQTT callback thread."""

    max_mb = settings.bambu_external_capture_max_mb
    if max_mb <= 0:
        await asyncio.to_thread(
            mark_capture_failed,
            session_factory,
            job_id,
            "external_artifact_capture_disabled",
            "External artifact capture is disabled by configuration.",
        )
        return
    try:
        from app.modules.storage.capacity import CapacityManager, CapacityResource
        from app.modules.storage.capacity_estimates import vault_allocation

        maximum = max_mb * 1024 * 1024
        resources = [
            CapacityResource.for_path(
                settings.staging_dir,
                maximum,
                role="printer capture staging",
            ),
            vault_allocation(maximum, role="printer capture publication"),
        ]
        with CapacityManager(session_factory).hold(
            f"printer-capture:{job_id}", resources
        ):
            with tempfile.TemporaryDirectory(
                prefix="printstash-bambu-", dir=settings.staging_dir
            ) as tmp:
                leaf = Path(unquote(urlparse(remote_path).path)).name or "external.3mf"
                staged = Path(tmp) / leaf
                await client.download_artifact(remote_path, staged, max_bytes=maximum)
                await asyncio.to_thread(
                    persist_external_artifact, session_factory, job_id, staged, leaf
                )
    except asyncio.CancelledError:
        raise
    except Exception as exc:  # noqa: BLE001 - metadata-only is a valid outcome
        detail = getattr(exc, "action_code", None) or getattr(
            exc, "code", UNCLASSIFIED_CAPTURE_FAILURE
        )
        message = str(exc) or detail
        logger.info(
            "external artifact capture unavailable for printer=%s job=%s: %s",
            printer_id,
            job_id,
            detail,
        )
        await asyncio.to_thread(
            mark_capture_failed, session_factory, job_id, detail, message
        )


def persist_external_artifact(
    session_factory: SessionFactory, job_id: int, staged: Path, filename: str
) -> None:
    lowered = filename.lower()
    file_type = FileType.THREE_MF if lowered.endswith(".3mf") else FileType.GCODE
    blob_hash = sha256_file(staged)
    with session_factory.session() as session:
        job = session.get(PrintJob, job_id)
        if job is None or job.source != "external":
            return
        display = job.external_display_name or Path(filename).stem or "External print"
        model, _created = ingestion.resolve_or_create_model(
            session,
            dedup_hash=blob_hash,
            model_name=display,
        )
        file_row = ingestion.persist_artifact(
            session,
            ingestion.ArtifactCommand(
                model=model,
                staged_path=staged,
                original_filename=filename,
                file_type=file_type,
                blob_hash=blob_hash,
                design=ingestion.SourceDesign(blob_hash),
                ingestion_key=f"bambu-job-{job_id}",
            ),
            session_factory=session_factory,
        )
        begin_write(session, immediate=True)
        job = production_attempts.lock_job(session, job_id)
        if job is None:
            return
        assert file_row.id is not None
        job.file_id = file_row.id
        job.model_id = file_row.model_id
        job.artifact_evidence = (
            "project_archived" if file_type == FileType.THREE_MF else "gcode_archived"
        )
        job.artifact_capture_error = None
        job.artifact_capture_error_code = None
        job.artifact_capture_error_message = None
        job.updated_at = utcnow()
        session.add(job)
        production_attempts.record(session, job)
        session.commit()


def mark_capture_failed(
    session_factory: SessionFactory, job_id: int, error: str, message: str | None = None
) -> None:
    with session_factory.session() as session:
        job = session.get(PrintJob, job_id)
        if job is None or job.artifact_evidence not in (
            "capture_pending",
            "capture_failed",
        ):
            return
        job.artifact_evidence = "capture_failed"
        job.artifact_capture_error = error[:1024]
        job.artifact_capture_error_code = error[:128]
        job.artifact_capture_error_message = (message or error)[:1024]
        job.updated_at = utcnow()
        session.add(job)
        session.commit()
