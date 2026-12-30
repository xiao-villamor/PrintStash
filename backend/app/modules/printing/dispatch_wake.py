"""Wake the parked queue dispatcher when work becomes routable."""

from sqlmodel import Session

from app.db.models import JobKind
from app.modules import work
from app.modules.work.sources import clear_idle, wake
from app.modules.work.submission import nudge_after_commit


def wake_dispatch() -> None:
    """New or released fleet work: unpark the dispatcher and nudge it."""
    clear_idle(JobKind.PRINTING_DISPATCH)
    work.nudge(JobKind.PRINTING_DISPATCH)


def wake_dispatch_after_commit(session: Session) -> None:
    """Release waiting work together with the change that makes it routable.

    The wake is part of the caller's transaction: rolling back leaves the
    dispatcher parked. Which job may start, and where, is still the drain's
    decision.
    """
    wake(session, JobKind.PRINTING_DISPATCH)
    nudge_after_commit(session, JobKind.PRINTING_DISPATCH)
