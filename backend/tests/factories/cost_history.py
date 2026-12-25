"""A vault whose financial records change through the commands that own them."""

from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from random import Random

from sqlalchemy import case
from sqlmodel import Session, col, func, select

from app.db.models import Printer, PrintJob, PrintJobState, User
from app.db.models.attempt_receipts import AttemptReceipt, ReceiptState
from app.db.models.cost_lots import CostLot, CostLotAttempt, LotState
from app.db.models.energy_rollups import EnergyRollup
from app.db.models.expense_catalog import ExpenseCategory
from app.db.models.production_attempts import ProductionAttempt
from app.db.models.shipments import (
    ClaimState,
    Shipment,
    ShipmentAction,
    ShipmentClaim,
    ShipmentState,
)
from app.modules.library.trash import hard_delete_printer
from app.modules.printing import attempt_backfill, production_attempts
from app.modules.printing.energy.retention import compact
from app.modules.printing.expenses import (
    attempt_receipts,
    catalog,
    lots,
    shipments,
)
from app.schemas.attempt_receipts import ReceiptRead
from app.schemas.cost_lots import LotClose, LotDraft, LotOutputConfirm
from app.schemas.expense_catalog import ExpensePeriodCreate
from app.schemas.expenses import (
    FixedExpense,
    ShipmentDraft,
    ShipmentItem,
)
from app.schemas.shipments import (
    CreditShipment,
    MonetaryCorrection,
    PhysicalReturn,
    PreviewRequest,
    Replacement,
    ReplaceShipment,
    ReturnShipment,
    ShipmentConfirmation,
    ShipmentVersion,
)
from tests.factories import a_gcode_artifact, build_print_job, build_printer, build_user
from tests.factories.energy_meters import Meter

START = datetime(2026, 1, 15, 12)
MINUTE = timedelta(minutes=1)


def _expense(category: ExpenseCategory, cents: int) -> FixedExpense:
    return FixedExpense(
        kind="fixed", category=category, label="Synthetic", amount=Decimal(cents) / 100
    )


def _closed_version():
    return case(
        (col(AttemptReceipt.state) == ReceiptState.CLOSED, col(AttemptReceipt.version))
    )


class CostHistory:
    """Each public step is one committed command, or a no-op with nothing to act on."""

    def __init__(self, session: Session, seed: int = 0) -> None:
        self.session = session
        self.random = Random(seed)
        self.actor: User = build_user(session, superuser=True)
        self.artifact = a_gcode_artifact(session)
        self.printers = [build_printer(session) for _ in range(2)]
        self.meter: tuple[Meter, int, Printer] | None = None
        self.clock = START
        self.keys = 0
        session.commit()

    @property
    def steps(self) -> dict[str, Callable[[], bool]]:
        return {
            "finish a print": self.finish_print,
            "revise a finished print": self.revise_print,
            "import old prints": self.import_prints,
            "issue a receipt": self.issue_receipt,
            "close a lot": self.close_lot,
            "draft a shipment": self.draft_shipment,
            "reserve a shipment": self.reserve,
            "replace a reservation": self.replace,
            "dispatch a shipment": self.dispatch,
            "cancel a shipment": self.cancel,
            "return units": self.return_units,
            "credit a shipment": self.credit,
            "add a period": self.add_period,
            "compact a meter": self.compact_meter,
            "expire hourly buckets": self.expire_hours,
            "purge a printer": self.purge_printer,
        }

    def _key(self) -> str:
        self.keys += 1
        return f"step-{self.keys}"

    def _finished_job(self) -> PrintJob:
        self.clock += 10 * MINUTE
        return build_print_job(
            self.session,
            self.artifact,
            printer=self.random.choice(self.printers),
            state=self.random.choice([PrintJobState.COMPLETED, PrintJobState.FAILED]),
            started_at=self.clock - 5 * MINUTE,
            finished_at=self.clock,
        )

    def finish_print(self) -> bool:
        production_attempts.record(self.session, self._finished_job(), observed=True)
        self.session.commit()
        return True

    def revise_print(self) -> bool:
        job = self._pick(
            select(PrintJob)
            .join(ProductionAttempt, col(ProductionAttempt.job_id) == col(PrintJob.id))
            .where(col(ProductionAttempt.printer_id).is_not(None))
        )
        if job is None:
            return False
        assert job.finished_at is not None
        job.finished_at += MINUTE
        job.state = self.random.choice(
            [PrintJobState.CANCELLED, PrintJobState.COMPLETED, PrintJobState.PRINTING]
        )
        production_attempts.record(self.session, job, end_observed=True)
        self.session.commit()
        return True

    def import_prints(self) -> bool:
        for _ in range(2):
            self._finished_job()
        cursor = self.session.get(attempt_backfill.AttemptBackfill, 1)
        if cursor is not None:
            cursor.ceiling = (
                self.session.exec(select(func.max(col(PrintJob.id)))).one() or 0
            )
        attempt_backfill.advance(self.session)
        self.session.commit()
        return True

    def issue_receipt(self) -> bool:
        attempt = self._pick(select(ProductionAttempt))
        if attempt is None:
            return False
        assert attempt.id is not None
        self.receipt(attempt.id)
        return True

    def receipt(self, attempt_id: int) -> ReceiptRead:
        cents = self.random.randint(1, 900)
        prior = attempt_receipts.latest(self.session, attempt_id)
        issued = attempt_receipts.persist(
            self.session,
            ReceiptRead.model_validate(
                {
                    "attempt_id": attempt_id,
                    "version": 0,
                    "state": ReceiptState.CLOSED,
                    "currency": "EUR",
                    "total": str(Decimal(cents) / 100),
                    "estimated": self.random.random() < 0.3,
                    "missing": [],
                    "breakdown": {
                        "subtotal": str(Decimal(cents) / 100),
                        "material": str(Decimal(cents) / 100),
                    },
                    "energy": {
                        "source": "measured_counter",
                        "energy_mwh": self.random.choice([None, 0, 20_000]),
                        "requires_review": False,
                        "evidence": {},
                    },
                    "manual": {},
                    "lines": [],
                    "preview_hash": "synthetic",
                }
            ),
            prior,
            actor_id=None,
            key=self._key(),
            digest="synthetic",
            reason=None,
        )
        self.session.commit()
        return issued

    def close_lot(self) -> bool:
        closed = (
            select(AttemptReceipt.attempt_id)
            .group_by(col(AttemptReceipt.attempt_id))
            .having(func.max(AttemptReceipt.version) == func.max(_closed_version()))
        )
        attempts = self.session.exec(
            select(ProductionAttempt.id)
            .where(
                col(ProductionAttempt.id).in_(closed),
                col(ProductionAttempt.id).not_in(select(CostLotAttempt.attempt_id)),
                col(ProductionAttempt.state).in_(production_attempts.TERMINAL),
            )
            .order_by(col(ProductionAttempt.id))
            .limit(2)
        ).all()
        ids = tuple(identity for identity in attempts if identity is not None)
        self.session.rollback()
        if not ids:
            return False
        self.lot(ids, units=self.random.randint(3, 6))
        return True

    def lot(self, attempt_ids: tuple[int, ...], *, units: int) -> int:
        session, actor = self.session, self.actor
        lot = lots.create(
            session,
            actor,
            LotDraft(
                reference="Synthetic",
                currency="EUR",
                attempt_ids=attempt_ids,
                lot_lines=(_expense(ExpenseCategory.LABOR, 100),),
                piece_lines=(_expense(ExpenseCategory.CONSUMABLE, 7),),
            ),
            self._key(),
        )
        draft = lots.preview(session, actor, lot.id)
        lots.confirm_output(
            session,
            actor,
            lot.id,
            LotOutputConfirm(
                version=draft.version,
                preview_hash=draft.preview_hash,
                produced_units=units,
                accepted_units=units,
            ),
            self._key(),
        )
        draft = lots.preview(session, actor, lot.id)
        lots.close(
            session,
            actor,
            lot.id,
            LotClose(
                version=draft.version,
                preview_hash=draft.preview_hash,
                accept_estimates=True,
            ),
            self._key(),
        )
        return lot.id

    def _shipment_draft(self, lot_id: int, quantity: int) -> ShipmentDraft:
        return ShipmentDraft(
            currency="EUR",
            reference="Synthetic",
            items=(ShipmentItem(lot_id=lot_id, quantity=quantity),),
            lines=(_expense(ExpenseCategory.PACKAGING, self.random.randint(1, 90)),),
        )

    def draft_shipment(self) -> bool:
        lot_id = self._pick(select(CostLot.id).where(CostLot.state == LotState.CLOSED))
        self.session.rollback()
        if lot_id is None:
            return False
        self.shipment(lot_id, quantity=1)
        return True

    def shipment(self, lot_id: int, *, quantity: int) -> int:
        return shipments.execute(
            self.session,
            self.actor,
            ShipmentAction.CREATE,
            None,
            self._shipment_draft(lot_id, quantity),
            self._key(),
        ).id

    def advance(self, action: ShipmentAction, shipment_id: int) -> None:
        preview = shipments.preview(self.session, self.actor, shipment_id)
        self._confirm(action, shipment_id, ShipmentConfirmation, preview)

    def _confirm(self, action, shipment_id, command, preview, **fields) -> None:
        shipments.execute(
            self.session,
            self.actor,
            action,
            shipment_id,
            command(
                version=preview.version, preview_hash=preview.preview_hash, **fields
            ),
            self._key(),
        )

    def _request(
        self,
        action: ShipmentAction,
        shipment_id: int,
        request: PreviewRequest,
        command: type[ShipmentConfirmation],
    ) -> None:
        preview = shipments.preview(self.session, self.actor, shipment_id, request)
        self._confirm(action, shipment_id, command, preview, **request.model_dump())

    def _in_state(self, *states: ShipmentState) -> int | None:
        chosen = self._pick(select(Shipment.id).where(col(Shipment.state).in_(states)))
        self.session.rollback()
        return chosen

    def _free(self, lot_id: int) -> int:
        return shipments.availability(self.session, self.actor, lot_id).free

    def _lot_of(self, shipment_id: int) -> int:
        current = shipments.get(self.session, self.actor, shipment_id)
        return current.items[0].lot_id

    def _reserved(self) -> int | None:
        held = self._in_state(ShipmentState.RESERVED)
        if held is None and self.reserve():
            return self._in_state(ShipmentState.RESERVED)
        return held

    def reserve(self) -> bool:
        shipment_id = self._in_state(ShipmentState.DRAFT)
        if shipment_id is None and self.draft_shipment():
            shipment_id = self._in_state(ShipmentState.DRAFT)
        if shipment_id is None or self._free(self._lot_of(shipment_id)) < 1:
            return False
        self.advance(ShipmentAction.RESERVE, shipment_id)
        return True

    def replace(self) -> bool:
        shipment_id = self._reserved()
        if shipment_id is None:
            return False
        lot_id = self._lot_of(shipment_id)
        quantity = min(2, 1 + self._free(lot_id))
        self._request(
            ShipmentAction.REPLACE,
            shipment_id,
            Replacement(
                kind="replace",
                reason="Synthetic",
                draft=self._shipment_draft(lot_id, quantity),
            ),
            ReplaceShipment,
        )
        return True

    def dispatch(self) -> bool:
        shipment_id = self._reserved()
        if shipment_id is None:
            return False
        self.advance(ShipmentAction.DISPATCH, shipment_id)
        return True

    def cancel(self) -> bool:
        shipment_id = self._in_state(ShipmentState.DRAFT, ShipmentState.RESERVED)
        if shipment_id is None:
            return False
        self.cancel_shipment(shipment_id)
        return True

    def cancel_shipment(self, shipment_id: int) -> None:
        current = shipments.get(self.session, self.actor, shipment_id)
        shipments.execute(
            self.session,
            self.actor,
            ShipmentAction.CANCEL,
            shipment_id,
            ShipmentVersion(version=current.version),
            self._key(),
        )

    def _shipped_unit(self) -> tuple[int, dict[str, int]] | None:
        claim = self._pick(
            select(ShipmentClaim).where(ShipmentClaim.state == ClaimState.SHIPPED)
        )
        if claim is None:
            return None
        unit = {
            "lot_id": claim.lot_id,
            "start": claim.start,
            "end": claim.start + 1,
        }
        shipment_id = claim.shipment_id
        self.session.rollback()
        return shipment_id, unit

    def return_units(self) -> bool:
        shipped = self._shipped_unit()
        if shipped is None:
            return False
        shipment_id, unit = shipped
        self._request(
            ShipmentAction.RETURN,
            shipment_id,
            PhysicalReturn.model_validate(
                {
                    "kind": "return",
                    "reason": "Synthetic",
                    "returned": [unit],
                    "restocked": [unit] if self.random.random() < 0.7 else [],
                }
            ),
            ReturnShipment,
        )
        return True

    def credit(self) -> bool:
        shipment_id = self._pick(
            select(Shipment.id).where(
                Shipment.state == ShipmentState.DISPATCHED,
                col(Shipment.id).not_in(
                    select(shipments.ShipmentRevision.shipment_id).where(
                        shipments.ShipmentRevision.operation == ShipmentAction.CREDIT
                    )
                ),
            )
        )
        self.session.rollback()
        if shipment_id is None:
            return False
        issued = shipments.get(self.session, self.actor, shipment_id).receipt
        assert issued is not None
        span = issued.allocation.positions[0]
        self._request(
            ShipmentAction.CREDIT,
            shipment_id,
            MonetaryCorrection.model_validate(
                {
                    "kind": "credit",
                    "reason": "Synthetic",
                    "credits": [
                        {
                            "line_id": 1,
                            "positions": [
                                {
                                    "lot_id": span.lot_id,
                                    "start": span.start,
                                    "end": span.end,
                                }
                            ],
                            "amount": "0.01",
                        }
                    ],
                }
            ),
            CreditShipment,
        )
        return True

    def add_period(self) -> bool:
        self.period()
        return True

    def period(self) -> int:
        at = self.clock.replace(tzinfo=UTC)
        return catalog.create_period(
            self.session,
            self.actor,
            ExpensePeriodCreate.model_validate(
                {
                    "reference": "Synthetic",
                    "currency": "EUR",
                    "starts_at": at,
                    "ends_at": at + timedelta(days=30),
                    "effective_at": at,
                    "lines": [
                        {
                            "source": "manual",
                            "scope": "period",
                            "line": _expense(
                                ExpenseCategory.OVERHEAD, self.random.randint(1, 9000)
                            ).model_dump(),
                        }
                    ],
                }
            ),
            self._key(),
        ).id

    def compact_meter(self) -> bool:
        if self.meter is None:
            printer = build_printer(self.session)
            assert printer.id is not None
            meter = Meter(self.session, printer.id)
            self.meter = (meter, meter.bind(START), printer)
            self._readings = 0
        meter, binding, _ = self.meter
        for _ in range(2):
            meter.reading(
                binding, START + self._readings * MINUTE, self._readings * 1000
            )
            self._readings += 1
        self.session.commit()
        compact(self.session, now=START + timedelta(days=31))
        self.session.commit()
        return True

    def expire_hours(self) -> bool:
        if self.meter is None:
            return False
        compact(self.session, now=START + timedelta(days=400))
        self.session.commit()
        return True

    def purge_printer(self) -> bool:
        metered = (
            self.meter is not None
            and self.session.exec(select(EnergyRollup).limit(1)).first() is not None
        )
        if metered:
            assert self.meter is not None
            printer, self.meter = self.meter[2], None
        else:
            printer = self.printers.pop(0)
            self.printers.append(build_printer(self.session))
        printer.deleted_at = START
        self.session.add(printer)
        self.session.commit()
        hard_delete_printer(self.session, printer)
        self.session.commit()
        return True

    def _pick(self, query):
        rows = self.session.exec(query).all()
        return self.random.choice(rows) if rows else None
