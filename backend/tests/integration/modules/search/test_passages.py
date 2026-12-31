"""Durable passage refresh is idempotent and belongs to the content transaction.

Old recipes survive live refreshes; absence removes every recipe. No inference
or user-facing retrieval is implied by these internal persistence contracts.
"""

from datetime import datetime

import pytest
from printstash_core.search.passages import RECIPE_VERSION, SearchSubject, SubjectType
from sqlmodel import select

from app.db.models import PassageVector
from app.db.models.search import SearchDependency, SearchPassage
from app.db.projections import ContentSource
from app.modules.search import configuration, jobs
from app.modules.search.passages import PassageChanges, sync_subject
from app.schemas.inference import SearchSettings


def _index_passes(engine) -> int:
    from app.db.models import JobKind
    from app.modules.work.contracts import PassSubmission

    return sum(
        isinstance(execution.submission, PassSubmission)
        and execution.submission.source is JobKind.SEARCH_INDEX
        for execution in engine.executions.values()
    )


def _forget_queued(engine) -> None:
    """Start from no queued pass, so a nudge here submits a fresh one."""
    from app.modules.work.submission import forget_queued_passes

    forget_queued_passes()
    engine.executions.clear()


@pytest.fixture
def indexed_model(
    db_session,
    make_model,
    make_file,
    make_embedding_space,
    make_index_generation,
    make_passage_vector,
):
    model = make_model("Dragon")
    file = make_file(model)
    subject = SearchSubject(SubjectType.MODEL, model.id)
    sync_subject(db_session, subject)
    db_session.commit()
    passage = db_session.exec(select(SearchPassage)).one()
    generation = make_index_generation(make_embedding_space())
    vector = make_passage_vector(
        generation,
        file,
        passage_id=passage.id,
        unit_kind="passage",
        unit_key=f"passage:{passage.id}",
        input_hash=passage.content_hash,
    )
    return model, subject, vector.id


class TestProjectionIndexing:
    def test_disabled_projection_waits_until_search_is_enabled(
        self, db_session, make_model, make_search_projection_request, work_engine
    ):
        configuration.update(db_session, SearchSettings(enabled=False))
        model = make_model("Dragon", description="No supports")
        make_search_projection_request(ContentSource("model", model.id))
        _forget_queued(work_engine)

        assert jobs._project_unit()
        db_session.expire_all()
        assert db_session.exec(select(SearchPassage.text)).all() == [
            "Title: Dragon\nDescription: No supports"
        ]
        assert _index_passes(work_engine) == 0

        configuration.update(db_session, SearchSettings(enabled=True))
        assert _index_passes(work_engine) == 1

    def test_enabled_projection_wakes_indexing_on_commit(
        self, db_session, make_model, make_search_projection_request, work_engine
    ):
        configuration.update(db_session, SearchSettings(enabled=True))
        make_search_projection_request(ContentSource("model", make_model().id))
        _forget_queued(work_engine)

        assert jobs._project_unit()
        assert _index_passes(work_engine) == 1


class TestSyncSubject:
    def test_inserts_a_subjects_new_dependencies_in_one_batch(
        self, db_session, make_model, make_file
    ):
        from tests._statements import StatementLog

        model = make_model("Mount")
        files = [make_file(model) for _ in range(5)]
        subject = SearchSubject(SubjectType.MODEL, model.id)

        with StatementLog().recording() as sql:
            sync_subject(db_session, subject)

        assert (
            sum(
                s.sql.startswith("INSERT INTO search_dependencies")
                for s in sql.statements
            )
            == 1
        )
        assert set(
            db_session.exec(
                select(SearchDependency.source_id).where(
                    SearchDependency.source_kind == "file"
                )
            )
        ) == {file.id for file in files}

    def test_retains_unchanged_dependencies_when_a_source_is_replaced(
        self, db_session, make_model, make_file
    ):
        model = make_model("Mount")
        subject = SearchSubject(SubjectType.MODEL, model.id)
        retained, removed = make_file(model), make_file(model)
        links = select(SearchDependency.source_id, SearchDependency.id).where(
            SearchDependency.source_kind == "file"
        )
        sync_subject(db_session, subject)
        before = dict(db_session.exec(links).all())
        db_session.delete(removed)
        added = make_file(model)

        sync_subject(db_session, subject)

        after = dict(db_session.exec(links).all())
        assert set(after) == {retained.id, added.id}
        assert after[retained.id] == before[retained.id]

    def test_inserts_a_new_passage_with_its_final_length(self, db_session, make_model):
        from tests._statements import StatementLog

        model = make_model("Rounded bracket")
        subject = SearchSubject(SubjectType.MODEL, model.id)

        with StatementLog().recording() as sql:
            sync_subject(db_session, subject)

        assert db_session.exec(select(SearchPassage.token_count)).one() > 0
        assert not any(
            s.sql.startswith("UPDATE search_passages ") for s in sql.statements
        )
        assert not any("FROM search_lexical_postings" in s.sql for s in sql.statements)

    def test_invalidates_vectors_when_indexed_content_changes(
        self, db_session, indexed_model
    ):
        model, subject, vector_id = indexed_model
        model.description = "Changed source text"
        db_session.add(model)

        sync_subject(db_session, subject)
        db_session.commit()

        assert db_session.get(PassageVector, vector_id, populate_existing=True) is None

    def test_preserves_vectors_for_nonindexed_edits(self, db_session, indexed_model):
        model, subject, vector_id = indexed_model
        model.thumbnail_path = "replacement.webp"
        db_session.add(model)

        sync_subject(db_session, subject)
        db_session.commit()

        assert (
            db_session.get(PassageVector, vector_id, populate_existing=True) is not None
        )

    def test_rolls_back_vector_invalidation_with_content(
        self, db_session, indexed_model
    ):
        model, subject, vector_id = indexed_model
        model.description = "Uncommitted change"
        db_session.add(model)

        sync_subject(db_session, subject)
        db_session.rollback()

        assert (
            db_session.get(PassageVector, vector_id, populate_existing=True) is not None
        )

    def test_changed_text_makes_indexing_prompt_once_committed(
        self, db_session, indexed_model, work_engine
    ):
        # A caption edit rewrites passages inside the request; without this
        # the new text waited for the tick before it was searchable.
        model, subject, _ = indexed_model
        _forget_queued(work_engine)
        model.description = "Changed source text"
        db_session.add(model)

        sync_subject(db_session, subject)
        assert _index_passes(work_engine) == 0
        db_session.commit()

        assert _index_passes(work_engine) == 1

    def test_unchanged_text_owes_no_indexing(
        self, db_session, indexed_model, work_engine
    ):
        _, subject, _ = indexed_model
        _forget_queued(work_engine)

        sync_subject(db_session, subject)
        db_session.commit()

        assert _index_passes(work_engine) == 0

    def test_persists_model_text(self, db_session, make_model):
        model = make_model("Dragon", description="No supports")

        changes = sync_subject(db_session, SearchSubject(SubjectType.MODEL, model.id))
        db_session.commit()
        row = db_session.exec(select(SearchPassage)).one()

        assert changes == PassageChanges(inserted=1)
        assert row.text == "Title: Dragon\nDescription: No supports"
        assert row.access_dependencies_json == "[]"

    def test_refreshes_the_normalized_title_in_place(self, db_session, make_model):
        model = make_model("Cafe\u0301    holder")
        subject = SearchSubject(SubjectType.MODEL, model.id)
        sync_subject(db_session, subject)
        db_session.commit()
        original = db_session.exec(select(SearchPassage)).one()
        identity = original.id
        assert original.title == "Café holder"

        model.name = "Tea   holder"
        db_session.add(model)
        changes = sync_subject(db_session, subject)
        db_session.commit()

        current = db_session.exec(select(SearchPassage)).one()
        assert changes == PassageChanges(updated=1)
        assert current.id == identity
        assert current.title == "Tea holder"
        assert current.truncated is False
        assert current.tags_text == ""

    def test_preserves_idempotent_passage_identity(self, db_session, make_model):
        model = make_model("Dragon")
        subject = SearchSubject(SubjectType.MODEL, model.id)
        sync_subject(db_session, subject)
        db_session.commit()
        row = db_session.exec(select(SearchPassage)).one()
        before = (row.id, row.content_hash, row.updated_at)

        changes = sync_subject(db_session, subject)
        db_session.commit()
        db_session.refresh(row)

        assert changes == PassageChanges()
        assert (row.id, row.content_hash, row.updated_at) == before

    def test_ignores_nonindexed_edits_for_content_freshness(
        self, db_session, make_model
    ):
        model = make_model("Dragon")
        subject = SearchSubject(SubjectType.MODEL, model.id)
        sync_subject(db_session, subject)
        row = db_session.exec(select(SearchPassage)).one()
        before = (row.id, row.content_hash, row.updated_at)
        model.updated_at = datetime(2026, 9, 12)
        model.thumbnail_path = "new-thumbnail.webp"
        db_session.add(model)

        changes = sync_subject(db_session, subject)
        db_session.commit()

        assert changes == PassageChanges()
        assert (row.id, row.content_hash, row.updated_at) == before

    def test_replaces_changed_passage_content(self, db_session, make_model):
        model = make_model("Dragon")
        subject = SearchSubject(SubjectType.MODEL, model.id)
        sync_subject(db_session, subject)
        row = db_session.exec(select(SearchPassage)).one()
        original_id, original_hash = row.id, row.content_hash
        model.description = "Prints without supports"
        db_session.add(model)

        changes = sync_subject(db_session, subject)
        db_session.commit()

        assert changes == PassageChanges(updated=1)
        assert row.id == original_id
        assert row.content_hash != original_hash
        assert row.text.endswith("Description: Prints without supports")

    def test_removes_obsolete_passage_windows(self, db_session, make_document):
        document = make_document(body="word " * 500)
        subject = SearchSubject(SubjectType.DOCUMENT, document.id)
        sync_subject(db_session, subject)
        document.body = "Short guide"
        db_session.add(document)

        changes = sync_subject(db_session, subject)

        assert changes == PassageChanges(updated=1, removed=1)
        assert db_session.exec(select(SearchPassage.text)).all() == [
            "Title: manual\nBody: Short guide"
        ]

    def test_preserves_other_live_recipes(
        self, db_session, make_model, make_search_passage
    ):
        model = make_model("Dragon")
        subject = SearchSubject(SubjectType.MODEL, model.id)
        old = make_search_passage(
            subject, recipe_version=RECIPE_VERSION + 2, text="Other recipe"
        )

        sync_subject(db_session, subject)
        db_session.commit()

        assert db_session.get(SearchPassage, old.id).text == "Other recipe"
        assert len(db_session.exec(select(SearchPassage)).all()) == 2

    def test_removes_every_recipe_for_a_trashed_subject(
        self,
        db_session,
        make_model,
        make_search_passage,
        make_embedding_space,
        make_index_generation,
        make_passage_vector,
        make_user,
    ):
        from app.db.models import PassageVector
        from app.modules.search.retrieval import search

        actor = make_user(superuser=True)
        model = make_model("Dragon", trashed=True)
        subject = SearchSubject(SubjectType.MODEL, model.id)
        generation = make_index_generation(make_embedding_space())
        for version in (RECIPE_VERSION, RECIPE_VERSION + 1):
            passage = make_search_passage(subject, recipe_version=version)
            make_passage_vector(generation, passage=passage)

        changes = sync_subject(db_session, subject)

        assert changes == PassageChanges(removed=2)
        assert db_session.exec(select(SearchPassage)).all() == []
        assert db_session.exec(select(PassageVector)).all() == []
        assert search(db_session, actor, "Stored passage").items == []

    def test_removes_passages_for_a_purged_subject(
        self, db_session, make_model, make_search_passage
    ):
        model = make_model("Dragon")
        subject = SearchSubject(SubjectType.MODEL, model.id)
        make_search_passage(subject)
        db_session.delete(model)
        db_session.commit()

        changes = sync_subject(db_session, subject)

        assert changes == PassageChanges(removed=1)
        assert db_session.exec(select(SearchPassage)).all() == []

    def test_restores_passages_for_a_restored_subject(
        self, db_session, make_model, make_user
    ):
        from app.modules.search.retrieval import search

        actor = make_user(superuser=True)
        model = make_model("Dragon", trashed=True)
        subject = SearchSubject(SubjectType.MODEL, model.id)
        sync_subject(db_session, subject)
        model.deleted_at = None
        db_session.add(model)

        changes = sync_subject(db_session, subject)

        assert changes == PassageChanges(inserted=1)
        assert db_session.exec(select(SearchPassage.text)).one() == "Title: Dragon"
        db_session.commit()
        result = search(db_session, actor, "Dragon", mode="lexical")
        assert [(item.subject_type, item.subject_id) for item in result.items] == [
            ("model", model.id)
        ]

    def test_rolls_projection_back_with_content(self, db_session, make_model):
        model = make_model("Dragon")
        subject = SearchSubject(SubjectType.MODEL, model.id)
        sync_subject(db_session, subject)
        db_session.commit()
        model.description = "Uncommitted description"
        db_session.add(model)
        sync_subject(db_session, subject)

        db_session.rollback()
        db_session.refresh(model)

        assert model.description is None
        assert db_session.exec(select(SearchPassage.text)).one() == "Title: Dragon"

    def test_does_not_create_rows_for_a_missing_subject(self, db_session):
        changes = sync_subject(db_session, SearchSubject(SubjectType.MODEL, 123456))

        assert changes == PassageChanges()
        assert db_session.exec(select(SearchPassage)).all() == []
