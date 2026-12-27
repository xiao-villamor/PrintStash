from __future__ import annotations

import json
from collections.abc import Awaitable, Callable
from typing import Annotated, Literal

from httpx import Response
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations
from pydantic import BaseModel, ConfigDict, Field

from app.bootstrap.mcp_uploads import ModelId, ModelName
from app.db.models import FileType
from app.schemas.models import ModelSort

READ_ONLY = ToolAnnotations(read_only_hint=True)


class DimensionRange(BaseModel):
    model_config = ConfigDict(allow_inf_nan=False)
    min_mm: float | None = Field(default=None, ge=0)
    max_mm: float | None = Field(default=None, ge=0)


def register_home_tools(
    server: MCPServer[object],
    request: Callable[..., Awaitable[Response]],
    issuer: str,
    account_id: Callable[[], int],
) -> None:
    @server.tool(annotations=READ_ONLY)
    async def prepare_startup_page(
        page: Literal["home", "gallery"],
    ) -> dict[str, object]:
        """Prepare a Settings link for Home or Gallery (Library). The user must confirm in the target browser. This tool cannot read or change browser storage."""
        return {
            "url": f"{issuer}/settings?section=design&startup={page}&account={account_id()}",
            "requires_confirmation": True,
        }

    @server.tool(annotations=READ_ONLY)
    async def get_home_overview(
        limit: Annotated[int, Field(ge=1, le=12)] = 12,
    ) -> dict[str, object]:
        """Get Home's visible Model and file totals and the newest Models, most recent first."""
        counts = await request("GET", "models/stats/library")
        page = await request(
            "GET",
            "models/page",
            params={"sort": ModelSort.DATE_DESC.value, "limit": limit},
        )
        return {
            **counts.json(),
            "recent_models": [
                {
                    field: item[field]
                    for field in ("id", "name", "collection", "file_count")
                }
                for item in page.json()["items"]
            ],
        }


def register_catalog_tools(
    server: MCPServer[object],
    request: Callable[..., Awaitable[Response]],
    issuer: str,
) -> None:
    @server.tool(annotations=READ_ONLY)
    async def get_collection(collection_id: ModelId) -> dict[str, object]:
        """Read a collection by ID, including its visible ancestors and subtree counts."""
        response = await request(
            "GET", "collections/lookup", params={"id": collection_id}
        )
        return response.json()

    @server.tool(annotations=READ_ONLY)
    async def search_models(
        query: Annotated[str, Field(max_length=512)] = "",
        collection: Annotated[str, Field(max_length=512)] | None = None,
        sort: ModelSort = ModelSort.RELEVANCE,
        direct: bool = False,
        favorites: bool = False,
        file_types: Annotated[list[FileType], Field(max_length=len(FileType))]
        | None = None,
        tags: Annotated[list[ModelName], Field(max_length=30)] | None = None,
        printed: bool | None = None,
        limit: Annotated[int, Field(ge=1, le=50)] = 20,
        cursor: Annotated[str, Field(max_length=1024)] | None = None,
    ) -> dict[str, object]:
        """Browse visible Models by text, collection, tags, file types, favorites or print history. Use direct to exclude subcollections."""
        params: dict[str, object] = {
            "q": query,
            "sort": sort.value,
            "limit": limit,
            "direct": direct,
            "favorites": favorites,
        }
        if file_types:
            params["file_type"] = [kind.value for kind in file_types]
        if tags:
            params["tag"] = tags
        if printed is not None:
            params["printed"] = printed
        if collection is not None:
            params["collection"] = collection
        if cursor is not None:
            params["cursor"] = cursor
        response = await request("GET", "models/page", params=params)
        page = response.json()
        return {
            **page,
            "items": [
                {
                    field: item[field]
                    for field in ("id", "name", "collection", "tags", "bounding_box")
                }
                for item in page["items"]
            ],
        }

    @server.tool(annotations=READ_ONLY)
    async def search_collections(
        query: Annotated[str, Field(max_length=128)],
        minimum_role: Literal["view", "edit"] = "view",
        limit: Annotated[int, Field(ge=1, le=50)] = 20,
        cursor: Annotated[str, Field(max_length=1024)] | None = None,
    ) -> dict[str, object]:
        """Find collection paths. Use minimum_role='edit' to find destinations."""
        params = {"q": query, "min_role": minimum_role, "limit": limit}
        if cursor is not None:
            params["cursor"] = cursor
        return (await request("GET", "collections/search", params=params)).json()

    @server.tool(annotations=READ_ONLY)
    async def get_model(model_id: ModelId) -> dict[str, object]:
        """Read a Model and get its current edit ETag."""
        response = await request("GET", f"models/{model_id}")
        return {**response.json(), "etag": response.headers["etag"]}

    @server.tool(annotations=READ_ONLY)
    async def list_design_versions(
        model_id: ModelId,
        limit: Annotated[int, Field(ge=1, le=200)] = 100,
        before: Annotated[int, Field(ge=2)] | None = None,
    ) -> dict[str, object]:
        """List a Model's Design Versions, newest first, with parents, the active version, recommended G-code and print outcomes per version."""
        params: dict[str, object] = {"limit": limit}
        if before is not None:
            params["before"] = before
        response = await request(
            "GET", f"models/{model_id}/design-versions", params=params
        )
        return response.json()

    @server.tool(annotations=READ_ONLY)
    async def get_design_version(
        model_id: ModelId, version_id: ModelId
    ) -> dict[str, object]:
        """Read one Design Version by its ID from list_design_versions, including parents and print outcomes."""
        response = await request(
            "GET", f"models/{model_id}/design-versions/{version_id}"
        )
        return response.json()

    @server.tool(annotations=READ_ONLY)
    async def get_download_link(file_id: ModelId) -> dict[str, str]:
        """Get a short-lived source download URL for a file you can read."""
        result = await request("GET", f"files/{file_id}/slicer-url")
        return {"url": issuer + result.json()["url"]}

    @server.tool(annotations=ToolAnnotations(read_only_hint=False))
    async def update_model(
        model_id: ModelId,
        etag: Annotated[str, Field(min_length=1, max_length=256)],
        name: ModelName | None = None,
        description: Annotated[str, Field(max_length=4096)] | None = None,
        source_url: Annotated[str, Field(max_length=2048)] | None = None,
        collection: Annotated[str, Field(min_length=1, max_length=512)] | None = None,
        tags: Annotated[list[str], Field(max_length=100)] | None = None,
    ) -> dict[str, object]:
        """Edit a Model or move it to a collection using the current ETag.

        source_url is the http or https page the design came from. Send an empty
        string to clear it.
        """
        fields = {
            "name": name,
            "description": description,
            "source_url": source_url,
            "collection": collection,
            "tags": tags,
        }
        changes = {field: value for field, value in fields.items() if value is not None}
        if not changes:
            raise ToolError("Provide at least one field to update.")
        response = await request(
            "PATCH",
            f"models/{model_id}",
            json=changes,
            headers={"If-Match": etag, "X-PrintStash-Edit-Contract": "conditional-v1"},
        )
        return {**response.json(), "etag": response.headers["etag"]}


def register_discovery_tools(
    server: MCPServer[object],
    request: Callable[..., Awaitable[Response]],
) -> None:
    @server.tool(annotations=READ_ONLY)
    async def find_models(
        query: Annotated[str, Field(max_length=512)] | None = None,
        collection: Annotated[str, Field(max_length=512)] | None = None,
        untagged: bool = False,
        extent_x: DimensionRange | None = None,
        extent_y: DimensionRange | None = None,
        extent_z: DimensionRange | None = None,
        limit: Annotated[int, Field(ge=1, le=50)] = 20,
        cursor: Annotated[str, Field(max_length=512)] | None = None,
    ) -> dict[str, object]:
        """Search by function, untagged status or measured model extents in millimetres."""
        filters: dict[str, object] = {"untagged": untagged}
        if collection is not None:
            filters["collection"] = collection
        for axis, bounds in (("x", extent_x), ("y", extent_y), ("z", extent_z)):
            if bounds is not None:
                filters[f"extent_{axis}"] = bounds.model_dump(exclude_none=True)
        params: dict[str, object] = {
            "limit": limit,
            "types[]": "model",
            "filters": json.dumps(filters),
        }
        if query is not None:
            params["q"] = query
        if cursor is not None:
            params["cursor"] = cursor
        response = await request("GET", "search", params=params)
        page = response.json()
        return {
            "items": [
                {
                    **{
                        field: item["model"][field]
                        for field in (
                            "id",
                            "name",
                            "collection",
                            "tags",
                            "bounding_box",
                        )
                    },
                    "evidence": item["evidence"],
                }
                for item in page["items"]
                if item["model"] is not None
            ],
            **{
                field: page[field]
                for field in ("next_cursor", "semantic_ready", "legs", "outcome")
            },
        }

    @server.tool(annotations=READ_ONLY)
    async def find_similar_models(
        model_id: ModelId,
        limit: Annotated[int, Field(ge=1, le=50)] = 20,
        cursor: Annotated[str, Field(max_length=128)] | None = None,
    ) -> dict[str, object]:
        """Read indexed geometric similarity candidates for a reference Model."""
        params: dict[str, object] = {"limit": limit}
        if cursor is not None:
            params["cursor"] = cursor
        response = await request("GET", f"models/{model_id}/similar", params=params)
        return response.json()

    @server.tool(
        annotations=ToolAnnotations(read_only_hint=False, destructive_hint=False)
    )
    async def refresh_similar_models(model_id: ModelId) -> dict[str, object]:
        """Queue geometric comparison for a reference Model and return current evidence."""
        response = await request("POST", f"models/{model_id}/similar/query")
        return response.json()

    @server.tool(annotations=READ_ONLY)
    async def get_similarity_status(run_id: ModelId) -> dict[str, object]:
        """Check the background geometric comparison started by refresh_similar_models."""
        response = await request("GET", f"similarity/runs/{run_id}")
        return response.json()
