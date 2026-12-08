"""A mixed library whose every browse order has ties, gaps and both kinds.

Shared by the SQLite and PostgreSQL keyset tests so both engines walk the
same rows: equal names and dates across kinds, models without print metrics,
and an average duration PostgreSQL computes as an exact decimal.
"""

from datetime import datetime, timezone

from sqlmodel import Session

from app.db.models import FileType, PrintJobState, User
from app.modules.library.model_views.browse import page_items
from app.schemas.library_browse import BrowseQuery
from tests.factories import (
    build_file,
    build_model,
    build_multipart_model,
    build_print_job,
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
