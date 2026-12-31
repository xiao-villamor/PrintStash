"""A new browser capture replaces the same user's abandoned transfer of that source.

The extension creates a Pending Import before it downloads anything from the
marketplace, so a failed download, a closed popup or a changed selection leaves
an unfinalized browser capture behind. That capture must not block the
publication: a later capture by the same user dismisses it through the normal
dismissal path, which releases its exact slots and staging leases. Captures
that are further along, URL captures still waiting to resolve and other users'
captures are never superseded; those still answer `capture_already_pending`.
"""

from __future__ import annotations

import hashlib
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlmodel import Session, select

from app.core.config import _overlay
from app.db.models import CaptureUploadSlot, InboxItem, InboxItemState, StagingLease
from app.modules.ingestion.inbox import disposal
from tests.integration.api.v1.inbox.conftest import CANONICAL_URL, capture_source

BODY = b"supersede-bytes"
OCTET = {"content-type": "application/octet-stream"}


@pytest.fixture
def staging(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setitem(_overlay, "staging_dir", tmp_path / "capture-staging")
    (tmp_path / "capture-staging").mkdir()
    return tmp_path / "capture-staging"


def _start_session(
    client: TestClient,
    headers: dict[str, str],
    *,
    request_key: str,
    file_id: str,
    on_ready: str = "review",
):
    return client.post(
        "/api/v1/inbox/capture-sessions",
        headers=headers,
        json={
            "request_key": request_key,
            "on_ready": on_ready,
            "source_url": CANONICAL_URL,
            "capture_source": capture_source(),
            "files": [{"id": file_id, "name": file_id, "file_type": "3mf"}],
        },
    )


def _upload_file(
    client: TestClient, headers: dict[str, str], item_id: int, file_id: str
) -> None:
    declared = client.post(
        f"/api/v1/inbox/{item_id}/capture-files",
        headers=headers,
        json={
            "id": file_id,
            "filename": file_id,
            "media_type": "application/octet-stream",
            "size_bytes": len(BODY),
            "sha256": hashlib.sha256(BODY).hexdigest(),
        },
    )
    assert declared.status_code == 201, declared.text
    uploaded = client.put(
        f"/api/v1/inbox/capture-upload-slots/{declared.json()['id']}",
        headers={**headers, **OCTET},
        content=BODY,
    )
    assert uploaded.status_code == 200, uploaded.text


def _state(db_session: Session, item_id: int) -> InboxItemState:
    db_session.expire_all()
    row = db_session.get(InboxItem, item_id)
    assert row is not None
    return row.state


class TestSupersedeAbandonedCapture:
    def test_new_session_dismisses_an_empty_abandoned_session(
        self, client: TestClient, db_session: Session, user_headers, staging
    ) -> None:
        headers = user_headers("supersede-empty")
        abandoned = _start_session(
            client, headers, request_key="first-attempt", file_id="a.3mf"
        )
        assert abandoned.status_code == 201, abandoned.text

        retried = _start_session(
            client, headers, request_key="second-attempt", file_id="b.3mf"
        )

        assert retried.status_code == 201, retried.text
        assert _state(db_session, abandoned.json()["item"]["id"]) == (
            InboxItemState.DISMISSED
        )

    def test_new_session_releases_the_staged_bytes_of_a_partial_transfer(
        self, client: TestClient, db_session: Session, user_headers, staging
    ) -> None:
        headers = user_headers("supersede-partial")
        abandoned = _start_session(
            client, headers, request_key="partial-attempt", file_id="a.3mf"
        )
        abandoned_id = abandoned.json()["item"]["id"]
        _upload_file(client, headers, abandoned_id, "a.3mf")

        retried = _start_session(
            client, headers, request_key="other-selection", file_id="b.3mf"
        )

        assert retried.status_code == 201, retried.text
        db_session.expire_all()
        assert (
            db_session.exec(
                select(CaptureUploadSlot).where(
                    CaptureUploadSlot.inbox_item_id == abandoned_id
                )
            ).all()
            == []
        )
        assert db_session.exec(select(StagingLease)).all() == []

    def test_upload_slots_route_replaces_an_abandoned_session(
        self, client: TestClient, db_session: Session, user_headers, staging
    ) -> None:
        headers = user_headers("supersede-manual")
        abandoned = _start_session(
            client, headers, request_key="failed-download", file_id="a.3mf"
        )

        manual = client.post(
            "/api/v1/inbox/capture-upload-slots",
            headers=headers,
            json={
                "source_url": CANONICAL_URL,
                "on_ready": "review",
                "import_again": False,
                "capture_source": capture_source(),
                "files": [
                    {
                        "id": "1234:manual.zip",
                        "filename": "manual.zip",
                        "media_type": "application/zip",
                        "size_bytes": len(BODY),
                        "sha256": hashlib.sha256(BODY).hexdigest(),
                    }
                ],
            },
        )

        assert manual.status_code == 201, manual.text
        assert _state(db_session, abandoned.json()["item"]["id"]) == (
            InboxItemState.DISMISSED
        )

    def test_replaying_the_same_request_keeps_the_capture(
        self, client: TestClient, db_session: Session, user_headers, staging
    ) -> None:
        headers = user_headers("supersede-replay")
        first = _start_session(client, headers, request_key="same", file_id="a.3mf")

        replayed = _start_session(client, headers, request_key="same", file_id="a.3mf")

        assert replayed.status_code == 201, replayed.text
        assert replayed.json()["item"]["id"] == first.json()["item"]["id"]
        assert _state(db_session, first.json()["item"]["id"]) == (
            InboxItemState.CAPTURED
        )


class TestCaptureStillPending:
    def test_refuses_while_a_capture_awaits_review(
        self, client: TestClient, db_session: Session, user_headers, staging
    ) -> None:
        headers = user_headers("pending-review")
        first = _start_session(client, headers, request_key="done", file_id="a.3mf")
        item_id = first.json()["item"]["id"]
        _upload_file(client, headers, item_id, "a.3mf")
        finalized = client.post(
            f"/api/v1/inbox/{item_id}/capture-upload-finalize", headers=headers
        )
        assert finalized.status_code == 200, finalized.text

        repeated = _start_session(client, headers, request_key="again", file_id="a.3mf")

        assert repeated.status_code == 409
        assert repeated.json()["detail"] == "capture_already_pending"
        assert _state(db_session, item_id) == InboxItemState.REVIEW

    def test_refuses_while_a_url_capture_awaits_resolution(
        self, client: TestClient, db_session: Session, user_headers, no_egress
    ) -> None:
        headers = user_headers("pending-url")
        resolving = client.post(
            "/api/v1/inbox",
            headers=headers,
            json={"url": CANONICAL_URL, "source_kind": "browser", "on_ready": "review"},
        )
        assert resolving.status_code == 202, resolving.text

        repeated = _start_session(
            client, headers, request_key="after-url", file_id="a.3mf"
        )

        assert repeated.status_code == 409
        assert repeated.json()["detail"] == "capture_already_pending"
        assert _state(db_session, resolving.json()["id"]) == InboxItemState.CAPTURED

    def test_leaves_another_users_abandoned_capture(
        self, client: TestClient, db_session: Session, user_headers, staging
    ) -> None:
        other = _start_session(
            client,
            user_headers("someone-else"),
            request_key="theirs",
            file_id="a.3mf",
        )

        mine = _start_session(
            client, user_headers("me"), request_key="mine", file_id="a.3mf"
        )

        assert mine.status_code == 201, mine.text
        assert _state(db_session, other.json()["item"]["id"]) == (
            InboxItemState.CAPTURED
        )

    def test_refuses_when_another_capture_appears_while_superseding(
        self,
        client: TestClient,
        db_session: Session,
        user_headers,
        staging,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        headers = user_headers("supersede-race")
        _start_session(client, headers, request_key="abandoned", file_id="a.3mf")
        real_dismiss = disposal.dismiss
        competitor: list[int] = []

        def dismiss_then_compete(session: Session, row: InboxItem) -> None:
            real_dismiss(session, row)
            if competitor:
                return
            # Another tab finishes its own capture of the same source in the
            # gap after the abandoned one is released.
            racing = InboxItem(
                owner_user_id=row.owner_user_id,
                source_kind=row.source_kind,
                source_url=row.source_url,
                source_identity_key=row.source_identity_key,
                source_hostname=row.source_hostname,
                state=InboxItemState.REVIEW,
            )
            session.add(racing)
            session.commit()
            assert racing.id is not None
            competitor.append(racing.id)

        monkeypatch.setattr(disposal, "dismiss", dismiss_then_compete)

        retried = _start_session(client, headers, request_key="retry", file_id="b.3mf")

        assert retried.status_code == 409
        assert retried.json()["detail"] == "capture_already_pending"
