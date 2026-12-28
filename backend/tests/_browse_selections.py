"""One library that every browse filter splits, and both ways to read it.

Shared by the SQLite and PostgreSQL selection tests. ``browsed`` follows the
card pages a person scrolls through; ``selected`` follows the selection read.
Both are reduced to the same facts, so a test can demand they agree.

``VIEWS`` has one entry per way a view can narrow the library. Each keeps some
of ``build_filtered_library`` and drops some, for an administrator.
``READER_VIEWS`` leaves out the printer filters, which only administrators have.
"""

from datetime import datetime, timedelta, timezone
from typing import Any, NamedTuple

from sqlalchemy import func, literal, select
from sqlmodel import Session, col

from app.db.models import (
    FileRevisionStatus,
    FileType,
    Model,
    ModelStar,
    PrintJobState,
    User,
)
from app.modules.library import multipart_models
from app.modules.library.model_views.browse import page_items, selection_items
from app.schemas.library_browse import (
    BrowseQuery,
    BrowseSelectionPage,
    BrowseSelectionQuery,
)
from app.schemas.multipart_models import MultipartChoiceWrite, MultipartPartWrite
from tests.factories import (
    build_collection,
    build_file,
    build_metadata,
    build_model,
    build_multipart_model,
    build_multipart_model_star,
    build_print_job,
    build_printer,
    build_printer_file,
    build_tag,
    build_user,
    grant_collection_role,
    save,
    tag_model,
    tag_multipart_model,
)

PRINTER_ID = 7
SPLIT = datetime(2026, 1, 15, tzinfo=timezone.utc)

VIEWS: dict[str, dict[str, Any]] = {
    "folder-tree": {"collection": "parts"},
    "folder-direct": {"collection": "parts", "direct": True},
    "root-direct": {"direct": True},
    "auto-scope-expands": {"collection": "shelf", "direct": True, "auto_scope": True},
    "auto-scope-keeps": {"collection": "parts", "direct": True, "auto_scope": True},
    "multipart-view": {"view": "multipart"},
    "grouped-view": {"view": "grouped"},
    "tag": {"tag": ["steel"]},
    "two-tags": {"tag": ["steel", "spare"]},
    "text": {"q": "bracket"},
    "text-by-relevance": {"q": "bracket", "sort": "relevance"},
    "printer": {"printer_id": PRINTER_ID},
    "on-a-printer": {"printer_presence": "any"},
    "on-no-printer": {"printer_presence": "none"},
    "favorites": {"favorites": True},
    "file-type": {"file_type": ["stl"]},
    "material": {"material_type": ["pla"]},
    "slicer": {"slicer_name": ["prusaslicer"]},
    "printer-model": {"printer_model": ["mk4"]},
    "revision-status": {"revision_status": ["known_good"]},
    "printed": {"printed": True},
    "never-printed": {"printed": False},
    "outcome": {"print_outcome": [PrintJobState.COMPLETED]},
    "storage": {"storage": ["external"]},
    "uploaded-after": {"uploaded_after": SPLIT},
    "uploaded-before": {"uploaded_before": SPLIT},
    "printed-after": {"printed_after": SPLIT},
    "printed-before": {"printed_before": SPLIT},
    "duration-at-least": {"print_duration_min_s": 500},
    "duration-under": {"print_duration_max_s": 500},
    "similar": {"has_similar_candidates": True},
    "not-similar": {"has_similar_candidates": False},
    "untagged": {"untagged": True},
    "width": {"extent_x": {"max_mm": 15}},
    "depth": {"extent_y": {"min_mm": 15}},
    "height": {"extent_z": {"min_mm": 15}},
}

READER_VIEWS = {"everything": {}} | {
    name: view
    for name, view in VIEWS.items()
    if not view.keys() & {"printer_id", "printer_presence"}
}


class NameSearch:
    """Ranks a model by whether its name contains the query."""

    def model_matches(self, session, query, allowed_model_ids):
        return (
            select(col(Model.id).label("model_id"), literal(1.0).label("score"))
            .where(
                col(Model.id).in_(allowed_model_ids),
                func.lower(col(Model.name)).contains(query.lower()),
            )
            .subquery()
        )


class NamedAlike:
    """Calls every bracket similar to another Model."""

    def summaries(self, session, actor, model_ids):
        return {}

    def has_open_candidates(self, session, actor):
        return func.lower(col(Model.name)).contains("bracket")


class FilteredLibrary(NamedTuple):
    administrator: User
    reader: User
    hidden: set[tuple[str, int]]


def build_filtered_library(session: Session) -> FilteredLibrary:
    """Live, private and trashed items of both kinds, and who may read them."""
    administrator = build_user(session, superuser=True)
    reader = build_user(session)
    parts = build_collection(session, "Parts")
    small = build_collection(session, "Small", parent=parts)
    shelf = build_collection(session, "Shelf")
    low = build_collection(session, "Low", parent=shelf)
    private = build_collection(session, "Private")
    gone = build_collection(session, "Gone", trashed=True)
    grant_collection_role(session, reader, parts)
    grant_collection_role(session, reader, shelf)
    steel, spare = build_tag(session, "Steel"), build_tag(session, "Spare")

    printed = build_model(session, "Bracket", collection=parts, edit_version=4)
    gcode = build_file(
        session,
        printed,
        file_type=FileType.GCODE,
        status=FileRevisionStatus.KNOWN_GOOD,
        uploaded_at=SPLIT - timedelta(days=5),
        metadata={
            "material_type": "PLA",
            "slicer_name": "PrusaSlicer",
            "printer_model": "MK4",
        },
    )
    build_print_job(
        session,
        gcode,
        state=PrintJobState.COMPLETED,
        actual_duration_s=100,
        finished_at=SPLIT - timedelta(days=1),
    )
    build_printer_file(session, build_printer(session, id=PRINTER_ID), file=gcode)
    tag_model(session, printed, steel)
    tag_model(session, printed, spare)

    failed = build_model(session, "Clip", collection=low, edit_version=2)
    external = build_file(
        session,
        failed,
        file_type=FileType.GCODE,
        external=True,
        uploaded_at=SPLIT + timedelta(days=5),
    )
    build_print_job(
        session,
        external,
        state=PrintJobState.FAILED,
        actual_duration_s=900,
        finished_at=SPLIT + timedelta(days=1),
    )

    for name, extent in (("Bracket small", 10), ("Plate", 20)):
        measured = build_model(session, name, collection=small)
        mesh = build_file(
            session,
            measured,
            file_type=FileType.STL,
            uploaded_at=SPLIT - timedelta(days=9),
        )
        build_metadata(
            session, mesh, bbox_x_mm=extent, bbox_y_mm=extent, bbox_z_mm=extent
        )
        tag_model(session, measured, steel)
    save(session, ModelStar(user_id=administrator.id, model_id=printed.id))
    save(session, ModelStar(user_id=reader.id, model_id=printed.id))
    build_model(session, "Loose")

    kit = build_multipart_model(session, "Bracket kit", collection=parts)
    tag_multipart_model(session, kit, steel)
    tag_multipart_model(session, kit, spare)
    build_multipart_model_star(session, administrator, kit)
    build_multipart_model(session, "Loose kit")
    shelf_kit = build_multipart_model(session, "Shelf kit", collection=low)
    for group, member in ((kit, printed), (shelf_kit, failed)):
        multipart_models.replace_parts(
            session,
            administrator,
            group,
            [
                MultipartPartWrite(
                    name="Body", choices=[MultipartChoiceWrite(model_id=member.id)]
                )
            ],
        )

    secret = build_model(session, "Bracket secret", collection=private)
    tag_model(session, secret, build_tag(session, "Private label"))
    secret_kit = build_multipart_model(session, "Secret kit", collection=private)
    build_model(session, "Bracket trashed", collection=parts, trashed=True)
    build_model(session, "Bracket in trashed folder", collection=gone)
    build_multipart_model(session, "Kit in trashed folder", collection=gone)
    session.commit()
    return FilteredLibrary(
        administrator,
        reader,
        {("model", secret.id), ("multipart", secret_kit.id)},
    )


Facts = dict[tuple[str, int], tuple]


def browsed(session: Session, user: User, view: dict[str, Any]) -> tuple[Facts, int]:
    """What the card pages list, and the total they announce."""
    facts: Facts = {}
    cursor = None
    while True:
        page = page_items(
            session,
            user,
            BrowseQuery.model_validate(view | {"limit": 2, "cursor": cursor}),
        )
        for item in page.items:
            if item.kind == "model":
                model = item.model
                facts["model", model.id] = (
                    model.name,
                    model.edit_epoch,
                    model.edit_version,
                    model.collection_id,
                    model.collection,
                    model.tags,
                )
            else:
                facts["multipart", item.multipart.id] = (item.multipart.name,)
        cursor = page.next_cursor
        if cursor is None:
            return facts, page.total


def facts_of(page: BrowseSelectionPage) -> Facts:
    paths = {collection.id: collection.path for collection in page.collections}
    names = {tag.id: tag.name for tag in page.tags}
    facts: Facts = {
        ("model", model.id): (
            model.name,
            page.edit_epoch,
            model.edit_version,
            model.collection_id,
            None if model.collection_id is None else paths[model.collection_id],
            [names[tag_id] for tag_id in model.tag_ids],
        )
        for model in page.models
    }
    return facts | {("multipart", item.id): (item.name,) for item in page.multipart}


def selected(
    session: Session, user: User, view: dict[str, Any], *, limit: int
) -> tuple[Facts, list[int]]:
    """What the selection read answers, and the total of each of its pages."""
    facts: Facts = {}
    totals = []
    cursor = None
    while True:
        page = selection_items(
            session,
            user,
            BrowseSelectionQuery.model_validate(
                view | {"limit": limit, "cursor": cursor}
            ),
        )
        found = facts_of(page)
        assert len(found) <= limit
        assert not facts.keys() & found.keys(), "an item was answered twice"
        facts |= found
        totals.append(page.total)
        cursor = page.next_cursor
        if cursor is None:
            return facts, totals
