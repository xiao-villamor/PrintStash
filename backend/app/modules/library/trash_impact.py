"""What moving Models or source files to the trash takes from Multipart Models."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Collection as Ids
from dataclasses import dataclass

from sqlalchemy import func, or_
from sqlmodel import Session, col, select

from app.db.models import (
    File,
    Model,
    MultipartModel,
    MultipartModelChoice,
    MultipartPart,
    User,
)
from app.db.scopes import live
from app.modules.identity import rbac


@dataclass(frozen=True)
class DependentSet:
    """A Multipart Model with choices in what is about to be trashed."""

    id: int
    name: str
    part_count: int
    available_part_count: int
    remaining_part_count: int


def dependent_sets(
    session: Session,
    user: User,
    *,
    model_ids: Ids[int] = (),
    source_file_ids: Ids[int] = (),
) -> list[DependentSet]:
    """The sets *user* can see that lose a choice, with their parts before and after.

    Models and sets out of the reader's reach are left out without a trace, so
    asking about an unknown id reveals nothing.
    """
    visible = rbac.accessible_collection_ids_stmt(session, user)
    choice = MultipartModelChoice
    usable = (
        select(
            col(choice.multipart_model_id),
            col(choice.multipart_part_id),
            col(choice.model_id),
            col(choice.source_file_id),
        )
        .join(Model, col(Model.id) == col(choice.model_id))
        .join(MultipartModel, col(MultipartModel.id) == col(choice.multipart_model_id))
        .where(
            live(Model),
            live(MultipartModel),
            rbac.live_folder_scope(col(Model.collection_id), user, visible),
            rbac.live_folder_scope(col(MultipartModel.collection_id), user, visible),
            or_(
                col(choice.source_file_id).is_(None),
                col(choice.source_file_id).in_(select(col(File.id)).where(live(File))),
            ),
        )
    )
    affected = usable.where(
        or_(
            col(choice.model_id).in_(model_ids),
            col(choice.source_file_id).in_(source_file_ids),
        )
    )
    set_ids = {row[0] for row in session.exec(affected)}
    if not set_ids:
        return []
    available: dict[int, set[int]] = defaultdict(set)
    remaining: dict[int, set[int]] = defaultdict(set)
    for set_id, part_id, model_id, source_id in session.exec(
        usable.where(col(choice.multipart_model_id).in_(set_ids))
    ):
        available[set_id].add(part_id)
        if model_id not in model_ids and source_id not in source_file_ids:
            remaining[set_id].add(part_id)
    totals = session.exec(
        select(col(MultipartModel.id), col(MultipartModel.name), func.count())
        .join(
            MultipartPart,
            col(MultipartPart.multipart_model_id) == col(MultipartModel.id),
        )
        .where(col(MultipartModel.id).in_(set_ids))
        .group_by(col(MultipartModel.id), col(MultipartModel.name))
        .order_by(func.lower(col(MultipartModel.name)), col(MultipartModel.id))
    ).all()
    return [
        DependentSet(
            id=set_id,
            name=name,
            part_count=total,
            available_part_count=len(available[set_id]),
            remaining_part_count=len(remaining[set_id]),
        )
        for set_id, name, total in totals
        if set_id is not None
    ]
