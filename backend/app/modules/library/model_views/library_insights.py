"""What the library holds, for Home: its weight, its growth and its largest collections.

Every read counts only the live Models the caller can view, so two accounts
with different access see different answers from the same library.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta

from sqlalchemy import func
from sqlmodel import Session, col, select

from app.core.time import utcnow
from app.db.models import Collection, File, Model, User
from app.db.scopes import live
from app.modules.library.model_views.access import accessible_live_model_ids_stmt
from app.schemas.models import (
    CollectionSizeRead,
    HeaviestModelRead,
    LibraryGrowthRead,
    LibraryGrowthWeek,
)


def heaviest_models(
    session: Session, user: User, limit: int
) -> list[HeaviestModelRead]:
    """The Models whose live files take the most space, largest first."""
    model_ids = accessible_live_model_ids_stmt(session, user).cte("home_models")
    size = func.sum(File.size_bytes).label("size_bytes")
    rows = session.exec(
        select(Model.id, Model.name, size, func.count(col(File.id)))
        .join(model_ids, model_ids.c.id == Model.id)
        .join(File, col(File.model_id) == Model.id)
        .where(live(File))
        .group_by(col(Model.id), col(Model.name))
        .order_by(size.desc(), col(Model.id))
        .limit(limit)
    ).all()
    return [
        HeaviestModelRead(
            model_id=model_id, name=name, size_bytes=int(total), file_count=files
        )
        for model_id, name, total, files in rows
        if model_id is not None
    ]


def library_growth(
    session: Session, user: User, weeks: int, now: datetime | None = None
) -> LibraryGrowthRead:
    """Totals, then the Models added in each of the last weeks, oldest first.

    Weeks start on Monday in UTC. The current week is partial and comes last.
    """
    model_ids = accessible_live_model_ids_stmt(session, user).cte("home_models")
    model_count, file_count, collection_count = session.exec(
        select(
            select(func.count()).select_from(model_ids).scalar_subquery(),
            select(func.count(col(File.id)))
            .join(model_ids, model_ids.c.id == File.model_id)
            .where(live(File))
            .scalar_subquery(),
            select(func.count(func.distinct(Model.collection_id)))
            .join(model_ids, model_ids.c.id == Model.id)
            .scalar_subquery(),
        )
    ).one()

    today = (now or utcnow()).date()
    first = today - timedelta(days=today.weekday()) - timedelta(weeks=weeks - 1)
    day = func.date(Model.created_at)
    added: dict[date, int] = {}
    for created, count in session.exec(
        select(day, func.count())
        .join(model_ids, model_ids.c.id == Model.id)
        .where(col(Model.created_at) >= datetime.combine(first, datetime.min.time()))
        .group_by(day)
    ).all():
        # SQLite answers the day as text, PostgreSQL as a date.
        on = created if isinstance(created, date) else date.fromisoformat(created)
        start = on - timedelta(days=on.weekday())
        added[start] = added.get(start, 0) + count
    return LibraryGrowthRead(
        model_count=model_count,
        file_count=file_count,
        collection_count=collection_count,
        weeks=[
            LibraryGrowthWeek(
                starts_on=first + timedelta(weeks=index),
                added=added.get(first + timedelta(weeks=index), 0),
            )
            for index in range(weeks)
        ],
    )


def largest_collections(
    session: Session, user: User, limit: int
) -> list[CollectionSizeRead]:
    """The collections holding the most Models directly, largest first."""
    model_ids = accessible_live_model_ids_stmt(session, user).cte("home_models")
    count = func.count().label("model_count")
    rows = session.exec(
        select(Collection.id, Collection.name, Collection.path, count)
        .join(Model, col(Model.collection_id) == Collection.id)
        .join(model_ids, model_ids.c.id == Model.id)
        .where(live(Collection))
        .group_by(col(Collection.id), col(Collection.name), col(Collection.path))
        .order_by(count.desc(), col(Collection.name), col(Collection.id))
        .limit(limit)
    ).all()
    return [
        CollectionSizeRead(
            collection_id=collection_id, name=name, path=path, model_count=models
        )
        for collection_id, name, path, models in rows
        if collection_id is not None
    ]
