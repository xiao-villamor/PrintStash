"""Remote MCP is opt-in and advertises the configured HTTPS resource."""

import pytest

from app.bootstrap.mcp import MCPSettings
from app.core.config import _overlay


class TestMCPSettings:
    def test_is_disabled_without_a_public_url(self, monkeypatch):
        monkeypatch.setitem(_overlay, "mcp_public_url", "")

        assert MCPSettings.load() is None

    @pytest.mark.parametrize(
        "url", ["http://vault.example.test/mcp", "https://vault.example.test/api"]
    )
    def test_rejects_an_invalid_public_url(self, monkeypatch, url):
        monkeypatch.setitem(_overlay, "mcp_public_url", url)

        with pytest.raises(RuntimeError, match="HTTPS URL ending in /mcp"):
            MCPSettings.load()

    def test_derives_issuer_from_the_public_resource(self, monkeypatch):
        resource = "https://vault.example.test:8443/mcp"
        monkeypatch.setitem(_overlay, "mcp_public_url", resource)

        config = MCPSettings.load()

        assert config.resource == resource
        assert config.issuer == "https://vault.example.test:8443"
