"""Candidate pages preserve authorization and the order of persisted evidence."""

import pytest
from sqlmodel import select

from app.db.models import CollectionRole, SimilarityCandidate
from app.modules.similarity import candidates


class TestCandidateOrdering:
    @pytest.mark.parametrize("count", [100, 101])
    def test_primary_lineage_precedes_the_detail_cutoff(
        self,
        db_session,
        make_model,
        make_file,
        make_geometry_fingerprint,
        make_similarity_candidate,
        make_similarity_observation,
        count,
    ):
        a, b = make_model(), make_model()
        left, right = [
            make_geometry_fingerprint(make_file(model), state="ready")
            for model in (a, b)
        ]
        primary = f"{count:064x}"
        row = make_similarity_candidate(a, b, primary_lineage_key=primary)
        ids = [
            make_similarity_observation(
                row, left, right, lineage_key=f"{index:064x}"
            ).id
            for index in range(1, count + 1)
        ]

        detail = candidates.project(db_session, row, detail=True)

        assert detail["freshness"] == "current"
        assert [item["id"] for item in detail["observations"]] == [ids[-1], *ids[:99]]
        assert detail["observations_truncated"] is (count > 100)

    def test_cursor_skips_inaccessible_ties(
        self,
        db_session,
        make_model,
        make_user,
        make_collection,
        grant_role,
        make_similarity_candidate,
    ):
        actor = make_user()
        allowed = make_collection(path="allowed")
        grant_role(actor, allowed.id, CollectionRole.EDIT)
        a, b, c = [make_model(collection=allowed) for _ in range(3)]
        first = make_similarity_candidate(a, b)
        hidden = make_model(collection=make_collection(path="hidden"))
        make_similarity_candidate(a, hidden)
        second = make_similarity_candidate(a, c)
        last = make_similarity_candidate(b, c, confidence=0.9)

        page = candidates.list_visible(
            db_session, actor, limit=1, minimum_confidence=0.9
        )
        assert [item["id"] for item in page.items] == [first.id]
        assert page.next_cursor is not None
        rest = candidates.list_visible(
            db_session, actor, cursor=page.next_cursor, minimum_confidence=0.9
        )
        assert [item["id"] for item in rest.items] == [second.id, last.id]
        assert rest.next_cursor is None

    def test_class_threshold_replaces_the_default(
        self, db_session, make_model, make_similarity_candidate
    ):
        a = make_model()
        default = make_similarity_candidate(a, make_model(), confidence=0.8)
        override = make_similarity_candidate(
            a, make_model(), evidence_class="similar_shape", confidence=0.9
        )
        make_similarity_candidate(
            a, make_model(), evidence_class="similar_shape", confidence=0.89
        )

        selected = db_session.exec(
            select(SimilarityCandidate.id).where(
                candidates.selection_predicate(0.8, {"similar_shape": 0.9})
            )
        ).all()

        assert set(selected) == {default.id, override.id}
