from __future__ import annotations

import time
from collections.abc import Awaitable, Callable
from typing import Annotated, Literal

import jwt
from httpx import Response
from mcp.server.auth.provider import AccessToken
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations
from pydantic import BaseModel, Field

from app.bootstrap.mcp_uploads import CollectionDestination, ModelId, ModelName
from app.core.config import settings
from app.modules.identity.mcp_oauth import EDIT_SCOPE
from app.schemas.multipart_models import MultipartGuideCreate

READ_ONLY = ToolAnnotations(read_only_hint=True)


class MoveModels(BaseModel):
    action: Literal["move"]
    model_ids: list[ModelId] = Field(min_length=1, max_length=50)
    collection: str = Field(min_length=1, max_length=512)


class TagModels(BaseModel):
    action: Literal["tags"]
    model_ids: list[ModelId] = Field(min_length=1, max_length=50)
    add: list[ModelName] = Field(default_factory=list, max_length=30)
    remove: list[ModelName] = Field(default_factory=list, max_length=30)


class ProjectPart(BaseModel):
    name: str = Field(min_length=1, max_length=128)
    model_id: ModelId
    quantity: int = Field(default=1, ge=1, le=10_000)


def register_batch_tools(
    server: MCPServer[object],
    request: Callable[..., Awaitable[Response]],
    current_token: Callable[[], AccessToken],
    lookup_collection: Callable[[str], Awaitable[CollectionDestination]],
    resource: str,
    issuer: str,
) -> None:
    @server.tool(annotations=READ_ONLY)
    async def preview_batch_change(
        change: Annotated[MoveModels | TagModels, Field(discriminator="action")],
    ) -> dict[str, object]:
        """Preview a bulk move or tag edit. Ask the user to confirm before applying."""
        token = current_token()
        if EDIT_SCOPE not in token.scopes:
            raise ToolError("The OAuth connection requires printstash:edit.")
        if len(set(change.model_ids)) != len(change.model_ids):
            raise ToolError("Provide unique Model IDs.")
        payload = change.model_dump(exclude={"action"})
        if isinstance(change, MoveModels):
            destination = await lookup_collection(change.collection)
            if destination["effective_role"] not in {"edit", "admin"}:
                raise ToolError("The destination collection is read-only.")
            payload["collection"] = destination["path"]
            payload["expected_collection_id"] = destination["id"]
        elif not change.add and not change.remove:
            raise ToolError("Provide tags to add or remove.")
        versions = {}
        items = []
        for model_id in change.model_ids:
            model = (await request("GET", f"models/{model_id}")).json()
            if model["effective_role"] not in {"edit", "admin"}:
                raise ToolError(f"Model {model_id} is read-only.")
            versions[model_id] = {
                field: model[field] for field in ("edit_version", "edit_epoch")
            }
            items.append(
                {field: model[field] for field in ("id", "name", "collection", "tags")}
            )
        plan = jwt.encode(
            {
                "aud": f"{resource}/batch-preview",
                "iss": issuer,
                "sub": token.subject,
                "client_id": token.client_id,
                "exp": int(time.time()) + 600,
                "action": change.action,
                "payload": {**payload, "expected_versions": versions},
            },
            settings.jwt_secret,
            algorithm=settings.jwt_algorithm,
        )
        return {
            "plan_id": plan,
            "change": {"action": change.action, **payload},
            "models": items,
        }

    @server.tool(
        annotations=ToolAnnotations(read_only_hint=False, destructive_hint=True)
    )
    async def apply_batch_change(
        plan_id: Annotated[str, Field(max_length=40_000)],
    ) -> dict[str, object]:
        """Apply the exact preview after confirmation. Changed Models report conflicts."""
        token = current_token()
        try:
            plan = jwt.decode(
                plan_id,
                settings.jwt_secret,
                algorithms=[settings.jwt_algorithm],
                audience=f"{resource}/batch-preview",
                issuer=issuer,
                subject=token.subject,
                options={"require": ["exp", "sub"]},
            )
        except jwt.InvalidTokenError:
            raise ToolError(
                "The preview is invalid or expired. Preview the changes again."
            ) from None
        if plan["client_id"] != token.client_id or plan["action"] not in {
            "move",
            "tags",
        }:
            raise ToolError("This preview belongs to a different connection.")
        response = await request(
            "POST",
            f"models/batch/{plan['action']}",
            json=plan["payload"],
            headers={"X-PrintStash-Edit-Contract": "conditional-v1"},
        )
        return response.json()


def register_multipart_tools(
    server: MCPServer[object],
    request: Callable[..., Awaitable[Response]],
    lookup_collection: Callable[[str], Awaitable[CollectionDestination]],
    issuer: str,
) -> None:
    @server.tool(annotations=READ_ONLY)
    async def list_projects(
        query: Annotated[str, Field(max_length=128)] = "",
        collection: Annotated[str, Field(min_length=1, max_length=512)] | None = None,
        direct: bool = False,
        favorites: bool = False,
        limit: Annotated[int, Field(ge=1, le=50)] = 20,
        offset: Annotated[int, Field(ge=0, le=2**31 - 1)] = 0,
    ) -> dict[str, object]:
        """Find visible multipart projects and variant sets. Use a collection path and direct for one folder."""
        params: dict[str, object] = {
            "q": query,
            "direct": direct,
            "favorites": favorites,
            "limit": limit,
            "offset": offset,
        }
        if collection is not None:
            params["collection"] = collection
        response = await request("GET", "multipart-models", params=params)
        return {
            "projects": [
                {
                    key: item[key]
                    for key in (
                        "id",
                        "name",
                        "collection",
                        "part_count",
                        "model_count",
                        "guide_count",
                        "starred",
                    )
                }
                for item in response.json()
            ]
        }

    @server.tool(annotations=READ_ONLY)
    async def get_project(project_id: ModelId) -> dict[str, object]:
        """Read a multipart project's parts, quantities, visible alternatives and guide references."""
        response = await request("GET", f"multipart-models/{project_id}")
        project = response.json()
        return {
            **{
                field: project[field]
                for field in (
                    "id",
                    "name",
                    "description",
                    "collection",
                    "parts",
                    "guides",
                )
            },
            "url": issuer + f"/multipart-models/{project_id}",
        }

    async def create_multipart(
        name: str,
        collection: str,
        description: str | None,
        parts: list[dict[str, object]],
        guide: MultipartGuideCreate | None = None,
    ) -> dict[str, object]:
        destination = await lookup_collection(collection)
        response = await request(
            "POST",
            "multipart-models",
            json={
                "name": name,
                "collection_id": destination["id"],
                "description": description,
                "parts": parts,
                "guide": guide.model_dump() if guide is not None else None,
            },
        )
        result = response.json()
        return {
            **{field: result[field] for field in ("id", "name", "parts", "guides")},
            "url": issuer + f"/multipart-models/{result['id']}",
        }

    @server.tool(
        annotations=ToolAnnotations(read_only_hint=False, destructive_hint=False)
    )
    async def link_variants(
        name: ModelName,
        collection: ModelName,
        original_model_id: ModelId,
        variant_model_ids: Annotated[list[ModelId], Field(min_length=1, max_length=49)],
        description: Annotated[str, Field(max_length=4096)] | None = None,
    ) -> dict[str, object]:
        """Group an original and its printable alternatives as choices in one part."""
        model_ids = [original_model_id, *variant_model_ids]
        if len(set(model_ids)) != len(model_ids):
            raise ToolError("The original and variants must be different Models.")
        return await create_multipart(
            name,
            collection,
            description,
            [
                {
                    "name": "Design",
                    "choices": [{"model_id": model_id} for model_id in model_ids],
                }
            ],
        )

    @server.tool(
        annotations=ToolAnnotations(read_only_hint=False, destructive_hint=False)
    )
    async def create_project(
        name: ModelName,
        collection: ModelName,
        parts: Annotated[list[ProjectPart], Field(min_length=1, max_length=50)],
        guide: MultipartGuideCreate,
        description: Annotated[str, Field(max_length=4096)] | None = None,
    ) -> dict[str, object]:
        """Create a multipart project with an assembly guide using uploaded Model IDs."""
        return await create_multipart(
            name,
            collection,
            description,
            [
                {
                    "name": part.name,
                    "quantity": part.quantity,
                    "choices": [{"model_id": part.model_id}],
                }
                for part in parts
            ],
            guide,
        )
