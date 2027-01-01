from collections.abc import Generator
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
from pathlib import Path
from uuid import uuid4

from app.core.config import settings
from app.db.session import get_session_factory
from app.modules.media import source_preparation
from app.modules.storage.artifact_content import ArtifactHandle
from app.modules.storage.capacity import CapacityManager, CapacityResource
from app.schemas.slicing import MAX_PLATE_BYTES


@dataclass(frozen=True)
class PreparedPlate:
    directory: Path
    source: Path


@contextmanager
def prepare(
    handle: ArtifactHandle,
    *,
    output_bytes: int = 0,
    preview_bytes: int = 0,
    retain_space: ExitStack | None = None,
) -> Generator[PreparedPlate]:
    budget = MAX_PLATE_BYTES + output_bytes
    with source_preparation.reserve_sources((handle,), output_bytes=budget) as batch:
        manager = CapacityManager(get_session_factory())
        resources = [
            CapacityResource.for_path(
                batch.directory,
                budget + 2 * handle.file.size_bytes,
                role="slice workspace",
            )
        ]
        if preview_bytes:
            resources.append(
                CapacityResource.for_path(
                    settings.incoming_dir, preview_bytes, role="slice preview"
                )
            )
        with ExitStack() as local:
            space = retain_space if retain_space is not None else local
            space.enter_context(
                manager.hold(f"slice:{uuid4().hex}", resources, transient=True)
            )
            with batch.materialize(capacity_claimed=True) as paths:
                yield PreparedPlate(batch.directory, paths[0])
