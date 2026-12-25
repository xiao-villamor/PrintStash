"""Administrators let assistants connect, or turn them off, from Settings.

The stored choice wins over VAULT_MCP_PUBLIC_URL and applies at once. Turning
assistants off keeps the address, so turning them on again needs no typing.
"""

from __future__ import annotations

from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient
from sqlmodel import Session

from app.core.config import ConfigResolver, FrozenSettings, _overlay, settings
from app.core.security import DelegatedMCPIdentity, delegated_mcp_identity
from app.db.models import SystemConfig
from app.modules.administration import mcp_access
from app.modules.administration.runtime_config import apply_overlay
from app.modules.identity.auth import create_access_token
from tests.factories import build_user

_URL = "/api/v1/config/mcp/access"
_MCP = "https://vault.example.test/mcp"
_ENVIRONMENT = "https://from-environment.example.test/mcp"


@pytest.fixture(autouse=True)
def restored_overlay() -> Iterator[None]:
    previous = dict(_overlay)
    _overlay.pop("mcp_public_url", None)
    yield
    _overlay.clear()
    _overlay.update(previous)


@pytest.fixture
def environment_address(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        mcp_access,
        "settings",
        ConfigResolver(FrozenSettings(mcp_public_url=_ENVIRONMENT)),
    )


def _put(client: TestClient, headers: dict[str, str], body: dict[str, object]):
    etag = client.get(_URL, headers=headers).headers["ETag"]
    return client.put(_URL, json=body, headers={**headers, "If-Match": etag})


def _choice(response) -> tuple[bool, str | None]:
    body = response.json()
    return body["enabled"], body["address"]


class TestMcpAccess:
    def test_is_off_without_an_address_by_default(
        self, client: TestClient, auth_headers: dict[str, str]
    ) -> None:
        response = client.get(_URL, headers=auth_headers)

        assert _choice(response) == (False, None)
        assert response.headers["ETag"].startswith('"vault-config-e')

    def test_turning_on_publishes_the_mcp_url_to_every_member(
        self, client: TestClient, auth_headers: dict[str, str]
    ) -> None:
        response = _put(
            client,
            auth_headers,
            {"enabled": True, "address": "https://vault.example.test"},
        )

        assert response.status_code == 200
        assert _choice(response) == (True, _MCP)
        connection = client.get("/api/v1/config/mcp", headers=auth_headers)
        assert connection.json() == {"url": _MCP}

    def test_turning_off_keeps_the_address(
        self, client: TestClient, auth_headers: dict[str, str]
    ) -> None:
        _put(client, auth_headers, {"enabled": True, "address": _MCP})

        response = _put(client, auth_headers, {"enabled": False})

        assert _choice(response) == (False, _MCP)
        assert settings.mcp_public_url == ""

    @pytest.mark.usefixtures("environment_address")
    def test_reports_the_environment_address_until_someone_chooses(
        self, client: TestClient, auth_headers: dict[str, str]
    ) -> None:
        response = client.get(_URL, headers=auth_headers)

        assert _choice(response) == (True, _ENVIRONMENT)

    @pytest.mark.usefixtures("environment_address")
    def test_turning_off_wins_over_the_environment(
        self, client: TestClient, auth_headers: dict[str, str]
    ) -> None:
        response = _put(client, auth_headers, {"enabled": False})

        assert _choice(response) == (False, _ENVIRONMENT)

    def test_a_restart_keeps_the_choice(
        self, client: TestClient, auth_headers: dict[str, str], db_session: Session
    ) -> None:
        _put(client, auth_headers, {"enabled": True, "address": _MCP})
        _overlay.pop("mcp_public_url")

        apply_overlay(db_session)

        assert settings.mcp_public_url == _MCP

    def test_refuses_an_address_without_https(
        self, client: TestClient, auth_headers: dict[str, str], db_session: Session
    ) -> None:
        response = _put(
            client,
            auth_headers,
            {"enabled": True, "address": "http://vault.example.test"},
        )

        assert response.status_code == 422
        assert response.json()["detail"] == "mcp_address_invalid"
        config = db_session.get(SystemConfig, 1)
        assert config is None or config.mcp_enabled is None

    @pytest.mark.parametrize(
        "body",
        [{"enabled": True}, {"enabled": True, "address": ""}, {"address": _MCP}, {}],
    )
    def test_refuses_an_incomplete_choice(
        self, client: TestClient, auth_headers: dict[str, str], body: dict[str, object]
    ) -> None:
        assert _put(client, auth_headers, body).status_code == 422

    def test_a_stale_page_cannot_turn_assistants_back_on(
        self, client: TestClient, auth_headers: dict[str, str]
    ) -> None:
        stale = client.get(_URL, headers=auth_headers).headers["ETag"]
        _put(client, auth_headers, {"enabled": False})

        response = client.put(
            _URL,
            json={"enabled": True, "address": _MCP},
            headers={**auth_headers, "If-Match": stale},
        )

        assert response.status_code == 412
        assert _choice(client.get(_URL, headers=auth_headers)) == (False, None)

    def test_requires_authentication(self, client: TestClient) -> None:
        assert client.get(_URL).status_code == 401

    @pytest.mark.parametrize("method", ["GET", "PUT"])
    def test_is_for_administrators_only(
        self, client: TestClient, db_session: Session, method: str
    ) -> None:
        member = build_user(db_session, "mcp-access-member")
        token = create_access_token(member.id, member.username, scope="admin")

        response = client.request(
            method,
            _URL,
            json={"enabled": False},
            headers={"Authorization": f"Bearer {token}"},
        )

        assert response.status_code == 403

    def test_an_administrator_assistant_cannot_change_it(
        self, client: TestClient, db_session: Session
    ) -> None:
        owner = build_user(db_session, "mcp-access-owner", superuser=True)
        assert owner.id is not None
        context = delegated_mcp_identity.set(
            DelegatedMCPIdentity(
                owner.id, owner.auth_version, 2**31, frozenset(), administration=True
            )
        )
        try:
            response = client.put(_URL, json={"enabled": False})
        finally:
            delegated_mcp_identity.reset(context)

        assert response.status_code == 403
        assert response.json()["detail"] == "mcp_permission_denied"
