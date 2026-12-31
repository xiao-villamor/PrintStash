"""Published demand facts for reservation integration fixtures."""

import json
from collections.abc import Mapping
from decimal import Decimal

from sqlmodel import Session

from app.db.models import (
    ArtifactDerivative,
    ArtifactMaterialRequirement,
    DerivativeKind,
    File,
    FilePlate,
    FilePlateMaterialRequirement,
)

from ._support import save
from .ops import build_derivative


def build_sliced_demand(
    session: Session, file: File, number: int, weights: Mapping[int, float | None]
) -> FilePlate:
    assert file.id is not None
    plate = save(
        session,
        FilePlate(file_id=file.id, number=number, object_count=1),
    )
    assert plate.id is not None
    session.add_all(
        FilePlateMaterialRequirement(
            plate_id=plate.id, tool_index=tool, material_type="PLA", used_g=weight
        )
        for tool, weight in weights.items()
    )
    session.commit()
    return plate


def build_plain_tool(
    session: Session, file: File, tool: int
) -> ArtifactMaterialRequirement:
    assert file.id is not None
    return save(
        session,
        ArtifactMaterialRequirement(
            file_id=file.id, tool_index=tool, material_type="PLA"
        ),
    )


def build_plain_demand(
    session: Session, file: File, grams: int | float | Decimal
) -> ArtifactDerivative:
    """Publish completed source evidence for a synthetic plain G-code fixture."""
    amount = Decimal(str(grams))
    assert amount.is_finite() and amount > 0
    return build_derivative(
        session,
        file,
        DerivativeKind.METADATA,
        output_json=json.dumps(
            {
                "plain_gcode_demand": {
                    "source_sha256": file.sha256,
                    "grams": format(amount, "f"),
                }
            }
        ),
    )
