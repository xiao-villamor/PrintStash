"""Administrative catalog and immutable period expense postings."""

from typing import Annotated

from fastapi import APIRouter, Depends, Header, Path, Query
from pydantic import AwareDatetime
from sqlmodel import Session

from app.core.security import require_auth, require_superuser
from app.core.time import utcnow
from app.db.models import User
from app.db.models.expense_catalog import ExpenseCategory
from app.db.session import get_session
from app.modules.printing.expenses import catalog
from app.modules.printing.expenses.money import INT64_MAX
from app.schemas.expense_catalog import (
    ExpenseItemRead,
    ExpenseItemUpdate,
    ExpensePeriodCreate,
    ExpensePeriodRead,
    ExpenseTemplate,
    ExpenseVersionRead,
    Page,
)

router = APIRouter(tags=["expenses"])

Admin = Annotated[User, Depends(require_superuser)]
DB = Annotated[Session, Depends(get_session)]
CommandKey = Annotated[
    str, Header(alias="Idempotency-Key", max_length=128, pattern=r"^[!-~]{1,128}$")
]
ResourceID = Annotated[int, Path(gt=0, le=INT64_MAX)]
Cursor = Annotated[int, Query(ge=0, le=INT64_MAX)]
PageSize = Annotated[int, Query(ge=1, le=100)]
Search = Annotated[str | None, Query(min_length=1, max_length=200)]


@router.get("/expense-items")
def list_expense_items(
    actor: Admin,
    session: DB,
    cursor: Cursor = 0,
    limit: PageSize = 50,
    q: Search = None,
    category: ExpenseCategory | None = None,
    include_archived: bool = False,
    upcoming: Annotated[
        bool,
        Query(description="List the templates whose first price starts after `at`."),
    ] = False,
    at: AwareDatetime | None = None,
) -> Page[ExpenseItemRead]:
    return catalog.list_items(
        session,
        actor,
        cursor=cursor,
        limit=limit,
        q=q,
        category=category,
        include_archived=include_archived,
        upcoming=upcoming,
        at=at if at is not None else utcnow(),
    )


@router.post("/expense-items", status_code=201, dependencies=[Depends(require_auth)])
def create_expense_item(
    payload: ExpenseTemplate, key: CommandKey, actor: Admin, session: DB
) -> ExpenseItemRead:
    return catalog.create_item(session, actor, payload, key)


@router.get("/expense-items/{item_id}")
def get_expense_item(item_id: ResourceID, actor: Admin, session: DB) -> ExpenseItemRead:
    return catalog.read_item(session, actor, item_id)


@router.patch("/expense-items/{item_id}", dependencies=[Depends(require_auth)])
def patch_expense_item(
    item_id: ResourceID,
    payload: ExpenseItemUpdate,
    key: CommandKey,
    actor: Admin,
    session: DB,
) -> ExpenseItemRead:
    return catalog.update_item(session, actor, item_id, payload, key)


@router.get("/expense-items/{item_id}/versions")
def get_expense_item_versions(
    item_id: ResourceID,
    actor: Admin,
    session: DB,
    cursor: Cursor = 0,
    limit: PageSize = 50,
) -> Page[ExpenseVersionRead]:
    return catalog.item_history(session, actor, item_id, cursor=cursor, limit=limit)


@router.get("/expense-periods")
def list_expense_periods(
    actor: Admin,
    session: DB,
    cursor: Cursor = 0,
    limit: PageSize = 50,
    currency: Annotated[str | None, Query(pattern=r"^[A-Z]{3}$")] = None,
    q: Search = None,
) -> Page[ExpensePeriodRead]:
    return catalog.list_periods(
        session,
        actor,
        cursor=cursor,
        limit=limit,
        currency=currency,
        q=q,
    )


@router.post("/expense-periods", status_code=201, dependencies=[Depends(require_auth)])
def post_expense_period(
    payload: ExpensePeriodCreate, key: CommandKey, actor: Admin, session: DB
) -> ExpensePeriodRead:
    return catalog.create_period(session, actor, payload, key)


@router.get("/expense-periods/{period_id}")
def get_expense_period(
    period_id: ResourceID, actor: Admin, session: DB
) -> ExpensePeriodRead:
    return catalog.read_period(session, actor, period_id)
