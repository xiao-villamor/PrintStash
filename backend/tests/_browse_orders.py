"""A mixed library whose every browse order has ties, gaps and both kinds.

Shared by the SQLite and PostgreSQL keyset tests so both engines walk the
same rows: equal names and dates across kinds, models without print metrics,
and an average duration PostgreSQL computes as an exact decimal.
"""

from datetime import datetime, timezone
from typing import Any

from sqlalchemy import update
from sqlmodel import Session

from app.core.time import utcnow
from app.db.models import FileType, Model, MultipartModel, PrintJobState, User
from app.modules.library.model_views.browse import page_items
from app.schemas.library_browse import BrowseQuery
from tests.factories import (
    build_collection,
    build_file,
    build_model,
    build_multipart_model,
    build_print_job,
    build_tag,
    build_user,
    grant_collection_role,
    tag_model,
)
from tests.factories.manufacturing import (
    build_multipart_model_choice,
    build_multipart_part,
)

TIED = datetime(2025, 1, 1, 12, 0, 0, 123456)


def _printed(session: Session, model, jobs, *, gcode: dict | None = None) -> None:
    artifact = build_file(
        session,
        model,
        file_type=FileType.GCODE,
        metadata=gcode or {"estimated_time_s": 100, "filament_weight_g": 10},
    )
    for state, duration, cost, day in jobs:
        build_print_job(
            session,
            artifact,
            state=state,
            actual_duration_s=duration,
            finished_at=datetime(2026, 1, day, tzinfo=timezone.utc),
            cost=cost,
        )


def build_ordered_library(session: Session) -> None:
    build_model(session, "Twin", updated_at=TIED)
    build_model(session, "twin", updated_at=TIED)
    build_multipart_model(session, "TWIN", updated_at=TIED)
    build_multipart_model(session, "Set", updated_at=datetime(2024, 6, 1))
    _printed(
        session,
        build_model(session, "Alpha", updated_at=datetime(2025, 3, 1)),
        [(PrintJobState.COMPLETED, 100, 5.0, 2)],
    )
    _printed(
        session,
        build_model(session, "Beta", updated_at=datetime(2025, 3, 1)),
        [
            (PrintJobState.COMPLETED, 100, 2.5, 3),
            (PrintJobState.FAILED, 201, 2.5, 4),
        ],
        gcode={"estimated_time_s": 50, "filament_weight_g": 10},
    )
    _printed(
        session,
        build_model(session, "Gamma", updated_at=datetime(2024, 1, 1)),
        [(PrintJobState.COMPLETED, 100, 5.0, 2)],
    )
    build_model(session, "Unprinted", updated_at=datetime(2023, 1, 1))
    session.commit()


def build_shared_library(session: Session) -> User:
    """The ordered library in one folder, a private card, and the folder's reader."""
    folder = build_collection(session, "Shared")
    reader = build_user(session)
    grant_collection_role(session, reader, folder)
    build_ordered_library(session)
    for table in (Model, MultipartModel):
        session.execute(update(table).values(collection_id=folder.id))
    session.commit()
    build_model(session, "Private", collection=build_collection(session))
    return reader


PLAIN_FILTERS: dict[str, dict[str, Any]] = {
    "untagged": {"untagged": True},
    "file-type": {"file_type": ["stl"]},
    "not-printed": {"printed": False},
}
"""Filters each card answers for itself."""


def build_plain_models(session: Session) -> list[tuple[str, int]]:
    """Entries every plain filter keeps, newest first, beside a card all of them drop."""
    matching = {}
    for day in (3, 1, 2):
        model = build_model(session, updated_at=datetime(2025, 1, day))
        build_file(session, model, file_type=FileType.STL)
        matching[day] = ("model", model.id)
    other = build_model(session, updated_at=datetime(2025, 1, 4))
    tag_model(session, other, build_tag(session, "Bracket"))
    build_print_job(
        session,
        build_file(session, other, file_type=FileType.GCODE),
        state=PrintJobState.COMPLETED,
        started_at=utcnow(),
    )
    return [matching[day] for day in (3, 2, 1)]


PART_FILTERS: dict[str, dict[str, Any]] = {
    "material": {"material_type": ["pla"]},
    "file-type": {"file_type": ["gcode"]},
}
"""One filter that lists matching Models and one that is asked of each Model."""


def build_part_choices(session: Session) -> tuple[str, int]:
    """Three sets, of which only the returned one has a live choice that matches."""
    match = build_model(session, "Match")
    build_file(
        session, match, file_type=FileType.GCODE, metadata={"material_type": "PLA"}
    )
    discarded = build_file(session, match, file_type=FileType.STL, trashed=True)
    other = build_model(session, "Other")
    build_file(
        session, other, file_type=FileType.STL, metadata={"material_type": "PETG"}
    )
    for name, member, source in (
        ("Wrong part", other, None),
        ("Part in Trash", match, discarded.id),
        ("Matching part", match, None),
    ):
        group = build_multipart_model(session, name)
        build_multipart_model_choice(
            session, build_multipart_part(session, group), member, source_file_id=source
        )
    return ("multipart", group.id)


def entry(item) -> tuple[str, int]:
    return (item.kind, item.model.id if item.kind == "model" else item.multipart.id)


def walk(session: Session, user: User, query: BrowseQuery) -> list[tuple[str, int]]:
    """Every entry reached by following continuations from the first page."""
    seen: list[tuple[str, int]] = []
    page = page_items(session, user, query)
    seen.extend(entry(item) for item in page.items)
    while page.next_cursor is not None:
        page = page_items(
            session, user, query.model_copy(update={"cursor": page.next_cursor})
        )
        seen.extend(entry(item) for item in page.items)
    return seen
