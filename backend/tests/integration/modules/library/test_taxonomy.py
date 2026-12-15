"""Unit tests for taxonomy resolution services."""

from __future__ import annotations

import pytest

from app.modules.library.taxonomy import parse_tag_input
from tests.factories.library import build_collection, build_tag


class TestParseTagInput:
    def test_parse_simple(self) -> None:
        assert parse_tag_input("bracket, functional, PLA") == [
            "bracket",
            "functional",
            "PLA",
        ]

    def test_parse_with_whitespace(self) -> None:
        assert parse_tag_input("  bracket , functional ,  PLA  ") == [
            "bracket",
            "functional",
            "PLA",
        ]

    def test_parse_empty(self) -> None:
        assert parse_tag_input("") == []

    def test_parse_none(self) -> None:
        assert parse_tag_input(None) == []

    def test_parse_blank_tags_skipped(self) -> None:
        assert parse_tag_input("bracket,,functional") == ["bracket", "functional"]


class TestResolveTags:
    def test_resolve_creates_new_tags(self, db_session) -> None:
        from app.modules.library.taxonomy import resolve_or_create_tags

        tags = resolve_or_create_tags(db_session, ["prototype", "v2"])
        assert len(tags) == 2
        names = {t.name for t in tags}
        assert names == {"prototype", "v2"}

    def test_resolve_skips_every_unusable_name(self, db_session) -> None:
        from app.modules.library.taxonomy import resolve_or_create_tags

        tags = resolve_or_create_tags(db_session, ["  ", "Bracket", "bracket"])
        names = {t.name for t in tags}
        assert names == {"Bracket"}

    def test_resolve_reuses_existing_tags(self, db_session) -> None:
        from app.modules.library.taxonomy import resolve_or_create_tags

        resolve_or_create_tags(db_session, ["shared"])
        tags = resolve_or_create_tags(db_session, ["shared", "new"])
        assert len(tags) == 2
        names = {t.name for t in tags}
        assert names == {"shared", "new"}

    def test_resolve_revives_a_trashed_tag(self, db_session) -> None:
        """Re-tagging with a soft-deleted tag's name must revive that row, not
        link the model to a dead tag list_tags() hides (mirrors collections)."""
        from app.core.time import utcnow
        from app.modules.library.taxonomy import resolve_or_create_tags

        (tag,) = resolve_or_create_tags(db_session, ["functional"])
        tag.deleted_at = utcnow()
        db_session.add(tag)
        db_session.commit()

        (revived,) = resolve_or_create_tags(db_session, ["Functional"])

        assert revived.id == tag.id  # same row, by slug
        assert revived.deleted_at is None  # brought back to life
        db_session.refresh(tag)
        assert tag.deleted_at is None


class TestResolveCollections:
    def test_resolve_creates_hierarchy(self, db_session) -> None:
        from app.modules.library.taxonomy import resolve_or_create_collection

        cat = resolve_or_create_collection(db_session, "Functional/Brackets")
        assert cat is not None
        assert cat.name == "Brackets"
        assert cat.path == "functional/brackets"

    def test_resolve_reuses_existing(self, db_session) -> None:
        from app.modules.library.taxonomy import resolve_or_create_collection

        first = resolve_or_create_collection(db_session, "Functional/Brackets")
        second = resolve_or_create_collection(db_session, "Functional/Brackets")
        assert first is not None and second is not None
        assert first.id == second.id

    def test_resolve_empty_returns_none(self, db_session) -> None:
        from app.modules.library.taxonomy import resolve_or_create_collection

        assert resolve_or_create_collection(db_session, "") is None
        assert resolve_or_create_collection(db_session, None) is None

    def test_resolve_whitespace_only_segments_returns_none(self, db_session) -> None:
        from app.modules.library.taxonomy import resolve_or_create_collection

        assert resolve_or_create_collection(db_session, "  /// ") is None

    def test_resolve_revives_a_trashed_collection(self, db_session) -> None:
        from app.core.time import utcnow
        from app.modules.library.taxonomy import resolve_or_create_collection

        cat = resolve_or_create_collection(db_session, "Archive")
        assert cat is not None
        cat.deleted_at = utcnow()
        db_session.add(cat)
        db_session.commit()

        revived = resolve_or_create_collection(db_session, "Archive")
        assert revived is not None
        assert revived.id == cat.id
        assert revived.deleted_at is None


class TestCollectionPathsWithSharedSlugs:
    """A collection path is spelled by slugs in the Library and by names in
    imports. Neither spelling may merge distinct names that share a slug:
    every Cyrillic or CJK name slugs to ``model`` (#785)."""

    def test_resolve_keeps_names_that_share_a_slug_apart(self, db_session) -> None:
        from app.modules.library.taxonomy import resolve_or_create_collection

        first = resolve_or_create_collection(db_session, "Workshop/打印件")
        second = resolve_or_create_collection(db_session, "Workshop/工具")

        assert first is not None and second is not None
        assert [(c.name, c.path) for c in (first, second)] == [
            ("打印件", "workshop/model"),
            ("工具", "workshop/model-2"),
        ]

    @pytest.mark.parametrize(
        "spelling", ["workshop/model-2", "Workshop/工具", "WORKSHOP / 工具"]
    )
    def test_find_accepts_either_path_spelling(self, db_session, spelling: str) -> None:
        from app.modules.library.taxonomy import (
            find_collection,
            resolve_or_create_collection,
        )

        resolve_or_create_collection(db_session, "Workshop/打印件")
        tools = resolve_or_create_collection(db_session, "Workshop/工具")

        found = find_collection(db_session, spelling)

        assert found is not None and tools is not None
        assert found.id == tools.id

    def test_find_never_creates_a_missing_segment(self, db_session) -> None:
        from sqlmodel import func, select

        from app.db.models import Collection
        from app.modules.library.taxonomy import find_collection

        build_collection(db_session, "Workshop")

        assert find_collection(db_session, "Workshop/工具") is None
        assert db_session.exec(select(func.count()).select_from(Collection)).one() == 1

    def test_resolve_never_revives_a_trashed_collection_with_another_name(
        self, db_session
    ) -> None:
        from app.modules.library.taxonomy import resolve_or_create_collection

        trashed = build_collection(db_session, "打印件", slug="model", trashed=True)

        tools = resolve_or_create_collection(db_session, "工具")

        assert tools is not None
        assert (tools.id != trashed.id, tools.path) == (True, "model-2")
        db_session.refresh(trashed)
        assert (trashed.name, trashed.deleted_at is not None) == ("打印件", True)


class TestConcurrentCreation:
    """Two imports creating the same new collection or tag at once (benchmark C).

    The other writer commits between this writer's lookup and its insert, so
    the insert meets the unique index. The loser must adopt the winner's row
    instead of failing its import.
    """

    @staticmethod
    def _commit_first_from_another_session(session, row_for) -> None:
        from sqlalchemy import event

        from app.db.session import get_session_factory

        @event.listens_for(session, "before_flush", once=True)
        def _other_writer_wins(*_args) -> None:
            with get_session_factory().session() as other:
                row_for(other)

    def test_collection_adopts_the_row_another_writer_created(
        self, threaded_hub_db
    ) -> None:
        from sqlmodel import func, select

        from app.db.models import Collection
        from app.db.session import get_session_factory
        from app.modules.library.taxonomy import resolve_or_create_collection

        with get_session_factory().session() as session:
            self._commit_first_from_another_session(
                session,
                lambda other: build_collection(other, "Brackets"),
            )
            resolved = resolve_or_create_collection(session, "Brackets")

            assert resolved is not None
            assert resolved.path == "brackets"
            count = session.exec(
                select(func.count()).where(Collection.path == "brackets")
            ).one()
            assert count == 1

    def test_collection_in_transaction_adopts_the_row_another_writer_created(
        self, threaded_hub_db
    ) -> None:
        from sqlmodel import func, select

        from app.db.models import Collection
        from app.db.session import get_session_factory
        from app.modules.library.taxonomy import (
            resolve_or_create_collection_in_transaction,
        )

        with get_session_factory().session() as session:
            self._commit_first_from_another_session(
                session,
                lambda other: build_collection(other, "Brackets"),
            )
            resolved = resolve_or_create_collection_in_transaction(session, "Brackets")
            session.commit()

            assert resolved is not None
            count = session.exec(
                select(func.count()).where(Collection.path == "brackets")
            ).one()
            assert count == 1

    def test_tag_in_transaction_adopts_the_row_another_writer_created(
        self, threaded_hub_db
    ) -> None:
        from sqlmodel import func, select

        from app.db.models import Tag
        from app.db.session import get_session_factory
        from app.modules.library.taxonomy import resolve_or_create_tags_in_transaction

        with get_session_factory().session() as session:
            self._commit_first_from_another_session(
                session, lambda other: build_tag(other, "PLA")
            )
            resolved = resolve_or_create_tags_in_transaction(session, ["PLA"])
            session.commit()

            assert [tag.slug for tag in resolved] == ["pla"]
            count = session.exec(select(func.count()).where(Tag.slug == "pla")).one()
            assert count == 1

    def test_tag_adopts_the_row_another_writer_created(self, threaded_hub_db) -> None:
        from sqlmodel import func, select

        from app.db.models import Tag
        from app.db.session import get_session_factory
        from app.modules.library.taxonomy import resolve_or_create_tags

        with get_session_factory().session() as session:
            self._commit_first_from_another_session(
                session, lambda other: build_tag(other, "PLA")
            )
            resolved = resolve_or_create_tags(session, ["PLA"])

            assert [tag.slug for tag in resolved] == ["pla"]
            count = session.exec(select(func.count()).where(Tag.slug == "pla")).one()
            assert count == 1


class TestResolveCollectionInTransaction:
    def test_creates_hierarchy_without_committing(self, db_session) -> None:
        from app.modules.library.taxonomy import (
            resolve_or_create_collection_in_transaction,
        )

        cat = resolve_or_create_collection_in_transaction(
            db_session, "Functional/Brackets"
        )
        assert cat is not None
        assert cat.path == "functional/brackets"
        # visible within the same uncommitted transaction
        db_session.commit()
        assert cat.id is not None

    def test_empty_returns_none(self, db_session) -> None:
        from app.modules.library.taxonomy import (
            resolve_or_create_collection_in_transaction,
        )

        assert resolve_or_create_collection_in_transaction(db_session, "   ") is None

    def test_reuses_live_row(self, db_session) -> None:
        from app.modules.library.taxonomy import (
            resolve_or_create_collection_in_transaction,
        )

        first = resolve_or_create_collection_in_transaction(db_session, "Reused")
        db_session.commit()
        second = resolve_or_create_collection_in_transaction(db_session, "Reused")
        assert first is not None and second is not None
        assert first.id == second.id

    def test_revives_trashed_row(self, db_session) -> None:
        from app.core.time import utcnow
        from app.modules.library.taxonomy import (
            resolve_or_create_collection_in_transaction,
        )

        cat = resolve_or_create_collection_in_transaction(db_session, "TrashMe")
        db_session.commit()
        assert cat is not None
        cat.deleted_at = utcnow()
        db_session.add(cat)
        db_session.commit()

        revived = resolve_or_create_collection_in_transaction(db_session, "TrashMe")
        assert revived is not None
        assert revived.id == cat.id
        assert revived.deleted_at is None


class TestListAndDescendantPaths:
    def test_list_collections_service(self, db_session) -> None:
        from app.modules.library.taxonomy import (
            list_collections,
            resolve_or_create_collection,
        )

        resolve_or_create_collection(db_session, "Alpha")
        resolve_or_create_collection(db_session, "Beta")
        cats = list_collections(db_session)
        paths = {c.path for c in cats}
        assert {"alpha", "beta"}.issubset(paths)

    def test_collection_descendant_paths(self, db_session) -> None:
        from app.modules.library.taxonomy import (
            collection_descendant_paths,
            resolve_or_create_collection,
        )

        resolve_or_create_collection(db_session, "Root")
        resolve_or_create_collection(db_session, "Root/Child")
        resolve_or_create_collection(db_session, "RootOther")

        paths = collection_descendant_paths(db_session, "root")
        assert set(paths) == {"root", "root/child"}


class TestResolveTagsInTransaction:
    def test_creates_each_name_once(self, db_session) -> None:
        from app.modules.library.taxonomy import resolve_or_create_tags_in_transaction

        tags = resolve_or_create_tags_in_transaction(
            db_session, ["Bracket", "bracket", "  ", "New"]
        )
        db_session.commit()
        names = {t.name for t in tags}
        assert names == {"Bracket", "New"}

    def test_reuses_live_tag(self, db_session) -> None:
        from app.modules.library.taxonomy import resolve_or_create_tags_in_transaction

        first = resolve_or_create_tags_in_transaction(db_session, ["shared"])
        db_session.commit()
        second = resolve_or_create_tags_in_transaction(db_session, ["shared"])
        assert first[0].id == second[0].id

    def test_revives_trashed_tag(self, db_session) -> None:
        from app.core.time import utcnow
        from app.modules.library.taxonomy import resolve_or_create_tags_in_transaction

        (tag,) = resolve_or_create_tags_in_transaction(db_session, ["gone"])
        db_session.commit()
        tag.deleted_at = utcnow()
        db_session.add(tag)
        db_session.commit()

        (revived,) = resolve_or_create_tags_in_transaction(db_session, ["gone"])
        assert revived.id == tag.id
        assert revived.deleted_at is None


class TestListTagsService:
    def test_list_tags_service(self, db_session) -> None:
        from app.modules.library.taxonomy import list_tags, resolve_or_create_tags

        resolve_or_create_tags(db_session, ["z-tag", "a-tag"])
        tags = list_tags(db_session)
        names = [t.name for t in tags]
        assert names == sorted(names)
        assert {"z-tag", "a-tag"}.issubset(set(names))


class TestCollectionTextLimits:
    """Folder names and trees PostgreSQL holds the same way SQLite does (#633)."""

    def test_keeps_a_long_folder_name_whole(self, db_session) -> None:
        from app.modules.library.taxonomy import resolve_or_create_mirrored_collection

        name = "Dragon Hunters of the Shattered Isles " * 6

        collection = resolve_or_create_mirrored_collection(db_session, name)

        assert collection is not None and collection.name == name

    def test_cuts_a_long_folder_slug_to_its_column(self, db_session) -> None:
        from app.modules.library.taxonomy import resolve_or_create_mirrored_collection

        collection = resolve_or_create_mirrored_collection(db_session, "x" * 200)

        assert collection is not None and len(collection.slug) == 128

    def test_keeps_long_sibling_folders_with_a_shared_prefix_apart(
        self, db_session
    ) -> None:
        from app.modules.library.taxonomy import resolve_or_create_mirrored_collection

        shared = "Loot Studios Monthly Release " * 6
        first = resolve_or_create_mirrored_collection(db_session, shared + "January")
        second = resolve_or_create_mirrored_collection(db_session, shared + "February")

        assert first is not None and second is not None and first.path != second.path

    def test_slug_paths_resolve_the_same_long_folder_to_one_row(
        self, db_session
    ) -> None:
        from app.modules.library.taxonomy import resolve_or_create_collection

        name = "Heroes and Champions of the Drowned Kingdom " * 4
        first = resolve_or_create_collection(db_session, f"{name}/{name}")
        second = resolve_or_create_collection(db_session, f"{name}/{name}")

        assert first is not None and second is not None and first.id == second.id

    def test_refuses_a_folder_name_longer_than_a_file_system_allows(
        self, db_session
    ) -> None:
        import pytest

        from app.core.errors import OperationError
        from app.modules.library.taxonomy import resolve_or_create_mirrored_collection

        with pytest.raises(OperationError, match="collection_name_too_long"):
            resolve_or_create_mirrored_collection(db_session, "n" * 256)

    def test_refuses_a_tree_deeper_than_the_path_column(self, db_session) -> None:
        import pytest

        from app.core.errors import OperationError
        from app.modules.library.taxonomy import resolve_or_create_collection

        deep = "/".join(f"{index:02d}" + "d" * 200 for index in range(20))

        with pytest.raises(OperationError, match="collection_path_too_long"):
            resolve_or_create_collection(db_session, deep)

    def test_a_refused_tree_creates_no_partial_path(self, db_session) -> None:
        import pytest
        from sqlmodel import select

        from app.core.errors import OperationError
        from app.db.models import Collection
        from app.modules.library.taxonomy import resolve_or_create_collection

        deep = "/".join(f"{index:02d}" + "d" * 200 for index in range(20))

        with pytest.raises(OperationError):
            resolve_or_create_collection(db_session, deep)
        assert db_session.exec(select(Collection)).all() == []


class TestTagTextLimits:
    def test_keeps_a_tag_name_up_to_its_column(self, db_session) -> None:
        from app.modules.library.taxonomy import resolve_or_create_tags

        (tag,) = resolve_or_create_tags(db_session, ["t" * 255])

        assert len(tag.name) == 255

    def test_refuses_a_tag_name_longer_than_its_column(self, db_session) -> None:
        import pytest

        from app.core.errors import OperationError
        from app.modules.library.taxonomy import resolve_or_create_tags_in_transaction

        with pytest.raises(OperationError, match="tag_name_too_long"):
            resolve_or_create_tags_in_transaction(db_session, ["t" * 256])
