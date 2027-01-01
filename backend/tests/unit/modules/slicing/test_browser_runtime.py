"""The browser can execute only a complete runtime pinned by PrintStash.

The operator supplies local files. A modified script, an uninstalled preset
or a linked directory must never become executable content on the app origin.
"""

import hashlib
import json
import os
import socket

import pytest

from app.core.config import _overlay
from app.core.errors import ErrorKind, OperationError
from app.modules.slicing import browser_runtime
from tests.factories.slicing import PROFILE
from tests.factories.slicing_browser import (
    CHUNK,
    HOST,
    OTHER,
    PRESET,
    WASM,
    browser_bundle,
    browser_preset,
    trust_bundle,
)


@pytest.fixture
def bundle(tmp_path, monkeypatch):
    return browser_bundle(tmp_path, monkeypatch)


def _invalid():
    for operation in (
        browser_runtime.catalog,
        lambda: browser_runtime.read_asset(HOST),
    ):
        with pytest.raises(OperationError, match="slicing_browser_invalid") as exc:
            operation()
        assert exc.value.kind == ErrorKind.UNAVAILABLE


class TestBrowserRuntime:
    def test_leaves_an_unconfigured_browser_engine_disabled(self, monkeypatch):
        monkeypatch.setitem(_overlay, "slicing_browser_runtime", "")

        assert not browser_runtime.enabled()
        for operation in (
            browser_runtime.catalog,
            lambda: browser_runtime.read_asset(HOST),
        ):
            with pytest.raises(OperationError, match="slicing_unavailable") as exc:
                operation()
            assert exc.value.kind == ErrorKind.NOT_FOUND

    def test_reads_the_verified_operator_catalog(self, bundle):
        _, content = bundle

        catalog = browser_runtime.catalog()

        assert browser_runtime.enabled()
        assert catalog.identity.id == "browser"
        assert catalog.identity.name == catalog.identity.label == "Muon3D"
        assert catalog.identity.version == "0.6.0-m1.9"
        assert catalog.identity.execution == "browser"
        assert (
            catalog.identity.binary_sha256 == hashlib.sha256(content[WASM]).hexdigest()
        )
        assert not catalog.identity.capabilities
        first, second = catalog.profiles
        assert (first.id, second.id) == (PRESET[:-5], OTHER[:-5])
        assert first.sha256 == hashlib.sha256(content[PRESET]).hexdigest()
        assert first.machine == "First nozzle"
        assert second.machine_model == "Second"
        assert first.filament == "Spool"
        assert first.material == "PLA"
        assert first.filament_diameter_mm == 1.75
        assert first.initial_layer_height_mm == 0.22
        assert first.skirt_distance_mm == 3.5
        assert first.layer_heights_mm == (0.12, 0.16, 0.2, 0.24, 0.28)
        assert first.defaults.model_dump(mode="json") == {
            **PROFILE.defaults.model_dump(mode="json"),
            "outer_wall_speed": 120,
            "enable_support": True,
            "sparse_infill_density": 27,
        }
        assert first.bed.model_dump(mode="json") == {
            "width": 250,
            "depth": 160,
            "height": 220,
            "origin_x": -1,
            "origin_y": -2,
            "exclusions": [
                {"left": -125, "front": -80, "right": -117, "back": -75},
                {"left": -75, "front": -75, "right": -69, "back": -68},
            ],
        }
        assert "unpublished" not in catalog.model_dump_json()

    def test_binds_the_available_profiles_to_the_provider(self, bundle):
        folder, content = bundle
        both = browser_runtime.catalog().identity
        (folder / OTHER).unlink()
        first = browser_runtime.catalog()
        assert [p.id for p in first.profiles] == [PRESET[:-5]]
        assert first.identity == browser_runtime.catalog().identity
        with pytest.raises(OperationError, match="slicing_unavailable"):
            browser_runtime.read_asset(OTHER)

        (folder / PRESET).unlink()
        (folder / OTHER).write_bytes(content[OTHER])
        second = browser_runtime.catalog()

        assert [p.id for p in second.profiles] == [OTHER[:-5]]
        identities = [both, first.identity, second.identity]
        assert len({identity.provider_sha256 for identity in identities}) == 3
        assert len({identity.binary_sha256 for identity in identities}) == 1

    def test_serves_only_current_verified_bytes(self, bundle):
        folder, content = bundle
        for name, data in content.items():
            media = (
                "application/wasm"
                if name.endswith(".wasm")
                else "application/json"
                if name.endswith(".json")
                else "application/javascript"
            )
            assert browser_runtime.read_asset(name) == (data, media)
            path = folder / name
            timestamp = path.stat().st_mtime_ns
            path.write_bytes(data[::-1])
            os.utime(path, ns=(timestamp, timestamp))
            with pytest.raises(OperationError, match="slicing_browser_invalid"):
                browser_runtime.read_asset(name)
            path.write_bytes(data)

    @pytest.mark.parametrize(
        "name",
        [
            "",
            ".",
            "./engine-st.wasm",
            "../engine-st.wasm",
            "..\\engine-st.wasm",
            "foo/../engine-st.wasm",
            "https://example.invalid/manifest.json",
            "file:///etc/passwd",
            "engine-st.wasm\0",
            "engine-st.wasm\n",
            "%2e%2e%2fengine-st.wasm",
            "/etc/passwd",
            "host-service.65ad13df900081e3.js",
            "engine-st.wasm.br",
            "engine-st.wasm%00",
            "ENGINE-ST.WASM",
            "manifest.json?x",
        ],
    )
    @pytest.mark.parametrize("enabled", [True, False])
    def test_rejects_names_outside_the_allowlist(
        self, bundle, monkeypatch, name, enabled
    ):
        folder, _ = bundle
        (folder / "host-service.65ad13df900081e3.js").write_bytes(b"private")
        if not enabled:
            monkeypatch.setitem(_overlay, "slicing_browser_runtime", "")

        with pytest.raises(OperationError, match="slicing_unavailable") as exc:
            browser_runtime.read_asset(name)

        assert exc.value.kind == ErrorKind.NOT_FOUND

    @pytest.mark.parametrize(
        "change", ["absent", "digest", "empty", "profile", "relative", "missing"]
    )
    def test_rejects_partial_or_modified_installations(
        self, bundle, monkeypatch, change
    ):
        folder, data = bundle
        if change == "absent":
            (folder / CHUNK).unlink()
        elif change == "digest":
            (folder / WASM).write_bytes(b"other")
        elif change == "empty":
            (folder / PRESET).unlink()
            (folder / OTHER).unlink()
        elif change == "profile":
            (folder / PRESET).write_bytes(data[OTHER])
        elif change == "relative":
            monkeypatch.setitem(_overlay, "slicing_browser_runtime", "relative")
        else:
            monkeypatch.setitem(
                _overlay, "slicing_browser_runtime", str(folder / "absent")
            )

        _invalid()

    @pytest.mark.parametrize(
        "change", ["parent", "directory", "script", "profile", "broken"]
    )
    def test_never_follows_local_links(self, bundle, monkeypatch, change):
        folder, _ = bundle
        if change in ("parent", "directory"):
            alias = folder.parent / "alias"
            alias.symlink_to(
                folder if change == "directory" else folder.parent,
                target_is_directory=True,
            )
            target = alias if change == "directory" else alias / folder.name
            monkeypatch.setitem(_overlay, "slicing_browser_runtime", str(target))
        else:
            source = folder / (CHUNK if change == "script" else OTHER)
            original = source.rename(folder.parent / "original")
            source.symlink_to(original if change != "broken" else folder / "missing")

        _invalid()

    @pytest.mark.parametrize("kind", ["file", "socket", "fifo", "directory"])
    def test_rejects_special_or_unbounded_files(self, bundle, kind):
        folder, _ = bundle
        target = folder / WASM
        target.unlink()
        with socket.socket(socket.AF_UNIX) as listener:
            if kind == "file":
                with target.open("wb") as stream:
                    stream.truncate(128 * 1024**2)
            elif kind == "socket":
                directory_fd = os.open(folder, os.O_DIRECTORY)
                try:
                    listener.bind(f"/proc/self/fd/{directory_fd}/{WASM}")
                finally:
                    os.close(directory_fd)
            elif kind == "fifo":
                os.mkfifo(target)
            else:
                target.mkdir()
            _invalid()

    @pytest.mark.parametrize(
        "case", ["coordinate", "ambiguous", "invalid", "truncated"]
    )
    def test_refuses_ambiguous_machine_controls(self, bundle, monkeypatch, case):
        folder, data = bundle
        value = browser_preset("Bad")
        if case == "coordinate":
            value["machine"]["printable_area"][0] = "-1x0"
        elif case == "ambiguous":
            value["process"]["outer_wall_speed"] = ["30", "120"]
        elif case == "invalid":
            value["process"]["outer_wall_speed"] = ["900"]
        data[PRESET] = b"{" if case == "truncated" else json.dumps(value).encode()
        (folder / PRESET).write_bytes(data[PRESET])
        trust_bundle(monkeypatch, data)

        _invalid()
