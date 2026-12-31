"""A Subject depends on every Collection above it, found in one statement.

A Model's passages repeat its collection path, so renaming or moving any
ancestor must re-project it. Projection prepares a dependency set for every
Subject it touches, so the walk up the tree is paid once per Subject: one
statement rather than one per level. Trashed ancestors still count, since
restoring them changes the path again, and a corrupt parent cycle ends.
"""

from __future__ import annotations

from printstash_core.search.passages import MAX_FIELD_ITEMS, SearchSubject, SubjectType
from sqlalchemy import event
from sqlmodel import Session

from app.db.projections import ContentSource
from app.modules.search.dependencies import extraction_dependencies
from tests.factories.manufacturing import build_multipart_model_choice


def _collections(sources: set[ContentSource]) -> set[int]:
    return {source.id for source in sources if source.kind == "collection"}


class TestCollectionAncestors:
    def test_a_model_depends_on_every_ancestor(
        self, db_session: Session, make_collection, make_model
    ) -> None:
        root = make_collection("Home")
        middle = make_collection("Storage", parent=root)
        leaf = make_collection("Shelves", parent=middle)
        model = make_model(collection=leaf)

        sources = extraction_dependencies(
            db_session, SearchSubject(SubjectType.MODEL, model.id)
        )

        assert _collections(sources) == {root.id, middle.id, leaf.id}

    def test_a_trashed_ancestor_still_counts(
        self, db_session: Session, make_collection, make_model
    ) -> None:
        root = make_collection("Archive", trashed=True)
        leaf = make_collection("Old", parent=root)
        model = make_model(collection=leaf)

        sources = extraction_dependencies(
            db_session, SearchSubject(SubjectType.MODEL, model.id)
        )

        assert _collections(sources) == {root.id, leaf.id}

    def test_a_parent_cycle_ends(
        self, db_session: Session, make_collection, make_model
    ) -> None:
        first = make_collection("First")
        second = make_collection("Second", parent=first)
        first.parent_id = second.id
        db_session.add(first)
        db_session.commit()
        model = make_model(collection=second)

        sources = extraction_dependencies(
            db_session, SearchSubject(SubjectType.MODEL, model.id)
        )

        assert _collections(sources) == {first.id, second.id}

    def test_reads_as_much_for_a_deep_tree_as_for_a_shallow_one(
        self, db_session: Session, make_collection, make_model
    ) -> None:
        def reads(depth: int) -> int:
            parent = None
            for level in range(depth):
                parent = make_collection(f"Depth {depth} level {level}", parent=parent)
            model = make_model(f"At depth {depth}", collection=parent)
            db_session.expire_all()
            seen: list[str] = []

            def record(_conn, _cursor, statement, *_rest) -> None:
                if "FROM collections" in statement:
                    seen.append(statement)

            target = db_session.get_bind()
            event.listen(target, "before_cursor_execute", record)
            try:
                extraction_dependencies(
                    db_session, SearchSubject(SubjectType.MODEL, model.id)
                )
            finally:
                event.remove(target, "before_cursor_execute", record)
            return len(seen)

        assert reads(5) == reads(1)

    def test_successive_subjects_walk_their_own_ancestors(
        self, db_session: Session, make_collection, make_model
    ) -> None:
        workshop = make_collection("Workshop")
        tools = make_collection("Tools", parent=workshop)
        toys = make_collection("Toys")
        tool = make_model("Clamp", collection=tools)
        toy = make_model("Dragon", collection=toys)

        walked = [
            _collections(
                extraction_dependencies(
                    db_session, SearchSubject(SubjectType.MODEL, model.id)
                )
            )
            for model in (tool, toy)
        ]

        assert walked == [{workshop.id, tools.id}, {toys.id}]


class TestExtractionDependencies:
    def test_limits_members_in_part_choice_order(
        self, db_session, make_multipart_model, make_multipart_part, make_model
    ):
        assembly = make_multipart_model()
        first = make_multipart_part(assembly, "Base")
        second = make_multipart_part(assembly, "Lid", sort_order=1)
        base = make_model("Base")
        included = make_model("First lid")
        excluded = make_model("Second lid")
        build_multipart_model_choice(db_session, second, excluded, sort_order=1)
        build_multipart_model_choice(db_session, second, included, sort_order=0)
        for index in range(MAX_FIELD_ITEMS):
            build_multipart_model_choice(db_session, first, base, sort_order=index)

        sources = extraction_dependencies(
            db_session, SearchSubject(SubjectType.MULTIPART_MODEL, assembly.id)
        )

        assert {source.id for source in sources if source.kind == "model"} == {
            base.id,
            included.id,
        }
