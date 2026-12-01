"""Drive the local MCP protocol through the real PrintStash API and upload pipeline."""

import importlib.util
from pathlib import Path
from types import ModuleType

import httpx
import pytest
import pytest_asyncio
from mcp import ClientSession
from mcp.shared.memory import create_connected_server_and_client_session
from mcp.types import TextContent

from tests.e2e._jobs import settle
from tests.factories.geometry import tetrahedron
from tests.paths import REPO_ROOT

pytestmark = pytest.mark.asyncio


@pytest.fixture
def mcp_script() -> ModuleType:
    spec = importlib.util.spec_from_file_location(
        "printstash_mcp", REPO_ROOT / "scripts" / "printstash_mcp.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def export_dir(tmp_path: Path) -> Path:
    folder = tmp_path / "exports"
    folder.mkdir()
    mesh = tetrahedron().export(file_type="stl")
    assert isinstance(mesh, bytes)
    (folder / "bracket.stl").write_bytes(mesh)
    return folder


@pytest_asyncio.fixture
async def mcp_session(api, superuser_headers, mcp_script, export_dir):
    key = await api.post(
        "/api/v1/auth/api-keys",
        headers=superuser_headers,
        json={"name": "MCP test", "access": "library_write"},
    )
    assert key.status_code == 200, key.text
    connector = mcp_script.PrintStashClient(api, None, key.json()["api_key"])
    server = mcp_script.build_server(connector, export_dir)
    return create_connected_server_and_client_session(server)


async def call(client: ClientSession, tool: str, **arguments):
    result = await client.call_tool(tool, arguments=arguments)
    assert not result.isError, result.content
    assert result.structuredContent is not None
    return result.structuredContent


async def publish_bracket(client: ClientSession, name: str = "Router bracket"):
    accepted = await call(
        client,
        "upload_model",
        file_path="bracket.stl",
        name=name,
        collection="Workshop/Network",
    )
    settle()
    result = await call(client, "get_upload_status", job_id=accepted["job_id"])
    assert result["state"] == "completed", result
    return result


class TestPrintStashMcp:
    async def test_generated_model_is_discoverable_with_description(self, mcp_session):
        async with mcp_session as mcp_client:
            upload = await publish_bracket(mcp_client)
            model = await call(mcp_client, "get_model", model_id=upload["model_id"])
            await call(
                mcp_client,
                "update_model",
                model_id=model["id"],
                etag=model["etag"],
                description="Wall mount for the router.",
                tags=["bracket"],
            )
            page = await call(
                mcp_client,
                "search_models",
                query="Router",
                collection="workshop",
                tags=["bracket"],
                sort="name-asc",
            )
            assert [(item["id"], item["url"]) for item in page["items"]] == [
                (model["id"], upload["url"])
            ]
            persisted = await call(mcp_client, "get_model", model_id=model["id"])
            assert persisted["description"] == "Wall mount for the router."

    async def test_reupload_returns_existing_model(self, mcp_session):
        async with mcp_session as mcp_client:
            first = await publish_bracket(mcp_client)
            second = await publish_bracket(mcp_client, name="A new title")
            assert second["created"] is False
            assert second["model_id"] == first["model_id"]
            stored = await call(mcp_client, "get_model", model_id=first["model_id"])
            assert stored["name"] == "Router bracket"

    async def test_collection_search_finds_upload_destination(self, mcp_session):
        async with mcp_session as mcp_client:
            await publish_bracket(mcp_client)
            page = await call(
                mcp_client, "search_collections", query="Network", minimum_role="edit"
            )
            assert [item["path"] for item in page["items"]] == ["workshop/network"]

    async def test_moves_model_to_a_different_collection(self, mcp_session):
        async with mcp_session as mcp_client:
            upload = await publish_bracket(mcp_client)
            model = await call(mcp_client, "get_model", model_id=upload["model_id"])
            await call(
                mcp_client,
                "update_model",
                model_id=model["id"],
                etag=model["etag"],
                collection="Workshop/Finished",
            )

            saved = await call(mcp_client, "get_model", model_id=model["id"])

            assert saved["collection"] == "workshop/finished"

    async def test_stale_edit_preserves_current_model(self, mcp_session):
        async with mcp_session as mcp_client:
            upload = await publish_bracket(mcp_client)
            model = await call(mcp_client, "get_model", model_id=upload["model_id"])
            await call(
                mcp_client,
                "update_model",
                model_id=model["id"],
                etag=model["etag"],
                name="First edit",
            )
            result = await mcp_client.call_tool(
                "update_model",
                arguments={
                    "model_id": model["id"],
                    "etag": model["etag"],
                    "name": "Stale edit",
                },
            )
            assert result.isError
            assert "model changed" in result.content[0].text
            saved = await call(mcp_client, "get_model", model_id=model["id"])
            assert saved["name"] == "First edit"

    @pytest.mark.parametrize("file_path", ["../outside.stl", "link.stl"])
    async def test_upload_rejects_files_outside_export_directory(
        self, mcp_script, export_dir, file_path
    ):
        outside = export_dir.parent / "outside.stl"
        outside.touch()
        (export_dir / "link.stl").symlink_to(outside)
        async with httpx.AsyncClient(base_url="http://unused") as http:
            server = mcp_script.build_server(
                mcp_script.PrintStashClient(http, "unused", "unused"), export_dir
            )
            async with create_connected_server_and_client_session(server) as client:
                result = await client.call_tool(
                    "upload_model",
                    arguments={"file_path": file_path, "collection": "Workshop"},
                )
        assert result.isError
        assert result.content == [
            TextContent(
                type="text",
                text="Error executing tool upload_model: The file must be inside the configured export directory.",
            )
        ]
