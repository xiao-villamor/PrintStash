"""A Spoolman address no request can use, through the configuration routes.

The address is typed by an administrator. A malformed one must be refused
before it is stored, and an installation that stored one in an earlier release
must still be able to open the settings and correct it.
"""

from __future__ import annotations

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import app.modules.printing.spoolman as spoolman_mod
from tests.factories import build_system_config

SPOOLMAN = "/api/v1/spoolman"
MALFORMED = ["http://spoolman.local:79l2", "http://spoolman.local:79120"]


@pytest.fixture
def api(app: FastAPI, monkeypatch: pytest.MonkeyPatch) -> TestClient:
    def answer(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"version": "0.22.1"})

    monkeypatch.setattr(
        spoolman_mod,
        "get_http_client",
        lambda: httpx.AsyncClient(transport=httpx.MockTransport(answer)),
    )
    return TestClient(app, raise_server_exceptions=False)


@pytest.mark.parametrize("address", MALFORMED)
class TestMalformedAddress:
    def test_saving_it_is_refused_and_stores_nothing(
        self, api: TestClient, auth_headers, db_session, address: str
    ) -> None:
        refused = api.put(
            SPOOLMAN,
            json={"base_url": address, "api_key": "new", "enabled": True},
            headers=auth_headers,
        )

        assert refused.status_code == 400, refused.text
        assert refused.json()["detail"] == {
            "code": "spoolman_unavailable",
            "reason": "transport",
            "http_status": None,
        }
        stored = api.get(SPOOLMAN, headers=auth_headers).json()
        assert (stored["base_url"], stored["has_api_key"], stored["enabled"]) == (
            None,
            False,
            False,
        )

    def test_testing_it_reports_a_failed_connection(
        self, api: TestClient, auth_headers, address: str
    ) -> None:
        tested = api.post(
            SPOOLMAN + "/test", json={"base_url": address}, headers=auth_headers
        )

        assert tested.status_code == 200, tested.text
        assert (tested.json()["connected"], tested.json()["error"]) == (
            False,
            "transport",
        )

    def test_one_already_stored_can_be_read_and_corrected(
        self, api: TestClient, auth_headers, db_session, address: str
    ) -> None:
        build_system_config(
            db_session, spoolman_base_url=address, spoolman_enabled=True
        )

        read = api.get(SPOOLMAN, headers=auth_headers)
        corrected = api.put(
            SPOOLMAN,
            json={"base_url": "http://spoolman.local:7912"},
            headers=auth_headers,
        )

        assert read.status_code == 200, read.text
        assert (read.json()["base_url"], read.json()["error"]) == (address, "transport")
        assert corrected.status_code == 200, corrected.text
        assert corrected.json()["connected"] is True
