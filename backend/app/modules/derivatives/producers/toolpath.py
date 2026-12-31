"""The ASCII toolpath of a binary G-code Artifact."""

from __future__ import annotations

import tempfile
import time
from pathlib import Path

from app.core.errors import OperationError
from app.core.time import utcnow
from app.db.models import DerivativeKind, DerivativeState, JobKind
from app.db.session import get_session_factory
from app.modules.storage.artifact_content import ArtifactContentError
from app.modules.storage.storage_backend.runtime import get_backend
from app.modules.storage.storage_ownership import adopt_publication, prepare_file
from app.modules.work.contracts import JobExecution

from .. import records
from ..kinds import group
from .runs import Outcome, announced, begin, fail


def _derive_toolpath(file_id: int, *, execution: JobExecution | None = None) -> Outcome:
    """A converted ASCII toolpath for a binary G-code Artifact."""
    from app.modules.media import toolpath

    begun = begin(file_id, JobKind.DERIVATIVES_TOOLPATH, execution=execution)
    if begun is None:
        return Outcome({})
    file_row, attempts = begun
    needed = attempts.keys()
    recipe = group(JobKind.DERIVATIVES_TOOLPATH).recipes_for(file_row.file_type)[
        DerivativeKind.TOOLPATH
    ]
    if DerivativeKind.TOOLPATH not in needed:
        return Outcome({})
    started = time.monotonic()
    with tempfile.TemporaryDirectory(prefix="printstash-toolpath-") as directory:
        try:
            output = toolpath.convert(file_row, Path(directory))
        except OperationError as exc:
            deterministic = exc.kind.value in {
                "unprocessable",
                "too_large",
                "not_found",
            }
            fail(
                attempts[DerivativeKind.TOOLPATH],
                exc.code,
                deterministic=deterministic,
            )
            return Outcome({DerivativeKind.TOOLPATH: DerivativeState.FAILED})
        except ArtifactContentError:
            fail(
                attempts[DerivativeKind.TOOLPATH],
                "invalid_source",
                deterministic=False,
            )
            return Outcome({DerivativeKind.TOOLPATH: DerivativeState.FAILED})
        backend = get_backend()
        key = backend.blob_key(
            "_derivatives",
            0,
            f"{file_row.sha256}-toolpath-r{recipe}-{attempts[DerivativeKind.TOOLPATH].token}.gcode",
        )
        with get_session_factory().scoped_session() as session:
            candidate = prepare_file(
                session,
                backend,
                key,
                output,
                object_kind="toolpath",
                sha256=None,
                move=True,
            )
            receipt = candidate.receipt
            records.mark_ready(
                session,
                attempts[DerivativeKind.TOOLPATH],
                now=utcnow(),
                storage_key=receipt.key,
                output={"size": receipt.size},
                duration_ms=int((time.monotonic() - started) * 1000),
            )
            session.flush()
            adopt_publication(session, candidate)
            session.commit()
    return Outcome({DerivativeKind.TOOLPATH: DerivativeState.READY})


derive_toolpath = announced(_derive_toolpath)
