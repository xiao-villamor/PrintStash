"""Count a mixed Library view and cut one page out of it.

A view mixes Models and multipart sets in one total order, (value nulls last,
value, kind, id). Each kind is counted and cut on its own and the two short cuts
are merged, so a page costs what it shows instead of what the library holds.
ADR 0019 records how the reading order is chosen and what it was measured on.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from enum import Enum
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import (
    ColumnElement,
    Integer,
    Row,
    Select,
    String,
    and_,
    case,
    cast,
    false,
    func,
    literal,
    null,
    or_,
    select,
    true,
    union_all,
)
from sqlmodel import Session, col

from app.db.models import Collection, Model, MultipartModel
from app.modules.identity import rbac
from app.schemas.library_browse import BrowseKind

SORTED_MATCHES = 20_000
"""Up to this many matches are collected and sorted; more are met in date order."""


class Position(BaseModel):
    """The last row shown, in the view's order."""

    model_config = ConfigDict(extra="forbid", strict=True)
    value_type: Literal["null", "text", "number", "decimal", "datetime"]
    value: str | float | None
    kind: BrowseKind
    id: int = Field(gt=0, le=2**63 - 1)

    @classmethod
    def of(cls, row: Row) -> Position:
        """Keep the value exact.

        A PostgreSQL average is a decimal. As a float it would compare unequal to
        the stored value and repeat or skip the row.
        """
        value = row.value
        kind = BrowseKind(row.kind)
        if value is None:
            return cls(value_type="null", value=None, kind=kind, id=row.id)
        if isinstance(value, datetime):
            return cls(
                value_type="datetime", value=value.isoformat(), kind=kind, id=row.id
            )
        if isinstance(value, str):
            return cls(value_type="text", value=value, kind=kind, id=row.id)
        if isinstance(value, Decimal):
            return cls(value_type="decimal", value=str(value), kind=kind, id=row.id)
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            return cls(value_type="number", value=float(value), kind=kind, id=row.id)
        raise TypeError(f"browse_sort_value_unsupported:{type(value).__name__}")

    @property
    def bound(self) -> object:
        if self.value_type == "datetime":
            return datetime.fromisoformat(str(self.value))
        if self.value_type == "decimal":
            return Decimal(str(self.value))
        return self.value


class SelectedEntry(BaseModel):
    """The last item a selection read answered, in (kind, id) order."""

    model_config = ConfigDict(extra="forbid", strict=True)
    kind: BrowseKind
    id: int = Field(gt=0, le=2**63 - 1)


class CardOrder(Enum):
    """What orders a view. Only a date is stored in an index."""

    DATE = "date"
    NAME = "name"
    METRIC = "metric"
    RANK = "rank"

    @property
    def always_valued(self) -> bool:
        return self in (CardOrder.DATE, CardOrder.NAME)


@dataclass(frozen=True)
class Cards:
    """The cards of one kind that a view holds."""

    kind: BrowseKind
    entity: type[Model] | type[MultipartModel]
    matching: Select
    """Every matching row, before the folder of an administrator's card is checked."""
    ordered: Select
    """``matching``, joined to whatever ``value`` reads."""
    value: ColumnElement
    date_scan: Select | None = None


@dataclass(frozen=True)
class BrowseEntries:
    cards: tuple[Cards, ...]
    order: CardOrder
    descending: bool
    superuser: bool
    """Reaches every folder but the Trash, which ``matching`` leaves unchecked."""
    narrowed: bool
    """Holds less than every live card, or than every one directly in a folder."""
    named: bool
    """A filter lists the matching ids. Grouping would read every card instead."""

    def total(self, session: Session) -> int:
        counts = [self._count(cards) for cards in self.cards]
        counted = counts[0]
        for count in counts[1:]:
            counted = counted + count
        return int(session.execute(select(counted)).scalar_one())

    def _count(self, cards: Cards):
        """Count per folder, so a folder is checked once and not once per card."""
        folder = col(cards.entity.collection_id)
        if self.named:
            reached = cards.matching.where(self._in_reach(folder))
            return (
                select(func.count())
                .select_from(
                    reached.with_only_columns(col(cards.entity.id)).subquery(
                        "browse_entries"
                    )
                )
                .scalar_subquery()
            )
        folders = (
            cards.matching.with_only_columns(
                folder.label("folder_id"), func.count().label("cards")
            )
            .group_by(folder)
            .subquery("browse_entries")
        )
        return (
            select(func.coalesce(func.sum(folders.c.cards), 0))
            .where(self._in_reach(folders.c.folder_id))
            .scalar_subquery()
        )

    def rows(
        self, session: Session, *, after: Position | None, limit: int, total: int
    ) -> list[Row]:
        if total == 0:
            return []
        entries = union_all(
            *(self._cut(cards, after, limit, total) for cards in self.cards)
        ).subquery("browse_entries")
        return list(
            session.execute(
                select(entries)
                .order_by(
                    *self._by_value(entries.c.value),
                    entries.c.kind.asc(),
                    entries.c.id.asc(),
                )
                .limit(limit)
            )
        )

    def by_identity(
        self, session: Session, *, after: SelectedEntry | None, limit: int
    ) -> list[Row]:
        """The next ``limit`` cards in (kind, id) order, each kind stopping early."""
        page = union_all(
            *(
                self._cut_by_identity(cards, after, limit)
                for cards in self.cards
                if after is None or cards.kind.value >= after.kind.value
            )
        ).subquery("selected_entries")
        return list(
            session.execute(select(page).order_by(page.c.kind, page.c.id).limit(limit))
        )

    def _cut_by_identity(self, cards: Cards, after: SelectedEntry | None, limit: int):
        entity, folder = cards.entity, col(cards.entity.collection_id)
        rows = cards.matching.where(self._in_reach(folder))
        if entity is Model:
            rows = rows.outerjoin(Collection, col(Collection.id) == folder)
            facts = (col(Model.edit_version), folder, col(Collection.path))
        else:
            facts = (cast(null(), Integer), cast(null(), Integer), cast(null(), String))
        if after is not None and after.kind is cards.kind:
            rows = rows.where(col(entity.id) > after.id)
        page = (
            rows.with_only_columns(
                literal(cards.kind.value).label("kind"),
                col(entity.id).label("id"),
                col(entity.name).label("name"),
                *(
                    fact.label(name)
                    for fact, name in zip(
                        facts, ("edit_version", "collection_id", "path"), strict=True
                    )
                ),
            )
            .order_by(col(entity.id))
            .limit(limit)
        )
        return select(page.subquery())

    def _cut(self, cards: Cards, after: Position | None, limit: int, total: int):
        """The first ``limit`` cards of one kind after ``after``."""
        item_id, value = col(cards.entity.id), cards.value
        ordered = cards.ordered
        if (
            self.order is CardOrder.DATE
            and total > SORTED_MATCHES
            and cards.date_scan is not None
        ):
            ordered = cards.date_scan
        rows = ordered.where(
            self._in_reach(
                col(cards.entity.collection_id),
                most_cards=self.order is not CardOrder.DATE and total > SORTED_MATCHES,
            )
        ).with_only_columns(
            item_id.label("id"),
            literal(cards.kind.value).label("kind"),
            value.label("value"),
        )
        if self._sorts_matches(total):
            matches = rows.cte(f"{cards.kind.value}_matches").prefix_with(
                "MATERIALIZED"
            )
            rows, item_id, value = select(matches), matches.c.id, matches.c.value
        if after is not None:
            rows = rows.where(self._after(cards.kind, value, item_id, after))
        page = rows.order_by(*self._by_value(value), item_id.asc()).limit(limit)
        return select(page.subquery())

    def _in_reach(
        self, folder: ColumnElement, *, most_cards: bool = False
    ) -> ColumnElement[bool]:
        if not self.superuser:
            return true()
        if most_cards:
            return rbac.among_live_folders(folder)
        return rbac.in_live_folder(folder)

    def _sorts_matches(self, total: int) -> bool:
        if self.order is CardOrder.RANK:
            return True
        return (
            self.order is CardOrder.DATE and self.narrowed and total <= SORTED_MATCHES
        )

    def _by_value(self, value: ColumnElement) -> tuple[ColumnElement, ...]:
        ordered = value.desc() if self.descending else value.asc()
        if self.order.always_valued:
            return (ordered,)
        return (case((value.is_(None), 1), else_=0), ordered)

    def _after(
        self, kind: BrowseKind, value: ColumnElement, item_id, after: Position
    ) -> ColumnElement[bool]:
        """Rows of ``kind`` past ``after``; equal values are settled by kind, then id.

        The outer comparison stays a plain range, where the date index can start.
        """
        if kind is after.kind:
            tie = item_id > after.id
        else:
            tie = true() if kind.value > after.kind.value else false()
        if after.value_type == "null":
            return and_(value.is_(None), tie)
        bound = after.bound
        beyond = value < bound if self.descending else value > bound
        reached = value <= bound if self.descending else value >= bound
        past = and_(reached, or_(beyond, tie))
        return past if self.order.always_valued else or_(value.is_(None), past)
