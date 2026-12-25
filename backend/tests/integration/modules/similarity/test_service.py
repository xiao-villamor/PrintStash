"""Public progress and cached evidence stay bounded by the requesting editor."""

import json

import pytest

from app.core.errors import OperationError
from app.db.models import CollectionRole
from app.modules.similarity import configuration, service


@pytest.fixture
def cached_pair(
    make_user,
    make_model,
    make_file,
    make_geometry_fingerprint,
    make_similarity_candidate,
    make_similarity_observation,
):
    actor = make_user(superuser=True)
    a, b = make_model(), make_model()
    left = make_geometry_fingerprint(make_file(a), state="ready")
    right = make_geometry_fingerprint(make_file(b), state="ready")
    row = make_similarity_candidate(a, b)
    make_similarity_observation(row, left, right)
    return actor, row, a, b


class TestModelSummary:
    def test_counts_current_open_candidates(self, db_session, cached_pair):
        actor, _, a, _ = cached_pair

        assert service.model_summary(db_session, actor, a.id) == {
            "open_candidates": 1,
            "confirmed": 0,
        }

    def test_counts_confirmed_evidence(self, db_session, cached_pair):
        actor, row, a, _ = cached_pair
        row.review_state = "confirmed"
        db_session.add(row)
        db_session.commit()

        assert service.model_summary(db_session, actor, a.id) == {
            "open_candidates": 0,
            "confirmed": 1,
        }

    def test_denies_hidden_model(self, db_session, cached_pair, make_user):
        _, _, a, _ = cached_pair

        with pytest.raises(OperationError, match="similarity_scope_unavailable"):
            service.model_summary(db_session, make_user(), a.id)


class TestPreviewSelection:
    def test_counts_only_eligible_pairs(
        self,
        db_session,
        make_user,
        make_collection,
        grant_role,
        make_model,
        make_file,
        make_geometry_fingerprint,
        make_similarity_candidate,
        make_similarity_observation,
    ):
        editor = make_user()
        editable, hidden = make_collection(path="edit"), make_collection(path="view")
        grant_role(editor, editable, CollectionRole.EDIT)
        grant_role(editor, hidden, CollectionRole.VIEW)
        source = make_model(collection=editable)
        left = make_geometry_fingerprint(make_file(source), state="ready")
        for collection, confidence, state in [
            (editable, 0.8, "open"),
            (editable, 0.79, "open"),
            (editable, 0.9, "confirmed"),
            (hidden, 0.9, "open"),
        ]:
            target = make_model(collection=collection)
            right = make_geometry_fingerprint(make_file(target), state="ready")
            row = make_similarity_candidate(
                source,
                target,
                evidence_class="similar_shape",
                exact_equivalence=False,
                confidence=confidence,
                review_state=state,
            )
            make_similarity_observation(row, left, right)

        selection = configuration.CandidateSelection(
            minimum_confidence=0.9, class_overrides={"similar_shape": 0.8}
        )
        assert service.preview_selection(db_session, editor, selection) == {
            "total": 1,
            "by_class": {"similar_shape": 1},
        }


class TestQueryModel:
    def test_returns_cached_evidence_before_analysis(self, db_session, cached_pair):
        actor, row, a, _ = cached_pair
        configuration.update_settings(db_session, actor, {"enabled": True})

        result = service.query_model(db_session, actor, a.id)

        assert [item["id"] for item in result["items"]] == [row.id]
        assert result["run"]["scope_ids"] == [a.id]
        assert result["run"]["state"] == "queued"

    def test_reuses_the_active_model_run(self, db_session, cached_pair):
        actor, _, a, _ = cached_pair
        configuration.update_settings(db_session, actor, {"enabled": True})
        first = service.query_model(db_session, actor, a.id)

        assert (
            service.query_model(db_session, actor, a.id)["run"]["id"]
            == first["run"]["id"]
        )

    def test_reports_disabled_analysis(self, db_session, cached_pair):
        actor, _, a, _ = cached_pair

        with pytest.raises(OperationError, match="similarity_disabled"):
            service.query_model(db_session, actor, a.id)


class TestListRuns:
    @pytest.mark.parametrize("distinct", [False, True], ids=["repeated", "distinct"])
    def test_batches_history_permissions(
        self,
        db_session,
        make_user,
        make_collection,
        make_model,
        grant_role,
        make_similarity_run,
        sql_statements,
        distinct,
    ):
        actor = make_user()
        collection = make_collection()
        grant_role(actor, collection, CollectionRole.EDIT)
        first = make_model(collection=collection)
        ids = []
        for index in range(100):
            model = make_model(collection=collection) if distinct and index else first
            ids.append(
                make_similarity_run(actor, model_ids=(model.id,), active=False).id
            )
        db_session.refresh(actor)
        costs = []
        for limit in (1, 100):
            with sql_statements.recording():
                page = service.list_runs(db_session, actor, limit=limit)
            assert [row["id"] for row in page["items"]] == ids[::-1][:limit]
            assert page["next_cursor"] == (ids[-1] if limit == 1 else None)
            costs.append((sql_statements.count, sql_statements.max_bound_parameters))
        assert [count for count, _ in costs] == [2, 2]
        assert costs[1][1] <= costs[0][1] + (99 if distinct else 0)

    def test_limits_history_to_permitted_scopes(
        self,
        db_session,
        make_user,
        make_collection,
        make_model,
        make_external_library,
        grant_role,
        make_similarity_run,
        tmp_path,
        sql_statements,
    ):
        actor = make_user()
        admin = make_user(superuser=True)
        allowed, hidden = make_collection("Editable"), make_collection("View only")
        grant_role(actor, allowed, CollectionRole.EDIT)
        grant_role(actor, hidden, CollectionRole.VIEW)
        visible = make_model(collection=allowed)
        private = make_model(collection=hidden)
        source = make_external_library(tmp_path)

        def run(scope, *ids):
            return make_similarity_run(
                actor, active=False, scope=scope, scope_ids_json=json.dumps(ids)
            ).id

        models = run("models", visible.id)
        mixed = run("models", private.id, visible.id)
        collections = run("collections", allowed.id)
        both = run("collections", allowed.id, hidden.id)
        sources = run("sources", source.id)
        library = run("library")
        run("sources", source.id, source.id + 100)
        run("models", True)
        run("collections", allowed.id + hidden.id + 100)
        make_similarity_run(actor, active=False, scope_ids_json="[")
        db_session.refresh(actor)
        db_session.refresh(admin)
        for user, expected, reads in (
            (actor, [collections, models], 3),
            (admin, [library, sources, both, collections, mixed, models], 4),
        ):
            with sql_statements.recording():
                page = service.list_runs(db_session, user)
            assert [row["id"] for row in page["items"]] == expected
            assert sql_statements.count == reads

    def test_bounds_history_scope_parameters(
        self,
        db_session,
        make_user,
        make_model,
        make_similarity_run,
        sql_statements,
    ):
        admin = make_user(superuser=True)
        model = make_model()
        visible = make_similarity_run(admin, active=False, model_ids=(model.id,))
        for start in (10000, 11000):
            make_similarity_run(
                admin, active=False, model_ids=tuple(range(start, start + 1000))
            )
        db_session.refresh(admin)
        with sql_statements.recording():
            page = service.list_runs(db_session, admin)
        assert [row["id"] for row in page["items"]] == [visible.id]
        assert sql_statements.max_bound_parameters <= 1000

    def test_paginates_history(self, db_session, make_user, make_similarity_run):
        actor = make_user(superuser=True)
        older = make_similarity_run(actor, active=False)
        newer = make_similarity_run(actor, active=False)

        first = service.list_runs(db_session, actor, limit=1)
        second = service.list_runs(
            db_session, actor, limit=1, before_id=first["next_cursor"]
        )

        assert [row["id"] for row in first["items"]] == [newer.id]
        assert [row["id"] for row in second["items"]] == [older.id]
        assert second["next_cursor"] is None

    def test_hides_other_editors_runs(
        self,
        db_session,
        make_user,
        make_similarity_run,
        make_model,
        make_collection,
        grant_role,
    ):
        collection = make_collection()
        model = make_model(collection=collection)
        editor = make_user()
        grant_role(editor, collection, CollectionRole.EDIT)
        own = make_similarity_run(editor, model_ids=(model.id,), active=False)
        make_similarity_run(make_user(superuser=True), active=False)

        assert [
            row["id"] for row in service.list_runs(db_session, editor)["items"]
        ] == [own.id]

    def test_hides_history_after_permission_loss(
        self, db_session, make_user, make_model, make_similarity_run
    ):
        actor = make_user()
        make_similarity_run(actor, model_ids=(make_model().id,), active=False)

        assert service.list_runs(db_session, actor) == {
            "items": [],
            "next_cursor": None,
        }

    def test_advances_past_inaccessible_page(
        self,
        db_session,
        make_user,
        make_model,
        make_collection,
        grant_role,
        make_similarity_run,
    ):
        actor = make_user()
        collection = make_collection()
        grant_role(actor, collection, CollectionRole.EDIT)
        visible = make_similarity_run(
            actor, model_ids=(make_model(collection=collection).id,), active=False
        )
        hidden = make_similarity_run(actor, model_ids=(make_model().id,), active=False)

        page = service.list_runs(db_session, actor, limit=1)
        assert page == {"items": [], "next_cursor": hidden.id}
        next_page = service.list_runs(
            db_session, actor, before_id=page["next_cursor"], limit=1
        )
        assert [row["id"] for row in next_page["items"]] == [visible.id]

    def test_omits_worker_ownership_details(self, make_user, make_similarity_run):
        run = make_similarity_run(
            make_user(superuser=True),
            checkpoint_json=json.dumps({"file_id": 10, "pending_pairs": [[1, 2]]}),
            writer="private-execution:1",
        )

        result = service.project_run(run)

        assert result["checkpoint"] == {"file_id": 10}
        assert not {"writer", "settings_json", "active_scope_key"}.intersection(result)


class TestStatus:
    def test_counts_only_current_pending_inputs(
        self, db_session, make_user, make_model, make_file, make_geometry_fingerprint
    ):
        actor = make_user(superuser=True)
        make_geometry_fingerprint(make_file(make_model()))
        make_geometry_fingerprint(make_file(make_model()), source_sha256="a" * 64)
        make_geometry_fingerprint(make_file(make_model(trashed=True)))

        assert service.status(db_session, actor)["pending_fingerprints"] == 1

    def test_hides_administrator_settings(self, db_session, make_user):
        result = service.status(db_session, make_user())

        assert result["settings"] is None
        assert result["selection"] == {"minimum_confidence": 0.9, "class_overrides": {}}
