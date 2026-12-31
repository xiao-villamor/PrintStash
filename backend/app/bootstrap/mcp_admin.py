from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Annotated

from httpx import Response
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations
from pydantic import Field

from app.api.v1.config import VaultConfigUpdate
from app.api.v1.external_libraries import LibraryCreate, LibraryUpdate
from app.api.v1.storage_connections import (
    StorageConnectionCreate,
    StorageConnectionUpdate,
)
from app.bootstrap.mcp_uploads import ModelId

READ_ONLY = ToolAnnotations(read_only_hint=True)


def register_admin_tools(
    server: MCPServer[object],
    request: Callable[..., Awaitable[Response]],
) -> None:
    def admin_edit_receipt(row: dict[str, object], aggregate: str) -> dict[str, object]:
        return {
            **row,
            "etag": f'"{aggregate}-{row["id"]}-e{row["edit_epoch"]}-v{row["edit_version"]}"',
        }

    @server.tool(annotations=READ_ONLY)
    async def check_printstash_update() -> dict[str, object]:
        """Compare the vault's running version with the latest stable release."""
        return (await request("GET", "health/releases/latest")).json()

    @server.tool(annotations=READ_ONLY)
    async def get_vault_settings() -> dict[str, object]:
        """Read vault settings and their edit ETag. Requires administrator approval."""
        response = await request("GET", "config")
        return {**response.json(), "etag": response.headers["etag"]}

    @server.tool(
        annotations=ToolAnnotations(read_only_hint=False, destructive_hint=False)
    )
    async def update_vault_settings(
        settings: VaultConfigUpdate,
        etag: Annotated[str, Field(min_length=1, max_length=256)],
    ) -> dict[str, object]:
        """Update vault settings using the reviewed ETag. Requires administrator approval."""
        submitted = settings.model_dump(mode="json", exclude_unset=True)
        if {
            "s3_secret_key",
            "s3_access_key",
            "backup_s3_secret_key",
            "backup_s3_access_key",
        } & submitted.keys():
            raise ToolError("Enter credentials directly in PrintStash Settings.")
        response = await request(
            "PUT",
            "config",
            json=submitted,
            headers={"If-Match": etag, "X-PrintStash-Edit-Contract": "conditional-v1"},
        )
        return {**response.json(), "etag": response.headers["etag"]}

    @server.tool(annotations=READ_ONLY)
    async def list_storage_connections() -> dict[str, object]:
        """List storage connections and their capabilities. Requires administrator approval."""
        rows = (await request("GET", "storage-connections")).json()
        return {
            "items": [admin_edit_receipt(row, "storage-connection") for row in rows]
        }

    @server.tool(
        annotations=ToolAnnotations(read_only_hint=False, destructive_hint=False)
    )
    async def create_storage_connection(
        connection: StorageConnectionCreate,
    ) -> dict[str, object]:
        """Create a server-side storage connection. Use PrintStash Settings to enter credentials."""
        if connection.secrets:
            raise ToolError("Enter credentials directly in PrintStash Settings.")
        response = await request(
            "POST", "storage-connections", json=connection.model_dump(mode="json")
        )
        return admin_edit_receipt(response.json(), "storage-connection")

    @server.tool(
        annotations=ToolAnnotations(read_only_hint=False, destructive_hint=False)
    )
    async def probe_storage_connection(connection_id: ModelId) -> dict[str, object]:
        """Test the remote connection using the credentials saved in PrintStash."""
        return (
            await request("POST", f"storage-connections/{connection_id}/probe")
        ).json()

    @server.tool(
        annotations=ToolAnnotations(read_only_hint=False, destructive_hint=False)
    )
    async def update_storage_connection(
        connection_id: ModelId,
        changes: StorageConnectionUpdate,
        etag: Annotated[str, Field(min_length=1, max_length=256)],
    ) -> dict[str, object]:
        """Change a storage connection using its edit ETag. Requires administrator approval."""
        if changes.secrets is not None:
            raise ToolError("Enter credentials directly in PrintStash Settings.")
        response = await request(
            "PATCH",
            f"storage-connections/{connection_id}",
            json=changes.model_dump(mode="json", exclude_unset=True),
            headers={"If-Match": etag, "X-PrintStash-Edit-Contract": "conditional-v1"},
        )
        return {**response.json(), "etag": response.headers["etag"]}

    @server.tool(annotations=READ_ONLY)
    async def list_external_libraries() -> dict[str, object]:
        """List configured external libraries and their scan status. Requires administrator approval."""
        rows = (await request("GET", "libraries")).json()
        return {"items": [admin_edit_receipt(row, "library-source") for row in rows]}

    @server.tool(annotations=READ_ONLY)
    async def list_library_locations() -> dict[str, object]:
        """List mounted directories that can be used as library sources."""
        return {"locations": (await request("GET", "libraries/locations")).json()}

    @server.tool(
        annotations=ToolAnnotations(read_only_hint=False, destructive_hint=False)
    )
    async def connect_external_library(library: LibraryCreate) -> dict[str, object]:
        """Attach a mounted library or a remote folder from a configured storage connection."""
        response = await request(
            "POST", "libraries", json=library.model_dump(mode="json")
        )
        return admin_edit_receipt(response.json(), "library-source")

    @server.tool(
        annotations=ToolAnnotations(read_only_hint=False, destructive_hint=False)
    )
    async def update_external_library(
        library_id: ModelId,
        changes: LibraryUpdate,
        etag: Annotated[str, Field(min_length=1, max_length=256)],
    ) -> dict[str, object]:
        """Update a library source using the current edit ETag."""
        response = await request(
            "PATCH",
            f"libraries/{library_id}",
            json=changes.model_dump(mode="json", exclude_unset=True),
            headers={"If-Match": etag, "X-PrintStash-Edit-Contract": "conditional-v1"},
        )
        return {**response.json(), "etag": response.headers["etag"]}

    @server.tool(
        annotations=ToolAnnotations(read_only_hint=False, destructive_hint=False)
    )
    async def scan_external_library(library_id: ModelId) -> dict[str, object]:
        """Schedule a scan of a configured external library."""
        return (await request("POST", f"libraries/{library_id}/scan")).json()
