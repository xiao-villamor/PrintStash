"""Expose the editor's approved inputs and private previews over Remote MCP."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Annotated
from uuid import uuid4

from httpx import Response
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations
from pydantic import (
    Field,
    StrictBool,
    StrictFloat,
    StrictInt,
    StrictStr,
    ValidationError,
)

from app.bootstrap.mcp_library import READ_ONLY
from app.bootstrap.mcp_uploads import ModelId
from app.db.models import FileType
from app.schemas.models import ModelRead
from app.schemas.slicing import (
    MAX_OBJECTS,
    MAX_PLATES,
    Identifier,
    Name,
    PlateLayout,
    PlateNumber,
    PlateObject,
    SliceComparison,
    SliceConfiguration,
    SliceInput,
    SliceSettings,
    SliceStatus,
    SliceValidation,
    SlicingProfiles,
    SubmitSlice,
)

_Overrides = dict[str, StrictStr | StrictInt | StrictFloat | StrictBool]
_Placement = Annotated[list[PlateObject], Field(min_length=1, max_length=MAX_OBJECTS)]
_OtherPlates = Annotated[list[PlateLayout], Field(max_length=MAX_PLATES - 1)]
_SUBMIT = ToolAnnotations(
    read_only_hint=False, destructive_hint=False, idempotent_hint=True
)


def _for_operator(issuer: str, receipt: SliceStatus) -> dict[str, object]:
    page = f"{issuer}/models/{receipt.model_id}"
    return {
        **receipt.model_dump(mode="json"),
        "preview_url": f"{page}?slice=1&artifact={receipt.source_file_id}&sliceId={receipt.id}",
        "requires_operator_approval": True,
    }


def register_slicing_tools(
    server: MCPServer[object],
    request: Callable[..., Awaitable[Response]],
    issuer: str,
) -> None:
    @server.tool(annotations=READ_ONLY)
    async def list_slicing_engines() -> dict[str, object]:
        """Discover optional slicing engines. An empty list means no provider is enabled."""
        return (await request("GET", "slicing/engines")).json()

    @server.tool(annotations=READ_ONLY)
    async def list_slicing_profiles(engine_id: Identifier) -> dict[str, object]:
        """List approved machine, nozzle, filament and process combinations with their defaults. With printer read access, match a printer's profile_ids and loaded feeds by material."""
        response = await request(
            "GET", "slicing/profiles", params={"engine_id": engine_id}
        )
        return response.json()

    @server.tool(annotations=READ_ONLY)
    async def validate_slice_configuration(
        model_id: ModelId,
        source_file_id: ModelId,
        engine_id: Identifier,
        profile_id: Identifier,
        settings: _Overrides | None = None,
        printer_id: ModelId | None = None,
        feed_id: Name | None = None,
        spool_id: ModelId | None = None,
        filament_profile_id: ModelId | None = None,
        objects: _Placement | None = None,
        plate_number: PlateNumber = 1,
        other_plates: _OtherPlates | None = None,
    ) -> dict[str, object]:
        """Validate one Library STL in millimeters using the exact Design Version and approved defaults. Supply only changed settings. For a loaded feed pass printer_id, feed_id and its current spool_id from list_slicing_profiles. For inventory pricing use filament_profile_id instead. Only plate_number is sliced. For a multi-plate project, include each sibling’s number, objects and full settings in other_plates to reopen its layout. Submit one request per desired plate. Objects default to one centered copy. Use source 0, offsets from plate center in mm, rotations in degrees and scale in percent. Returns a five-minute submission for slice_model. Requires Library upload access."""
        model = ModelRead.model_validate_json(
            (await request("GET", f"models/{model_id}")).content
        )
        source = next((file for file in model.files if file.id == source_file_id), None)
        if source is None or source.file_type != FileType.STL:
            raise ToolError("Choose an STL Artifact from this Model.")
        catalog = SlicingProfiles.model_validate(await list_slicing_profiles(engine_id))
        profile = next((row for row in catalog.profiles if row.id == profile_id), None)
        if profile is None:
            raise ToolError("Select a profile returned by list_slicing_profiles.")
        try:
            values = SliceSettings.model_validate(
                profile.defaults.model_dump() | (settings or {})
            )
            config = SliceConfiguration(
                engine_id=engine_id,
                profile_id=profile_id,
                profile_sha256=profile.sha256,
                settings=values,
                plate_number=plate_number,
                other_plates=tuple(other_plates or ()),
                objects=tuple(objects)
                if objects is not None
                else (PlateObject(source=0, x=0, y=0, rx=0, ry=0, rz=0, scale=100),),
                printer_id=printer_id,
                feed_id=feed_id,
                spool_id=spool_id,
                filament_profile_id=filament_profile_id,
            )
            item = SliceInput(
                model_id=model_id,
                source_file_id=source.id,
                source_sha256=source.sha256,
                design_version_id=source.design_version_id,
                configuration=config,
            )
        except ValidationError as exc:
            field = ".".join(str(part) for part in exc.errors()[0]["loc"])
            raise ToolError(
                f"Check {field or 'the material assignment'} against the approved profile."
            ) from exc
        response = await request(
            "POST", "slicing/validate", json=item.model_dump(mode="json")
        )
        checked = SliceValidation.model_validate_json(response.content)
        submission = SubmitSlice(
            input=item,
            validation_token=checked.validation_token,
            idempotency_key=uuid4().hex,
        )
        return {
            "submission": submission.model_dump(mode="json"),
            "warnings": list(checked.plan.warnings),
            "engine": checked.plan.engine.model_dump(mode="json"),
            "profile": checked.plan.profile.model_dump(mode="json"),
            "target": checked.plan.target.model_dump(mode="json")
            if checked.plan.target
            else None,
        }

    @server.tool(annotations=_SUBMIT)
    async def slice_model(submission: SubmitSlice) -> dict[str, object]:
        """Submit the unchanged submission from validate_slice_configuration for private preview. Retry with that same submission. This never saves a Revision or starts a print."""
        response = await request(
            "POST", "slicing/requests", json=submission.model_dump(mode="json")
        )
        return _for_operator(issuer, SliceStatus.model_validate_json(response.content))

    @server.tool(annotations=READ_ONLY)
    async def get_slice_status(slice_id: Identifier) -> dict[str, object]:
        """Read progress, warnings, failures and estimates. Show the operator the native preview_url for review. A completed slice still requires explicit operator approval."""
        response = await request("GET", f"slicing/requests/{slice_id}")
        return _for_operator(issuer, SliceStatus.model_validate_json(response.content))

    @server.tool(
        annotations=ToolAnnotations(read_only_hint=False, destructive_hint=True)
    )
    async def cancel_slice(slice_id: Identifier) -> dict[str, object]:
        """Cancel your queued or running slice. Does not control a printer."""
        response = await request("POST", f"slicing/requests/{slice_id}/cancel")
        return _for_operator(issuer, SliceStatus.model_validate_json(response.content))

    @server.tool(annotations=READ_ONLY)
    async def compare_slices(left: Identifier, right: Identifier) -> dict[str, object]:
        """Compare two slice IDs, including placements, settings, preview links and differences measured as right minus left. Unknown costs stay unset."""
        response = await request(
            "GET", "slicing/compare", params={"left": left, "right": right}
        )
        comparison = SliceComparison.model_validate_json(response.content)
        return {
            **comparison.model_dump(mode="json", exclude={"left", "right"}),
            "left": _for_operator(issuer, comparison.left),
            "right": _for_operator(issuer, comparison.right),
        }
