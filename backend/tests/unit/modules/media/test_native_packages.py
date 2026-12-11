"""Versioned entry points of ``printstash_native`` and their adapters."""

from __future__ import annotations

import io
import resource
import sys
from types import SimpleNamespace

import pytest

from app.modules.media import canonical_3mf, native_packages, project_conversion
from app.modules.media.mesh_contracts import ThumbnailFailureReason
from app.modules.media.mesh_isolation import MeshWorkerError
from app.modules.media.native_packages import NativeEntry

ENTRIES = [canonical_3mf.WRITER, project_conversion.CONVERTER]


@pytest.fixture
def entry() -> NativeEntry:
    return NativeEntry("example", "EXAMPLE_ABI", 3)


class TestNativeEntry:
    def test_accepts_a_module_speaking_its_contract(self, entry, monkeypatch):
        module = SimpleNamespace(EXAMPLE_ABI=3)
        monkeypatch.setitem(sys.modules, "printstash_native", module)

        assert entry.module() is module

    def test_refuses_a_module_with_another_contract(self, entry, monkeypatch):
        monkeypatch.setitem(
            sys.modules, "printstash_native", SimpleNamespace(EXAMPLE_ABI=4)
        )

        assert entry.module() is None

    def test_refuses_a_module_without_the_entry_point(self, entry, monkeypatch):
        monkeypatch.setitem(sys.modules, "printstash_native", SimpleNamespace(ABI=2))

        assert entry.available() is False

    def test_reports_a_missing_module_as_unavailable(self, entry, monkeypatch):
        monkeypatch.setitem(sys.modules, "printstash_native", None)

        assert entry.available() is False

    def test_keeps_its_first_verdict(self, entry, monkeypatch):
        monkeypatch.setitem(sys.modules, "printstash_native", None)
        assert entry.available() is False
        monkeypatch.setitem(
            sys.modules, "printstash_native", SimpleNamespace(EXAMPLE_ABI=3)
        )

        assert entry.available() is False

    @pytest.mark.parametrize("adapter", ENTRIES, ids=lambda adapter: adapter.name)
    def test_each_adapter_checks_its_own_contract(self, adapter, monkeypatch):
        monkeypatch.setattr(adapter, "_module", NativeEntry("x", "X", 1)._module)
        others = {other.abi_attribute: other.abi + 1 for other in ENTRIES}
        module = SimpleNamespace(**{**others, adapter.abi_attribute: adapter.abi})
        monkeypatch.setitem(sys.modules, "printstash_native", module)

        assert adapter.module() is module


class TestPrepareOutput:
    def test_reports_an_unreadable_source_as_storage(self, tmp_path):
        with pytest.raises(MeshWorkerError) as refused:
            with native_packages.prepare_output(
                "app.modules.media.canonical_3mf_worker",
                {},
                source=tmp_path / "missing.stl",
                source_suffix=".stl",
                output_name="out.3mf",
                output_bytes=1,
                workspace=tmp_path,
            ):
                pytest.fail("a missing source starts no worker")

        assert refused.value.reason is ThumbnailFailureReason.STORAGE


class TestWorkerMemory:
    def test_refuses_to_run_without_an_address_space_cap(self, monkeypatch):
        monkeypatch.setattr(
            resource,
            "getrlimit",
            lambda _limit: (resource.RLIM_INFINITY, resource.RLIM_INFINITY),
        )

        with pytest.raises(RuntimeError, match="without an address-space cap"):
            native_packages.worker_memory_bytes()

    def test_leaves_half_of_the_unmapped_cap(self, monkeypatch):
        monkeypatch.setattr(resource, "getrlimit", lambda _limit: (1000, 1000))
        monkeypatch.setattr(native_packages, "_mapped_bytes", lambda: 400)

        assert native_packages.worker_memory_bytes() == 300

    def test_refuses_a_worker_already_at_its_cap(self, monkeypatch):
        monkeypatch.setattr(resource, "getrlimit", lambda _limit: (1000, 1000))
        monkeypatch.setattr(native_packages, "_mapped_bytes", lambda: 1000)

        with pytest.raises(MeshWorkerError) as refused:
            native_packages.worker_memory_bytes()

        assert refused.value.reason is ThumbnailFailureReason.RESOURCE_LIMIT

    def test_counts_nothing_mapped_off_linux(self, monkeypatch):
        monkeypatch.setattr(native_packages.sys, "platform", "darwin")

        assert native_packages._mapped_bytes() == 0

    def test_reads_the_mapped_size_on_linux(self, monkeypatch):
        monkeypatch.setattr(native_packages.sys, "platform", "linux")
        status = io.StringIO("Name:\tpython\nVmSize:\t  2048 kB\n")
        monkeypatch.setattr(
            native_packages, "open", lambda _path: status, raising=False
        )

        assert native_packages._mapped_bytes() == 2048 * 1024

    def test_refuses_a_status_without_its_mapped_size(self, monkeypatch):
        monkeypatch.setattr(native_packages.sys, "platform", "linux")
        status = io.StringIO("Name:\tpython\n")
        monkeypatch.setattr(
            native_packages, "open", lambda _path: status, raising=False
        )

        with pytest.raises(RuntimeError, match="VmSize missing"):
            native_packages._mapped_bytes()
