"""Native lexical results retain exact transactional content and authorization."""

import pytest
from sqlalchemy import delete, text

from app.db.models import SearchPassage
from app.db.projections import bind_content_projection, content_changed
from app.modules.library.commands import update_model
from app.modules.library.trash import soft_delete_model
from app.modules.search import lexical_index
from app.modules.search.projection import LibraryProjection
from app.modules.search.retrieval import search
from app.schemas.models import ModelUpdate
from tests.search_projection import drain_search


@pytest.fixture(autouse=True)
def projection():
    previous = bind_content_projection(LibraryProjection())
    yield
    bind_content_projection(previous)


class TestOrderedPassages:
    def test_orders_like_matches_by_field_priority(
        self, db_session, make_model, make_search_passage
    ):
        from printstash_core.search.passages import SearchSubject, SubjectType
        from sqlmodel import select

        from app.db.models import SearchPassage
        from app.modules.search.lexical_query import ordered_passages

        def passage(title, tags="", body=""):
            model = make_model(title)
            return make_search_passage(
                SearchSubject(SubjectType.MODEL, model.id),
                title=title,
                tags_text=tags,
                text=body,
            )

        body = passage("Mount", body="bracket")
        substring = passage("Shelf bracket")
        tagged = passage("Support", tags="bracket")
        prefix = passage("Bracket kit")
        exact = passage("Bracket")
        allowed = select(SearchPassage.id)

        rows = db_session.exec(
            ordered_passages(db_session, "bracket", allowed, force_like=True)
        ).all()

        assert rows == [
            (exact.id, 100.0),
            (prefix.id, 80.0),
            (tagged.id, 60.0),
            (substring.id, 40.0),
            (body.id, 10.0),
        ]


def _model_ids(session, passage_ids):
    return [session.get(SearchPassage, id).subject_id for id in passage_ids]


class TestLexicalQuery:
    @pytest.mark.parametrize(
        "query",
        ["specter", "spectre", "spectr", "spectrre", "spectxe"],
        ids=["transpose", "exact", "deletion", "insertion", "substitution"],
    )
    def test_finds_a_named_model_despite_one_spelling_error(
        self, db_session, make_user, make_model, query
    ):
        actor = make_user(superuser=True)
        expected = make_model("Spectre_Option_A")
        other = make_model(
            "Organization", description="A decorative spectrometer stand"
        )
        content_changed(db_session, "model", [expected.id, other.id])
        drain_search(db_session)
        lexical_index.rebuild_partition(db_session)
        db_session.commit()

        result = search(db_session, actor, query, mode="lexical")

        assert [row.subject_id for row in result.items] == [expected.id]

    @pytest.mark.parametrize(
        "query,name,description",
        [("specter", "Spectre", ""), ("holder", "Phone base", "A phone cradle")],
        ids=["spelling", "functional-metadata"],
    )
    def test_candidates_respect_access_scope(
        self,
        db_session,
        make_user,
        make_collection,
        make_model,
        query,
        name,
        description,
    ):
        from app.db.models import CollectionRole, ModelStar
        from app.schemas.models import ModelFilters
        from tests.factories import grant_collection_role

        viewer = make_user()
        shared = make_collection("Shared")
        private = make_collection("Private")
        grant_collection_role(db_session, viewer, shared, CollectionRole.VIEW)
        visible = make_model(
            name, description=description, collection=shared, starred=True
        )
        db_session.add(ModelStar(user_id=viewer.id, model_id=visible.id))
        db_session.commit()
        hidden = make_model(
            name + " secret", description=description, collection=private
        )
        deleted = make_model(
            name + " deleted", description=description, collection=shared, trashed=True
        )
        excluded = make_model(
            name + " other", description=description, collection=shared
        )
        content_changed(
            db_session, "model", [visible.id, hidden.id, deleted.id, excluded.id]
        )
        drain_search(db_session)
        lexical_index.rebuild_partition(db_session)
        db_session.commit()

        result = search(db_session, viewer, query, filters=ModelFilters(favorites=True))

        assert [row.subject_id for row in result.items] == [visible.id]
        assert hidden.name not in str(result)
        assert deleted.name not in str(result)

    def test_exact_names_precede_spelling_recovery_across_pages(
        self, db_session, make_user, make_model
    ):
        actor = make_user(superuser=True)
        fuzzy = make_model("Spectre")
        exact = make_model("Specter")
        content_changed(db_session, "model", [fuzzy.id, exact.id])
        drain_search(db_session)
        lexical_index.rebuild_partition(db_session)
        db_session.commit()
        first = search(db_session, actor, "specter", limit=1)
        second = search(db_session, actor, "specter", limit=1, cursor=first.next_cursor)
        assert [item.subject_id for item in first.items] == [exact.id]
        assert [item.subject_id for item in second.items] == [fuzzy.id]
        assert second.next_cursor is None

    @pytest.mark.parametrize("query", ["boat", "specter model", "spxctar"])
    def test_does_not_broaden_short_multiword_or_distant_names(
        self, db_session, make_user, make_model, query
    ):
        model = make_model("Spectre")
        actor = make_user(superuser=True)
        content_changed(db_session, "model", [model.id])
        drain_search(db_session)
        lexical_index.rebuild_partition(db_session)
        db_session.commit()
        assert search(db_session, actor, query).items == []

    @pytest.mark.parametrize(
        "query,description,distractor",
        [
            (
                "holder",
                "An angled cradle for a mobile phone",
                "A plastic phone figurine",
            ),
            (
                "gear",
                "A toothed wheel transfers rotation",
                "A smooth wheel spins freely",
            ),
            (
                "bolt",
                "A threaded screw fastens the assembly",
                "A recess for a screw head",
            ),
        ],
    )
    def test_finds_functional_metadata_without_a_matching_filename(
        self, db_session, make_user, make_model, query, description, distractor
    ):
        actor = make_user(superuser=True)
        expected = make_model("Export_001", description=description)
        other = make_model("Export_002", description=distractor)
        content_changed(db_session, "model", [expected.id, other.id])
        drain_search(db_session)
        lexical_index.rebuild_partition(db_session)
        db_session.commit()
        assert [item.subject_id for item in search(db_session, actor, query).items] == [
            expected.id
        ]

    @pytest.mark.parametrize("limit", [0, -1, 2049])
    def test_rejects_unbounded_candidate_requests(self, db_session, limit):
        from sqlmodel import select

        from app.db.models import SearchPassage
        from app.modules.search.lexical_query import concept_candidates, name_candidates

        with pytest.raises(ValueError, match="search_candidate_limit"):
            name_candidates(
                db_session, "specter", select(SearchPassage.id), limit=limit
            )
        with pytest.raises(ValueError, match="search_candidate_limit"):
            concept_candidates(
                db_session, "holder", select(SearchPassage.id), limit=limit
            )

    @pytest.mark.parametrize("private", ["Apples", "Spectra", "Spectrr"])
    def test_private_vocabulary_cannot_crowd_out_visible_names(
        self, db_session, make_user, make_collection, make_model, private
    ):
        from app.db.models import CollectionRole
        from app.modules.search.access import visible_passage_ids
        from app.modules.search.lexical_query import name_candidates
        from tests.factories import grant_collection_role

        viewer = make_user()
        shared = make_collection("Visible collection")
        grant_collection_role(db_session, viewer, shared, CollectionRole.VIEW)
        hidden = make_model(private, collection=make_collection("Private"))
        expected = make_model("Spectre", collection=shared)
        content_changed(db_session, "model", [hidden.id, expected.id])
        drain_search(db_session)
        lexical_index.rebuild_partition(db_session)
        db_session.commit()
        matches = name_candidates(
            db_session, "spectrr", visible_passage_ids(db_session, viewer), limit=1
        )
        assert _model_ids(db_session, matches) == [expected.id]

    def test_other_visible_words_cannot_crowd_out_a_near_name(
        self, db_session, make_user, make_model
    ):
        from app.modules.search.access import visible_passage_ids
        from app.modules.search.lexical_query import name_candidates

        actor = make_user(superuser=True)
        other = make_model("Apples")
        expected = make_model("Spectre")
        content_changed(db_session, "model", [other.id, expected.id])
        drain_search(db_session)
        matches = name_candidates(
            db_session, "specter", visible_passage_ids(db_session, actor), limit=1
        )
        assert _model_ids(db_session, matches) == [expected.id]

    @pytest.mark.parametrize("query", ["secretword", "secretwrod"])
    def test_a_private_word_answers_like_an_unknown_one(
        self, db_session, make_user, make_collection, make_model, query
    ):
        from app.db.models import CollectionRole
        from tests.factories import grant_collection_role

        viewer = make_user()
        shared = make_collection("Shared")
        grant_collection_role(db_session, viewer, shared, CollectionRole.VIEW)
        visible = make_model("Bracket", collection=shared)
        hidden = make_model("Secretword", collection=make_collection("Private"))
        content_changed(db_session, "model", [visible.id, hidden.id])
        drain_search(db_session)
        lexical_index.rebuild_partition(db_session)
        db_session.commit()

        private = search(db_session, viewer, query, mode="lexical")
        unknown = search(db_session, viewer, "zzzzqqzzzz", mode="lexical")

        assert private.items == []
        assert private == unknown

    @pytest.mark.parametrize(
        ("query", "expected"),
        [
            pytest.param(
                "bracket", ["Bracket", "Wall bracket", "Brackets"], id="exact"
            ),
            pytest.param(
                "brackett", ["Brackets", "Wall bracket", "Bracket"], id="typo"
            ),
            pytest.param("brack", [], id="prefix"),
            pytest.param("gear", ["Gear"], id="short"),
            pytest.param("12345", ["Part 12345", "Part 12346"], id="digits"),
            pytest.param("soporté", ["Soporte", "Soporté"], id="accent"),
            pytest.param("кронштейн", ["Кронштейн", "Кронштейны"], id="cyrillic"),
            pytest.param("zzzzqq", [], id="unknown"),
        ],
    )
    def test_orders_names_by_spelling_distance(
        self, db_session, make_user, make_model, query, expected
    ):
        actor = make_user(superuser=True)
        names = [
            "Brackets",
            "Wall bracket",
            "Bracket",
            "Gear",
            "Gears",
            "Part 12346",
            "Part 12345",
            "Soporte",
            "Soporté",
            "Кронштейны",
            "Кронштейн",
        ]
        models = [make_model(name) for name in names]
        content_changed(db_session, "model", [model.id for model in models])
        drain_search(db_session)
        lexical_index.rebuild_partition(db_session)
        db_session.commit()

        result = search(db_session, actor, query, mode="lexical")

        assert [item.name for item in result.items] == expected

    def test_maintains_statistics_through_the_content_lifecycle(
        self, db_session, make_user, make_model
    ):
        from app.db.models import SearchLexicalState, SearchLexicalTerm

        actor = make_user(superuser=True)
        first, second = make_model("Bracket"), make_model("Bracket")
        content_changed(db_session, "model", [first.id, second.id])
        db_session.commit()
        drain_search(db_session)
        state = db_session.get(SearchLexicalState, 1)
        assert (state.document_count, state.total_length) == (2, 6)
        assert db_session.get(SearchLexicalTerm, "bracket").document_frequency == 2

        update_model(first.id, ModelUpdate(name="Support"), actor, db_session)
        drain_search(db_session)
        db_session.expire_all()
        assert (state.document_count, state.total_length) == (2, 6)
        assert db_session.get(SearchLexicalTerm, "bracket").document_frequency == 1
        assert db_session.get(SearchLexicalTerm, "support").document_frequency == 1

        soft_delete_model(db_session, first)
        drain_search(db_session)
        db_session.expire_all()
        assert (state.document_count, state.total_length) == (1, 3)
        assert db_session.get(SearchLexicalTerm, "support") is None
        assert db_session.get(SearchLexicalTerm, "bracket").document_frequency == 1

    def test_ranks_exact_title_above_body(self, db_session, make_user, make_model):
        actor = make_user(superuser=True)
        body = make_model("Notes", description="bracket")
        title = make_model("Bracket")
        content_changed(db_session, "model", [body.id, title.id])
        drain_search(db_session)
        lexical_index.rebuild_partition(db_session)
        db_session.commit()
        drain_search(db_session)

        result = search(db_session, actor, "bracket")

        assert result.lexical_backend == "fts5"
        assert [row.subject_id for row in result.items] == [title.id, body.id]

    def test_searches_current_content_after_edit(
        self, db_session, make_user, make_model
    ):
        actor = make_user(superuser=True)
        model = make_model("Bracket")
        content_changed(db_session, "model", [model.id])
        drain_search(db_session)
        lexical_index.rebuild_partition(db_session)
        db_session.commit()
        drain_search(db_session)
        update_model(model.id, ModelUpdate(name="Hinge"), actor, db_session)
        drain_search(db_session)

        assert [row.subject_id for row in search(db_session, actor, "hinge").items] == [
            model.id
        ]
        assert search(db_session, actor, "bracket").items == []

    def test_removes_deleted_content_from_native_index(
        self, db_session, make_user, make_model
    ):
        actor = make_user(superuser=True)
        model = make_model("Bracket")
        content_changed(db_session, "model", [model.id])
        drain_search(db_session)
        lexical_index.rebuild_partition(db_session)
        db_session.commit()
        drain_search(db_session)
        soft_delete_model(db_session, model)
        drain_search(db_session)

        assert search(db_session, actor, "bracket").items == []

    def test_rolls_back_lexical_edits(self, db_session, make_user, make_model):
        actor = make_user(superuser=True)
        model = make_model("Bracket")
        content_changed(db_session, "model", [model.id])
        drain_search(db_session)
        lexical_index.rebuild_partition(db_session)
        db_session.commit()
        drain_search(db_session)
        model.name = "Hinge"
        db_session.add(model)
        content_changed(db_session, "model", [model.id])
        db_session.rollback()

        assert [
            row.subject_id for row in search(db_session, actor, "bracket").items
        ] == [model.id]
        assert search(db_session, actor, "hinge").items == []

    def test_falls_back_when_fts_is_unavailable(
        self, db_session, make_user, make_model
    ):
        actor = make_user(superuser=True)
        model = make_model("Bracket")
        content_changed(db_session, "model", [model.id])
        db_session.commit()
        drain_search(db_session)

        result = search(db_session, actor, "bracket")

        assert result.lexical_backend == "ranked_like"
        assert [row.subject_id for row in result.items] == [model.id]

    def test_preserves_content_when_native_update_fails(
        self, db_session, make_user, make_model
    ):
        actor = make_user(superuser=True)
        model = make_model("Bracket")
        content_changed(db_session, "model", [model.id])
        drain_search(db_session)
        lexical_index.rebuild_partition(db_session)
        db_session.commit()
        drain_search(db_session)
        db_session.execute(text("DROP TABLE search_passages_fts"))
        db_session.commit()
        drain_search(db_session)

        update_model(model.id, ModelUpdate(name="Hinge"), actor, db_session)
        drain_search(db_session)
        result = search(db_session, actor, "hinge")

        assert result.lexical_backend == "ranked_like"
        assert [row.subject_id for row in result.items] == [model.id]

    def test_repairs_native_index_in_bounded_pages(
        self, db_session, make_user, make_model
    ):
        actor = make_user(superuser=True)
        models = [make_model(f"Bracket {i}") for i in range(3)]
        content_changed(db_session, "model", [row.id for row in models])
        drain_search(db_session)
        assert lexical_index.rebuild_partition(db_session, limit=2) == 2
        db_session.commit()
        drain_search(db_session)
        assert lexical_index.capability(db_session) == "ranked_like"
        drain_search(db_session)
        assert lexical_index.rebuild_partition(db_session, limit=2) == 1
        db_session.commit()
        drain_search(db_session)

        result = search(db_session, actor, "bracket")

        assert result.lexical_backend == "fts5"
        assert {row.subject_id for row in result.items} == {row.id for row in models}

    def test_escapes_like_wildcards(self, db_session, make_user, make_model):
        actor = make_user(superuser=True)
        literal = make_model("50%_bracket")
        other = make_model("50mm bracket")
        content_changed(db_session, "model", [literal.id, other.id])
        db_session.commit()
        drain_search(db_session)

        result = search(db_session, actor, "%_")

        assert [row.subject_id for row in result.items] == [literal.id]

    def test_ranks_library_browse_through_read_port(
        self, db_session, make_user, make_model
    ):
        from app.db.content_search import bind_content_search
        from app.modules.library.model_views.listing import list_items
        from app.modules.search.lexical_query import LibrarySearch

        actor = make_user(superuser=True)
        title = make_model("Bracket")
        body = make_model("Notes", description="bracket")
        content_changed(db_session, "model", [title.id, body.id])
        drain_search(db_session)
        lexical_index.rebuild_partition(db_session)
        db_session.commit()
        drain_search(db_session)
        previous = bind_content_search(LibrarySearch())
        try:
            rows = list_items(db_session, actor, q="bracket")
            assert [row.id for row in rows] == [title.id, body.id]
        finally:
            bind_content_search(previous)

    def test_paginates_ranked_library_browse(self, db_session, make_user, make_model):
        from app.db.content_search import bind_content_search
        from app.modules.library.model_views.pagination import page_items
        from app.modules.search.lexical_query import LibrarySearch
        from app.schemas.models import ModelFilters

        actor = make_user(superuser=True)
        title = make_model("Bracket")
        body = make_model("Notes", description="bracket")
        content_changed(db_session, "model", [title.id, body.id])
        drain_search(db_session)
        lexical_index.rebuild_partition(db_session)
        db_session.commit()
        drain_search(db_session)
        previous = bind_content_search(LibrarySearch())
        try:
            first = page_items(
                db_session, actor, filters=ModelFilters(q="bracket"), limit=1
            )
            second = page_items(
                db_session,
                actor,
                filters=ModelFilters(q="bracket"),
                limit=1,
                cursor=first.next_cursor,
            )
            assert [row.id for row in first.items + second.items] == [title.id, body.id]
            assert first.total == second.total == 2
            assert second.next_cursor is None
        finally:
            bind_content_search(previous)

    def test_searches_mixed_browse_inside_a_granted_collection(
        self, db_session, make_user, make_collection, make_model
    ):
        from app.db.content_search import bind_content_search
        from app.db.models import CollectionRole
        from app.modules.library.model_views.browse import page_items
        from app.modules.search.lexical_query import LibrarySearch
        from app.schemas.library_browse import BrowseModel, BrowseQuery
        from tests.factories import grant_collection_role

        actor = make_user()
        shared = make_collection("Shared")
        private = make_collection("Private")
        grant_collection_role(db_session, actor, shared, CollectionRole.VIEW)
        expected = make_model("Cover model", collection=shared)
        hidden = make_model("Cover model", collection=private)
        content_changed(db_session, "model", [expected.id, hidden.id])
        drain_search(db_session)
        lexical_index.rebuild_partition(db_session)
        db_session.commit()
        drain_search(db_session)

        previous = bind_content_search(LibrarySearch())
        try:
            page = page_items(
                db_session, actor, BrowseQuery(collection=shared.path, q="cover model")
            )
        finally:
            bind_content_search(previous)

        assert page.total == 1
        entry = page.items[0]
        assert isinstance(entry, BrowseModel)
        assert entry.model.id == expected.id

    def test_composes_independent_library_search_scopes(self, db_session, make_model):
        from sqlmodel import select

        from app.db.models import Model
        from app.modules.search.lexical_query import LibrarySearch

        first = make_model("Bracket left")
        second = make_model("Bracket right")
        content_changed(db_session, "model", [first.id, second.id])
        drain_search(db_session)
        lexical_index.rebuild_partition(db_session)
        db_session.commit()
        searcher = LibrarySearch()
        left = searcher.model_matches(
            db_session, "bracket", select(Model.id).where(Model.id == first.id)
        )
        right = searcher.model_matches(
            db_session, "bracket", select(Model.id).where(Model.id == second.id)
        )

        rows = db_session.exec(
            select(left.c.model_id).union_all(select(right.c.model_id))
        ).all()

        assert sorted(row[0] for row in rows) == sorted([first.id, second.id])

    def test_browse_falls_back_after_native_table_loss(
        self, db_session, make_user, make_model
    ):
        from app.db.content_search import bind_content_search
        from app.modules.library.model_views.listing import list_items
        from app.modules.search.lexical_query import LibrarySearch

        actor = make_user(superuser=True)
        model = make_model("Bracket")
        content_changed(db_session, "model", [model.id])
        drain_search(db_session)
        lexical_index.rebuild_partition(db_session)
        db_session.commit()
        drain_search(db_session)
        db_session.execute(text("DROP TABLE search_passages_fts"))
        db_session.commit()
        drain_search(db_session)
        previous = bind_content_search(LibrarySearch())
        try:
            assert [row.id for row in list_items(db_session, actor, q="bracket")] == [
                model.id
            ]
        finally:
            bind_content_search(previous)


class TestBoundedCandidates:
    def test_bounds_rare_lookup_work_to_matching_passages(
        self,
        db_session,
        make_user,
        make_model,
        make_search_passage,
    ):
        from printstash_core.search.passages import SearchSubject, SubjectType

        from app.modules.search.access import visible_passage_ids
        from app.modules.search.lexical_query import ordered_passages
        from app.modules.search.passages import sync_subject
        from tests.fakes.sqlite_work import sqlite_work

        actor = make_user(superuser=True)
        target = make_model("UniqueNeedle")
        sync_subject(db_session, SearchSubject(SubjectType.MODEL, target.id))
        drain_search(db_session)
        while lexical_index.rebuild_partition(db_session):
            pass
        db_session.commit()
        drain_search(db_session)
        statement = ordered_passages(
            db_session, "UniqueNeedle", visible_passage_ids(db_session, actor)
        )
        with sqlite_work(db_session) as small:
            before = db_session.exec(statement).all()
        for _ in range(1000):
            model = make_model("Stored passage")
            make_search_passage(SearchSubject(SubjectType.MODEL, model.id))
        state = lexical_index.state(db_session)
        state.native_phase = "broken"
        state.native_after_id = 0
        db_session.add(state)
        drain_search(db_session)
        while lexical_index.rebuild_partition(db_session):
            pass
        db_session.commit()
        drain_search(db_session)
        statement = ordered_passages(
            db_session, "UniqueNeedle", visible_passage_ids(db_session, actor)
        )
        with sqlite_work(db_session) as large:
            after = db_session.exec(statement).all()
        assert [row[0] for row in before] == [row[0] for row in after]
        assert len(after) == 1
        assert large.instructions <= max(1000, small.instructions * 2)

    @pytest.mark.usefixtures("no_planner_statistics")
    @pytest.mark.parametrize("analyzed", [False, True], ids=["fresh", "analyzed"])
    @pytest.mark.parametrize(
        ("query", "matches"),
        [("needleword", 1), ("needlewrod", 1), ("zzzzqq", 0)],
        ids=["exact", "typo", "unknown"],
    )
    def test_ignores_authorized_passages_without_the_word(
        self, db_session, make_user, make_model, query, matches, analyzed
    ):
        from printstash_core.search.passages import SearchSubject, SubjectType

        from app.modules.search.access import visible_passage_ids
        from app.modules.search.lexical_query import name_candidates
        from app.modules.search.passages import sync_subject
        from tests.factories.search_scale import replicate_models
        from tests.fakes.sqlite_work import sqlite_work

        actor = make_user(superuser=True)
        target = make_model("Needleword")
        filler = make_model(
            "Phone cradle", description="Holds one small phone on a desk"
        )
        for model in (target, filler):
            sync_subject(db_session, SearchSubject(SubjectType.MODEL, model.id))

        def measure():
            db_session.commit()
            if analyzed:
                db_session.execute(text("ANALYZE"))
            allowed = visible_passage_ids(db_session, actor)
            with sqlite_work(db_session) as work:
                found = name_candidates(db_session, query, allowed)
            return found, work.instructions

        replicate_models(db_session, [filler], None, count=50)
        before, small = measure()
        replicate_models(db_session, [filler], None, count=2000)
        after, large = measure()
        assert before == after
        assert len(after) == matches
        assert large <= small * 2


SPELLINGS = [
    pytest.param("Calibración", id="composed"),
    pytest.param("Calibracio\u0301n", id="decomposed"),
    pytest.param("CALIBRACIÓN", id="uppercase"),
    pytest.param("calibracion", id="unaccented"),
]


def _index_as_before_folding(session) -> None:
    """The index an earlier release left ready, with its accents."""
    from app.db.models import SearchLexicalPosting, SearchLexicalTerm

    session.exec(delete(SearchLexicalPosting))
    session.exec(delete(SearchLexicalTerm))
    session.exec(text("DROP TABLE IF EXISTS search_passages_fts"))
    session.exec(
        text(
            "CREATE VIRTUAL TABLE search_passages_fts USING fts5(title,tags_text,text,"
            "content='search_passages',content_rowid='id',"
            "tokenize='unicode61 remove_diacritics 0')"
        )
    )
    session.exec(
        text(
            "INSERT INTO search_passages_fts(rowid,title,tags_text,text) "
            "SELECT id,title,tags_text,text FROM search_passages"
        )
    )
    state = lexical_index.state(session)
    state.native_phase = "ready"
    session.add(state)
    session.commit()


class TestSpellingsOfOneWord:
    @pytest.fixture
    def named(self, db_session, make_model):
        models = [make_model("Calibración fina"), make_model("Calibracio\u0301n base")]
        content_changed(db_session, "model", [model.id for model in models])
        drain_search(db_session)
        db_session.commit()
        return {"Calibración fina", "Calibracio\u0301n base"}

    @pytest.mark.parametrize("query", SPELLINGS)
    def test_finds_every_spelling_in_a_new_index(
        self, db_session, make_user, named, query
    ):
        while lexical_index.capability(db_session) != "fts5":
            lexical_index.rebuild_partition(db_session)

        result = search(db_session, make_user(superuser=True), query, mode="lexical")

        assert {item.name for item in result.items} == named

    @pytest.mark.parametrize("query", SPELLINGS)
    @pytest.mark.parametrize("repaired", [False, True], ids=["before", "after"])
    def test_finds_every_spelling_around_the_repair_of_an_older_index(
        self, db_session, make_user, named, query, repaired
    ):
        _index_as_before_folding(db_session)
        if repaired:
            while lexical_index.capability(db_session) != "fts5":
                lexical_index.rebuild_partition(db_session, limit=1)

        result = search(db_session, make_user(superuser=True), query, mode="lexical")

        assert {item.name for item in result.items} == named

    def test_marks_the_word_as_it_was_written(self, db_session, make_user, named):
        result = search(
            db_session, make_user(superuser=True), "calibracion", mode="lexical"
        )

        marked = {
            item.evidence[0].text[slice(*item.evidence[0].ranges[0])]
            for item in result.items
        }
        assert marked == {"Calibración"}
