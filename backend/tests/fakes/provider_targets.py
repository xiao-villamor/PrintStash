"""Compatibility facade for shared notification provider fakes."""

from printstash_core_testkit.provider_targets import (
    FLAKY_FAILURES,
    ROBOT_SECRET,
    build_provider_app,
)

__all__ = ["FLAKY_FAILURES", "ROBOT_SECRET", "build_provider_app"]
