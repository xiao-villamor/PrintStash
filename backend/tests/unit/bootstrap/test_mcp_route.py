"""The MCP route claims every path its server answers, and no other."""

import pytest
from fastapi import FastAPI
from starlette.routing import Match

from app.bootstrap.mcp import MCPSettings, build_remote_mcp
from app.bootstrap.mcp_route import MCP_PATHS, RemoteMcpRoute
from app.core.config import _overlay
from app.modules.identity.mcp_oauth import CONSENT_PATH

RESOURCE = "https://vault.example.test/mcp"


def _match(path: str, *, kind: str = "http") -> Match:
    match, _scope = RemoteMcpRoute(FastAPI()).matches({"type": kind, "path": path})
    return match


class TestRemoteMcpRoute:
    def test_claims_every_path_the_server_answers(self):
        served = {
            getattr(route, "path", None)
            for route in build_remote_mcp(FastAPI(), MCPSettings(RESOURCE)).routes
        }

        assert served == {*MCP_PATHS, f"{CONSENT_PATH}/{{nonce}}"}

    @pytest.mark.parametrize("path", [*sorted(MCP_PATHS), f"{CONSENT_PATH}/abc"])
    def test_matches_while_assistants_are_allowed(self, monkeypatch, path: str):
        monkeypatch.setitem(_overlay, "mcp_public_url", RESOURCE)

        assert _match(path) is Match.FULL

    @pytest.mark.parametrize("path", [*sorted(MCP_PATHS), f"{CONSENT_PATH}/abc"])
    def test_matches_nothing_while_assistants_are_off(self, monkeypatch, path: str):
        monkeypatch.setitem(_overlay, "mcp_public_url", "")

        assert _match(path) is Match.NONE

    def test_leaves_other_paths_to_the_api(self, monkeypatch):
        monkeypatch.setitem(_overlay, "mcp_public_url", RESOURCE)

        assert _match("/api/v1/models") is Match.NONE

    def test_leaves_websockets_to_the_api(self, monkeypatch):
        monkeypatch.setitem(_overlay, "mcp_public_url", RESOURCE)

        assert _match("/mcp", kind="websocket") is Match.NONE

    @pytest.mark.asyncio
    async def test_startup_refuses_an_invalid_environment_address(self, monkeypatch):
        monkeypatch.setitem(_overlay, "mcp_public_url", "http://vault.example.test")

        with pytest.raises(RuntimeError, match="VAULT_MCP_PUBLIC_URL"):
            async with RemoteMcpRoute(FastAPI()).run():
                pass
