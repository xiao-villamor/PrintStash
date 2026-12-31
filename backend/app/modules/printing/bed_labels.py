"""Confirm a clear bed from the label on the printer.

Its token opens one printer and nothing else: what is on the bed, what comes next, how
a print came out, and that the bed is clear. The printer's administrator chooses if the
label is permission enough or the person has to sign in. The reasoning is in
docs/adr/0039-bed-labels.md.
"""

import secrets
from collections.abc import Iterable, Mapping
from dataclasses import dataclass

from sqlmodel import Session, col, select

from app.core.errors import ErrorKind, OperationError
from app.core.opaque_tokens import token_digest
from app.db.models import (
    BedLabelAccess,
    BedPhotoAccess,
    Model,
    OperatorGateState,
    Printer,
    PrinterBedLabel,
    PrinterRole,
    PrintJob,
    PrintJobState,
    PrintPhoto,
    PrintPhotoKind,
    User,
)
from app.db.models.types import DISPATCH_OUTCOME_UNKNOWN, PROVIDER_JOB_DISAPPEARED
from app.db.scopes import live
from app.db.stored_ids import stored_id
from app.db.transactions import begin_write
from app.modules.administration import audit
from app.modules.identity.printer_rbac import (
    effective_printer_role,
    require_printer_role,
    role_allows,
)
from app.modules.identity.rbac import accessible_live_model_ids_stmt
from app.modules.printing import (
    cameras,
    fleet,
    job_names,
    observations,
    print_photos,
    print_reviews,
)
from app.modules.printing.dispatch_wake import wake_dispatch_after_commit
from app.modules.printing.fleet_summary import fleet_summary
from app.schemas.bed_labels import (
    MOST_PRINTS,
    BedLabelRead,
    BedLabelWrite,
    BedNextPrint,
    BedPrint,
    BedPrintEnd,
    BedRead,
    ClearedPrint,
)
from app.schemas.fleet import FleetPrinterBoardRead, FleetSummary

_TOKEN_BYTES = 16
_UNSEEN_ENDS = frozenset({DISPATCH_OUTCOME_UNKNOWN, PROVIDER_JOB_DISAPPEARED})


def _not_found() -> OperationError:
    return OperationError("not_found", kind=ErrorKind.NOT_FOUND)


def _read(label: PrinterBedLabel) -> BedLabelRead:
    return BedLabelRead(
        path=f"/bed/{label.token}",
        access=label.access,
        photo_access=label.photo_access,
        created_at=label.created_at,
    )


def read(session: Session, user: User, printer_id: int) -> BedLabelRead | None:
    require_printer_role(session, user, printer_id, PrinterRole.ADMIN)
    label = session.get(PrinterBedLabel, printer_id)
    return None if label is None else _read(label)


def _authorize_policy(
    session: Session, user: User, printer_id: int, policy: BedLabelWrite
) -> None:
    require_printer_role(session, user, printer_id, PrinterRole.ADMIN)
    if policy.photo_access is BedPhotoAccess.LABEL:
        cameras.require_manage(session, user, printer_id)


def issue(
    session: Session, user: User, printer_id: int, policy: BedLabelWrite
) -> BedLabelRead:
    """Give the printer a new label. The one it had stops working."""
    begin_write(session, immediate=True)
    _authorize_policy(session, user, printer_id, policy)
    token = secrets.token_urlsafe(_TOKEN_BYTES)
    label = session.merge(
        PrinterBedLabel(
            printer_id=printer_id,
            token=token,
            token_hash=token_digest(token),
            access=policy.access,
            photo_access=policy.photo_access,
            created_by=user.id,
        )
    )
    session.flush()
    receipt = _read(label)
    _record(
        session,
        "printer.bed_label_created",
        printer_id,
        access=policy.access,
        photo_access=policy.photo_access,
    )
    return receipt


def set_access(
    session: Session, user: User, printer_id: int, policy: BedLabelWrite
) -> BedLabelRead:
    """Change who may use the label. The printed one stays valid."""
    begin_write(session, immediate=True)
    _authorize_policy(session, user, printer_id, policy)
    label = session.get(PrinterBedLabel, printer_id)
    if label is None:
        raise _not_found()
    label.access = policy.access
    label.photo_access = policy.photo_access
    session.add(label)
    session.flush()
    receipt = _read(label)
    _record(
        session,
        "printer.bed_label_changed",
        printer_id,
        access=policy.access,
        photo_access=policy.photo_access,
    )
    return receipt


def withdraw(session: Session, user: User, printer_id: int) -> None:
    begin_write(session, immediate=True)
    require_printer_role(session, user, printer_id, PrinterRole.ADMIN)
    label = session.get(PrinterBedLabel, printer_id)
    if label is None:
        session.rollback()
        return
    session.delete(label)
    session.flush()
    _record(session, "printer.bed_label_removed", printer_id)


def _record(session: Session, action: str, printer_id: int, **diff: str) -> None:
    audit.record(
        session,
        action=action,
        resource_type="printers",
        resource_id=printer_id,
        diff=diff,
    )


class SignInRequired(Exception):
    """The label works, for a person who signs in."""


@dataclass(frozen=True)
class Visit:
    """Somebody in front of a printer. ``user`` is None if nobody signed in."""

    printer: Printer
    user: User | None
    show_photos: bool
    reader: User | None
    """Whose Library access decides what is shown. An open label shows it to anybody."""


def visit(session: Session, token: str, user: User | None) -> Visit:
    """Let the holder of a label in. A label that does not work is always a 404.

    A signed-in person who may not print there uses an open label like anybody else,
    so what they do is not recorded as theirs.
    """
    found = session.exec(
        select(PrinterBedLabel.access, PrinterBedLabel.photo_access, Printer)
        .join(Printer, col(PrinterBedLabel.printer_id) == col(Printer.id))
        .where(PrinterBedLabel.token_hash == token_digest(token), live(Printer))
    ).first()
    if found is None:
        raise _not_found()
    access, photo_access, printer = found
    may_print = user is not None and role_allows(
        effective_printer_role(session, user, stored_id(printer)), PrinterRole.PRINT
    )
    if access is BedLabelAccess.ACCOUNT and not may_print:
        if user is None:
            raise SignInRequired
        raise OperationError("printer_permission_denied", kind=ErrorKind.FORBIDDEN)
    asks = access is BedLabelAccess.ACCOUNT
    show_photos = photo_access is BedPhotoAccess.LABEL or (
        photo_access is BedPhotoAccess.CAMERA
        and user is not None
        and cameras.can_view(session, user, stored_id(printer))
    )
    return Visit(
        printer, user if may_print else None, show_photos, user if asks else None
    )


def _lock_label(session: Session, token: str) -> None:
    session.exec(
        select(PrinterBedLabel.printer_id)
        .where(PrinterBedLabel.token_hash == token_digest(token))
        .with_for_update()
    ).first()


def _visit_to_write(session: Session, token: str, user: User | None) -> Visit:
    """Decide again inside the write: the label or the account may have ended since.

    The label is locked first, because the wait for it is where the others can end, and
    stays locked, so it cannot be withdrawn before the confirmation counts.
    """
    signed_in = None if user is None else (stored_id(user), user.auth_version)
    begin_write(session, immediate=True)
    _lock_label(session, token)
    session.expire_all()
    if signed_in is None:
        return visit(session, token, None)
    account = session.get(User, signed_in[0])
    works = (
        account is not None
        and account.is_active
        and account.deleted_at is None
        and account.auth_version == signed_in[1]
    )
    return visit(session, token, account if works else None)


def _on_the_bed(session: Session, printer: Printer) -> list[PrintJob]:
    return list(
        session.exec(
            select(PrintJob)
            .where(
                PrintJob.printer_id == stored_id(printer),
                PrintJob.operator_gate_state == OperatorGateState.PENDING,
                live(PrintJob),
            )
            .order_by(col(PrintJob.finished_at).desc(), col(PrintJob.id).desc())
            .limit(MOST_PRINTS)
        )
    )


def _ended(job: PrintJob) -> BedPrintEnd:
    if job.state is PrintJobState.COMPLETED:
        return BedPrintEnd.COMPLETED
    if job.state is PrintJobState.CANCELLED:
        return BedPrintEnd.CANCELLED
    return BedPrintEnd.UNKNOWN if job.error in _UNSEEN_ENDS else BedPrintEnd.FAILED


def _images(
    session: Session, reader: User | None, jobs: Iterable[PrintJob]
) -> dict[int, Model]:
    """The Models with a picture that *reader* may see, by ID. No reader sees all."""
    models = select(Model).where(
        col(Model.id).in_({job.model_id for job in jobs}),
        live(Model),
        col(Model.cover_filename).is_not(None)
        | col(Model.thumbnail_file_id).is_not(None),
    )
    if reader is not None:
        models = models.where(
            col(Model.id).in_(accessible_live_model_ids_stmt(session, reader))
        )
    return {stored_id(model): model for model in session.exec(models)}


def describe(session: Session, visitor: Visit) -> BedRead:
    printer, reader = visitor.printer, visitor.reader
    printer_id = stored_id(printer)
    summary = fleet_summary(
        session,
        {printer_id},
        snapshots=observations.snapshots(session, {printer_id}),
        reader=reader,
    )
    [board] = FleetSummary.model_validate(summary).printers
    ended = _on_the_bed(session, printer)
    upcoming = (
        None
        if board.next_job_id is None
        else session.get_one(PrintJob, board.next_job_id)
    )
    shown = ended if upcoming is None else [*ended, upcoming]
    images = _images(session, reader, shown)
    return BedRead(
        printer_name=printer.name,
        status=printer.status,
        waits_for_release=printer.operator_release_required,
        has_current_print=board.current_job_id is not None,
        current_name=board.current_job_name,
        remaining_minutes=board.remaining_minutes,
        paused_queue=board.drain_mode,
        maintenance=board.maintenance,
        prints=_prints(session, visitor, ended, images),
        next_print=_next(board, upcoming, images),
    )


def _prints(
    session: Session,
    visitor: Visit,
    ended: list[PrintJob],
    images: Mapping[int, Model],
) -> list[BedPrint]:
    files = job_names.job_files(session, visitor.reader, ended)
    photos = (
        print_photos.finish_photo_ids(session, [stored_id(job) for job in ended])
        if visitor.show_photos
        else {}
    )
    reviews = print_reviews.for_jobs(
        session, {stored_id(job): print_reviews.Run.of(job) for job in ended}
    )
    return [
        BedPrint(
            id=stored_id(job),
            name=job_names.display_name(job, files.get(job.file_id)),
            ended=_ended(job),
            finished_at=job.finished_at,
            has_image=job.model_id in images,
            has_finish_photo=stored_id(job) in photos,
            can_judge=_open(reviews[stored_id(job)]),
        )
        for job in ended
    ]


def _open(review: print_reviews.PrintReviewFields) -> bool:
    return review["can_review"] and review["review"] is None


def _next(
    board: FleetPrinterBoardRead, job: PrintJob | None, images: Mapping[int, Model]
) -> BedNextPrint | None:
    if job is None or board.next_job_name is None:
        return None
    return BedNextPrint(
        id=stored_id(job),
        name=board.next_job_name,
        has_image=job.model_id in images,
        start_at=board.next_start_at,
        hold_reason=job.hold_reason,
        blocked_reason=job.blocked_reason,
    )


def finish_photo(
    session: Session, visitor: Visit, job_id: int
) -> print_photos.PhotoContent:
    if not visitor.show_photos:
        raise _not_found()
    photo = session.exec(
        select(PrintPhoto)
        .join(PrintJob, col(PrintJob.id) == PrintPhoto.job_id)
        .where(
            PrintJob.id == job_id,
            PrintJob.printer_id == stored_id(visitor.printer),
            PrintJob.operator_gate_state == OperatorGateState.PENDING,
            live(PrintJob),
            PrintPhoto.kind == PrintPhotoKind.FINISH,
        )
    ).one_or_none()
    if photo is None:
        raise _not_found()
    return print_photos.read_thumbnail(photo)


def pictured(session: Session, visitor: Visit, job_id: int) -> Model:
    """The Model of a print on the bed or in this printer's queue."""
    job = session.get(PrintJob, job_id)
    if (
        job is None
        or job.deleted_at is not None
        or job.printer_id != visitor.printer.id
        or not (
            job.operator_gate_state is OperatorGateState.PENDING
            or job.state is PrintJobState.QUEUED
        )
    ):
        raise _not_found()
    model = _images(session, visitor.reader, [job]).get(job.model_id)
    if model is None:
        raise _not_found()
    return model


def clear(
    session: Session, token: str, user: User | None, prints: list[ClearedPrint]
) -> bool:
    """Confirm the bed for the prints that still wait. False if none did.

    A verdict somebody already gave stays as it is.
    """
    visitor = _visit_to_write(session, token, user)
    printer_id = stored_id(visitor.printer)
    by = None if visitor.user is None else stored_id(visitor.user)
    _, address = audit.current_audit_context()
    audit.set_audit_context(actor_id=by, ip=address)
    verdicts = {item.id: item.verdict for item in prints}
    waiting = session.exec(
        select(PrintJob)
        .where(
            col(PrintJob.id).in_(verdicts),
            PrintJob.printer_id == printer_id,
            PrintJob.operator_gate_state == OperatorGateState.PENDING,
            live(PrintJob),
        )
        .order_by(col(PrintJob.id))
        .with_for_update()
        .execution_options(populate_existing=True)
    ).all()
    if not waiting:
        session.rollback()
        return False
    judged: set[int] = set()
    for job in waiting:
        verdict = verdicts[stored_id(job)]
        if verdict is not None and print_reviews.record_first(
            session, visitor.user, job, verdict
        ):
            judged.add(job.model_id)
        fleet.release_bed(job, by=by)
        session.add(job)
    wake_dispatch_after_commit(session)
    session.flush()
    _record(session, "printer.bed_cleared_from_label", printer_id)
    for model_id in judged:
        print_reviews.published(model_id)
    return True
