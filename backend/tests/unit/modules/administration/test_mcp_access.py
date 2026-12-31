"""A PrintStash address becomes the one MCP URL assistants authorize against."""

import pytest

from app.core.errors import ErrorKind, OperationError
from app.modules.administration.mcp_access import mcp_resource


class TestMcpResource:
    @pytest.mark.parametrize(
        "address",
        [
            "https://vault.example.test",
            "https://vault.example.test/",
            "https://vault.example.test/mcp",
            "https://vault.example.test/mcp/",
            "  HTTPS://Vault.Example.test:443/mcp  ",
        ],
    )
    def test_accepts_the_address_with_or_without_the_mcp_path(self, address: str):
        assert mcp_resource(address) == "https://vault.example.test/mcp"

    def test_keeps_a_custom_port(self):
        assert (
            mcp_resource("https://192.168.1.20:8443") == "https://192.168.1.20:8443/mcp"
        )

    @pytest.mark.parametrize(
        "address",
        [
            "http://vault.example.test",
            "vault.example.test",
            "https://",
            "https://user@vault.example.test",
            "https://vault.example.test/files",
            "https://vault.example.test?next=/mcp",
            "https://vault.example.test#mcp",
            "https://vault.example.test:port",
            "https://bóveda.example.test",
        ],
    )
    def test_refuses_an_address_assistants_cannot_use(self, address: str):
        with pytest.raises(OperationError) as refused:
            mcp_resource(address)

        assert refused.value.code == "mcp_address_invalid"
        assert refused.value.kind is ErrorKind.UNPROCESSABLE
