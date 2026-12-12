"""How much mesh this host can afford, which is not a constant.

A fixed triangle ceiling is wrong in both directions: generous enough for a
32 GB workstation, it OOM-kills a 2 GB Raspberry Pi; tight enough for the Pi, it
refuses thumbnails the workstation would render in a second. So the effective
ceiling is derived at runtime from the memory actually available, divided by how
many renders may run at once (issue #29).

The mesh policy uses the process memory limit even on hosts where the visible
physical memory is larger. The cgroup and host detection cases live with
`app.core.host_memory`. A render uses its admitted allowance, so adding an idle
slot must not shrink a job's budget.

**Failing closed on unknown cost.** `_exceeds_cap` permits an unknown triangle
estimate only after a successful stat proves the source fits the byte budget.
That keeps an unreadable stat or disabled byte ceiling from authorising an
unbounded full-mesh allocation.

`_reclaim_memory` is the other half: a loaded mesh's arrays are returned to the
OS between files so a long library scan's RSS does not only ever climb. It is
best-effort by construction — it must never raise, whatever libc offers.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from printstash_core.mesh.similarity import GeometryError

from app.core.config import _overlay
from app.modules.media import (
    mesh_policy,
    native_process,
)
from app.modules.media.three_mf_scene import read_scene
from tests.factories import content
from tests.factories.geometry import three_mf

from .._meshes import _write_binary_stl


class TestDetectMemoryLimitBytes:
    def test_reports_the_container_ceiling_to_mesh_callers(self, monkeypatch):
        def read(path, *args, **kwargs):
            if str(path) == "/sys/fs/cgroup/memory.max":
                return "536870912"
            if str(path) == "/proc/meminfo":
                return "MemTotal: 8388608 kB"
            raise OSError("absent")

        monkeypatch.setattr(Path, "read_text", read)
        assert mesh_policy.detect_memory_limit_bytes() == 512 * 1024**2


class TestRamTriangleCap:
    @pytest.mark.parametrize("suffix,cost", [(".stl", 3000), (".3mf", 3600)])
    def test_uses_the_admitted_memory_allowance(self, monkeypatch, suffix, cost):
        from app.runtime.native_admission import Resources
        from app.runtime.native_runtime import admit

        monkeypatch.setitem(_overlay, "mesh_memory_budget_fraction", 0.5)
        with admit(Resources(1, 72000), Resources(4, 288000), checkpoint=lambda: None):
            assert mesh_policy.ram_triangle_cap(suffix) == 72000 // cost

    def test_weighs_a_lib3mf_scene_by_its_lighter_cost(self, monkeypatch) -> None:
        from app.runtime.native_admission import Resources
        from app.runtime.native_runtime import admit

        monkeypatch.setitem(_overlay, "mesh_memory_budget_fraction", 0.5)
        with admit(Resources(1, 72000), Resources(4, 288000), checkpoint=lambda: None):
            assert mesh_policy.ram_triangle_cap(".3mf", lib3mf=True) == 72000 // 600

    def test_uses_current_host_capacity(self, monkeypatch) -> None:
        monkeypatch.setattr(native_process, "memory_limit_bytes", lambda: 4 * 1024**3)
        monkeypatch.setitem(_overlay, "mesh_memory_budget_fraction", 0.5)

        assert mesh_policy.ram_triangle_cap(".stl") == (2 * 1024**3) // 3000

    @pytest.mark.parametrize(
        "suffix,cost", [(".stl", 3000), (".3mf", 3600)], ids=["stl", "3mf"]
    )
    def test_applies_format_specific_geometry_cost(
        self, monkeypatch, suffix, cost
    ) -> None:
        monkeypatch.setattr(native_process, "memory_limit_bytes", lambda: 4 * 1024**3)
        monkeypatch.setitem(_overlay, "mesh_memory_budget_fraction", 0.5)

        assert mesh_policy.ram_triangle_cap(suffix) == (2 * 1024**3) // cost

    def test_concurrency_does_not_reduce_an_idle_jobs_capacity(
        self, monkeypatch
    ) -> None:
        monkeypatch.setattr(native_process, "memory_limit_bytes", lambda: 4 * 1024**3)
        monkeypatch.setitem(_overlay, "mesh_memory_budget_fraction", 0.5)
        monkeypatch.setitem(_overlay, "max_render_jobs", 1)
        one = mesh_policy.ram_triangle_cap(".stl")
        monkeypatch.setitem(_overlay, "max_render_jobs", 4)

        assert mesh_policy.ram_triangle_cap(".stl") == one

    def test_ram_cap_disabled_when_fraction_zero(self, monkeypatch) -> None:
        monkeypatch.setitem(_overlay, "mesh_memory_budget_fraction", 0)

        assert mesh_policy.ram_triangle_cap(".stl") is None

    def test_undetected_memory_retains_bounded_geometry(self, monkeypatch) -> None:
        monkeypatch.setitem(_overlay, "mesh_memory_budget_fraction", 0.5)
        monkeypatch.setattr(native_process, "memory_limit_bytes", lambda: None)

        assert mesh_policy.ram_triangle_cap(".stl") == (2 * 1024**3) // 3000


class TestExceedsCap:
    def test_3mf_keeps_the_global_source_byte_ceiling(self, tmp_path, monkeypatch):
        source = tmp_path / "bytes.3mf"
        source.write_bytes(
            content.zip_bytes({"Metadata/unused.bin": b"x" * 1024**2}, compress=False)
        )
        monkeypatch.setitem(_overlay, "mesh_max_load_mb", 1)

        assert mesh_policy.exceeds_cap(source) is True

    def test_3mf_with_disabled_byte_cap_still_uses_bounded_scene_admission(
        self, tmp_path, monkeypatch
    ):
        source = tmp_path / "bounded.3mf"
        source.write_bytes(three_mf(extras={"3D/unused.model": b"unreachable-" * 1000}))
        monkeypatch.setitem(_overlay, "mesh_max_load_mb", 0)
        monkeypatch.setitem(_overlay, "mesh_max_render_triangles", 100)

        assert mesh_policy.exceeds_cap(source) is False
        with pytest.raises(GeometryError, match="resource_limit"):
            read_scene(source, max_faces=3)

    def test_unknown_estimate_without_a_size_proof_uses_the_bounded_path(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        monkeypatch.setitem(_overlay, "mesh_max_load_mb", 1)
        monkeypatch.setitem(_overlay, "mesh_max_render_triangles", 100_000_000)
        p = tmp_path / "ghost.stl"
        _write_binary_stl(p, 10)

        original_stat = Path.stat

        def fake_stat(self, *args, **kwargs):
            if self == p:
                raise OSError("gone")
            return original_stat(self, *args, **kwargs)

        monkeypatch.setattr(Path, "stat", fake_stat)
        # A failed stat is not evidence that the file is small enough for an
        # unrestricted trimesh load. Real stat is restored by teardown.
        assert mesh_policy.exceeds_cap(p) is True

    def test_unknown_estimate_is_safe_when_the_byte_budget_is_proven(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        monkeypatch.setitem(_overlay, "mesh_max_load_mb", 1)
        p = tmp_path / "small.ply"
        p.write_bytes(b"ply\nend_header\n")
        monkeypatch.setattr(
            mesh_policy,
            "estimate_triangle_count",
            lambda *_a, **_k: None,
        )

        assert mesh_policy.exceeds_cap(p) is False


class TestReclaimMemory:
    def test_reclaim_memory_is_safe_to_call(self) -> None:
        # Must never raise, regardless of libc/platform — it's best-effort cleanup.
        mesh_policy.reclaim_memory()
