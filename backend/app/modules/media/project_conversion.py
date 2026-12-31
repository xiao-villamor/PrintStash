"""OrcaSlicer and Bambu Studio projects converted for the other slicer.

The converter is the ``printstash-3mf`` crate's ``convert_project``, exposed by
the image's native module. It keeps geometry, plates, embedded profiles and
settings, and rewrites the settings each slicer represents differently. The
direction follows from the slicer that saved the project
(:func:`three_mf_profile.read_slicer`, which the producer reads before the
worker starts): a project converts only to the other slicer.

Like the canonical 3MF writer, the converter has no Python fallback, and it
runs in a supervised worker (``project_conversion_worker``) through
:func:`native_packages.prepare_output`.
"""

from __future__ import annotations

import sys
import zipfile
from collections.abc import Iterator
from contextlib import contextmanager
from enum import StrEnum
from pathlib import Path
from types import ModuleType
from typing import BinaryIO

from app.modules.media import native_packages, project_report
from app.modules.media.mesh_contracts import ThumbnailFailureReason
from app.modules.media.mesh_isolation import MeshWorkerError
from app.modules.media.native_entry import NativeEntry
from app.modules.media.stl_isolation import (
    FAILURE_MAGIC,
    PreparedSTL,
    STLManifest,
    decode_manifest,
)
from app.modules.media.three_mf_profile import ProjectSlicer

# The contract of ``convert_project`` this adapter speaks
# (``PROJECT_CONVERSION_ABI`` in ``backend/rust/src/python.rs``).
CONVERTER = NativeEntry("project_conversion", "PROJECT_CONVERSION_ABI", 2)
OUTPUT_NAME = "converted.3mf"
# The converter bounds rewritten settings and the embedded report at 2 MiB
# each. The remaining overhead covers ZIP records.
_OUTPUT_OVERHEAD_BYTES = 6 * 1024 * 1024
MEDIA_TYPE = "application/vnd.ms-package.3dmanufacturing-3dmodel+xml"

# Each slicer's project converts to the other one's.
TARGETS = {
    ProjectSlicer.ORCA_SLICER: ProjectSlicer.BAMBU_STUDIO,
    ProjectSlicer.BAMBU_STUDIO: ProjectSlicer.ORCA_SLICER,
}
_DIRECTIONS = {
    ProjectSlicer.ORCA_SLICER: "orca_to_bambu",
    ProjectSlicer.BAMBU_STUDIO: "bambu_to_orca",
}
# How each target names a converted download: ``part (Converted for Bambu Studio).3mf``.
DISPLAY_NAMES = {
    ProjectSlicer.BAMBU_STUDIO: "Bambu Studio",
    ProjectSlicer.ORCA_SLICER: "OrcaSlicer",
}


class ConversionFailure(StrEnum):
    """Why a project could not be converted, beyond reading or resources."""

    SLICER_IDENTITY_AMBIGUOUS = "slicer_identity_ambiguous"
    NOT_A_SLICER_PROJECT = "not_a_slicer_project"
    SLICED_PROJECT = "sliced_project"
    SIGNED_PROJECT = "signed_project"
    INVALID_PROJECT_PROFILE = "invalid_project_profile"
    UNSUPPORTED_PROJECT_SETTING = "unsupported_project_setting"


Failure = ConversionFailure | ThumbnailFailureReason


class ProjectConversionError(Exception):
    """The worker refused or failed the conversion; ``reason`` says why."""

    def __init__(self, reason: Failure) -> None:
        super().__init__(reason.value)
        self.reason = reason


def native() -> ModuleType | None:
    return CONVERTER.module()


def available() -> bool:
    return CONVERTER.available()


def output_limit(source_bytes: int) -> int:
    """The bytes a conversion of a ``source_bytes`` project may write."""
    return source_bytes + _OUTPUT_OVERHEAD_BYTES


def converted_filename(original: str, target: ProjectSlicer) -> str:
    """``part.3mf`` for Bambu Studio → ``part (Converted for Bambu Studio).3mf``."""
    return f"{Path(original).stem} (Converted for {DISPLAY_NAMES[target]}).3mf"


def read_report(stream: BinaryIO) -> tuple[project_report.ConversionReport, str]:
    """Read the report from the same verified descriptor used for storage."""
    try:
        with zipfile.ZipFile(stream) as archive:
            return project_report.read(archive)
    except (OSError, KeyError, zipfile.BadZipFile, ValueError) as exc:
        raise MeshWorkerError(ThumbnailFailureReason.WORKER_FAILED) from exc
    finally:
        stream.seek(0)


def failure_reason(error_class: str, code: str) -> Failure:
    """The derivative failure for a native refusal ``(class, code)``."""
    if error_class == "unsupported_project" or code == "invalid_project_profile":
        return ConversionFailure(code)
    if error_class in {"invalid", "unsupported_capability"}:
        return ThumbnailFailureReason.INVALID_SOURCE
    if error_class == "budget":
        return (
            ThumbnailFailureReason.TIMEOUT
            if code == "deadline_exceeded"
            else ThumbnailFailureReason.RESOURCE_LIMIT
        )
    # The worker passes no cancel token, so "cancelled" cannot be reported.
    raise ValueError(f"unknown project conversion refusal {error_class}/{code}")


def write(
    source: Path,
    slicer: ProjectSlicer,
    destination: Path,
    *,
    max_memory_bytes: int,
    max_output_bytes: int,
    timeout_seconds: float,
) -> None:
    """Write the project saved by ``slicer`` for the other one at ``destination``."""
    module = native()
    if module is None:
        raise ProjectConversionError(ThumbnailFailureReason.UNSUPPORTED_FORMAT)
    try:
        module.convert_project(  # type: ignore[attr-defined]
            str(source),
            str(destination),
            _DIRECTIONS[slicer],
            max_memory_bytes=max_memory_bytes,
            max_output_bytes=max_output_bytes,
            timeout_ns=int(timeout_seconds * 1e9),
        )
    except module.ProjectConversionError as exc:  # type: ignore[attr-defined]
        error_class, code = exc.args
        raise ProjectConversionError(failure_reason(error_class, code)) from exc
    except OSError as exc:
        raise ProjectConversionError(ThumbnailFailureReason.STORAGE) from exc


def encode_failure(reason: Failure) -> bytes:
    return FAILURE_MAGIC + reason.value.encode("ascii")


def decode_reply(payload: bytes) -> STLManifest:
    """The output's size and digest, or the refusal the worker reported."""
    if not payload.startswith(FAILURE_MAGIC):
        return decode_manifest(payload)
    try:
        value = payload[len(FAILURE_MAGIC) :].decode("ascii")
    except UnicodeDecodeError:
        raise MeshWorkerError(ThumbnailFailureReason.WORKER_FAILED) from None
    if value in ConversionFailure:
        raise ProjectConversionError(ConversionFailure(value))
    if value in ThumbnailFailureReason:
        raise ProjectConversionError(ThumbnailFailureReason(value))
    raise MeshWorkerError(ThumbnailFailureReason.WORKER_FAILED)


@contextmanager
def prepare(
    path: Path, *, slicer: ProjectSlicer, expected_sha256: str, workspace: Path
) -> Iterator[PreparedSTL]:
    """Convert the project ``slicer`` saved in a supervised worker.

    Holds the verified output open. Raises :class:`ProjectConversionError` for
    a refused project and :class:`MeshWorkerError` when supervision stops the
    worker.
    """
    if not available():
        raise ProjectConversionError(ThumbnailFailureReason.UNSUPPORTED_FORMAT)
    try:
        source_bytes = path.stat().st_size
    except OSError as exc:
        raise MeshWorkerError(ThumbnailFailureReason.STORAGE) from exc
    with native_packages.prepare_output(
        "app.modules.media.project_conversion_worker",
        {"slicer": slicer.value, "expected_sha256": expected_sha256},
        source=path,
        source_suffix=".3mf",
        output_name=OUTPUT_NAME,
        output_bytes=output_limit(source_bytes),
        workspace=workspace,
        decode=decode_reply,
    ) as prepared:
        yield prepared


def main(argv: list[str]) -> int:
    """``--require``: exit non-zero unless the converter loads here (image build)."""
    if argv != ["--require"]:
        print("usage: python -m app.modules.media.project_conversion --require")
        return 2
    loaded = available()
    print(f"project_conversion available={'true' if loaded else 'false'}")
    return 0 if loaded else 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
