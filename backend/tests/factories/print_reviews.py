"""Builder for the verdict a person gave a completed print."""

from __future__ import annotations

from typing import Any

from sqlmodel import Session

from app.db.models import PrintJob, PrintReview, PrintVerdict
from tests.factories._support import save


def build_print_review(
    session: Session,
    job: PrintJob,
    *,
    verdict: PrintVerdict = PrintVerdict.BAD,
    **overrides: Any,
) -> PrintReview:
    """The stored verdict alone: no revision is promoted or demoted for it."""
    return save(session, PrintReview(job_id=job.id, verdict=verdict, **overrides))
