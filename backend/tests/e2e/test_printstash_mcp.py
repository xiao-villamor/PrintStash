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

from app.db.projections import bind_content_projection
from app.modules.search.projection import LibraryProjection
from app.modules.work.reconciler import tick
from tests.e2e._jobs import settle
from tests.factories.geometry import tetrahedron
from tests.paths import REPO_ROOT
from tests.search_projection import drain_search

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
    for filename, factor, shift in (
        ("bracket.stl", 1, 0),
        ("large.stl", 2, 0),
        ("translated.stl", 1, 30),
    ):
        mesh = tetrahedron()
        mesh.apply_scale(factor)
        mesh.apply_translation([shift, 0, 0])
        content = mesh.export(file_type="stl")
        assert isinstance(content, bytes)
        (folder / filename).write_bytes(content)
    return folder


@pytest.fixture
def projection():
    previous = bind_content_projection(LibraryProjection())
    yield
    bind_content_projection(previous)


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


async def publish_bracket(
    client: ClientSession, name: str = "Router bracket", filename: str = "bracket.stl"
):
    accepted = await call(
        client,
        "upload_model",
        file_path=filename,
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

    async def test_downloads_original_bytes_to_the_workspace(
        self, mcp_session, export_dir
    ):
        async with mcp_session as client:
            uploaded = await publish_bracket(client)
            model = await call(client, "get_model", model_id=uploaded["model_id"])

            downloaded = await call(
                client,
                "download_model_file",
                model_id=model["id"],
                file_id=model["files"][0]["id"],
                output_name="download.stl",
            )

            target = Path(downloaded["path"])
            assert target == export_dir / "download.stl"
            assert target.read_bytes() == (export_dir / "bracket.stl").read_bytes()

    async def test_download_preserves_an_existing_file(self, mcp_session, export_dir):
        async with mcp_session as client:
            uploaded = await publish_bracket(client)
            model = await call(client, "get_model", model_id=uploaded["model_id"])
            original = (export_dir / "large.stl").read_bytes()

            error = await client.call_tool(
                "download_model_file",
                arguments={
                    "model_id": model["id"],
                    "file_id": model["files"][0]["id"],
                    "output_name": "large.stl",
                },
            )

            assert error.isError
            assert (export_dir / "large.stl").read_bytes() == original

    async def test_applies_only_the_previewed_bulk_move(self, mcp_session):
        async with mcp_session as client:
            first = await publish_bracket(client)
            second = await publish_bracket(client, "Second", "large.stl")
            model_ids = [first["model_id"], second["model_id"]]
            preview = await call(
                client,
                "preview_batch_change",
                change={
                    "action": "move",
                    "collection": "workshop",
                    "model_ids": model_ids,
                },
            )
            current = await call(client, "get_model", model_id=model_ids[0])
            assert current["collection"] == "workshop/network"

            applied = await call(
                client, "apply_batch_change", plan_id=preview["plan_id"]
            )

            assert applied["succeeded_ids"] == model_ids
            page = await call(client, "search_models", collection="workshop")
            assert {item["collection"] for item in page["items"]} == {"workshop"}

    async def test_rejects_reuse_of_a_bulk_tag_preview(self, mcp_session):
        async with mcp_session as client:
            uploaded = await publish_bracket(client)
            model_id = uploaded["model_id"]
            preview = await call(
                client,
                "preview_batch_change",
                change={
                    "action": "tags",
                    "model_ids": [model_id],
                    "add": ["Router"],
                },
            )
            applied = await call(
                client, "apply_batch_change", plan_id=preview["plan_id"]
            )
            assert applied["succeeded_ids"] == [model_id]

            again = await client.call_tool(
                "apply_batch_change", arguments={"plan_id": preview["plan_id"]}
            )

            assert again.isError
            model = await call(client, "get_model", model_id=model_id)
            assert model["tags"] == ["Router"]

    async def test_links_original_to_printable_variants(self, mcp_session):
        async with mcp_session as client:
            original = await publish_bracket(client)
            variant = await publish_bracket(client, "Reinforced", "large.stl")

            group = await call(
                client,
                "link_variants",
                name="Router bracket variants",
                collection="workshop",
                original_model_id=original["model_id"],
                variant_model_ids=[variant["model_id"]],
            )

            assert len(group["parts"]) == 1
            assert [choice["id"] for choice in group["parts"][0]["models"]] == [
                original["model_id"],
                variant["model_id"],
            ]

    async def test_search_filters_measured_models_by_dimensions(
        self, mcp_session, projection, e2e_db
    ):
        async with mcp_session as client:
            original = await publish_bracket(client)
            await publish_bracket(client, "Router bracket large", "large.stl")
            drain_search(e2e_db)

            page = await call(
                client,
                "find_models",
                query="Router bracket",
                extent_x={"min_mm": 9, "max_mm": 11},
            )

            assert [item["id"] for item in page["items"]] == [original["model_id"]]
            assert page["items"][0]["bounding_box"]["x_mm"] == pytest.approx(10)

    async def test_search_finds_untagged_models(self, mcp_session):
        async with mcp_session as client:
            tagged = await publish_bracket(client)
            untagged = await publish_bracket(
                client, "Router bracket large", "large.stl"
            )
            model = await call(client, "get_model", model_id=tagged["model_id"])
            await call(
                client,
                "update_model",
                model_id=model["id"],
                etag=model["etag"],
                tags=["router"],
            )

            page = await call(
                client, "find_models", collection="workshop", untagged=True
            )

            assert [item["id"] for item in page["items"]] == [untagged["model_id"]]

    async def test_search_returns_verified_shape_evidence(
        self, mcp_session, api, superuser_headers
    ):
        configured = await api.patch(
            "/api/v1/similarity/settings",
            headers=superuser_headers,
            json={"enabled": True, "sample_points": 256},
        )
        assert configured.status_code == 200, configured.text
        async with mcp_session as client:
            original = await publish_bracket(client)
            await publish_bracket(client, "Translated bracket", "translated.stl")
            analysis = await call(
                client, "refresh_similar_models", model_id=original["model_id"]
            )
            tick()
            settle()

            run = await call(
                client, "get_similarity_status", run_id=analysis["run"]["id"]
            )
            neighbors = await call(
                client, "find_similar_models", model_id=original["model_id"]
            )

            assert run["state"] == "completed"
            assert [entry["evidence_class"] for entry in neighbors["items"]] == [
                "identical_geometry"
            ]

    async def test_creates_a_multipart_project_with_assembly_guide(
        self, mcp_session, api, superuser_headers
    ):
        async with mcp_session as client:
            base = await publish_bracket(client)
            lid = await publish_bracket(client, "Lid", "large.stl")

            project = await call(
                client,
                "create_project",
                name="Router enclosure",
                collection="workshop",
                parts=[
                    {"name": "Base", "model_id": base["model_id"]},
                    {"name": "Clips", "model_id": lid["model_id"], "quantity": 2},
                ],
                guide={"name": "Assembly", "body": "Snap the two clips onto the base."},
            )

            assert [(part["name"], part["quantity"]) for part in project["parts"]] == [
                ("Base", 1),
                ("Clips", 2),
            ]
            guide = await api.get(
                f"/api/v1/documents/{project['guides'][0]['id']}",
                headers=superuser_headers,
            )
            assert guide.json()["body"] == "Snap the two clips onto the base."
