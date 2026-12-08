"""Versioned entry points of ``printstash_native`` and their adapters."""

from __future__ import annotations

import sys
from types import SimpleNamespace

import pytest

from app.modules.media import canonical_3mf, project_conversion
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
