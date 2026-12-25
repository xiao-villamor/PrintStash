"""Scratch admission for backend tests that exercise real storage."""

from __future__ import annotations

import os
import shutil
import tempfile
from pathlib import Path

import pytest

from app.core.config import settings
from app.modules.storage.capacity_policy import CapacityPolicy
from tests.paths import TESTS_DIR


def preflight_scratch(config: pytest.Config) -> None:
    if config.option.collectonly or hasattr(config, "workerinput"):
        return
    if needs_scratch(config.args):
        check_scratch(config.option.basetemp)


def needs_scratch(targets: list[str]) -> bool:
    for target in targets:
        name, _, node = target.partition("::")
        path = Path(name).resolve()
        for tier in ("integration", "contract", "e2e"):
            root = TESTS_DIR / tier
            if root.is_relative_to(path):
                return True
            if path.is_relative_to(root):
                if (
                    not node
                    or tier == "e2e"
                    or "storage" in path.relative_to(root).parts
                ):
                    return True
    return False


def check_scratch(basetemp: str | None = None) -> None:
    policy = CapacityPolicy(
        settings.storage_min_free_bytes, settings.storage_min_free_percent
    )
    debug_root = os.environ.get("PYTEST_DEBUG_TEMPROOT")
    if basetemp:
        remedy = "Choose a fresh --basetemp path on a volume with more free space."
    else:
        source = "PYTEST_DEBUG_TEMPROOT" if debug_root else "TMPDIR"
        remedy = (
            f"Set {source} to a writable directory on a volume with more free space."
        )
    try:
        root = (
            Path(basetemp).absolute().parent
            if basetemp
            else Path(debug_root or tempfile.gettempdir())
        )
        volume = "/tmp" if root == Path("/tmp") else f"device {root.stat().st_dev}"
        usage = shutil.disk_usage(root)
    except OSError:
        raise pytest.UsageError(
            f"Cannot measure test scratch volume. {remedy}"
        ) from None

    required = policy.headroom(usage.total)
    if usage.free < required:
        raise pytest.UsageError(
            f"Test scratch volume {volume} has insufficient space "
            f"(free={usage.free} bytes, required={required} bytes). {remedy}"
        )
