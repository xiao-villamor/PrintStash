"""A key obtained from OctoPrint is used by its owner, at its address, and never shown."""

from __future__ import annotations

import pytest
from sqlmodel import select

from app.db.models import OctoPrintKeyRequest, Printer

URL = "/api/v1/octoprint-key-requests"
OCTOPI = "http://192.168.1.41:5000"


@pytest.fixture
def owner(make_user):
    return make_user("owner", superuser=True)


@pytest.fixture
def owner_headers(owner, headers_for):
    return headers_for(owner, scope="admin")


def draft(request_id: str, **changes: object) -> dict[str, object]:
    return {
        "name": "Shelf",
        "provider": "octoprint",
        "octoprint_url": OCTOPI,
        "octoprint_key_request": request_id,
    } | changes


class TestAccess:
    @pytest.mark.parametrize(
        ("method", "path", "body"),
        [
            pytest.param("POST", "/support", {"address": OCTOPI}, id="support"),
            pytest.param("POST", "", {"address": OCTOPI}, id="ask"),
            pytest.param("POST", "/{id}/wait", None, id="wait"),
            pytest.param("DELETE", "/{id}", None, id="forget"),
        ],
    )
    def test_refuses_somebody_who_is_not_an_administrator(
        self,
        client,
        db_session,
        make_user,
        headers_for,
        make_octoprint_key_request,
        method,
        path,
        body,
    ):
        operator = make_user("operator")
        request = make_octoprint_key_request(operator, allowed=True)
        url = URL + path.format(id=request.id)

        refused = client.request(method, url, json=body, headers=headers_for(operator))
        anonymous = client.request(method, url, json=body)

        assert (refused.status_code, anonymous.status_code) == (403, 401)
        assert len(db_session.exec(select(OctoPrintKeyRequest)).all()) == 1

    @pytest.mark.parametrize(
        ("method", "path"),
        [
            pytest.param("POST", "/{id}/wait", id="wait"),
            pytest.param("DELETE", "/{id}", id="forget"),
        ],
    )
    def test_hides_the_request_of_another_administrator(
        self,
        client,
        db_session,
        auth_headers,
        owner,
        make_octoprint_key_request,
        method,
        path,
    ):
        request = make_octoprint_key_request(owner, allowed=True)

        answer = client.request(
            method, URL + path.format(id=request.id), headers=auth_headers
        )

        assert answer.status_code == 404
        assert answer.json()["detail"] == "octoprint_key_request_not_found"
        assert len(db_session.exec(select(OctoPrintKeyRequest)).all()) == 1


class TestAddress:
    @pytest.mark.parametrize(
        "address",
        [
            pytest.param("ftp://192.168.1.41", id="other-scheme"),
            pytest.param("192.168.1.41", id="no-scheme"),
            pytest.param("http://", id="no-host"),
            pytest.param("http://admin:pw@192.168.1.41", id="credentials"),
            pytest.param("http://192.168.1.41/?next=x", id="query"),
            pytest.param("http://192.168.1.41/#x", id="fragment"),
            pytest.param("http://" + "a" * 512, id="too-long"),
        ],
    )
    @pytest.mark.parametrize("path", ["", "/support"])
    def test_refuses_what_is_not_an_octoprint_address(
        self, client, auth_headers, path, address
    ):
        answer = client.post(
            URL + path, json={"address": address}, headers=auth_headers
        )

        assert answer.status_code == 422


class TestWaitForKey:
    def test_tells_that_a_key_arrived_without_showing_it(
        self, client, owner, owner_headers, make_octoprint_key_request
    ):
        request = make_octoprint_key_request(owner, allowed=True)

        answer = client.post(f"{URL}/{request.id}/wait", headers=owner_headers)

        assert answer.json() == {"state": "allowed"}


class TestUseKey:
    def test_saves_the_printer_with_the_key(
        self, client, db_session, owner, owner_headers, make_octoprint_key_request
    ):
        request = make_octoprint_key_request(owner, OCTOPI, allowed=True)
        key = request.api_key

        added = client.post(
            "/api/v1/printers",
            json=draft(request.id, octoprint_url=f"{OCTOPI}/"),
            headers=owner_headers,
        )

        assert added.status_code == 201, added.text
        assert key not in added.text
        assert db_session.exec(select(Printer)).one().octoprint_api_key == key
        assert db_session.exec(select(OctoPrintKeyRequest)).all() == []

    @pytest.mark.parametrize("path", ["", "/connection-test"])
    @pytest.mark.parametrize(
        ("state", "address"),
        [
            pytest.param({"allowed": True}, "http://192.168.1.66:5000", id="moved"),
            pytest.param({"allowed": True, "expired": True}, OCTOPI, id="expired"),
            pytest.param({}, OCTOPI, id="undecided"),
        ],
    )
    def test_refuses_a_key_it_may_not_use(
        self,
        client,
        db_session,
        owner,
        owner_headers,
        make_octoprint_key_request,
        path,
        state,
        address,
    ):
        request = make_octoprint_key_request(owner, OCTOPI, **state)

        refused = client.post(
            f"/api/v1/printers{path}",
            json=draft(request.id, octoprint_url=address),
            headers=owner_headers,
        )

        assert refused.status_code == 409
        assert refused.json()["detail"] == "octoprint_key_request_unusable"
        assert db_session.exec(select(Printer)).all() == []

    @pytest.mark.parametrize("path", ["", "/connection-test"])
    def test_refuses_the_key_of_another_administrator(
        self,
        client,
        db_session,
        auth_headers,
        owner,
        make_octoprint_key_request,
        path,
    ):
        request = make_octoprint_key_request(owner, OCTOPI, allowed=True)

        refused = client.post(
            f"/api/v1/printers{path}", json=draft(request.id), headers=auth_headers
        )

        assert refused.status_code == 404
        assert db_session.exec(select(Printer)).all() == []

    @pytest.mark.parametrize(
        "changes",
        [
            pytest.param({"octoprint_api_key": "typed"}, id="typed-key-too"),
            pytest.param(
                {"provider": "moonraker", "moonraker_url": "http://192.168.1.40:7125"},
                id="another-provider",
            ),
        ],
    )
    def test_refuses_a_request_that_does_not_apply(self, client, auth_headers, changes):
        refused = client.post(
            "/api/v1/printers", json=draft("any", **changes), headers=auth_headers
        )

        assert refused.status_code == 422
        assert refused.json()["errors"] == [{"type": "value_error", "loc": ["body"]}]


class TestForgetKey:
    def test_removes_the_request(
        self, client, db_session, owner, owner_headers, make_octoprint_key_request
    ):
        request = make_octoprint_key_request(owner, allowed=True)

        gone = client.delete(f"{URL}/{request.id}", headers=owner_headers)

        assert gone.status_code == 204
        assert db_session.exec(select(OctoPrintKeyRequest)).all() == []
