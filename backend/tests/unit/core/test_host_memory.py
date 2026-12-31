"""Native work must respect the tightest visible memory ceiling.

Simulate the entire set of readable files so a low limit on the runner cannot
hide a failure to read a service, parent slice or container limit.
"""

from pathlib import Path

import pytest

from app.core.host_memory import memory_limit_bytes


def _expose(monkeypatch, files: dict[str, str]) -> None:
    def read(path, *args, **kwargs):
        try:
            return files[str(path)]
        except KeyError as exc:
            raise OSError("absent") from exc

    monkeypatch.setattr(Path, "read_text", read)


class TestMemoryLimitBytes:
    @pytest.mark.parametrize(
        ("v2", "v1", "expected"),
        [
            ("2147483648", None, 2 * 1024**3),
            (None, "1073741824", 1024**3),
            ("max", str(1 << 63), 8 * 1024**3),
            ("17179869184", None, 8 * 1024**3),
            ("invalid", "invalid", 8 * 1024**3),
        ],
        ids=["v2", "v1", "unlimited", "smaller-host", "invalid"],
    )
    def test_uses_the_smallest_finite_limit(self, monkeypatch, v2, v1, expected):
        files = {"/proc/meminfo": "MemTotal: 8388608 kB"}
        if v2 is not None:
            files["/sys/fs/cgroup/memory.max"] = v2
        if v1 is not None:
            files["/sys/fs/cgroup/memory/memory.limit_in_bytes"] = v1
        _expose(monkeypatch, files)

        assert memory_limit_bytes() == expected

    def test_returns_unknown_when_no_source_is_readable(self, monkeypatch):
        _expose(monkeypatch, {})

        assert memory_limit_bytes() is None

    @pytest.mark.parametrize(
        "membership",
        ["1:cpu:/slice", "0::/", "0::/../outside", "0::/" + "/".join(["slice"] * 129)],
    )
    def test_ignores_unusable_cgroup_membership(self, monkeypatch, membership):
        files = {
            "/proc/self/cgroup": membership,
            "/sys/fs/cgroup/memory.max": "max",
            "/proc/meminfo": "MemTotal:       8388608 kB\n",
        }

        _expose(monkeypatch, files)

        assert memory_limit_bytes() == 8 * 1024**3

    @pytest.mark.parametrize(
        "parent,child,expected",
        [("max", "1073741824", 1073741824), ("536870912", "max", 536870912)],
        ids=["service-limit", "parent-slice-limit"],
    )
    def test_detects_effective_nested_cgroup_limit(
        self, monkeypatch, parent, child, expected
    ):
        files = {
            "/proc/self/cgroup": "0::/test.slice/printstash.service\n",
            "/sys/fs/cgroup/memory.max": "max",
            "/sys/fs/cgroup/test.slice/memory.max": parent,
            "/sys/fs/cgroup/test.slice/printstash.service/memory.max": child,
            "/proc/meminfo": "MemTotal:       8388608 kB\n",
        }

        _expose(monkeypatch, files)

        assert memory_limit_bytes() == expected
