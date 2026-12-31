"""Builders for the failure detector, the printers it watches and its alerts.

A print is watched only while its printer has the switch on and a detector
exists: a test of a watched print needs all three rows.
"""

from __future__ import annotations

from datetime import timedelta
from typing import Any

from sqlmodel import Session

from app.core.time import utcnow
from app.db.models import (
    FailureDetector,
    Printer,
    PrinterFailureSettings,
    PrintFailureAlert,
    PrintFailureWatch,
    PrintJob,
)
from app.db.models.failure_alerts import DetectorKind, FailureSensitivity
from tests.factories._support import save


def build_failure_detector(session: Session, **overrides: Any) -> FailureDetector:
    """The vault's one detector: a server at addresses that do not resolve.

    ``kind=DetectorKind.MODEL`` is PrintStash looking by itself, which has none.
    """
    if overrides.setdefault("kind", DetectorKind.SERVER) is DetectorKind.SERVER:
        overrides.setdefault("url", "http://detector.invalid:3333")
        overrides.setdefault("photo_base_url", "http://printstash.invalid:8000")
    overrides.setdefault("updated_by", None)
    return save(session, FailureDetector(**overrides))


def build_failure_settings(
    session: Session,
    printer: Printer,
    *,
    enabled: bool = True,
    sensitivity: FailureSensitivity = FailureSensitivity.NORMAL,
) -> PrinterFailureSettings:
    """A printer's switch, on unless asked otherwise."""
    assert printer.id is not None
    return save(
        session,
        PrinterFailureSettings(
            printer_id=printer.id,
            enabled=enabled,
            sensitivity=sensitivity,
            updated_by=None,
        ),
    )


def build_failure_watch(
    session: Session, job: PrintJob, *, due: bool = True, **overrides: Any
) -> PrintFailureWatch:
    """The evidence about one print. Not due means its next photo is a minute away."""
    assert job.id is not None
    assert job.printer_id is not None
    now = utcnow()
    overrides.setdefault("due_at", now if due else now + timedelta(minutes=1))
    return save(
        session,
        PrintFailureWatch(job_id=job.id, printer_id=job.printer_id, **overrides),
    )


def build_failure_alert(
    session: Session, job: PrintJob, **overrides: Any
) -> PrintFailureAlert:
    """An open alert about a print."""
    assert job.id is not None
    assert job.printer_id is not None
    overrides.setdefault("raised_at", utcnow())
    return save(
        session,
        PrintFailureAlert(job_id=job.id, printer_id=job.printer_id, **overrides),
    )
