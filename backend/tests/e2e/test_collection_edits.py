"""E2E: two simultaneous saves of one Collection never both succeed.

Both editors opened the same version and press Save together, each on its own
SQLite connection. Comparing versions before writing would let both through;
the comparison and the write have to be one statement.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context
from threading import Barrier

import pytest
from fastapi.testclient import TestClient
from sqlmodel import select

from app.db.models import LibraryRevision
from tests.factories import bearer, build_collection, build_user


class TestSimultaneousSaves:
    @pytest.mark.parametrize(
        ("method", "path", "field", "read"),
        [
            ("PATCH", "", "name", "/api/v1/collections/lookup?id={id}"),
            ("PUT", "/readme", "readme", "/api/v1/collections/{id}/readme"),
        ],
        ids=["name", "description"],
    )
    def test_refuse_exactly_one_editor(
        self, app, e2e_db, method, path, field, read
    ) -> None:
        collection_id = build_collection(e2e_db, "Original").id
        epoch = e2e_db.exec(select(LibraryRevision.epoch)).one()
        headers = {
            **bearer(build_user(e2e_db, "editor", superuser=True)),
            "X-PrintStash-Edit-Contract": "conditional-v1",
            "If-Match": f'"collection-{collection_id}-e{epoch}-v1"',
        }
        e2e_db.commit()
        together = Barrier(2)

        def save(value: str) -> tuple[int, str]:
            client = TestClient(app)
            together.wait(timeout=10)
            response = client.request(
                method,
                f"/api/v1/collections/{collection_id}{path}",
                json={field: value},
                headers=headers,
            )
            return response.status_code, value

        with ThreadPoolExecutor(max_workers=2) as editors:
            saves = [
                editors.submit(copy_context().run, save, value)
                for value in ("First editor", "Second editor")
            ]
            results = [pending.result(timeout=30) for pending in saves]

        assert sorted(status for status, _value in results) == [200, 412]
        outcomes = dict(results)
        saved = TestClient(app).get(read.format(id=collection_id), headers=headers)
        body = saved.json()
        assert body.get("collection", body)[field] == outcomes[200]
