"""Rate-limited routes must have independent durable operation names."""

from collections.abc import Iterator

from app.api.admission import RequestLimit
from app.main import app


def _rate_limiters_in(target: object) -> Iterator[RequestLimit]:
    """Every rate limiter reachable from an app or router, mounts included."""
    for route in getattr(target, "routes", ()):
        dependant = getattr(route, "dependant", None)
        if dependant is not None:
            for dep in [dependant, *dependant.dependencies]:
                if isinstance(dep.call, RequestLimit):
                    yield dep.call
        # A router included with `include_router` shows up as an opaque
        # `_IncludedRouter` holding the real router; a mount holds a sub-app.
        for nested in (
            getattr(route, "original_router", None),
            getattr(route, "app", None),
        ):
            if nested is not None and nested is not target:
                yield from _rate_limiters_in(nested)


class TestRateLimiterIsolation:
    def test_every_rate_limited_route_has_a_durable_window(self):
        operations = {limit.operation for limit in _rate_limiters_in(app)}
        assert operations == {
            "login",
            "refresh",
            "pairing.claim",
            "bed-label",
            "bed-label-clear",
            "share",
            "shared-collection",
            "print-request",
            "print-request-status",
            "energy",
            "upload.create",
            "upload.plan",
            "upload.chunk",
            "upload.finalize",
            "upload.part",
            "setup.session",
            "setup.preview",
            "setup.storage",
            "setup.complete",
        }
