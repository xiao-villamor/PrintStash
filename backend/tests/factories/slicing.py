"""Inputs shared by the runner, request and persistence tests."""

import json

from app.schemas.slicing import (
    PlateObject,
    SliceConfiguration,
    SliceEngine,
    SliceInput,
    SlicePlan,
    SliceProfile,
)
from tests.paths import FIXTURES_DIR, TESTS_DIR

RUNNER = TESTS_DIR / "fakes" / "slicer.py"
CONFIG = FIXTURES_DIR / "slicing.json"
_CATALOG = json.loads(CONFIG.read_bytes())
PROFILE = SliceProfile.model_validate(_CATALOG["profiles"][0])
ENGINE = SliceEngine(
    id="orca",
    name=_CATALOG["engine"],
    version=_CATALOG["version"],
    binary_sha256=_CATALOG["binary_sha256"],
)


def slice_input(
    model_id: int, design_version_id: int, source_file_id: int, source_sha256: str
) -> SliceInput:
    return SliceInput(
        model_id=model_id,
        design_version_id=design_version_id,
        source_file_id=source_file_id,
        source_sha256=source_sha256,
        configuration=SliceConfiguration(
            engine_id=ENGINE.id,
            profile_id=PROFILE.id,
            profile_sha256=PROFILE.sha256,
            settings=PROFILE.defaults,
            objects=(PlateObject(source=0, x=0, y=0, rx=0, ry=0, rz=0, scale=100),),
        ),
    )


def slice_plan(
    model_id: int, design_version_id: int, source_file_id: int, source_sha256: str
) -> SlicePlan:
    item = slice_input(model_id, design_version_id, source_file_id, source_sha256)
    return SlicePlan(
        **item.model_dump(), engine=ENGINE, profile=PROFILE, warnings=(), currency="USD"
    )
