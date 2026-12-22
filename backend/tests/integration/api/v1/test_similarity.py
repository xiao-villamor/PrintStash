"""Public analysis controls enforce scope and do not reveal hidden candidates."""

import json

import httpx
import pytest
from sqlalchemy import event
from sqlmodel import select

from app.core.time import utcnow
from app.db.models import (
    CollectionRole,
    GeometryFingerprint,
    SimilarityCandidateObservation,
    SimilarityRun,
)
from tests.factories import grant_collection_role


@pytest.fixture
def current_pair(
    make_model,
    make_file,
    make_geometry_fingerprint,
    make_similarity_candidate,
    make_similarity_observation,
):
    first, second = make_model(), make_model()
    candidate = make_similarity_candidate(first, second)
    make_similarity_observation(
        candidate,
        make_geometry_fingerprint(make_file(first), state="ready"),
        make_geometry_fingerprint(make_file(second), state="ready"),
    )
    return candidate


class TestSimilarity:
    @pytest.mark.parametrize(
        "method,path,payload",
        [
            ("get", "/similarity/status", None),
            ("get", "/similarity/candidates", None),
            ("get", "/similarity/candidates/1", None),
            ("get", "/similarity/runs", None),
            ("get", "/similarity/runs/1", None),
            ("post", "/similarity/runs", {}),
            ("post", "/similarity/search", {"text": "cup"}),
            ("post", "/similarity/selection-preview", {}),
            ("post", "/similarity/runs/1/cancel", {}),
            (
                "post",
                "/similarity/candidates/1/decision",
                {"action": "reject", "version": 1, "request_id": "test"},
            ),
            ("patch", "/similarity/settings", {"enabled": True}),
            ("get", "/models/1/similar", None),
            ("post", "/models/1/similar/query", {}),
        ],
    )
    def test_requires_authentication(self, client, method, path, payload):
        kwargs = {} if payload is None else {"json": payload}
        assert client.request(method, "/api/v1" + path, **kwargs).status_code == 401

    def test_reports_standalone_capabilities(self, client, auth_headers):
        response = client.get("/api/v1/similarity/status", headers=auth_headers)
        assert response.status_code == 200
        assert response.json()["enabled"] is False
        assert response.json()["pending_fingerprints"] == 0

    def test_admin_can_configure_start_cancel(self, client, auth_headers, db_session):
        settings = client.patch(
            "/api/v1/similarity/settings", json={"enabled": True}, headers=auth_headers
        )
        assert settings.status_code == 200
        response = client.post(
            "/api/v1/similarity/runs", json={"scope": "library"}, headers=auth_headers
        )
        assert response.status_code == 202, response.text
        run_id = response.json()["id"]
        assert "writer" not in response.json()
        assert (
            client.post(
                f"/api/v1/similarity/runs/{run_id}/cancel", headers=auth_headers
            ).status_code
            == 200
        )
        assert db_session.exec(select(SimilarityRun)).one().cancel_requested

    @pytest.mark.parametrize(
        "patch",
        [
            {"max_candidates": 101},
            {"sample_points": 5001},
            {"triangle_cap": 2000001},
            {"minimum_confidence": 0.1},
            {"class_overrides": {"made_up": 0.9}},
            {"surprise": True},
        ],
    )
    def test_rejects_invalid_caps(self, client, auth_headers, patch):
        response = client.patch(
            "/api/v1/similarity/settings", json=patch, headers=auth_headers
        )
        assert response.status_code == 422
        assert (
            client.get("/api/v1/similarity/status", headers=auth_headers).json()[
                "enabled"
            ]
            is False
        )

    def test_nonadmin_cannot_change_settings(self, client, user_headers):
        response = client.patch(
            "/api/v1/similarity/settings",
            headers=user_headers(),
            json={"enabled": True},
        )
        assert response.status_code == 403

    def test_hidden_model_query_creates_no_run(
        self, client, user_headers, make_model, db_session
    ):
        model = make_model()
        response = client.post(
            f"/api/v1/models/{model.id}/similar/query", headers=user_headers()
        )
        assert response.status_code == 404
        assert db_session.exec(select(SimilarityRun)).all() == []

    @pytest.mark.parametrize(
        "payload",
        [
            {},
            {"text": " "},
            {"text": "cup", "model_id": 1},
            {"text": "cup", "limit": 101},
            {"model_id": True},
        ],
    )
    def test_rejects_invalid_semantic_query(self, client, auth_headers, payload):
        response = client.post(
            "/api/v1/similarity/search", json=payload, headers=auth_headers
        )
        assert response.status_code == 422

    def test_rejects_disabled_semantic_search(self, client, auth_headers):
        response = client.post(
            "/api/v1/similarity/search", json={"text": "cup"}, headers=auth_headers
        )
        assert response.status_code == 409
        assert response.json()["detail"] == "embedding_disabled"

    def test_previews_thresholds_without_starting_analysis(
        self,
        client,
        auth_headers,
        db_session,
        make_model,
        make_file,
        make_geometry_fingerprint,
        make_similarity_candidate,
        make_similarity_observation,
    ):

        a, b = make_model(), make_model()
        candidate = make_similarity_candidate(a, b, confidence=0.95)
        make_similarity_observation(
            candidate,
            make_geometry_fingerprint(make_file(a), state="ready"),
            make_geometry_fingerprint(make_file(b), state="ready"),
        )
        endpoint = "/api/v1/similarity/selection-preview"
        before = client.post(
            endpoint, json={"minimum_confidence": 0.99}, headers=auth_headers
        )
        assert before.json() == {"total": 0, "by_class": {}}
        after = client.post(
            endpoint,
            json={
                "minimum_confidence": 0.99,
                "class_overrides": {"identical_geometry": 0.9},
            },
            headers=auth_headers,
        )
        assert after.json() == {"total": 1, "by_class": {"identical_geometry": 1}}
        db_session.refresh(candidate)
        assert candidate.review_state == "open"
        assert candidate.version == 1
        assert db_session.exec(select(SimilarityRun)).all() == []


class TestPersistedResults:
    def test_reads_run_progress(self, client, auth_headers, app, monkeypatch):
        # Persisted work remains available when a process has no local wakeup.
        monkeypatch.delattr(app.state, "similarity_wakeup", raising=False)
        client.patch(
            "/api/v1/similarity/settings", json={"enabled": True}, headers=auth_headers
        ).raise_for_status()
        started = client.post("/api/v1/similarity/runs", json={}, headers=auth_headers)
        assert started.status_code == 202
        expected = started.json()
        listed = client.get("/api/v1/similarity/runs", headers=auth_headers)
        detail = client.get(
            f"/api/v1/similarity/runs/{expected['id']}", headers=auth_headers
        )

        assert listed.status_code == detail.status_code == 200
        assert listed.json() == {"items": [expected], "next_cursor": None}
        assert detail.json() == expected
        assert "writer" not in expected
        assert "active_scope_key" not in expected
        assert expected["state"] == "queued"

    def test_empty_candidate_page(self, client, auth_headers):
        page = client.get("/api/v1/similarity/candidates", headers=auth_headers)
        assert page.status_code == 200
        assert page.json() == {"items": [], "next_cursor": None}

    def test_pages_candidate_summaries(
        self, client, auth_headers, current_pair, make_model, make_similarity_candidate
    ):
        other = make_similarity_candidate(make_model(), make_model())
        path = "/api/v1/similarity/candidates"
        page = client.get(path, params={"limit": 1}, headers=auth_headers)
        assert page.status_code == 200
        [item] = page.json()["items"]
        assert item["id"] == current_pair.id
        assert item["summary"] == {}
        assert item["stale_reason"] is None
        assert item["reviewed_at"] is None
        assert "observations" not in item
        assert "observations_truncated" not in item
        assert "summary_json" not in item
        cursor = page.json()["next_cursor"]
        assert isinstance(cursor, str)
        last = client.get(
            path, params={"limit": 1, "cursor": cursor}, headers=auth_headers
        )
        assert last.status_code == 200
        assert [row["id"] for row in last.json()["items"]] == [other.id]
        assert last.json()["next_cursor"] is None

    def test_reads_comparison_evidence(
        self, client, auth_headers, current_pair, db_session
    ):
        observation = db_session.exec(select(SimilarityCandidateObservation)).one()
        proof = {
            "transform": [[1, 0, 0, 2], [0, 1, 0, 0], [0, 0, 1, 0], [0, 0, 0, 1]],
            "voxel_iou": None,
            "version": "surface-verification-v4",
            "sampled_surface_chamfer": 0.01,
            "unavailable": [["voxel_iou", "partial"]],
        }
        current_pair.primary_lineage_key = observation.lineage_key
        current_pair.summary_json = observation.evidence_json = json.dumps(proof)
        db_session.commit()
        path = "/api/v1/similarity/candidates"
        response = client.get(f"{path}/{current_pair.id}", headers=auth_headers)
        assert response.status_code == 200
        result = response.json()
        [summary] = client.get(path, headers=auth_headers).json()["items"]
        [item] = result.pop("observations")
        assert result.pop("observations_truncated") is False
        assert result == summary
        assert result["model_a_id"] == current_pair.model_a_id
        assert result["model_b_id"] == current_pair.model_b_id
        assert result["created_at"] == current_pair.created_at.isoformat()
        assert result["updated_at"] == current_pair.updated_at.isoformat()
        assert result["run_id"] is result["reviewer_id"] is None
        assert result["summary"] == item["evidence"] == proof
        assert result["primary_lineage_key"] == item["lineage_key"]
        assert result["freshness"] == "current"
        assert result["exact_equivalence"] is True
        assert "confirm_evidence" in result["allowed_actions"]
        assert item["candidate_id"] == current_pair.id
        assert item["created_at"] == observation.created_at.isoformat()
        assert item["contained_side"] is None
        assert "evidence_json" not in item

    @pytest.mark.parametrize("side", ["a", "b"], ids=["left", "right"])
    def test_exposes_only_comparison_references(
        self, client, auth_headers, current_pair, db_session, side
    ):
        detail = client.get(
            f"/api/v1/similarity/candidates/{current_pair.id}", headers=auth_headers
        )
        assert detail.status_code == 200
        result = detail.json()
        [item] = result["observations"]
        model = result[f"model_{side}"]
        assert set(model) == {"id", "name", "slug", "thumbnail_file_id"}
        assert model["id"] == result[f"model_{side}_id"]
        assert model["thumbnail_file_id"] is None
        fingerprint = db_session.get(
            GeometryFingerprint, item[f"fingerprint_{side}_id"]
        )
        assert item[f"input_hash_{side}"] == fingerprint.source_sha256
        assert item[f"source_{side}"] == {
            "file_id": fingerprint.file_id,
            "component_index": 0,
            "surface_area": None,
            "volume": None,
            "face_count": None,
            "watertight": None,
        }

    def test_preserves_missing_source(
        self, client, auth_headers, current_pair, db_session
    ):
        observation = db_session.exec(select(SimilarityCandidateObservation)).one()
        db_session.delete(
            db_session.get(GeometryFingerprint, observation.fingerprint_a_id)
        )
        db_session.commit()
        detail = client.get(
            f"/api/v1/similarity/candidates/{current_pair.id}", headers=auth_headers
        )
        assert detail.status_code == 200
        result = detail.json()
        assert result["freshness"] == "stale"
        assert result["stale_reason"] == "source_changed_or_unavailable"
        assert result["allowed_actions"] == ["reject", "later", "reopen"]
        [item] = result["observations"]
        assert item["source_a"] is item["fingerprint_a_id"] is None
        assert item["source_b"] is not None
        assert item["evidence"] == {}

    def test_preserves_component_summary(
        self, client, auth_headers, make_similarity_candidate, make_model
    ):
        first, second = make_model(), make_model()
        proof = {
            "contained_side": "a",
            "copies": 2,
            "composition": [{"model_id": first.id, "quantity": 2}],
            "component_assignments": [[0, 1, 2]],
            "basis": "verified_component_multiset",
        }
        pair = make_similarity_candidate(
            first,
            second,
            evidence_class="plate_of",
            exact_equivalence=False,
            summary_json=json.dumps(proof),
        )

        detail = client.get(
            f"/api/v1/similarity/candidates/{pair.id}", headers=auth_headers
        )

        assert detail.status_code == 200
        assert detail.json()["summary"] == proof

    def test_reads_without_observations(
        self, client, auth_headers, make_similarity_candidate, make_model
    ):
        pair = make_similarity_candidate(make_model(), make_model())
        detail = client.get(
            f"/api/v1/similarity/candidates/{pair.id}", headers=auth_headers
        )
        assert detail.status_code == 200
        assert detail.json()["observations"] == []
        assert detail.json()["observations_truncated"] is False
        assert detail.json()["primary_lineage_key"] is None

    @pytest.mark.parametrize(
        "role,trashed",
        [(CollectionRole.VIEW, False), (CollectionRole.EDIT, True)],
        ids=["restricted", "trashed"],
    )
    def test_conceals_unavailable_pair(
        self,
        client,
        db_session,
        make_user,
        headers_for,
        make_collection,
        make_model,
        make_similarity_candidate,
        role,
        trashed,
    ):
        editor = make_user()
        shelf = make_collection()
        grant_collection_role(db_session, editor, shelf, CollectionRole.EDIT)
        private = make_collection("Private")
        grant_collection_role(db_session, editor, private, role)
        first = make_model(collection=shelf)
        second = make_model(
            "Private model",
            collection=private,
            trashed=trashed,
        )
        pair = make_similarity_candidate(first, second)
        headers = headers_for(editor)
        path = "/api/v1/similarity/candidates"
        page = client.get(path, headers=headers)
        assert page.status_code == 200
        assert page.json() == {"items": [], "next_cursor": None}
        detail = client.get(f"{path}/{pair.id}", headers=headers)
        assert detail.status_code == 404
        assert detail.json() == {"detail": "similarity_candidate_not_found"}

    def test_obsolete_interpretation_is_excluded_from_current_results(
        self, client, auth_headers, current_pair, db_session
    ):
        previous = "geometry-v4-sh5f4577c4"
        current_pair.algorithm_version = previous
        db_session.add(current_pair)
        observation = db_session.exec(
            select(SimilarityCandidateObservation).where(
                SimilarityCandidateObservation.candidate_id == current_pair.id
            )
        ).one()
        for fingerprint_id in (
            observation.fingerprint_a_id,
            observation.fingerprint_b_id,
        ):
            fingerprint = db_session.get(GeometryFingerprint, fingerprint_id)
            fingerprint.algorithm_version = previous
            db_session.add(fingerprint)
        db_session.commit()

        current = client.get(
            "/api/v1/similarity/candidates?freshness=current", headers=auth_headers
        )
        assert current.status_code == 200, current.text
        assert current.json()["items"] == []
        stale = client.get(
            "/api/v1/similarity/candidates?freshness=stale", headers=auth_headers
        )
        assert stale.status_code == 200, stale.text
        assert [item["id"] for item in stale.json()["items"]] == [current_pair.id]
        detail = stale.json()["items"][0]
        assert detail["freshness"] == "stale"
        assert "confirm_evidence" not in detail["allowed_actions"]
        summary = client.get(
            f"/api/v1/models/{current_pair.model_a_id}/similar", headers=auth_headers
        )
        assert summary.status_code == 200, summary.text
        assert [item["id"] for item in summary.json()["items"]] == [current_pair.id]
        assert summary.json()["items"][0]["freshness"] == "stale"
        assert "confirm_evidence" not in summary.json()["items"][0]["allowed_actions"]

    def test_scopes_cached_candidates_to_model(
        self, client, auth_headers, current_pair, make_model, make_similarity_candidate
    ):
        make_similarity_candidate(make_model(), make_model())
        response = client.get(
            f"/api/v1/models/{current_pair.model_a_id}/similar", headers=auth_headers
        )

        assert response.status_code == 200
        assert [row["id"] for row in response.json()["items"]] == [current_pair.id]

    def test_schedules_model_query(
        self, client, auth_headers, current_pair, db_session
    ):
        client.patch(
            "/api/v1/similarity/settings", json={"enabled": True}, headers=auth_headers
        ).raise_for_status()
        response = client.post(
            f"/api/v1/models/{current_pair.model_a_id}/similar/query",
            headers=auth_headers,
        )

        assert response.status_code == 200
        result = response.json()
        assert [row["id"] for row in result["items"]] == [current_pair.id]
        assert result["run"]["scope"] == "models"
        assert result["run"]["scope_ids"] == [current_pair.model_a_id]
        assert db_session.exec(select(SimilarityRun)).one().id == result["run"]["id"]

    def test_refuses_semantic_work_during_maintenance(self, client, auth_headers):
        from app.runtime.maintenance import (
            end_restore_maintenance,
            hold_restore_maintenance,
        )

        hold_restore_maintenance()
        try:
            response = client.post(
                "/api/v1/similarity/search", json={"text": "cup"}, headers=auth_headers
            )
        finally:
            end_restore_maintenance()

        assert response.status_code == 503
        assert response.json()["detail"] == "restore_in_progress"


@pytest.fixture
def enabled_similarity(client, auth_headers):
    client.patch(
        "/api/v1/similarity/settings", json={"enabled": True}, headers=auth_headers
    ).raise_for_status()


RUN_FIELDS = {
    "id",
    "actor_id",
    "scope",
    "scope_ids",
    "algorithm_version",
    "state",
    "phase",
    "checkpoint",
    "counters",
    "cutoff",
    "cancel_requested",
    "failure_code",
    "trigger",
    "peak_rss_bytes",
    "created_at",
    "started_at",
    "finished_at",
}


@pytest.mark.usefixtures("enabled_similarity")
class TestModelSimilar:
    @staticmethod
    def path(model_id):
        return f"/api/v1/models/{model_id}/similar"

    def test_query_returns_current_evidence(
        self, client, auth_headers, current_pair, db_session
    ):
        observation = db_session.exec(select(SimilarityCandidateObservation)).one()
        proof = {
            "transform": [[1, 0, 0, 2], [0, 1, 0, 0], [0, 0, 1, 0], [0, 0, 0, 1]],
            "voxel_iou": None,
            "version": "surface-verification-v4",
            "sampled_surface_chamfer": 0.01,
        }
        current_pair.primary_lineage_key = observation.lineage_key
        current_pair.summary_json = observation.evidence_json = json.dumps(proof)
        db_session.commit()

        response = client.post(
            f"{self.path(current_pair.model_a_id)}/query", headers=auth_headers
        )

        assert response.status_code == 200
        result = response.json()
        assert set(result) == {"items", "next_cursor", "run"}
        assert result["next_cursor"] is None
        [item] = result["items"]
        assert item["summary"] == proof
        assert item["freshness"] == "current"
        assert item["stale_reason"] is None
        assert "observations" not in item
        queue = client.get("/api/v1/similarity/candidates", headers=auth_headers)
        assert result["items"] == queue.json()["items"]

    def test_query_describes_queued_run(
        self, client, auth_headers, make_model, db_session
    ):
        model = make_model()
        response = client.post(f"{self.path(model.id)}/query", headers=auth_headers)

        assert response.status_code == 200
        assert response.json()["items"] == []
        assert response.json()["next_cursor"] is None
        run = db_session.exec(select(SimilarityRun)).one()
        assert response.json()["run"] == {
            "id": run.id,
            "actor_id": run.actor_id,
            "scope": "models",
            "scope_ids": [model.id],
            "algorithm_version": run.algorithm_version,
            "state": "queued",
            "phase": "fingerprint",
            "checkpoint": {},
            "counters": {},
            "cutoff": run.cutoff.isoformat(),
            "cancel_requested": False,
            "failure_code": None,
            "trigger": "manual",
            "peak_rss_bytes": None,
            "created_at": run.created_at.isoformat(),
            "started_at": None,
            "finished_at": None,
        }

    def test_query_reuses_active_run(
        self, client, make_user, headers_for, make_model, make_similarity_run
    ):
        admin, other = make_user(superuser=True), make_user(superuser=True)
        model = make_model()
        make_similarity_run(other, model_ids=(model.id,))
        counters = {"ready": 2, "verified": 1, "implied_by_whole": 3, "retired": 1}
        checkpoint = {"fingerprint_id": 8, "embedding_failure_code": "unavailable"}
        active = make_similarity_run(
            admin,
            model_ids=(model.id,),
            state="running",
            phase="candidates",
            writer="job:1",
            started_at=utcnow(),
            settings_json=json.dumps({"private_setting": "secret"}),
            counters_json=json.dumps(counters),
            checkpoint_json=json.dumps(checkpoint | {"pending_pairs": [[1, 2]]}),
        )

        response = client.post(
            f"{self.path(model.id)}/query", headers=headers_for(admin)
        )

        assert response.status_code == 200
        run = response.json()["run"]
        assert set(run) == RUN_FIELDS
        assert run["id"] == active.id
        assert run["state"] == "running"
        assert run["phase"] == "candidates"
        assert run["started_at"] == active.started_at.isoformat()
        assert run["counters"] == counters
        assert run["checkpoint"] == checkpoint
        assert "secret" not in response.text

    def test_query_uses_current_algorithm_run(
        self, client, make_user, headers_for, make_model, make_similarity_run
    ):
        admin = make_user(superuser=True)
        model = make_model()
        older = make_similarity_run(
            admin,
            model_ids=(model.id,),
            algorithm_version="geometry-fingerprint-v0",
            active_scope_key="0" * 64,
        )
        path, headers = f"{self.path(model.id)}/query", headers_for(admin)

        first = client.post(path, headers=headers)
        second = client.post(path, headers=headers)

        assert first.status_code == second.status_code == 200
        assert first.json()["run"]["id"] != older.id
        assert second.json()["run"]["id"] == first.json()["run"]["id"]

    def test_query_cursor_continues_model_page(
        self,
        client,
        auth_headers,
        make_model,
        make_file,
        make_geometry_fingerprint,
        make_similarity_candidate,
        make_similarity_observation,
    ):
        target = make_model()
        source = make_geometry_fingerprint(make_file(target), state="ready")
        expected = []
        for _ in range(101):
            other = make_model()
            pair = make_similarity_candidate(target, other)
            make_similarity_observation(
                pair,
                source,
                make_geometry_fingerprint(make_file(other), state="ready"),
            )
            expected.append(pair.id)

        first = client.post(f"{self.path(target.id)}/query", headers=auth_headers)
        assert first.status_code == 200
        cursor = first.json()["next_cursor"]
        assert isinstance(cursor, str)
        last = client.get(
            self.path(target.id), params={"cursor": cursor}, headers=auth_headers
        )

        assert last.status_code == 200
        assert last.json()["next_cursor"] is None
        items = first.json()["items"] + last.json()["items"]
        assert [item["id"] for item in items] == expected

    def test_read_returns_empty_page(
        self, client, auth_headers, make_model, db_session
    ):
        response = client.get(self.path(make_model().id), headers=auth_headers)

        assert response.status_code == 200
        assert response.json() == {"items": [], "next_cursor": None}
        assert db_session.exec(select(SimilarityRun)).all() == []

    def test_query_omits_evidence_without_sources(
        self, client, auth_headers, current_pair, db_session
    ):
        observation = db_session.exec(select(SimilarityCandidateObservation)).one()
        db_session.delete(
            db_session.get(GeometryFingerprint, observation.fingerprint_a_id)
        )
        db_session.commit()
        path = self.path(current_pair.model_a_id)

        query = client.post(f"{path}/query", headers=auth_headers)
        cached = client.get(path, headers=auth_headers)

        assert query.status_code == cached.status_code == 200
        assert query.json()["items"] == []
        [item] = cached.json()["items"]
        assert item["id"] == current_pair.id
        assert item["freshness"] == "stale"
        assert item["stale_reason"] == "source_changed_or_unavailable"
        assert item["allowed_actions"] == ["reject", "later", "reopen"]
        assert item["summary"] == {}
        assert item["primary_lineage_key"] is None

    @pytest.mark.parametrize("method", ["get", "post"], ids=["read", "query"])
    @pytest.mark.parametrize(
        "role,trashed",
        [
            (None, False),
            (CollectionRole.VIEW, False),
            (CollectionRole.EDIT, True),
        ],
        ids=["hidden", "view-only", "trashed"],
    )
    def test_refuses_unavailable_model(
        self,
        client,
        db_session,
        make_user,
        headers_for,
        make_collection,
        make_model,
        method,
        role,
        trashed,
    ):
        editor = make_user()
        shelf = make_collection()
        if role is not None:
            grant_collection_role(db_session, editor, shelf, role)
        model = make_model("Private model", collection=shelf, trashed=trashed)
        path = self.path(model.id) + ("/query" if method == "post" else "")

        response = client.request(method, path, headers=headers_for(editor))

        assert response.status_code == 404
        assert response.json() == {"detail": "similarity_scope_unavailable"}
        assert db_session.exec(select(SimilarityRun)).all() == []

    @pytest.mark.parametrize("method", ["get", "post"], ids=["read", "query"])
    @pytest.mark.parametrize("trashed", [False, True], ids=["restricted", "trashed"])
    def test_conceals_unavailable_match(
        self,
        client,
        db_session,
        make_user,
        headers_for,
        make_collection,
        make_model,
        make_file,
        make_geometry_fingerprint,
        make_similarity_candidate,
        make_similarity_observation,
        method,
        trashed,
    ):
        editor = make_user()
        shelf = make_collection()
        grant_collection_role(db_session, editor, shelf, CollectionRole.EDIT)
        model = make_model(collection=shelf)
        match = make_model(
            "Private match",
            collection=shelf if trashed else make_collection("Private"),
            trashed=trashed,
        )
        make_similarity_observation(
            make_similarity_candidate(model, match),
            make_geometry_fingerprint(make_file(model), state="ready"),
            make_geometry_fingerprint(make_file(match), state="ready"),
        )
        path = self.path(model.id) + ("/query" if method == "post" else "")

        response = client.request(method, path, headers=headers_for(editor))

        assert response.status_code == 200
        assert response.json()["items"] == []
        assert response.json()["next_cursor"] is None
        assert "Private match" not in response.text

    def test_query_refuses_read_token(
        self, client, make_user, headers_for, make_model, db_session
    ):
        headers = headers_for(make_user(superuser=True), scope="read")
        path = self.path(make_model().id)

        assert client.get(path, headers=headers).status_code == 200
        refused = client.post(f"{path}/query", headers=headers)
        assert refused.status_code == 401
        assert refused.json() == {"detail": "insufficient_scope"}
        assert db_session.exec(select(SimilarityRun)).all() == []

    def test_query_refuses_disabled_analysis(
        self, client, auth_headers, current_pair, db_session
    ):
        client.patch(
            "/api/v1/similarity/settings", json={"enabled": False}, headers=auth_headers
        ).raise_for_status()

        response = client.post(
            f"{self.path(current_pair.model_a_id)}/query", headers=auth_headers
        )

        assert response.status_code == 409
        assert response.json() == {"detail": "similarity_disabled"}
        assert db_session.exec(select(SimilarityRun)).all() == []


class TestRunScopeInput:
    @pytest.mark.parametrize(
        "invalid_id",
        [True, False, 1.5, "1", 0, -1, 2**63],
        ids=["true", "false", "fraction", "string", "zero", "negative", "overflow"],
    )
    def test_rejects_non_identifier_values(self, client, auth_headers, invalid_id):
        response = client.post(
            "/api/v1/similarity/runs",
            json={"scope": "models", "ids": [invalid_id]},
            headers=auth_headers,
        )

        assert response.status_code == 422, response.text


class TestIdentifierBounds:
    @pytest.mark.parametrize(
        "path",
        [
            "/similarity/runs/9223372036854775808",
            "/similarity/candidates/9223372036854775808",
            "/models/9223372036854775808/similar",
            "/similarity/runs?before_id=9223372036854775808",
            "/similarity/candidates?model_id=9223372036854775808",
            "/similarity/candidates?collection_id=9223372036854775808",
        ],
    )
    def test_refuses_identifiers_outside_database_range(
        self, client, auth_headers, path
    ):
        assert client.get("/api/v1" + path, headers=auth_headers).status_code == 422

    @pytest.mark.parametrize(
        "cursor",
        ["[true,1]", "[1,9223372036854775808]", "[1,true]", "[1,-1]", "invalid"],
    )
    def test_refuses_invalid_candidate_cursor(self, client, auth_headers, cursor):
        response = client.get(
            "/api/v1/similarity/candidates",
            params={"cursor": cursor},
            headers=auth_headers,
        )
        assert response.status_code == 400
        assert response.json()["detail"] == "similarity_cursor_invalid"

    @pytest.mark.parametrize("field", ["space_id", "model_id"])
    def test_refuses_oversized_embedding_identifiers(self, client, auth_headers, field):
        payload = {field: 2**63}
        if field == "space_id":
            payload["text"] = "cup"
        assert (
            client.post(
                "/api/v1/similarity/search", json=payload, headers=auth_headers
            ).status_code
            == 422
        )


class TestReviewIdentifiers:
    @pytest.mark.parametrize("field", ["version", "target_id", "collection_id"])
    @pytest.mark.parametrize("value", [True, "1", 2**63])
    def test_rejects_invalid_resolution_identifier(
        self, client, auth_headers, field, value
    ):
        payload = {
            "action": "create_multipart",
            "request_id": "invalid-id",
            "version": 1,
            field: value,
        }
        response = client.post(
            "/api/v1/similarity/candidates/1/decision",
            json=payload,
            headers=auth_headers,
        )
        assert response.status_code == 422


class TestSimilarityExecution:
    @pytest.mark.asyncio
    @pytest.mark.parametrize("action", ["start", "cancel", "query"])
    async def test_keeps_loop_responsive_during_run_commands(
        self, app, auth_headers, db_session, make_model, loop_handshake, action
    ):
        wait_for_loop, observations = loop_handshake
        model = make_model()
        engine = db_session.get_bind()

        def delayed_query(connection, cursor, statement, parameters, context, many):
            if "similarity_runs" in statement.lower() and not observations:
                wait_for_loop()

        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            configured = await client.patch(
                "/api/v1/similarity/settings",
                headers=auth_headers,
                json={"enabled": True},
            )
            assert configured.status_code == 200, configured.text
            if action == "cancel":
                started = await client.post(
                    "/api/v1/similarity/runs", headers=auth_headers, json={}
                )
                assert started.status_code == 202, started.text
                endpoint = f"/api/v1/similarity/runs/{started.json()['id']}/cancel"
            elif action == "query":
                endpoint = f"/api/v1/models/{model.id}/similar/query"
            else:
                endpoint = "/api/v1/similarity/runs"
            event.listen(engine, "before_cursor_execute", delayed_query)
            try:
                response = await client.post(endpoint, headers=auth_headers, json={})
            finally:
                event.remove(engine, "before_cursor_execute", delayed_query)

        assert response.status_code == (202 if action == "start" else 200), (
            response.text
        )
        if action == "cancel":
            assert response.json()["state"] == "cancelling"
        else:
            run = response.json()["run"] if action == "query" else response.json()
            assert run["state"] == "queued"
        assert observations == [True]
