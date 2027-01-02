"""Cost reports for persisted printing workflows."""

from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import TypeAlias

import pytest
from sqlmodel import Session

from app.db.models import User
from app.db.models.attempt_receipts import ReceiptState
from app.db.models.production_attempts import ProductionAttempt, ProductionAttemptSource
from app.db.models.types import PrintJobState
from app.modules.printing.energy.attribution import Source
from app.modules.printing.expenses import attempt_receipts
from app.modules.printing.expenses.attempt_costs import compose_attempt
from app.schemas.attempt_receipts import EnergySummary, ManualAmounts, ReceiptRead
from app.schemas.expenses import ExpenseLine
from tests.factories import build_user

START = datetime(2026, 3, 29, tzinfo=UTC)


END = START + timedelta(days=2)


CUT = END + timedelta(days=1)


MakeAttempt: TypeAlias = Callable[..., int]


SaveReceipt: TypeAlias = Callable[..., ReceiptRead]


@pytest.fixture
def admin(db_session: Session) -> User:
    actor = build_user(db_session, superuser=True)
    db_session.commit()
    return actor


@pytest.fixture
def make_attempt(db_session: Session) -> MakeAttempt:
    ordinal = 0

    def make(
        finished_at: datetime = START,
        *,
        state: PrintJobState = PrintJobState.COMPLETED,
        length: int = 3600,
        error: str | None = None,
    ) -> int:
        nonlocal ordinal
        ordinal += 1
        attempt = ProductionAttempt(
            historical_job_id=1,
            ordinal=ordinal,
            file_id=1,
            model_id=1,
            remote_filename="=HYPERLINK(private.gcode)",
            source=ProductionAttemptSource.MANUAL,
            state=state,
            error=error,
            progress=1,
            started_at=finished_at - timedelta(seconds=length),
            finished_at=finished_at,
            created_at=START - timedelta(days=1),
        )
        db_session.add(attempt)
        db_session.commit()
        assert attempt.id is not None
        return attempt.id

    return make


@pytest.fixture
def save_receipt(db_session: Session, monkeypatch: pytest.MonkeyPatch) -> SaveReceipt:
    def save(
        attempt_id: int,
        *,
        currency: str = "EUR",
        material: str = "0",
        machine: str = "0",
        electricity: str | None = "0",
        mwh: int | None = 0,
        at: datetime = START,
        observed: int = 1800,
        lines: list[ExpenseLine] | None = None,
    ) -> ReceiptRead:
        attempt = db_session.get(ProductionAttempt, attempt_id)
        assert attempt is not None
        amounts = ManualAmounts(
            currency=currency,
            material=Decimal(material),
            machine=Decimal(machine),
            electricity=Decimal(electricity) if electricity is not None else None,
        )
        charge = compose_attempt(
            attempt, mwh, energy_estimated=False, manual=amounts, lines=lines or []
        )
        previous = attempt_receipts.latest(db_session, attempt_id)
        receipt = ReceiptRead(
            attempt_id=attempt_id,
            version=0,
            state=ReceiptState.CLOSED
            if not charge.missing
            else ReceiptState.PROVISIONAL,
            currency=currency,
            total=str(Decimal(f"{charge.total_micros}e-6"))
            if charge.total_micros is not None
            else None,
            estimated=False,
            missing=list(charge.missing),
            breakdown=charge.breakdown,
            energy=EnergySummary(
                source=Source.MEASURED_COUNTER if mwh is not None else None,
                energy_mwh=mwh,
                evidence={"counter": {"covered_microseconds": observed * 1_000_000}},
            ),
            manual=amounts,
            lines=lines or [],
            preview_hash="test",
        )
        monkeypatch.setattr(attempt_receipts, "utcnow", lambda: at.replace(tzinfo=None))
        result = attempt_receipts.persist(
            db_session,
            receipt,
            previous,
            actor_id=None,
            key=f"test-{at.isoformat()}",
            digest="x" * 64,
            reason="=PRIVATE_REASON",
        )
        db_session.commit()
        return result

    return save
