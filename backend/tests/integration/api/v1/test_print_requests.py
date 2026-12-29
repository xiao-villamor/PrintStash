"""Print requests: what a visitor may leave, and who may read and decide them.

The visitor has no account, so the form is the one write an anonymous caller has.
It must be off unless the link allows it, bounded in length and number, and safe
to send twice. The visitor's status page is reached by its own token and repeats
none of the contact details.

A request holds personal data. Only the creator of the link and superusers can
tell it exists; for anyone else every route answers 404. Accepting never queues
anything: the owner's own print jobs are linked afterwards and move the status.
"""

from __future__ import annotations

from datetime import timedelta
from typing import Any
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlmodel import Session, select

from app.core.time import utcnow
from app.db.models import (
    AuditLog,
    Collection,
    CollectionRole,
    Model,
    NotificationDelivery,
    PrintJobState,
    PrintRequest,
    PrintRequestState,
    ShareLink,
    User,
)
from app.db.stored_ids import stored_id
from app.modules.sharing import print_requests
from app.modules.sharing.references import LinkReferences, ReferenceKind

TOKEN = "collection-link-token"
STATUS_FIELDS = {
    "model_name",
    "quantity",
    "material_wish",
    "status",
    "decline_message",
    "created_at",
    "retention_days",
}


def _wish(**fields: Any) -> dict[str, Any]:
    return {"request_key": str(uuid4()), "name": "Robin", "quantity": 2, **fields}


def _form(link: ShareLink, model: Model, token: str = TOKEN) -> str:
    reference = LinkReferences(stored_id(link)).seal(
        ReferenceKind.MODEL, stored_id(model)
    )
    return f"/api/v1/shared-collections/{token}/models/{reference}/requests"


def _status(client: TestClient, token: str) -> dict[str, Any]:
    response = client.get(f"/api/v1/print-request-status/{token}")
    assert response.status_code == 200, response.text
    return response.json()


@pytest.fixture
def shelf(make_collection) -> Collection:
    return make_collection("Workshop")


@pytest.fixture
def model(make_model, shelf: Collection) -> Model:
    return make_model("Hook", collection=shelf)


@pytest.fixture
def owner(make_user, grant_role, shelf: Collection) -> User:
    user = make_user("owner")
    grant_role(user, shelf, CollectionRole.EDIT)
    return user


@pytest.fixture
def link(make_collection_share_link, shelf: Collection, owner: User) -> ShareLink:
    return make_collection_share_link(shelf, owner, token=TOKEN, allow_requests=True)


@pytest.fixture
def request_row(make_print_request, link: ShareLink, model: Model) -> PrintRequest:
    return make_print_request(link, model, token="status-token")


@pytest.fixture
def accepted(make_print_request, link: ShareLink, model: Model) -> PrintRequest:
    return make_print_request(
        link, model, token="status-token", state=PrintRequestState.ACCEPTED
    )


class TestAskForAPrint:
    def test_returns_the_status_page_of_the_recorded_wish(
        self, client: TestClient, db_session: Session, link: ShareLink, model: Model
    ) -> None:
        response = client.post(
            _form(link, model),
            json=_wish(contact="robin@example.invalid", material_wish="Red PLA"),
        )

        receipt = response.json()
        assert response.status_code == 201, response.text
        assert receipt["url"] == f"/share/request/{receipt['token']}"
        row = db_session.exec(select(PrintRequest)).one()
        assert (row.requester_name, row.contact, row.quantity, row.material_wish) == (
            "Robin",
            "robin@example.invalid",
            2,
            "Red PLA",
        )
        assert _status(client, receipt["token"])["status"] == "received"

    def test_makes_one_request_of_a_double_click(
        self, client: TestClient, db_session: Session, link: ShareLink, model: Model
    ) -> None:
        wish = _wish()

        first = client.post(_form(link, model), json=wish)
        second = client.post(_form(link, model), json=wish)

        assert second.json() == first.json()
        assert len(db_session.exec(select(PrintRequest)).all()) == 1

    def test_refuses_a_used_key_for_another_wish(
        self, client: TestClient, link: ShareLink, model: Model
    ) -> None:
        wish = _wish()
        client.post(_form(link, model), json=wish)

        response = client.post(_form(link, model), json={**wish, "quantity": 3})

        assert (response.status_code, response.json()["detail"]) == (
            409,
            "print_request_key_reused",
        )

    def test_is_refused_unless_the_link_allows_requests(
        self,
        client: TestClient,
        db_session: Session,
        make_collection_share_link,
        shelf: Collection,
        owner: User,
        model: Model,
    ) -> None:
        silent = make_collection_share_link(shelf, owner, token="silent")

        response = client.post(_form(silent, model, "silent"), json=_wish())

        assert (response.status_code, response.json()["detail"]) == (
            403,
            "requests_disabled",
        )
        assert db_session.exec(select(PrintRequest)).all() == []

    def test_is_refused_for_a_model_outside_the_link(
        self, client: TestClient, link: ShareLink, make_model
    ) -> None:
        response = client.post(_form(link, make_model("Secret")), json=_wish())

        assert response.status_code == 404

    @pytest.mark.parametrize(
        "fields",
        [
            {"name": ""},
            {"name": "  \u202e "},
            {"name": "x" * 81},
            {"contact": "x" * 201},
            {"material_wish": "x" * 201},
            {"message": "x" * 1001},
            {"quantity": 0},
            {"quantity": 101},
            {"quantity": "2"},
            {"request_key": "again"},
            {"status": "ready"},
        ],
    )
    def test_refuses_a_wish_out_of_bounds(
        self,
        client: TestClient,
        db_session: Session,
        link: ShareLink,
        model: Model,
        fields: dict[str, Any],
    ) -> None:
        response = client.post(_form(link, model), json=_wish(**fields))

        assert response.status_code == 422
        assert db_session.exec(select(PrintRequest)).all() == []

    def test_caps_the_open_requests_of_a_link(
        self,
        client: TestClient,
        link: ShareLink,
        model: Model,
        make_print_request,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setattr(print_requests, "MAX_OPEN_PER_LINK", 2)
        make_print_request(link, model)
        make_print_request(link, model, state=PrintRequestState.ACCEPTED)

        response = client.post(_form(link, model), json=_wish())

        assert (response.status_code, response.json()["detail"]) == (
            409,
            "too_many_open_requests",
        )

    def test_does_not_count_closed_requests_against_the_cap(
        self,
        client: TestClient,
        link: ShareLink,
        model: Model,
        make_print_request,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setattr(print_requests, "MAX_OPEN_PER_LINK", 1)
        make_print_request(link, model, state=PrintRequestState.DECLINED)

        assert client.post(_form(link, model), json=_wish()).status_code == 201

    def test_limits_the_requests_of_a_link(
        self,
        client: TestClient,
        link: ShareLink,
        model: Model,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setattr(print_requests, "_LINK_LIMIT", 1)
        client.post(_form(link, model), json=_wish())

        response = client.post(_form(link, model), json=_wish())

        assert response.status_code == 429

    def test_limits_the_requests_of_an_address(
        self,
        client: TestClient,
        link: ShareLink,
        model: Model,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        from app.api import admission

        monkeypatch.setattr(
            admission, "admit", lambda operation, *_: operation != "print-request"
        )

        assert client.post(_form(link, model), json=_wish()).status_code == 429

    def test_keeps_personal_data_out_of_the_audit_log(
        self, client: TestClient, db_session: Session, link: ShareLink, model: Model
    ) -> None:
        client.post(_form(link, model), json=_wish(name="Personal-name"))

        logged = db_session.exec(
            select(AuditLog).where(AuditLog.resource_type == "print_requests")
        ).all()

        assert logged == []


class TestRequestNotification:
    def test_tells_a_subscribed_channel_without_personal_data(
        self,
        client: TestClient,
        db_session: Session,
        link: ShareLink,
        model: Model,
        make_notification_channel,
        make_system_config,
    ) -> None:
        make_system_config(notifications_enabled=True)
        make_notification_channel(events=["print_request_received"])

        client.post(
            _form(link, model),
            json=_wish(name="Robin-name", contact="call-me", message="note-text"),
        )

        delivery = db_session.exec(select(NotificationDelivery)).one()
        assert '"model_name": "Hook"' in delivery.context_json
        assert '"quantity": 2' in delivery.context_json
        assert "Robin-name" not in delivery.context_json
        assert "call-me" not in delivery.context_json
        assert "note-text" not in delivery.context_json

    def test_stays_silent_on_a_channel_that_did_not_ask(
        self,
        client: TestClient,
        db_session: Session,
        link: ShareLink,
        model: Model,
        make_notification_channel,
        make_system_config,
    ) -> None:
        make_system_config(notifications_enabled=True)
        make_notification_channel(events=["print_completed"])

        client.post(_form(link, model), json=_wish())

        assert db_session.exec(select(NotificationDelivery)).all() == []


class TestStatusPage:
    def test_repeats_no_contact_details(
        self, client: TestClient, link: ShareLink, model: Model, make_print_request
    ) -> None:
        make_print_request(
            link,
            model,
            token="status-token",
            requester_name="Robin-name",
            contact="call-me",
            message="note-text",
        )

        response = client.get("/api/v1/print-request-status/status-token")

        assert set(response.json()) == STATUS_FIELDS
        assert "Robin-name" not in response.text
        assert "call-me" not in response.text
        assert "note-text" not in response.text

    def test_is_not_found_for_an_unknown_token(self, client: TestClient) -> None:
        response = client.get("/api/v1/print-request-status/unknown")

        assert (response.status_code, response.json()) == (
            404,
            {"detail": "not_found"},
        )

    def test_outlives_a_revoked_link(
        self,
        client: TestClient,
        db_session: Session,
        link: ShareLink,
        request_row: PrintRequest,
    ) -> None:
        link.revoked_at = utcnow()
        db_session.add(link)
        db_session.commit()

        assert _status(client, "status-token")["status"] == "received"

    @pytest.mark.parametrize(
        ("job_state", "started", "status"),
        [
            (PrintJobState.QUEUED, False, "accepted"),
            (PrintJobState.UPLOADING, False, "accepted"),
            (PrintJobState.PRINTING, True, "printing"),
            (PrintJobState.PAUSED, True, "printing"),
            (PrintJobState.COMPLETED, True, "printing"),
            (PrintJobState.COMPLETED, False, "accepted"),
            (PrintJobState.FAILED, True, "accepted"),
            (PrintJobState.CANCELLED, True, "accepted"),
        ],
    )
    def test_follows_the_linked_job(
        self,
        client: TestClient,
        accepted: PrintRequest,
        model: Model,
        make_file,
        make_print_job,
        make_print_request_job,
        job_state: PrintJobState,
        started: bool,
        status: str,
    ) -> None:
        file = make_file(model, filename="hook.gcode")
        job = make_print_job(
            file, state=job_state, start_requested_at=utcnow() if started else None
        )
        make_print_request_job(accepted, job)

        assert _status(client, "status-token")["status"] == status


class TestWhoSeesRequests:
    def test_lists_them_for_the_creator_of_the_link(
        self, client: TestClient, owner: User, headers_for, request_row: PrintRequest
    ) -> None:
        body = client.get("/api/v1/print-requests", headers=headers_for(owner)).json()

        (item,) = body["items"]
        assert (item["id"], item["requester_name"], item["collection_name"]) == (
            request_row.id,
            "Robin",
            "Workshop",
        )
        assert item["model_id"] == request_row.model_id

    def test_lists_them_for_a_superuser(
        self, client: TestClient, user_headers, request_row: PrintRequest
    ) -> None:
        headers = user_headers("root", is_superuser=True)

        body = client.get("/api/v1/print-requests", headers=headers).json()

        assert [item["id"] for item in body["items"]] == [request_row.id]

    def test_hides_them_from_another_admin_of_the_collection(
        self,
        client: TestClient,
        make_user,
        grant_role,
        headers_for,
        shelf: Collection,
        request_row: PrintRequest,
    ) -> None:
        other = make_user("other")
        grant_role(other, shelf, CollectionRole.ADMIN)
        headers = headers_for(other)

        listed = client.get("/api/v1/print-requests", headers=headers).json()
        summary = client.get("/api/v1/print-requests/summary", headers=headers).json()

        assert listed["items"] == []
        assert summary == {"visible": False, "open": 0}

    @pytest.mark.parametrize(
        ("method", "action", "body"),
        [
            ("GET", "", None),
            ("POST", "/accept", None),
            ("POST", "/decline", {}),
            ("POST", "/ready", None),
            ("POST", "/jobs", {"job_ids": [1]}),
        ],
    )
    def test_answers_another_member_with_not_found(
        self,
        client: TestClient,
        db_session: Session,
        user_headers,
        request_row: PrintRequest,
        method: str,
        action: str,
        body: dict[str, Any] | None,
    ) -> None:
        response = client.request(
            method,
            f"/api/v1/print-requests/{request_row.id}{action}",
            json=body,
            headers=user_headers("other"),
        )

        assert (response.status_code, response.json()["detail"]) == (
            404,
            "print_request_not_found",
        )
        db_session.refresh(request_row)
        assert request_row.state is PrintRequestState.RECEIVED

    def test_needs_a_login(self, client: TestClient, request_row) -> None:
        assert client.get("/api/v1/print-requests").status_code == 401

    def test_keeps_a_request_whose_model_is_gone(
        self,
        client: TestClient,
        db_session: Session,
        owner: User,
        headers_for,
        model: Model,
        request_row: PrintRequest,
    ) -> None:
        db_session.delete(model)
        db_session.commit()

        item = client.get(
            f"/api/v1/print-requests/{request_row.id}", headers=headers_for(owner)
        ).json()

        assert (item["model_id"], item["model_name"]) == (None, "Hook")


class TestRequestSummary:
    def test_counts_open_requests(
        self,
        client: TestClient,
        owner: User,
        headers_for,
        link: ShareLink,
        model: Model,
        make_print_request,
    ) -> None:
        make_print_request(link, model)
        make_print_request(link, model, state=PrintRequestState.ACCEPTED)
        make_print_request(link, model, state=PrintRequestState.READY)

        response = client.get(
            "/api/v1/print-requests/summary", headers=headers_for(owner)
        )

        assert response.json() == {"visible": True, "open": 2}

    def test_shows_the_page_once_a_link_accepts_requests(
        self, client: TestClient, owner: User, headers_for, link: ShareLink
    ) -> None:
        response = client.get(
            "/api/v1/print-requests/summary", headers=headers_for(owner)
        )

        assert response.json() == {"visible": True, "open": 0}

    @pytest.mark.parametrize(
        "options",
        [
            {"allow_requests": False},
            {"allow_requests": True, "revoked": True},
            {"allow_requests": True, "expired": True},
        ],
    )
    def test_hides_the_page_when_nothing_accepts_requests(
        self,
        client: TestClient,
        make_collection_share_link,
        shelf: Collection,
        owner: User,
        headers_for,
        options: dict[str, bool],
    ) -> None:
        make_collection_share_link(shelf, owner, **options)

        response = client.get(
            "/api/v1/print-requests/summary", headers=headers_for(owner)
        )

        assert response.json() == {"visible": False, "open": 0}


class TestListRequests:
    @pytest.mark.parametrize(
        "status", ["received", "accepted", "printing", "ready", "declined"]
    )
    def test_filters_by_status(
        self,
        client: TestClient,
        owner: User,
        headers_for,
        link: ShareLink,
        model: Model,
        make_file,
        make_print_job,
        make_print_request,
        make_print_request_job,
        status: str,
    ) -> None:
        make_print_request(link, model)
        make_print_request(link, model, state=PrintRequestState.ACCEPTED)
        make_print_request(link, model, state=PrintRequestState.READY)
        make_print_request(link, model, state=PrintRequestState.DECLINED)
        printing = make_print_request(link, model, state=PrintRequestState.ACCEPTED)
        file = make_file(model, filename="hook.gcode")
        make_print_request_job(
            printing, make_print_job(file, state=PrintJobState.PRINTING)
        )

        body = client.get(
            f"/api/v1/print-requests?status={status}", headers=headers_for(owner)
        ).json()

        assert [item["status"] for item in body["items"]] == [status]

    def test_pages_from_newest_to_oldest(
        self,
        client: TestClient,
        owner: User,
        headers_for,
        link: ShareLink,
        model: Model,
        make_print_request,
    ) -> None:
        oldest = make_print_request(link, model)
        newest = make_print_request(link, model)
        headers = headers_for(owner)

        page = client.get("/api/v1/print-requests?limit=1", headers=headers).json()
        rest = client.get(
            f"/api/v1/print-requests?before_id={page['next_before_id']}",
            headers=headers,
        ).json()

        assert [item["id"] for item in page["items"]] == [newest.id]
        assert [item["id"] for item in rest["items"]] == [oldest.id]
        assert rest["next_before_id"] is None


class TestDecideRequest:
    def test_accepts_without_queueing_anything(
        self,
        client: TestClient,
        owner: User,
        headers_for,
        request_row: PrintRequest,
    ) -> None:
        body = client.post(
            f"/api/v1/print-requests/{request_row.id}/accept",
            headers=headers_for(owner),
        ).json()

        assert (body["status"], body["jobs"]) == ("accepted", [])
        assert _status(client, "status-token")["status"] == "accepted"

    def test_declines_with_a_message_the_visitor_reads(
        self,
        client: TestClient,
        owner: User,
        headers_for,
        request_row: PrintRequest,
    ) -> None:
        client.post(
            f"/api/v1/print-requests/{request_row.id}/decline",
            json={"message": "Out of red."},
            headers=headers_for(owner),
        )

        seen = _status(client, "status-token")
        assert (seen["status"], seen["decline_message"]) == ("declined", "Out of red.")

    def test_marks_an_accepted_request_ready(
        self, client: TestClient, owner: User, headers_for, accepted: PrintRequest
    ) -> None:
        body = client.post(
            f"/api/v1/print-requests/{accepted.id}/ready", headers=headers_for(owner)
        ).json()

        assert body["status"] == "ready"
        assert body["closed_at"] is not None

    @pytest.mark.parametrize(
        ("state", "action"),
        [
            (PrintRequestState.ACCEPTED, "accept"),
            (PrintRequestState.DECLINED, "accept"),
            (PrintRequestState.RECEIVED, "ready"),
            (PrintRequestState.READY, "decline"),
        ],
    )
    def test_refuses_a_step_the_state_does_not_allow(
        self,
        client: TestClient,
        db_session: Session,
        owner: User,
        headers_for,
        link: ShareLink,
        model: Model,
        make_print_request,
        state: PrintRequestState,
        action: str,
    ) -> None:
        row = make_print_request(link, model, state=state)

        response = client.post(
            f"/api/v1/print-requests/{row.id}/{action}",
            json={},
            headers=headers_for(owner),
        )

        assert (response.status_code, response.json()["detail"]) == (
            409,
            "print_request_already_decided",
        )
        db_session.refresh(row)
        assert row.state is state


class TestLinkJobs:
    def test_links_the_jobs_made_for_the_request(
        self,
        client: TestClient,
        owner: User,
        headers_for,
        accepted: PrintRequest,
        model: Model,
        make_file,
        make_print_job,
    ) -> None:
        file = make_file(model, filename="hook.gcode")
        jobs = [make_print_job(file, requested_by=owner.id).id for _ in range(2)]

        body = client.post(
            f"/api/v1/print-requests/{accepted.id}/jobs",
            json={"job_ids": jobs},
            headers=headers_for(owner),
        ).json()

        assert body["jobs"] == [{"id": job, "state": "queued"} for job in jobs]

    def test_can_be_repeated(
        self,
        client: TestClient,
        owner: User,
        headers_for,
        accepted: PrintRequest,
        model: Model,
        make_file,
        make_print_job,
        make_print_request_job,
    ) -> None:
        job = make_print_job(make_file(model, filename="hook.gcode"))
        make_print_request_job(accepted, job)

        response = client.post(
            f"/api/v1/print-requests/{accepted.id}/jobs",
            json={"job_ids": [job.id]},
            headers=headers_for(owner),
        )

        assert response.status_code == 200
        assert len(response.json()["jobs"]) == 1

    def test_refuses_a_job_of_another_model(
        self,
        client: TestClient,
        owner: User,
        headers_for,
        accepted: PrintRequest,
        make_model,
        make_file,
        make_print_job,
    ) -> None:
        job = make_print_job(make_file(make_model("Other"), filename="x.gcode"))

        response = client.post(
            f"/api/v1/print-requests/{accepted.id}/jobs",
            json={"job_ids": [job.id]},
            headers=headers_for(owner),
        )

        assert (response.status_code, response.json()["detail"]) == (
            400,
            "print_job_not_for_request",
        )

    def test_refuses_the_job_of_another_member(
        self,
        client: TestClient,
        owner: User,
        make_user,
        headers_for,
        accepted: PrintRequest,
        model: Model,
        make_file,
        make_print_job,
    ) -> None:
        job = make_print_job(
            make_file(model, filename="hook.gcode"), requested_by=make_user("other").id
        )

        response = client.post(
            f"/api/v1/print-requests/{accepted.id}/jobs",
            json={"job_ids": [job.id]},
            headers=headers_for(owner),
        )

        assert response.status_code == 400

    def test_refuses_a_job_older_than_the_decision(
        self,
        client: TestClient,
        owner: User,
        headers_for,
        accepted: PrintRequest,
        model: Model,
        make_file,
        make_print_job,
    ) -> None:
        job = make_print_job(
            make_file(model, filename="hook.gcode"),
            created_at=utcnow() - timedelta(days=1),
        )

        response = client.post(
            f"/api/v1/print-requests/{accepted.id}/jobs",
            json={"job_ids": [job.id]},
            headers=headers_for(owner),
        )

        assert response.status_code == 400

    def test_refuses_a_job_of_another_request(
        self,
        client: TestClient,
        owner: User,
        headers_for,
        link: ShareLink,
        accepted: PrintRequest,
        model: Model,
        make_file,
        make_print_job,
        make_print_request,
        make_print_request_job,
    ) -> None:
        job = make_print_job(make_file(model, filename="hook.gcode"))
        other = make_print_request(link, model, state=PrintRequestState.ACCEPTED)
        make_print_request_job(other, job)

        response = client.post(
            f"/api/v1/print-requests/{accepted.id}/jobs",
            json={"job_ids": [job.id]},
            headers=headers_for(owner),
        )

        assert (response.status_code, response.json()["detail"]) == (
            409,
            "print_job_already_linked",
        )

    def test_refuses_an_undecided_request(
        self, client: TestClient, owner: User, headers_for, request_row: PrintRequest
    ) -> None:
        response = client.post(
            f"/api/v1/print-requests/{request_row.id}/jobs",
            json={"job_ids": [1]},
            headers=headers_for(owner),
        )

        assert (response.status_code, response.json()["detail"]) == (
            409,
            "print_request_not_accepted",
        )
