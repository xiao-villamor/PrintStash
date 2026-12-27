"""Similarity tools forward the selected Model, cursor and run to the API."""

import pytest
from httpx import Response
from mcp.server.mcpserver import MCPServer
from mcp.types import CallToolResult

from app.bootstrap.mcp_library import register_discovery_tools


class TestSimilarityTools:
    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("tool", "arguments", "method", "path", "params"),
        [
            (
                "find_similar_models",
                {"model_id": 7},
                "GET",
                "models/7/similar",
                {"limit": 20},
            ),
            (
                "find_similar_models",
                {"model_id": 7, "cursor": "next", "limit": 3},
                "GET",
                "models/7/similar",
                {"limit": 3, "cursor": "next"},
            ),
            (
                "refresh_similar_models",
                {"model_id": 7},
                "POST",
                "models/7/similar/query",
                None,
            ),
            (
                "get_similarity_status",
                {"run_id": 12},
                "GET",
                "similarity/runs/12",
                None,
            ),
        ],
    )
    async def test_forwards_request(self, tool, arguments, method, path, params):
        calls = []

        async def request(verb, url, **kwargs):
            calls.append((verb, url, kwargs.get("params")))
            return Response(200, json={"id": 12})

        server: MCPServer[object] = MCPServer("test")
        register_discovery_tools(server, request)
        result = await server.call_tool(tool, arguments)
        assert calls == [(method, path, params)]
        assert isinstance(result, CallToolResult)
        assert result.structured_content == {"id": 12}
