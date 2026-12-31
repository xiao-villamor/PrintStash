"""Reading the pending-import queue.

The queue is owner-scoped and the scoping is the whole point: an inbox row carries a URL
somebody visited, so another ordinary user must not see it, and asking for one by id must
answer 404 rather than 403 — a 403 would confirm the row exists. A superuser may inspect
every queue, which is what makes the app supportable.

A completed item keeps its per-file results so a partial import can say which file failed
and whether retrying it is worth anything.
"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient
from sqlmodel import Session

from app.core.time import utcnow
from app.db.models import InboxItemResult, InboxItemResultState, InboxItemState
from tests._statements import StatementLog
from tests.factories import build_file, build_model


class TestListItems:
    def test_corrupt_manifest_list_remains_readable(
        self, client, make_user, make_inbox_item, headers_for
    ) -> None:
        owner = make_user()
        item = make_inbox_item(
            owner, manifest={"schema_version": 2, "kind": "model_files"}
        )

        response = client.get("/api/v1/inbox", headers=headers_for(owner))

        assert response.status_code == 200, response.text
        assert response.json()[0]["id"] == item.id
        assert response.json()[0]["manifest"] == {
            "kind": "model_files",
            "files": [],
            "selected_ids": [],
            "schema_version": 1,
        }

    def test_marks_a_damaged_item_while_listing_the_rest(
        self, client, make_user, make_inbox_item, headers_for
    ) -> None:
        owner = make_user()
        healthy = make_inbox_item(owner)
        damaged = make_inbox_item(owner, manifest_json="{damaged")

        response = client.get("/api/v1/inbox", headers=headers_for(owner))

        assert response.status_code == 200, response.text
        flags = {row["id"]: row["data_unreadable"] for row in response.json()}
        assert flags == {healthy.id: False, damaged.id: True}

    def test_lists_the_callers_own_items(
        self, client: TestClient, make_user, headers_for, make_item
    ) -> None:
        owner = make_user("list-owner")
        row = make_item(owner)

        body = client.get("/api/v1/inbox", headers=headers_for(owner)).json()

        assert [item["id"] for item in body] == [row.id]

    def test_hides_another_accounts_items_from_an_ordinary_user(
        self, client: TestClient, make_user, make_item, user_headers
    ) -> None:
        make_item(make_user("list-hidden-owner"))

        body = client.get("/api/v1/inbox", headers=user_headers("list-stranger")).json()

        assert body == []

    def test_shows_every_queue_to_a_superuser(
        self, client: TestClient, make_user, make_item, user_headers
    ) -> None:
        row = make_item(make_user("list-admin-owner"))

        body = client.get(
            "/api/v1/inbox",
            headers=user_headers("list-admin", is_superuser=True, scope="admin"),
        ).json()

        assert row.id in {item["id"] for item in body}

    def test_can_leave_out_the_items_that_already_finished(
        self, client: TestClient, make_user, headers_for, make_item
    ) -> None:
        owner = make_user("list-completed")
        pending = make_item(owner)
        make_item(owner, state=InboxItemState.COMPLETED)

        body = client.get(
            "/api/v1/inbox?include_completed=false", headers=headers_for(owner)
        ).json()

        assert [item["id"] for item in body] == [pending.id]

    def test_rejects_an_unauthenticated_caller(self, client: TestClient) -> None:
        assert client.get("/api/v1/inbox").status_code == 401


class TestPendingCount:
    @pytest.mark.parametrize(
        "role,expected", [("owner", 5), ("stranger", 0), ("admin", 6)]
    )
    def test_matches_the_visible_pending_list(
        self, client, make_user, make_item, headers_for, role, expected
    ) -> None:
        owner = make_user()
        for state in InboxItemState:
            make_item(owner, state=state)
        make_item(make_user())
        actor = owner if role == "owner" else make_user(superuser=role == "admin")
        headers = headers_for(actor, scope="admin" if role == "admin" else "read")

        pending = client.get("/api/v1/inbox?include_completed=false", headers=headers)
        count = client.get("/api/v1/inbox/count", headers=headers)

        assert pending.status_code == count.status_code == 200
        assert count.json() == len(pending.json()) == expected

    def test_rejects_an_unauthenticated_caller(self, client: TestClient) -> None:
        assert client.get("/api/v1/inbox/count").status_code == 401

    @pytest.mark.parametrize("size", [1, 10])
    def test_reads_one_aggregate(
        self, client, make_user, make_item, headers_for, size
    ) -> None:
        owner = make_user()
        for _ in range(size):
            make_item(owner)
        headers = headers_for(owner)

        with StatementLog().recording() as log:
            response = client.get("/api/v1/inbox/count", headers=headers)

        assert response.json() == size
        (query,) = [stmt for stmt in log.statements if "inbox_items" in stmt.sql]
        assert "count(" in query.sql.lower()
        assert query.bound_parameters == 3


class TestGetItem:
    def test_corrupt_manifest_detail_remains_readable(
        self, client, make_user, make_inbox_item, headers_for
    ) -> None:
        owner = make_user()
        item = make_inbox_item(
            owner, manifest={"schema_version": 2, "kind": "model_files"}
        )

        response = client.get(f"/api/v1/inbox/{item.id}", headers=headers_for(owner))

        assert response.status_code == 200, response.text
        assert response.json()["manifest"] == {
            "kind": "model_files",
            "files": [],
            "selected_ids": [],
            "schema_version": 1,
        }

    def test_returns_the_callers_own_item(
        self, client: TestClient, make_user, headers_for, make_item
    ) -> None:
        owner = make_user("get-owner")
        row = make_item(owner)

        response = client.get(f"/api/v1/inbox/{row.id}", headers=headers_for(owner))

        assert response.status_code == 200, response.text
        assert response.json()["id"] == row.id

    def test_includes_the_per_file_results_of_an_import(
        self,
        client: TestClient,
        db_session: Session,
        make_user,
        headers_for,
        make_item,
    ) -> None:
        owner = make_user("get-results")
        row = make_item(owner)
        # Real rows: `inbox_item_results.model_id` and `.file_id` are foreign keys,
        # so the ids an import records have to be the ones it actually produced.
        imported = build_model(db_session, name="Imported", slug="imported")
        imported_file = build_file(db_session, imported, filename="bracket.stl")
        db_session.add(
            InboxItemResult(
                inbox_item_id=row.id,
                source_selection_id="remote-stl",
                result_key="self",
                original_filename="bracket.stl",
                state=InboxItemResultState.IMPORTED,
                model_id=imported.id,
                file_id=imported_file.id,
                retryable=False,
            )
        )
        db_session.commit()

        response = client.get(f"/api/v1/inbox/{row.id}", headers=headers_for(owner))

        assert response.json()["results"][0]["state"] == "imported"
        assert response.json()["results"][0]["result_key"] == "self"

    def test_hides_another_accounts_item_behind_a_404(
        self, client: TestClient, make_user, make_item, user_headers
    ) -> None:
        row = make_item(make_user("get-hidden-owner"))

        response = client.get(
            f"/api/v1/inbox/{row.id}", headers=user_headers("get-stranger")
        )

        # 403 would confirm the row exists, and the row is a URL somebody visited.
        assert response.status_code == 404, response.text

    def test_reports_an_item_that_does_not_exist(
        self, client: TestClient, user_headers
    ) -> None:
        response = client.get("/api/v1/inbox/9999", headers=user_headers("get-missing"))

        assert response.status_code == 404, response.text

    def test_rejects_an_unauthenticated_caller(
        self, client: TestClient, make_user, make_item
    ) -> None:
        row = make_item(make_user("get-anon-owner"))

        assert client.get(f"/api/v1/inbox/{row.id}").status_code == 401


class TestInboxAttention:
    def test_attention_hides_another_accounts_pending_import(
        self, client, make_user, make_inbox_item, headers_for
    ) -> None:
        owner = make_user()
        mine = make_inbox_item(owner, state=InboxItemState.REVIEW, display_title="Mine")
        make_inbox_item(
            make_user(), state=InboxItemState.FAILED, display_title="Private"
        )

        response = client.get("/api/v1/inbox/attention", headers=headers_for(owner))

        assert response.status_code == 200
        assert [row["id"] for row in response.json()] == [mine.id]
        assert "Private" not in response.text

    def test_attention_returns_bounded_latest_decisions(
        self, client, make_user, make_inbox_item, auth_headers
    ) -> None:
        owner = make_user()
        tied = utcnow()
        items = [
            make_inbox_item(owner, state=InboxItemState.REVIEW, updated_at=tied)
            for _ in range(7)
        ]
        last = make_inbox_item(
            make_user(), state=InboxItemState.FAILED, updated_at=tied
        )
        for state in {
            InboxItemState.CAPTURED,
            InboxItemState.COMPLETED,
            InboxItemState.DISMISSED,
        }:
            make_inbox_item(owner, state=state, updated_at=tied)

        response = client.get("/api/v1/inbox/attention", headers=auth_headers)

        assert response.status_code == 200
        rows = response.json()
        assert [row["id"] for row in rows] == [
            last.id,
            *(item.id for item in reversed(items[-5:])),
        ]
        assert set(rows[0]) == {"id", "display_title", "state", "updated_at"}
        assert rows[0]["state"] == "failed"
