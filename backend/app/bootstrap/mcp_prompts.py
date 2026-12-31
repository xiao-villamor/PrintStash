"""User-selected workflows exposed through the native MCP prompts capability."""

from __future__ import annotations

import json
from typing import Annotated, Any, override

from mcp import GetPromptResult, MCPError
from mcp.server.auth.middleware.auth_context import get_access_token
from mcp.server.mcpserver import Context, MCPServer
from mcp.types import INVALID_PARAMS, InputRequiredResult, Tool
from pydantic import Field

from app.modules.identity.mcp_oauth import CAMERA_SCOPE, PRINTER_READ_SCOPE, READ_SCOPE

Collection = Annotated[
    str, Field(min_length=1, max_length=512, description="Collection path")
]
ModelQuery = Annotated[
    str, Field(min_length=1, max_length=512, description="Model name or use")
]
ProjectName = Annotated[
    str, Field(min_length=1, max_length=255, description="Project name")
]


_READER_TOOLS = {
    READ_SCOPE: {
        "search_models",
        "find_models",
        "find_similar_models",
        "get_similarity_status",
        "get_collection",
        "search_collections",
        "get_model",
        "get_home_overview",
        "list_design_versions",
        "get_design_version",
        "get_download_link",
        "list_projects",
        "get_project",
        "prepare_startup_page",
    },
    PRINTER_READ_SCOPE: {
        "list_printers",
        "get_printer_status",
        "get_fleet_overview",
        "get_loaded_filament",
        "list_print_alerts",
        "plan_print_batch",
        "get_artifact_cost",
        "get_print_options",
        "list_print_queue",
        "list_printer_jobs",
        "get_print_job",
        "get_print_job_spools",
        "find_printable_now",
    },
    CAMERA_SCOPE: {"list_printer_cameras", "get_camera_snapshot"},
}


class PrintStashMCPServer(MCPServer[Any]):
    @override
    async def list_tools(self) -> list[Tool]:
        tools = await super().list_tools()
        token = get_access_token()
        if token is None or not set(token.scopes) <= _READER_TOOLS.keys():
            return tools
        names = {name for scope in token.scopes for name in _READER_TOOLS[scope]}
        return [
            tool
            for tool in tools
            if tool.name in names
            and tool.annotations
            and tool.annotations.read_only_hint
        ]

    @override
    async def get_prompt(
        self,
        name: str,
        arguments: dict[str, Any] | None = None,
        context: Context[Any, Any] | None = None,
    ) -> GetPromptResult | InputRequiredResult:
        try:
            return await super().get_prompt(name, arguments, context)
        except ValueError as exc:
            if not isinstance(exc.__cause__, ValueError):
                raise
            raise MCPError(INVALID_PARAMS, "Invalid prompt name or arguments.") from exc


def register_library_prompts(server: MCPServer[Any]) -> None:
    @server.prompt(
        title="Reorganize my library",
        description="Propose collections and tags for the library or one collection.",
    )
    def reorganize_library(collection: Collection | None = None) -> str:
        scope = (
            f"the collection at {json.dumps(collection, ensure_ascii=False)}"
            if collection is not None
            else "the library I can access"
        )
        return (
            f"Review {scope} and propose a collection and tag structure. "
            "Use search_models and search_collections to inspect the existing catalog. "
            "Follow search cursors when reviewing more than one page and state how much you inspected. "
            "Show a before-and-after example, which tags you would standardize, and where ambiguous models would go. "
            "For a move or tag edit to an existing collection, run preview_batch_change and show me the affected models. "
            "Wait for my confirmation before applying the preview."
        )

    @server.prompt(
        title="Find a part that fits",
        description="Search by use and outer dimensions, then review the matching evidence.",
    )
    def find_a_part(need: ModelQuery) -> str:
        return (
            f"Find a PrintStash model that might meet this need: {json.dumps(need, ensure_ascii=False)}. "
            "Use find_models for purpose and measured outside dimensions. Use find_similar_models when I provide a reference Model ID. "
            "Show why the strongest results matched and point me to the original files. "
            "Check hole diameter and fit tolerances from the design notes or CAD source before claiming a fit."
        )

    @server.prompt(
        title="Reuse a design",
        description="Find an original, download its source, then save an edited version as a variant.",
    )
    def reuse_design(model: ModelQuery, collection: Collection | None = None) -> str:
        where = (
            f" in collection {json.dumps(collection, ensure_ascii=False)}"
            if collection
            else ""
        )
        return (
            f"Find the PrintStash model matching {json.dumps(model, ensure_ascii=False)}{where}. "
            "Identify its original source files with get_model, then request a short-lived URL with get_download_link. "
            "If I provide a revised export, use upload_model for a small file or prepare_model_upload for a larger one. "
            "Wait for the upload to finish before adding a description, tags or the source_url of the original page. "
            "Use link_variants to group the new model with the original if I request that link."
        )

    @server.prompt(
        title="Build an assembly project",
        description="Group printable parts, quantities and assembly instructions in one project.",
    )
    def assemble_project(
        name: ProjectName, collection: Collection | None = None
    ) -> str:
        where = (
            f" in collection {json.dumps(collection, ensure_ascii=False)}"
            if collection
            else ""
        )
        return (
            f"Help me put together the multipart project {json.dumps(name, ensure_ascii=False)}{where}. "
            "Find parts already saved in PrintStash or upload any exports I provide. "
            "Ask about missing part quantities or assembly steps. Review the parts and draft the guide with me, "
            "then use create_project to save the complete assembly."
        )

    @server.prompt(
        title="Connect a remote library",
        description="Attach a folder from an existing remote storage connection and run its first scan.",
    )
    def connect_library(folder: Collection) -> str:
        return (
            f"Connect folder {json.dumps(folder, ensure_ascii=False)} as an external PrintStash library. "
            "Use list_storage_connections and list_external_libraries to find the intended connection and avoid duplicate sources. "
            "Confirm any ambiguous connection, prefix or target collection. Use connect_external_library to attach it "
            "and scan_external_library to queue the first scan. This workflow needs PrintStash administrator approval. "
            "Use credentials already configured in PrintStash Settings."
        )

    @server.prompt(
        title="Update PrintStash",
        description="Check the latest stable version and prepare the upgrade for this deployment.",
    )
    def update_printstash() -> str:
        return (
            "Help me update PrintStash to the latest stable release. "
            "Use check_printstash_update to compare the running version with the official stable release. "
            "If the release check is unavailable, verify the release on the official PrintStash GitHub repository. "
            "Review the release notes and the deployment guide at "
            "https://github.com/xiao-villamor/PrintStash/blob/main/docs/deployment.md. "
            "Identify how this vault is deployed, the backup and migration requirements, and the commands for that deployment. "
            "If you have authorized access to the deployment, use its upgrade procedure and verify the running version afterward. "
            "If you only have the MCP connection, give me the verified upgrade steps and say that the server still needs updating."
        )
