"""A folder tree whose sets hold Models beside them, below them and elsewhere.

Shared by the SQLite and PostgreSQL tests of the grouped view. ``shown_in`` reads
one folder the way the grid does and ``counted_in`` the way the tree does, so a
test can demand that a folder's number is the number of cards it opens.
"""

from typing import NamedTuple

from sqlmodel import Session

from app.db.models import Collection, Model, MultipartModel, User
from app.modules.library import outliner
from app.modules.library.model_views.browse import page_items
from app.schemas.library_browse import BrowseQuery, LibraryView
from app.schemas.outliner import OutlinerQuery, OutlinerRestoreQuery, OutlinerView
from tests.factories import (
    build_collection,
    build_model,
    build_tag,
    build_user,
    grant_collection_role,
    tag_multipart_model,
)
from tests.factories.manufacturing import build_multipart_set


class GroupedLibrary(NamedTuple):
    reader: User
    folders: dict[str, Collection]
    models: dict[str, Model]
    sets: dict[str, MultipartModel]


def build_grouped_library(session: Session) -> GroupedLibrary:
    """Everything is in Tools, which ``reader`` can open, except the Private folder.

    Tools        gauge set, caliper
      Leaves     leaf and shim, both in the gauge set; shim also in the kit set
      Kits       kit set, handle (kit set), knob (trashed set only)
      Discarded  in Trash, with a set that holds the caliper
    Private      a set that holds the caliper and the knob
    """
    tools = build_collection(session, "Tools")
    leaves = build_collection(session, "Leaves", parent=tools)
    kits = build_collection(session, "Kits", parent=tools)
    discarded = build_collection(session, "Discarded", parent=tools, trashed=True)
    private = build_collection(session, "Private")
    reader = build_user(session)
    grant_collection_role(session, reader, tools)
    models = {
        name: build_model(session, name, collection=folder)
        for name, folder in (
            ("caliper", tools),
            ("leaf", leaves),
            ("shim", leaves),
            ("handle", kits),
            ("knob", kits),
        )
    }
    caliper, leaf, shim, handle, knob = models.values()
    gauge = build_multipart_set(session, "Gauge", leaf, shim, collection=tools)
    kit = build_multipart_set(session, "Kit", shim, handle, collection=kits)
    build_multipart_set(session, "Trashed", knob, collection=kits, trashed=True)
    build_multipart_set(session, "Discarded", caliper, collection=discarded)
    build_multipart_set(session, "Private", caliper, knob, collection=private)
    tag_multipart_model(session, gauge, build_tag(session, "metric"))
    return GroupedLibrary(
        reader,
        {"tools": tools, "leaves": leaves, "kits": kits},
        models,
        {"gauge": gauge, "kit": kit},
    )


def shown_in(session: Session, user: User, folder: Collection, **filters) -> list[str]:
    """The cards of a folder and its subfolders, by name."""
    page = page_items(
        session,
        user,
        BrowseQuery(
            view=LibraryView.GROUPED, collection=folder.path, limit=100, **filters
        ),
    )
    names = sorted(
        item.model.name if item.kind == "model" else item.multipart.name
        for item in page.items
    )
    assert page.total == len(names)
    return names


def counted_in(session: Session, user: User, library: GroupedLibrary, **filters):
    """What the tree says each folder holds, first by page and then by restore."""
    query = {"view": OutlinerView.GROUPED, **filters}
    tools = library.folders["tools"]
    paged = [
        *outliner.collections(session, user, OutlinerQuery(**query)).items,
        *outliner.collections(
            session, user, OutlinerQuery(parent_id=tools.id, **query)
        ).items,
    ]
    restored = [
        node
        for level in outliner.restore(
            session,
            user,
            OutlinerRestoreQuery(
                expanded_paths=[tools.path], selected_path=None, **query
            ),
        ).collections
        for node in level.page.items
    ]
    return [
        {node.name.lower(): node.subtree_entry_count for node in nodes}
        for nodes in (paged, restored)
    ]
