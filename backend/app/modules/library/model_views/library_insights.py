"""What the library holds, for Home: its weight, its growth and its largest collections.

Every read counts only the live Models the caller can view, so two accounts
with different access see different answers from the same library.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta

from sqlalchemy import func, literal, union_all
from sqlmodel import Session, col, select
from sqlmodel.sql.expression import Select as ModelSelect

from app.core.time import utcnow
from app.db.models import Collection, File, Model, MultipartModel, User
from app.db.scopes import live
from app.modules.identity import rbac
from app.modules.library.model_views.access import accessible_live_model_ids_stmt
from app.schemas.models import (
    CollectionSizeRead,
    HeaviestModelRead,
    LibraryGrowthRead,
    LibraryGrowthWeek,
)


def _direct_entries(session: Session, user: User):
    """One row per Model and set the caller can view, with the folder it sits in."""
    visible = rbac.accessible_collection_ids_stmt(session, user)
    models = select(
        col(Model.collection_id).label("collection_id"), literal(0).label("multipart")
    ).where(col(Model.id).in_(accessible_live_model_ids_stmt(session, user)))
    sets = select(
        col(MultipartModel.collection_id), literal(1).label("multipart")
    ).where(
        live(MultipartModel),
        rbac.live_folder_scope(col(MultipartModel.collection_id), user, visible),
    )
    return union_all(models, sets).cte("home_entries")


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
    entries = _direct_entries(session, user)
    model_count, set_count, file_count, collection_count, with_content = session.exec(
        ModelSelect[int, int, int, int, int](
            select(func.count()).select_from(model_ids).scalar_subquery(),
            select(func.coalesce(func.sum(entries.c.multipart), 0)).scalar_subquery(),
            select(func.count(col(File.id)))
            .join(model_ids, model_ids.c.id == File.model_id)
            .where(live(File))
            .scalar_subquery(),
            select(func.count())
            .select_from(rbac.accessible_collection_ids_stmt(session, user).subquery())
            .scalar_subquery(),
            select(func.count(func.distinct(entries.c.collection_id)))
            .join(Collection, col(Collection.id) == entries.c.collection_id)
            .where(live(Collection))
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
        multipart_model_count=set_count,
        file_count=file_count,
        collection_count=collection_count,
        collections_with_content=with_content,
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
    """The collections holding the most Models and sets directly, largest first."""
    entries = _direct_entries(session, user)
    count = func.count().label("entry_count")
    sets = func.sum(entries.c.multipart).label("multipart_model_count")
    rows = session.exec(
        ModelSelect[int, str, str, int, int](
            col(Collection.id),
            col(Collection.name),
            col(Collection.path),
            count,
            sets,
        )
        .join(entries, entries.c.collection_id == col(Collection.id))
        .where(live(Collection))
        .group_by(col(Collection.id), col(Collection.name), col(Collection.path))
        .order_by(count.desc(), col(Collection.name), col(Collection.id))
        .limit(limit)
    ).all()
    return [
        CollectionSizeRead(
            collection_id=collection_id,
            name=name,
            path=path,
            model_count=total - multipart,
            multipart_model_count=multipart,
        )
        for collection_id, name, path, total, multipart in rows
    ]
