"""Settle old prints in pages; a print that just finished keeps its own Job.

An upgrade or a history import makes thousands of prints due at once. A page is
a fixed block of attempt identities, so its Job subject always names the same
prints and two pages never overlap.
"""

import time
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Self

from sqlalchemy import ColumnElement, or_, update
from sqlmodel import Session, col, select
from sqlmodel.sql.expression import SelectOfScalar

from app.core.time import utcnow
from app.db.affected import affected
from app.db.models import Printer
from app.db.models.attempt_receipts import AttemptSettlement, SettlementIssue
from app.db.models.production_attempts import ProductionAttempt

PAGE_PREFIX = "history/"
PAGE_ATTEMPTS = 500
SLICE_SECONDS = 10.0
JUST_FINISHED = timedelta(hours=1)


def slice_deadline() -> float:
    return time.monotonic() + SLICE_SECONDS


def just_finished(now: datetime) -> SelectOfScalar[int | None]:
    """Prints that ended lately, sought per printer through its finish-time index."""
    printer = col(ProductionAttempt.printer_id)
    ended = col(ProductionAttempt.finished_at) >= now - JUST_FINISHED
    return select(col(ProductionAttempt.id)).where(
        or_(printer.in_(select(Printer.id)) & ended, printer.is_(None) & ended)
    )


def _set_apart(session: Session, prints: ColumnElement[bool], now: datetime) -> None:
    session.execute(
        update(AttemptSettlement)
        .where(prints)
        .values(due_at=now, error_code=SettlementIssue.SET_APART)
        .execution_options(synchronize_session=False)
    )


def set_apart(session: Session, attempt_id: int) -> None:
    """Give a print that is still owed its own Job, which records its own error."""
    _set_apart(
        session,
        (col(AttemptSettlement.attempt_id) == attempt_id)
        & col(AttemptSettlement.due_at).is_not(None),
        utcnow(),
    )


@dataclass(frozen=True)
class HistoryPage:
    number: int

    @classmethod
    def containing(cls, attempt_id: int) -> Self:
        return cls(attempt_id // PAGE_ATTEMPTS)

    @classmethod
    def parse(cls, subject: str) -> Self | None:
        """The page ``subject`` names, or ``None`` for a single print."""
        if not subject.startswith(PAGE_PREFIX):
            return None
        return cls(int(subject[len(PAGE_PREFIX) :]))

    @property
    def subject(self) -> str:
        return f"{PAGE_PREFIX}{self.number}"

    @property
    def _prints(self) -> ColumnElement[bool]:
        first = self.number * PAGE_ATTEMPTS
        identity = col(AttemptSettlement.attempt_id)
        return (identity >= first) & (identity < first + PAGE_ATTEMPTS)

    def _owed(self, now: datetime) -> ColumnElement[bool]:
        return (
            self._prints
            & (col(AttemptSettlement.due_at) <= now)
            & col(AttemptSettlement.error_code).is_(None)
            & col(AttemptSettlement.attempt_id).not_in(just_finished(now))
        )

    def owed(self, session: Session) -> list[int]:
        return list(
            session.exec(
                select(AttemptSettlement.attempt_id)
                .where(self._owed(utcnow()))
                .order_by(col(AttemptSettlement.attempt_id))
            )
        )

    def withdraw(self, session: Session) -> None:
        session.execute(
            update(AttemptSettlement)
            .where(self._owed(utcnow()))
            .values(due_at=None, error_code=SettlementIssue.WITHDRAWN)
            .execution_options(synchronize_session=False)
        )

    def restore(self, session: Session) -> bool:
        """Owe the unsettled prints again. Settled ones are left alone."""
        return bool(
            affected(
                session,
                update(AttemptSettlement)
                .where(self._prints, col(AttemptSettlement.error_code).is_not(None))
                .values(due_at=utcnow(), error_code=None)
                .execution_options(synchronize_session=False),
            )
        )

    def set_apart(self, session: Session) -> None:
        """Give each print still owed its own Job after the page itself failed."""
        now = utcnow()
        _set_apart(session, self._owed(now), now)
