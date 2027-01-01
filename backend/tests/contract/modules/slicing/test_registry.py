"""The optional operator registry isolates discovery failures and never leaks paths."""

import json
import os

import pytest

from app.core.config import _overlay
from app.core.errors import ErrorKind, OperationError
from app.modules.slicing import provider
from tests.factories.slicing import CONFIG, RUNNER


def entry(identifier="desk", execution="desktop", **overrides):
    return {
        "id": identifier,
        "label": identifier.title(),
        "execution": execution,
        "runner": str(RUNNER),
        "config": str(CONFIG),
        "enabled": True,
    } | overrides


@pytest.fixture
def registration(tmp_path):
    path = tmp_path / "private registry.json"
    _overlay.update(
        slicing_runner=str(RUNNER),
        slicing_config=str(CONFIG),
        slicing_providers=str(path),
    )

    def publish(*items):
        path.write_text(json.dumps({"providers": items}))
        return path

    return publish


def catalog(tmp_path, key):
    home = tmp_path / key
    home.mkdir()
    path = home / "profiles.json"
    path.write_text(json.dumps(json.loads(CONFIG.read_bytes()) | {"fault": "count"}))
    return path


class TestProviderRegistry:
    @pytest.mark.parametrize("data", [entry("browser"), entry(execution="browser")])
    def test_prevents_claiming_the_browser_runtime(self, registration, data):
        registration(data)
        with pytest.raises(OperationError) as exc:
            provider.engines()
        assert exc.value.code == "slicing_registry_invalid"

    def test_discovers_registered_installations(self, registration):
        registration(
            entry("native", "server"),
            entry(),
            entry("boxed", "container"),
            entry("hidden", enabled=False),
        )

        result = provider.engines()

        assert result.enabled
        assert [(r.id, r.execution, r.label) for r in result.engines] == [
            ("native", "server", "Native"),
            ("desk", "desktop", "Desk"),
            ("boxed", "container", "Boxed"),
        ]
        assert len({r.provider_sha256 for r in result.engines}) == 3
        assert result.unavailable == ()
        assert "unavailable" not in result.model_dump()
        assert str(RUNNER) not in result.model_dump_json()
        assert str(CONFIG) not in result.model_dump_json()
        assert result.engines[1] == provider.discovery("desk").identity

    @pytest.mark.parametrize(
        "data",
        [
            b"{",
            b"[]",
            b"{}",
            b'{"providers":[],"providers":[]}',
            b'{"providers":[],"extra":false}',
            b'{"providers":null}',
            {"providers": [entry(), entry()]},
            {"providers": [entry(str(i)) for i in range(5)]},
            {"providers": [entry(enabled=1)]},
            {"providers": [entry("bad/../id")]},
            {"providers": [entry(label=" ")]},
            {"providers": [entry(execution="web")]},
            {"providers": [entry(runner="orca")]},
            {"providers": [entry(config="local.json")]},
            {"providers": [entry(config="/tmp/\x00")]},
            {"providers": [entry(args=["--print"])]},
            b'{"providers":[]}' + b" " * 65536,
        ],
        ids=[
            "invalid",
            "array",
            "missing",
            "duplicate-key",
            "unknown",
            "null",
            "duplicate-id",
            "limit",
            "boolean",
            "identifier",
            "label",
            "mode",
            "runner",
            "config",
            "control",
            "arguments",
            "oversize",
        ],
    )
    def test_rejects_malformed_registry(self, registration, data):
        path = registration()
        path.write_bytes(data if isinstance(data, bytes) else json.dumps(data).encode())

        with pytest.raises(OperationError) as problem:
            provider.engines()

        assert str(problem.value) == "slicing_registry_invalid"
        assert problem.value.kind is ErrorKind.UNAVAILABLE

    @pytest.mark.parametrize("kind", ["missing", "relative", "directory", "fifo"])
    def test_rejects_unreadable_registry(self, registration, kind):
        path = registration()
        path.unlink()
        if kind == "relative":
            _overlay["slicing_providers"] = path.name
        if kind == "directory":
            path.mkdir()
        if kind == "fifo":
            os.mkfifo(path)

        with pytest.raises(OperationError, match="^slicing_registry_invalid$"):
            provider.engines()

    def test_reports_disconnected_installations(self, registration, tmp_path):
        bad = tmp_path / "bad.json"
        bad.write_bytes(b"{}")
        registration(
            entry("online", "server"),
            entry("offline", runner=str(tmp_path / "missing")),
            entry("broken", config=str(bad)),
            entry("removed", config=str(tmp_path / "gone")),
        )

        result = provider.engines()

        assert [r.id for r in result.engines] == ["online"]
        assert [r.id for r in result.unavailable] == ["offline", "broken", "removed"]
        assert [r.execution for r in result.unavailable] == ["desktop"] * 3
        assert str(tmp_path) not in result.model_dump_json()
        with pytest.raises(OperationError) as problem:
            provider.catalog("offline")
        assert problem.value.kind is ErrorKind.UNAVAILABLE
        assert provider.discovery("online").profiles[0].machine_model == "Test printer"

        registration(entry("offline", runner=str(tmp_path / "missing")))
        unavailable = provider.engines()
        assert unavailable.enabled
        assert not unavailable.engines
        assert unavailable.unavailable[0].id == "offline"

    @pytest.mark.parametrize("identifier", ["invalid", "disabled", "orca"])
    def test_declines_unknown_selection(self, registration, identifier):
        registration(entry(), entry("disabled", enabled=False))

        with pytest.raises(OperationError) as problem:
            provider.discovery(identifier)

        assert problem.value.kind is ErrorKind.NOT_FOUND
        assert problem.value.code == "slicing_unavailable"

    @pytest.mark.parametrize(
        "entries", [[], [entry(enabled=False)]], ids=["empty", "disabled"]
    )
    def test_reflects_disabled_registry(self, registration, entries):
        registration(*entries)

        assert provider.engines().model_dump(mode="json") == {
            "engines": [],
            "enabled": False,
        }
        assert not provider.enabled()
        with pytest.raises(OperationError, match="slicing_unavailable"):
            provider.require_enabled()

    def test_caches_each_display_identity(self, registration, tmp_path):
        configs = [catalog(tmp_path, key) for key in ("desk", "local")]
        registration(
            entry(config=str(configs[0])),
            entry("local", "server", config=str(configs[1])),
        )
        first = provider.engines()

        assert provider.discovery("desk").identity == first.engines[0]
        assert provider.discovery("local").identity == first.engines[1]
        assert [(path.parent / "calls").read_text() for path in configs] == [
            "catalog\n"
        ] * 2

        configs[1].write_bytes(configs[1].read_bytes() + b" ")
        second = provider.engines()

        assert first.engines[0] == second.engines[0]
        assert first.engines[1].provider_sha256 != second.engines[1].provider_sha256
        provider.catalog("desk")
        assert [(path.parent / "calls").read_text() for path in configs] == [
            "catalog\ncatalog\n"
        ] * 2

    def test_does_not_accept_provider_metadata_from_runner(
        self, registration, tmp_path
    ):
        path = catalog(tmp_path, "desk")
        fake = {
            "id": "alternate",
            "label": "Primary",
            "execution": "server",
            "provider_sha256": "a" * 64,
        }
        path.write_text(json.dumps(json.loads(path.read_bytes()) | {"binding": fake}))
        registration(entry(config=str(path)))

        with pytest.raises(OperationError, match="slicing_unavailable"):
            provider.discovery("desk")

        assert not provider.engines().engines
