"""Publish and read compact plain G-code demand evidence."""

from collections.abc import Mapping

from printstash_core.gcode.print_demand import PrintDemand, positive_grams
from sqlalchemy import case, cast, func, or_
from sqlalchemy.dialects.postgresql import JSONB
from sqlmodel import Session, col, select

from app.db.models import (
    ArtifactDerivative,
    DerivativeKind,
    DerivativeState,
    File,
    FileType,
)
from app.db.scopes import live

from .kinds import GCODE_METADATA_RECIPE

_KEY = "plain_gcode_demand"
_PLAIN_SUFFIXES = (".gcode", ".g", ".gco")


def plain_gcode(file: File) -> bool:
    return file.file_type is FileType.GCODE and file.original_filename.lower().endswith(
        _PLAIN_SUFFIXES
    )


def publication(file: File, demand: PrintDemand) -> dict[str, dict[str, str | int]]:
    evidence: dict[str, str | int] = {
        "source_sha256": file.sha256,
        "grams": format(demand.grams, "f"),
    }
    if demand.tool_index is not None:
        evidence["tool_index"] = demand.tool_index
    return {_KEY: evidence}


def published_demand(
    session: Session, file_hashes: Mapping[int, str]
) -> dict[int, PrintDemand]:
    """Read only the small current proof fields, even if metadata also has settings."""
    if not file_hashes:
        return {}

    output = col(ArtifactDerivative.output_json)
    if session.get_bind().dialect.name == "postgresql":
        evidence = cast(output, JSONB)[_KEY]
        source_sha256 = evidence["source_sha256"].astext
        grams = evidence["grams"].astext
        tool_index = evidence["tool_index"].astext
    else:
        document = case((func.json_valid(output), output), else_="{}")
        source_sha256 = func.json_extract(document, f"$.{_KEY}.source_sha256")
        grams = func.json_extract(document, f"$.{_KEY}.grams")
        tool_index = func.json_extract(document, f"$.{_KEY}.tool_index")
    result = {}
    for file_id, current_hash, weight, tool in session.exec(
        select(
            col(File.id),
            col(File.sha256),
            grams.label("plain_gcode_demand_grams"),
            tool_index,
        )
        .join(ArtifactDerivative, col(ArtifactDerivative.file_id) == col(File.id))
        .where(
            col(File.id).in_(file_hashes.keys()),
            File.file_type == FileType.GCODE,
            or_(
                *(
                    func.lower(col(File.original_filename)).endswith(suffix)
                    for suffix in _PLAIN_SUFFIXES
                )
            ),
            live(File),
            ArtifactDerivative.kind == DerivativeKind.METADATA,
            ArtifactDerivative.recipe_version == GCODE_METADATA_RECIPE,
            ArtifactDerivative.state == DerivativeState.READY,
            source_sha256 == col(File.sha256),
        )
    ):
        if (
            file_id is None
            or current_hash != file_hashes.get(file_id)
            or not isinstance(weight, str)
            or (amount := positive_grams(weight)) is None
        ):
            continue
        if tool is not None:
            value = str(tool)
            if len(value) > 3 or not value.isascii() or not value.isdigit():
                continue
            tool = int(value)
        result[file_id] = PrintDemand(amount, tool)
    return result
