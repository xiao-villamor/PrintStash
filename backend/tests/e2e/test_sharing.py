"""E2E: public share links — create, anonymous read, revoke.

A share link must let an unauthenticated visitor read a model, and revoking it
must immediately deny further access. A collection link does the same for the
models inside it, and may carry a visitor's print request to its owner: nothing
is queued until the owner makes a print, and the visitor follows it by a page of
their own.
"""

from __future__ import annotations

from uuid import uuid4

import pytest

from app.db.models import FileType, PrintJobState
from tests.factories import (
    build_collection,
    build_file,
    build_model,
    build_print_job,
    build_printer,
)


def _seed_model(session) -> int:

    model = build_model(
        session, name="Shared Bracket", slug="shared-bracket", hash="c" * 64
    )
    return model.id


class TestShareLink:
    @pytest.mark.asyncio
    async def test_share_link_grants_then_revokes_anonymous_access(
        self, api, superuser_headers, e2e_db
    ):
        model_id = _seed_model(e2e_db)

        created = await api.post(
            f"/api/v1/models/{model_id}/shares",
            json={"expires_in_days": 7, "allow_download": False},
            headers=superuser_headers,
        )
        assert created.status_code == 200, created.text
        payload = created.json()
        token = payload["token"]
        share_id = payload["id"]

        # Anonymous visitor (no auth header) can read the shared model.
        public = await api.get(f"/api/v1/share/{token}")
        assert public.status_code == 200, public.text
        assert public.json()["name"] == "Shared Bracket"

        # A bogus token is rejected.
        assert (await api.get("/api/v1/share/not-a-real-token")).status_code in (
            403,
            404,
        )

        # Revoke -> the same token no longer resolves.
        revoked = await api.delete(
            f"/api/v1/shares/{share_id}", headers=superuser_headers
        )
        assert revoked.status_code == 200, revoked.text
        after = await api.get(f"/api/v1/share/{token}")
        assert after.status_code in (403, 404, 410), after.text

        # Revoked links drop out of the owner's management list (the row is kept so
        # the token above stays permanently dead).
        listed = await api.get(
            f"/api/v1/models/{model_id}/shares", headers=superuser_headers
        )
        assert listed.status_code == 200, listed.text
        assert all(link["id"] != share_id for link in listed.json())


class TestCollectionShareLink:
    @pytest.mark.asyncio
    async def test_print_request_follows_the_owners_print(
        self, api, superuser_headers, e2e_db
    ):
        shelf = build_collection(e2e_db, "Gifts")
        hook = build_model(e2e_db, name="Wall Hook", collection_id=shelf.id)
        sliced = build_file(
            e2e_db, hook, filename="hook.gcode", file_type=FileType.GCODE
        )
        printer = build_printer(e2e_db)
        created = await api.post(
            f"/api/v1/collections/{shelf.id}/shares",
            json={"expires_in_days": 7, "allow_requests": True},
            headers=superuser_headers,
        )
        assert created.status_code == 200, created.text
        public = f"/api/v1/shared-collections/{created.json()['token']}"

        listed = await api.get(f"{public}/models")
        assert [item["name"] for item in listed.json()["items"]] == ["Wall Hook"]
        asked = await api.post(
            f"{public}/models/{listed.json()['items'][0]['ref']}/requests",
            json={"request_key": uuid4().hex, "name": "Noa", "quantity": 1},
        )
        assert asked.status_code == 201, asked.text
        status = f"/api/v1/print-request-status/{asked.json()['token']}"
        assert (await api.get(status)).json()["status"] == "received"

        inbox = await api.get("/api/v1/print-requests", headers=superuser_headers)
        request = f"/api/v1/print-requests/{inbox.json()['items'][0]['id']}"
        accepted = await api.post(f"{request}/accept", headers=superuser_headers)
        assert accepted.json()["jobs"] == []
        assert (await api.get(status)).json()["status"] == "accepted"

        job = build_print_job(
            e2e_db, sliced, printer=printer, state=PrintJobState.PRINTING
        )
        linked = await api.post(
            f"{request}/jobs", json={"job_ids": [job.id]}, headers=superuser_headers
        )
        assert linked.status_code == 200, linked.text
        assert (await api.get(status)).json()["status"] == "printing"

        revoked = await api.delete(
            f"/api/v1/collections/{shelf.id}/shares/{created.json()['id']}",
            headers=superuser_headers,
        )
        assert revoked.status_code == 200, revoked.text
        assert (await api.get(public)).status_code == 404
        ready = await api.post(f"{request}/ready", headers=superuser_headers)
        assert ready.status_code == 200, ready.text
        assert (await api.get(status)).json()["status"] == "ready"
