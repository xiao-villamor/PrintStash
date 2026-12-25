"""Candidate visibility stays fresh without scanning unrelated library owners."""

import json

import pytest
from printstash_core.search.passages import SearchSubject, SubjectType
from sqlalchemy import select

from app.core.time import utcnow
from app.db.models import SearchPassage
from app.modules.search.access import visible_passage_ids, visible_subjects
from tests.factories import grant_collection_role
from tests.fakes.sqlite_work import sqlite_work


class TestVisiblePassageIds:
    @pytest.mark.parametrize(
        "contributor_state", ["visible", "hidden", "trashed", "unfiled"]
    )
    def test_bounds_visibility_work_to_candidate_identities(
        self,
        db_session,
        make_user,
        make_collection,
        make_model,
        make_search_passage,
        contributor_state,
    ):
        actor = make_user()
        owned = make_collection("Visible")
        hidden = make_collection("Hidden")
        grant_collection_role(db_session, actor, owned)
        target = make_model("Target", collection_id=owned.id)
        contributor = make_model(
            "Contributor",
            collection_id={"hidden": hidden.id, "unfiled": None}.get(
                contributor_state, owned.id
            ),
            deleted_at=utcnow() if contributor_state == "trashed" else None,
        )
        passage = make_search_passage(
            SearchSubject(SubjectType.MODEL, target.id),
            access_dependencies_json=json.dumps([["model", contributor.id]]),
        )
        db_session.commit()
        statement = visible_passage_ids(db_session, actor).where(
            SearchPassage.id == passage.id
        )
        with sqlite_work(db_session) as small:
            before = db_session.execute(statement).scalars().all()
        for index in range(1000):
            make_model(f"Unrelated {index}", collection_id=owned.id)
        db_session.commit()
        statement = visible_passage_ids(db_session, actor).where(
            SearchPassage.id == passage.id
        )
        with sqlite_work(db_session) as large:
            after = db_session.execute(statement).scalars().all()
        assert (
            before == after == ([passage.id] if contributor_state == "visible" else [])
        )
        assert large.instructions <= max(1000, small.instructions * 2)

    @pytest.mark.parametrize("reader", ["admin", "viewer", "inactive"])
    def test_agrees_with_the_list_of_visible_subjects(
        self,
        db_session,
        make_user,
        make_collection,
        make_model,
        make_document,
        make_multipart_model,
        make_search_passage,
        reader,
    ):
        actor = make_user(superuser=reader == "admin", active=reader != "inactive")
        shared = make_collection("Shared")
        private = make_collection("Private")
        grant_collection_role(db_session, actor, shared)
        subjects = [
            SearchSubject(kind, row.id)
            for collection in (shared, private, None)
            for trashed in (False, True)
            for kind, row in (
                (
                    SubjectType.MODEL,
                    make_model("Part", collection=collection, trashed=trashed),
                ),
                (
                    SubjectType.DOCUMENT,
                    make_document(
                        "Guide",
                        collection_id=collection.id if collection else None,
                        trashed=trashed,
                    ),
                ),
                (
                    SubjectType.MULTIPART_MODEL,
                    make_multipart_model(collection=collection, trashed=trashed),
                ),
            )
        ]
        subjects += [
            SearchSubject(SubjectType.COLLECTION, row.id)
            for row in (shared, private, make_collection("Old", trashed=True))
        ]
        for subject in subjects:
            make_search_passage(subject)
        visible = visible_subjects(db_session, actor)
        listed = db_session.execute(select(visible.c.kind, visible.c.id)).all()

        found = db_session.execute(
            select(SearchPassage.subject_type, SearchPassage.subject_id).where(
                SearchPassage.id.in_(visible_passage_ids(db_session, actor))
            )
        ).all()

        assert len(found) == {"admin": 11, "viewer": 4, "inactive": 0}[reader]
        assert sorted(found) == sorted(listed)


class TestPassageInScope:
    @pytest.mark.parametrize("shape", ["limited", "joined", "distinct", "empty"])
    def test_preserves_bounded_scope_membership(
        self, db_session, make_model, make_search_passage, shape
    ):
        from sqlmodel import select

        from app.db.models import Model
        from app.modules.search.access import passage_in_scope

        first = make_search_passage(
            SearchSubject(SubjectType.MODEL, make_model("First").id)
        )
        second = make_search_passage(
            SearchSubject(SubjectType.MODEL, make_model("Second").id)
        )
        scope = select(SearchPassage.id)
        if shape == "limited":
            scope = scope.order_by(SearchPassage.id.desc()).limit(1)
        elif shape == "joined":
            scope = scope.join(Model, Model.id == SearchPassage.subject_id).where(
                Model.name == "Second"
            )
        elif shape == "distinct":
            scope = scope.where(SearchPassage.id == first.id).distinct()
        else:
            scope = scope.where(SearchPassage.id == -1)
        expected = db_session.exec(scope).all()
        found = db_session.exec(
            select(SearchPassage.id).where(passage_in_scope(scope))
        ).all()
        assert found == expected
        assert found == (
            []
            if shape == "empty"
            else [first.id]
            if shape == "distinct"
            else [second.id]
        )


class TestMultipartTrashVisibility:
    @pytest.mark.parametrize("active", [True, False])
    def test_scopes_multipart_subjects_to_the_current_member(
        self, db_session, make_multipart_model, make_user, make_collection, active
    ):
        from sqlalchemy import select

        from app.modules.search.access import visible_subjects

        actor = make_user(active=active)
        allowed = make_collection("Shared")
        grant_collection_role(db_session, actor, allowed)
        visible = make_multipart_model(collection=allowed)
        make_multipart_model(collection=allowed, trashed=True)
        make_multipart_model(collection=make_collection("Private"))

        subjects = visible_subjects(db_session, actor)
        rows = (
            db_session.connection()
            .scalars(select(subjects.c.id).where(subjects.c.kind == "multipart_model"))
            .all()
        )
        assert rows == ([visible.id] if active else [])

    def test_trashed_set_is_not_a_visible_search_subject(
        self, db_session, make_multipart_model, make_user
    ):
        from sqlalchemy import select

        from app.modules.search.access import visible_subjects

        aggregate = make_multipart_model(trashed=True)
        subjects = visible_subjects(db_session, make_user(superuser=True))
        rows = db_session.execute(
            select(subjects.c.id).where(
                subjects.c.kind == "multipart_model", subjects.c.id == aggregate.id
            )
        ).all()
        assert rows == []
