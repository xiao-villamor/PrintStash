"""No operation answers an integer past 64 bits with a server error.

The operations come from the OpenAPI document of the composed application, so a
route added later is swept without being listed here.
"""

from collections.abc import Iterator

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlmodel import Session

from app.db.session import get_session
from app.modules.administration import runtime_config
from tests._integer_requests import IntegerRequest, integer_requests
from tests.factories.printers import (
    build_printer_maintenance_log,
    build_printer_maintenance_window,
)
from tests.factories.scenarios import a_printer_with_a_queue

_PAST_INTEGER = 2**63
_PAST_EVERY_INTEGER_TYPE = 2**200


@pytest.fixture
def http(app: FastAPI) -> TestClient:
    """A client that receives a failure as the operator does, as a response."""
    return TestClient(app, raise_server_exceptions=False)


@pytest.fixture
def populated(db_session: Session, monkeypatch: pytest.MonkeyPatch) -> None:
    """Rows and features that let a request get past its first lookup."""
    printer, _ = a_printer_with_a_queue(db_session)
    build_printer_maintenance_log(db_session, printer)
    build_printer_maintenance_window(db_session, printer)
    monkeypatch.setattr(runtime_config, "external_libraries_enabled", lambda _: True)


def _send(
    http: TestClient, request: IntegerRequest, headers: dict[str, str]
) -> tuple[int, str]:
    response = http.request(
        request.method,
        request.url,
        params=request.params,
        headers={**request.headers, **headers},
        **request.content,
    )
    return response.status_code, response.text[:200]


class TestIntegersPastTheColumn:
    @pytest.mark.parametrize("value", [_PAST_INTEGER, _PAST_EVERY_INTEGER_TYPE])
    @pytest.mark.usefixtures("populated")
    def test_no_operation_fails_on_one(self, app, http, auth_headers, value):
        answers = {
            str(request): _send(http, request, auth_headers)
            for request in integer_requests(app.openapi(), value)
        }

        assert {k: v for k, v in answers.items() if v[0] == 500} == {}

    @pytest.mark.usefixtures("populated")
    def test_no_operation_accepts_one_as_an_identifier(self, app, http, auth_headers):
        answers = {
            str(request): _send(http, request, auth_headers)
            for request in integer_requests(app.openapi(), _PAST_INTEGER)
            if request.place[0] == "path"
        }

        assert {k: v for k, v in answers.items() if not 400 <= v[0] < 500} == {}
        out_of_range = [status for status, _ in answers.values() if status == 422]
        assert len(out_of_range) > len(answers) / 2

    def test_names_the_reason(self, http, auth_headers):
        response = http.get(f"/api/v1/models/{_PAST_INTEGER}", headers=auth_headers)

        assert response.json() == {"detail": "integer_out_of_range"}

    def test_the_largest_integer_is_an_ordinary_identifier(self, http, auth_headers):
        response = http.get(f"/api/v1/models/{_PAST_INTEGER - 1}", headers=auth_headers)

        assert response.status_code == 404, response.text

    def test_a_refused_write_stores_nothing(self, http, auth_headers):
        response = http.post(
            "/api/v1/collections",
            json={"name": "Shelf", "parent_id": _PAST_INTEGER},
            headers=auth_headers,
        )

        assert response.status_code == 422, response.text
        assert http.get("/api/v1/collections", headers=auth_headers).json() == []

    def test_another_overflow_is_still_a_server_error(self, app, http, auth_headers):
        def overflowing_session() -> Iterator[Session]:
            raise OverflowError("cannot convert float infinity to integer")
            yield

        app.dependency_overrides[get_session] = overflowing_session
        try:
            response = http.get("/api/v1/models/1", headers=auth_headers)
        finally:
            app.dependency_overrides.pop(get_session)

        assert response.status_code == 500
