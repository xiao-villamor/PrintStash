"""Own template lifetimes, authorized copying and posted period expenses."""

from collections import defaultdict
from collections.abc import Callable, Sequence
from datetime import datetime
from hashlib import sha256
from json import dumps

from pydantic import BaseModel, TypeAdapter, ValidationError
from sqlalchemy.orm import aliased
from sqlmodel import Session, col, select

from app.core.errors import ErrorKind, OperationError
from app.core.time import ensure_utc, utcnow
from app.db.models import AnalyticsFactKind, User
from app.db.models.expense_catalog import (
    ExpenseCatalogCommand,
    ExpenseCatalogCommandKind,
    ExpenseCategory,
    ExpenseItem,
    ExpenseMode,
    ExpensePeriod,
    ExpensePeriodLine,
    ExpenseScope,
    ExpenseVersion,
)
from app.db.scopes import live
from app.db.text_search import contains_text
from app.db.transactions import begin_write, rollback_on_failure
from app.modules.analytics.outbox import record_cost_changes
from app.modules.printing.expenses.calculation import (
    CALCULATION_VERSION,
    compose_expenses,
)
from app.modules.printing.expenses.currencies import currency_for
from app.modules.printing.expenses.money import Currency, Money
from app.schemas.expense_catalog import (
    ArchiveExpenseItem,
    CatalogExpenseCopy,
    CatalogExpenseSelection,
    ExpenseCopy,
    ExpenseItemRead,
    ExpenseItemUpdate,
    ExpensePeriodCreate,
    ExpensePeriodRead,
    ExpenseTemplate,
    ExpenseUsage,
    ExpenseVersionRead,
    ManualExpenseCopy,
    ManualExpenseSelection,
    Page,
    PeriodExpenseRead,
    SelectedExpense,
)
from app.schemas.expenses import ExpenseLine

_LINE = TypeAdapter(ExpenseLine)
_COPY = TypeAdapter(ExpenseCopy)
_RATE_FIELD = {
    ExpenseMode.FIXED: "amount",
    ExpenseMode.UNIT: "unit_price",
    ExpenseMode.DURATION: "hourly_rate",
    ExpenseMode.PERCENTAGE: "rate",
}


def _utc_naive(value: datetime) -> datetime:
    return ensure_utc(value).replace(tzinfo=None)


def _id(row: ExpenseItem | ExpenseVersion | ExpensePeriod) -> int:
    if row.id is None:
        raise RuntimeError("expense_row_not_persisted")
    return row.id


def fingerprint(data: object) -> str:
    return sha256(
        dumps(data, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


def require_catalog_admin(session: Session, actor: User, *, lock: bool = False) -> int:
    if lock:
        begin_write(session, immediate=True)
    statement = select(col(User.id)).where(
        col(User.id) == actor.id,
        col(User.auth_version) == actor.auth_version,
        col(User.is_active).is_(True),
        col(User.is_superuser).is_(True),
        live(User),
    )
    if lock:
        statement = statement.with_for_update()
    actor_id = session.exec(statement).one_or_none()
    if actor_id is None:
        raise OperationError("admin_required", kind=ErrorKind.FORBIDDEN)
    return actor_id


def _command[T: BaseModel](
    session: Session,
    actor: User,
    operation: ExpenseCatalogCommandKind,
    owner_id: int,
    key: str,
    payload: BaseModel,
    receipt_type: type[T],
    apply: Callable[[int], T],
) -> T:
    with rollback_on_failure(session):
        # The actor lock both revalidates the session and serializes its command keys
        # on PostgreSQL, including first use before a command row exists.
        actor_id = require_catalog_admin(session, actor, lock=True)
        request_hash = fingerprint(payload.model_dump(mode="json"))
        existing = session.exec(
            select(ExpenseCatalogCommand).where(
                col(ExpenseCatalogCommand.actor_id) == actor_id,
                col(ExpenseCatalogCommand.operation) == operation,
                col(ExpenseCatalogCommand.owner_id) == owner_id,
                col(ExpenseCatalogCommand.key) == key,
            )
        ).one_or_none()
        if existing is not None:
            if existing.request_hash != request_hash:
                raise OperationError(
                    "expense_idempotency_conflict", kind=ErrorKind.CONFLICT
                )
            receipt = receipt_type.model_validate(existing.receipt)
        else:
            receipt = apply(actor_id)
            session.add(
                ExpenseCatalogCommand(
                    actor_id=actor_id,
                    operation=operation,
                    owner_id=owner_id,
                    key=key,
                    request_hash=request_hash,
                    receipt=receipt.model_dump(mode="json"),
                    created_at=_utc_naive(utcnow()),
                )
            )
        session.commit()
        return receipt


def _item(session: Session, item_id: int, *, lock: bool = False) -> ExpenseItem:
    item = session.get(
        ExpenseItem, item_id, with_for_update=lock, populate_existing=True
    )
    if item is None:
        raise OperationError("expense_item_not_found", kind=ErrorKind.NOT_FOUND)
    return item


def _latest(session: Session, item_id: int) -> ExpenseVersion:
    return session.exec(
        select(ExpenseVersion)
        .where(col(ExpenseVersion.item_id) == item_id)
        .order_by(col(ExpenseVersion.version).desc())
        .limit(1)
    ).one()


def _effective_version(item_id, at: datetime):
    candidate = aliased(ExpenseVersion)
    return (
        select(candidate.id)
        .where(col(candidate.item_id) == item_id, col(candidate.effective_from) <= at)
        .order_by(col(candidate.effective_from).desc())
        .limit(1)
        .scalar_subquery()
    )


def _first_version_after(item_id, at: datetime):
    """The first price of an item that has none yet at *at*."""
    candidate = aliased(ExpenseVersion)
    earlier = aliased(ExpenseVersion)
    return (
        select(candidate.id)
        .where(
            col(candidate.item_id) == item_id,
            ~select(earlier.id)
            .where(
                col(earlier.item_id) == col(candidate.item_id),
                col(earlier.effective_from) <= at,
            )
            .exists(),
        )
        .order_by(col(candidate.effective_from))
        .limit(1)
        .scalar_subquery()
    )


def _read_version(row: ExpenseVersion) -> ExpenseVersionRead:
    line_data = row.inputs | {
        "kind": row.mode,
        "label": row.name,
        "category": row.category,
        _RATE_FIELD[row.mode]: Money(row.currency, row.rate_micros).decimal,
    }
    if row.base_micros is not None:
        line_data["base_amount"] = Money(row.currency, row.base_micros).decimal
    return ExpenseVersionRead(
        id=_id(row),
        item_id=row.item_id,
        version=row.version,
        currency=row.currency,
        currency_exponent=row.currency_exponent,
        scopes=row.scopes,
        line=_LINE.validate_python(line_data),
        effective_from=ensure_utc(row.effective_from),
        created_at=ensure_utc(row.created_at),
        actor_id=row.actor_id,
    )


def _read_item(item: ExpenseItem, row: ExpenseVersion) -> ExpenseItemRead:
    return ExpenseItemRead(
        id=_id(item),
        version=item.version,
        archived_at=ensure_utc(item.archived_at)
        if item.archived_at is not None
        else None,
        archived_by=item.archived_by,
        revision=_read_version(row),
    )


def _next_cursor(ids: Sequence[int], limit: int) -> int | None:
    return ids[limit - 1] if len(ids) > limit else None


def list_items(
    session: Session,
    actor: User,
    *,
    cursor: int,
    limit: int,
    q: str | None,
    category: ExpenseCategory | None,
    include_archived: bool,
    upcoming: bool,
    at: datetime,
) -> Page[ExpenseItemRead]:
    require_catalog_admin(session, actor)
    shown_version = _first_version_after if upcoming else _effective_version
    statement = (
        select(ExpenseItem, ExpenseVersion)
        .join(
            ExpenseVersion,
            col(ExpenseVersion.id)
            == shown_version(col(ExpenseItem.id), _utc_naive(at)),
        )
        .where(col(ExpenseItem.id) > cursor)
        .order_by(col(ExpenseItem.id))
        .limit(limit + 1)
    )
    if not include_archived:
        statement = statement.where(col(ExpenseItem.archived_at).is_(None))
    if q is not None:
        statement = statement.where(contains_text(col(ExpenseVersion.name), q))
    if category is not None:
        statement = statement.where(col(ExpenseVersion.category) == category)
    rows = session.exec(statement).all()
    return Page(
        items=[_read_item(item, version) for item, version in rows[:limit]],
        next_cursor=_next_cursor([_id(item) for item, _ in rows], limit),
    )


def item_history(
    session: Session, actor: User, item_id: int, *, cursor: int, limit: int
) -> Page[ExpenseVersionRead]:
    require_catalog_admin(session, actor)
    _item(session, item_id)
    rows = session.exec(
        select(ExpenseVersion)
        .where(col(ExpenseVersion.item_id) == item_id, col(ExpenseVersion.id) > cursor)
        .order_by(col(ExpenseVersion.id))
        .limit(limit + 1)
    ).all()
    return Page(
        items=[_read_version(row) for row in rows[:limit]],
        next_cursor=_next_cursor([_id(row) for row in rows], limit),
    )


def read_item(session: Session, actor: User, item_id: int) -> ExpenseItemRead:
    require_catalog_admin(session, actor)
    latest = aliased(ExpenseVersion)
    latest_id = (
        select(latest.id)
        .where(col(latest.item_id) == col(ExpenseItem.id))
        .order_by(col(latest.version).desc())
        .limit(1)
        .scalar_subquery()
    )
    row = session.exec(
        select(ExpenseItem, ExpenseVersion)
        .join(ExpenseVersion, col(ExpenseVersion.id) == latest_id)
        .where(col(ExpenseItem.id) == item_id)
    ).one_or_none()
    if row is None:
        raise OperationError("expense_item_not_found", kind=ErrorKind.NOT_FOUND)
    return _read_item(*row)


def _new_revision(
    session: Session,
    item: ExpenseItem,
    template: ExpenseTemplate,
    actor_id: int,
    *,
    effective_from: datetime,
    now: datetime,
) -> ExpenseItemRead:
    currency = currency_for(template.currency)
    try:
        for scope in template.scopes:
            compose_expenses(
                currency.code,
                scope,
                (template.line,),
                accepted_units=1 if scope == ExpenseScope.PIECE else None,
            )
    except ValueError as error:
        raise OperationError(
            "expense_template_invalid", kind=ErrorKind.UNPROCESSABLE
        ) from error
    mode = ExpenseMode(template.line.kind)
    line = template.line.model_dump(mode="python")
    rate = Money.from_decimal(currency.code, line.pop(_RATE_FIELD[mode]))
    base = (
        Money.from_decimal(currency.code, template.line.base_amount)
        if template.line.kind == "percentage"
        else None
    )
    row = ExpenseVersion(
        item_id=_id(item),
        version=item.version,
        name=template.line.label,
        category=template.line.category,
        mode=mode,
        allows_attempt=ExpenseScope.ATTEMPT in template.scopes,
        allows_piece=ExpenseScope.PIECE in template.scopes,
        allows_lot=ExpenseScope.LOT in template.scopes,
        allows_shipment=ExpenseScope.SHIPMENT in template.scopes,
        allows_period=ExpenseScope.PERIOD in template.scopes,
        inputs=template.line.model_dump(
            mode="json",
            exclude={"label", "category", "kind", "base_amount", _RATE_FIELD[mode]},
        ),
        rate_micros=rate.micros,
        base_micros=base.micros if base is not None else None,
        currency=currency.code,
        currency_exponent=currency.exponent,
        effective_from=effective_from,
        created_at=now,
        actor_id=actor_id,
    )
    session.add(row)
    session.flush()
    return _read_item(item, row)


def create_item(
    session: Session, actor: User, template: ExpenseTemplate, key: str
) -> ExpenseItemRead:
    def apply(actor_id: int) -> ExpenseItemRead:
        now = _utc_naive(utcnow())
        item = ExpenseItem()
        session.add(item)
        session.flush()
        return _new_revision(
            session,
            item,
            template,
            actor_id,
            effective_from=_utc_naive(template.effective_from)
            if template.effective_from is not None
            else now,
            now=now,
        )

    return _command(
        session,
        actor,
        ExpenseCatalogCommandKind.CREATE_ITEM,
        0,
        key,
        template,
        ExpenseItemRead,
        apply,
    )


def update_item(
    session: Session, actor: User, item_id: int, payload: ExpenseItemUpdate, key: str
) -> ExpenseItemRead:
    def apply(actor_id: int) -> ExpenseItemRead:
        item = _item(session, item_id, lock=True)
        if item.version != payload.version:
            raise OperationError(
                "expense_item_changed", kind=ErrorKind.PRECONDITION_FAILED
            )
        if item.archived_at is not None:
            raise OperationError("expense_item_archived", kind=ErrorKind.CONFLICT)
        latest = _latest(session, item_id)
        now = _utc_naive(utcnow())
        item.version += 1
        if isinstance(payload, ArchiveExpenseItem):
            item.archived_at = now
            item.archived_by = actor_id
            return _read_item(item, latest)
        effective = (
            _utc_naive(payload.template.effective_from)
            if payload.template.effective_from is not None
            else now
        )
        if effective <= latest.effective_from:
            raise OperationError(
                "expense_effective_date_conflict", kind=ErrorKind.CONFLICT
            )
        return _new_revision(
            session, item, payload.template, actor_id, effective_from=effective, now=now
        )

    return _command(
        session,
        actor,
        ExpenseCatalogCommandKind.UPDATE_ITEM,
        item_id,
        key,
        payload,
        ExpenseItemRead,
        apply,
    )


def _apply_usage(line: ExpenseLine, usage: ExpenseUsage | None) -> ExpenseLine:
    if usage is None:
        return line
    if line.kind != usage.kind:
        raise OperationError("expense_usage_mismatch", kind=ErrorKind.UNPROCESSABLE)
    try:
        return _LINE.validate_python(line.model_dump() | usage.model_dump())
    except ValidationError as error:
        raise OperationError(
            "expense_usage_invalid", kind=ErrorKind.UNPROCESSABLE
        ) from error


def copy_expenses(
    session: Session,
    actor: User,
    currency: Currency,
    selections: Sequence[SelectedExpense],
    *,
    lock: bool,
    effective_at: datetime | None = None,
    previous: Sequence[ExpenseCopy] = (),
) -> tuple[ExpenseCopy, ...]:
    """Copy current catalog facts in one lookup; retained copies own their evidence."""
    if actor.id is None:
        raise RuntimeError("expense_actor_not_persisted")
    actor_id = actor.id
    retained = {
        (line.scope, line.item_id, line.version): line
        for line in previous
        if isinstance(line, CatalogExpenseCopy)
    }
    new_ids = sorted(
        {
            selection.item_id
            for selection in selections
            if isinstance(selection, CatalogExpenseSelection)
            and (selection.scope, selection.item_id, selection.version) not in retained
        }
    )
    available: dict[int, tuple[ExpenseItem, ExpenseVersion]] = {}
    if new_ids:
        require_catalog_admin(session, actor, lock=lock)
        if lock:
            # A revision or archive must wait for the owner accepting the copy.
            session.exec(
                select(col(ExpenseItem.id))
                .where(col(ExpenseItem.id).in_(new_ids))
                .order_by(col(ExpenseItem.id))
                .with_for_update()
            ).all()
    effective_at = ensure_utc(effective_at) if effective_at is not None else utcnow()
    at = _utc_naive(effective_at)
    if new_ids:
        available = {
            _id(item): (item, version)
            for item, version in session.exec(
                select(ExpenseItem, ExpenseVersion)
                .join(
                    ExpenseVersion,
                    col(ExpenseVersion.id)
                    == _effective_version(col(ExpenseItem.id), at),
                )
                .where(col(ExpenseItem.id).in_(new_ids))
            )
        }
    copies: list[ExpenseCopy] = []
    for selection in selections:
        if isinstance(selection, ManualExpenseSelection):
            copies.append(
                ManualExpenseCopy(
                    **selection.model_dump(),
                    currency=currency.code,
                    effective_at=effective_at,
                    actor_id=actor_id,
                )
            )
            continue
        copy = retained.get((selection.scope, selection.item_id, selection.version))
        if copy is not None:
            if copy.currency != currency.code:
                raise OperationError(
                    "expense_currency_mismatch", kind=ErrorKind.UNPROCESSABLE
                )
            copies.append(
                copy.model_copy(
                    update={
                        "line": _apply_usage(copy.line, selection.usage),
                        "note": selection.note,
                        "external_reference": selection.external_reference,
                    }
                )
            )
            continue
        candidate = available.get(selection.item_id)
        if candidate is None:
            raise OperationError(
                "expense_item_unavailable", kind=ErrorKind.PRECONDITION_FAILED
            )
        item, version = candidate
        if (
            item.archived_at is not None and _utc_naive(item.archived_at) <= at
        ) or version.version != selection.version:
            raise OperationError(
                "expense_item_unavailable", kind=ErrorKind.PRECONDITION_FAILED
            )
        if selection.scope not in version.scopes:
            raise OperationError("expense_scope_mismatch", kind=ErrorKind.UNPROCESSABLE)
        if (version.currency, version.currency_exponent) != (
            currency.code,
            currency.exponent,
        ):
            raise OperationError(
                "expense_currency_mismatch", kind=ErrorKind.UNPROCESSABLE
            )
        copies.append(
            CatalogExpenseCopy(
                **selection.model_dump(exclude={"usage"}),
                line=_apply_usage(_read_version(version).line, selection.usage),
                currency=currency.code,
                effective_at=effective_at,
                actor_id=actor_id,
            )
        )
    return tuple(copies)


def _read_period(
    row: ExpensePeriod, lines: Sequence[ExpensePeriodLine]
) -> ExpensePeriodRead:
    return ExpensePeriodRead(
        id=_id(row),
        reference=row.reference,
        currency=row.currency,
        currency_exponent=row.currency_exponent,
        starts_at=ensure_utc(row.starts_at),
        ends_at=ensure_utc(row.ends_at),
        effective_at=ensure_utc(row.effective_at),
        created_at=ensure_utc(row.created_at),
        actor_id=row.actor_id,
        calculation_version=row.calculation_version,
        total=Money(row.currency, row.total_micros).decimal,
        lines=[
            PeriodExpenseRead(
                position=line.position,
                expense=_COPY.validate_python(line.evidence),
                amount=Money(row.currency, line.amount_micros).decimal,
            )
            for line in lines
        ],
    )


def _period_lines(
    session: Session, period_ids: list[int]
) -> dict[int, list[ExpensePeriodLine]]:
    grouped: dict[int, list[ExpensePeriodLine]] = defaultdict(list)
    if period_ids:
        for line in session.exec(
            select(ExpensePeriodLine)
            .where(col(ExpensePeriodLine.period_id).in_(period_ids))
            .order_by(col(ExpensePeriodLine.period_id), col(ExpensePeriodLine.position))
        ):
            grouped[line.period_id].append(line)
    return dict(grouped)


def read_period(session: Session, actor: User, period_id: int) -> ExpensePeriodRead:
    require_catalog_admin(session, actor)
    row = session.get(ExpensePeriod, period_id)
    if row is None:
        raise OperationError("expense_period_not_found", kind=ErrorKind.NOT_FOUND)
    return _read_period(row, _period_lines(session, [period_id])[period_id])


def list_periods(
    session: Session,
    actor: User,
    *,
    cursor: int,
    limit: int,
    currency: str | None,
    q: str | None,
) -> Page[ExpensePeriodRead]:
    require_catalog_admin(session, actor)
    statement = (
        select(ExpensePeriod)
        .where(col(ExpensePeriod.id) > cursor)
        .order_by(col(ExpensePeriod.id))
        .limit(limit + 1)
    )
    if currency is not None:
        statement = statement.where(col(ExpensePeriod.currency) == currency)
    if q is not None:
        statement = statement.where(contains_text(col(ExpensePeriod.reference), q))
    rows = session.exec(statement).all()
    lines = _period_lines(session, [_id(row) for row in rows[:limit]])
    return Page(
        items=[_read_period(row, lines[_id(row)]) for row in rows[:limit]],
        next_cursor=_next_cursor([_id(row) for row in rows], limit),
    )


def create_period(
    session: Session, actor: User, payload: ExpensePeriodCreate, key: str
) -> ExpensePeriodRead:
    def apply(actor_id: int) -> ExpensePeriodRead:
        currency = currency_for(payload.currency)
        copies = copy_expenses(
            session,
            actor,
            currency,
            payload.lines,
            effective_at=ensure_utc(payload.effective_at),
            lock=True,
        )
        try:
            composed = compose_expenses(
                currency.code, ExpenseScope.PERIOD, [copy.line for copy in copies]
            )
        except ValueError as error:
            raise OperationError(
                "expense_period_invalid", kind=ErrorKind.UNPROCESSABLE
            ) from error
        period = ExpensePeriod(
            reference=payload.reference,
            currency=currency.code,
            currency_exponent=currency.exponent,
            starts_at=_utc_naive(payload.starts_at),
            ends_at=_utc_naive(payload.ends_at),
            effective_at=_utc_naive(payload.effective_at),
            created_at=_utc_naive(utcnow()),
            actor_id=actor_id,
            calculation_version=CALCULATION_VERSION,
            total_micros=composed.amount.micros,
        )
        session.add(period)
        session.flush()
        lines = [
            ExpensePeriodLine(
                period_id=_id(period),
                position=position,
                evidence=copy.model_dump(mode="json"),
                amount_micros=amount.amount.micros,
            )
            for position, (copy, amount) in enumerate(
                zip(copies, composed.lines, strict=True), start=1
            )
        ]
        session.add_all(lines)
        record_cost_changes(session, AnalyticsFactKind.COST_PERIOD, [_id(period)])
        return _read_period(period, lines)

    return _command(
        session,
        actor,
        ExpenseCatalogCommandKind.CREATE_PERIOD,
        0,
        key,
        payload,
        ExpensePeriodRead,
        apply,
    )
