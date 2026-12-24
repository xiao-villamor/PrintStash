"""Every image is declared once, in `docker-bake.hcl`, and none is tagged unchecked.

The plan comes from the real `docker buildx bake --print`, which needs no daemon. The
release script runs against it with a recorder in place of the container commands.
"""

from __future__ import annotations

import importlib.util
import json
import os
import subprocess
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

from tests.paths import REPO_ROOT

SCRIPT = REPO_ROOT / "scripts/container_images.py"
VARIABLES = (
    "REGISTRY",
    "TAG",
    "DIGEST_ONLY",
    "CACHE_ARCH",
    "SOURCE",
    "REVISION",
    "VERSION",
)
PUBLISHED = {
    "api": "printstash-api",
    "api-lite": "printstash-api-lite",
    "frontend": "printstash-frontend",
    "unified": "printstash",
}


def _plan(target: str = "publish", **variables: str) -> dict[str, Any]:
    environment = {k: v for k, v in os.environ.items() if k not in VARIABLES}
    printed = subprocess.run(
        ["docker", "buildx", "bake", "-f", "docker-bake.hcl", target, "--print"],
        cwd=REPO_ROOT,
        env=environment | variables,
        capture_output=True,
        check=True,
        text=True,
    )
    return json.loads(printed.stdout)


def _tags(plan: dict[str, Any]) -> dict[str, list[str]]:
    return {name: target["tags"] for name, target in plan["target"].items()}


class TestBakeFile:
    def test_builds_the_single_container_by_default(self) -> None:
        plan = _plan("default")

        assert plan["target"]["unified"]["output"] == [{"type": "docker"}]
        assert plan["target"]["unified"]["contexts"] == {
            "api-image": "target:api",
            "frontend-image": "target:frontend",
        }

    def test_names_local_images_without_a_registry(self) -> None:
        assert _tags(_plan()) == {
            target: [f"{image}:local"] for target, image in PUBLISHED.items()
        }

    def test_tags_images_for_a_registry(self) -> None:
        plan = _plan(REGISTRY="ghcr.io/Example", TAG="1.2.3")

        assert _tags(plan) == {
            target: [f"ghcr.io/example/{image}:1.2.3"]
            for target, image in PUBLISHED.items()
        }

    def test_pushes_a_release_build_without_a_tag(self) -> None:
        plan = _plan(REGISTRY="ghcr.io/example", DIGEST_ONLY="true")

        assert _tags(plan) == {
            target: [f"ghcr.io/example/{image}"] for target, image in PUBLISHED.items()
        }
        for target in plan["target"].values():
            assert target["output"] == [
                {
                    "type": "image",
                    "push-by-digest": "true",
                    "name-canonical": "true",
                    "push": "true",
                }
            ]

    @pytest.mark.parametrize(
        ("target", "variant"), [("api", "full"), ("api-lite", "lite")], ids=str
    )
    def test_builds_each_api_variant(self, target: str, variant: str) -> None:
        arguments = _plan()["target"][target]["args"]

        assert arguments == {"PRINTSTASH_VARIANT": variant}

    def test_labels_an_image_with_its_commit(self) -> None:
        plan = _plan(REVISION="abc", VERSION="1.2.3", SOURCE="https://example.test/r")

        for target in plan["target"].values():
            labels = target["labels"]
            assert labels["org.opencontainers.image.revision"] == "abc"
            assert labels["org.opencontainers.image.version"] == "1.2.3"
            assert labels["org.opencontainers.image.source"] == "https://example.test/r"
            assert labels["org.opencontainers.image.licenses"] == "Elastic-2.0"

    def test_leaves_unknown_facts_out_of_the_labels(self) -> None:
        for target in _plan()["target"].values():
            assert "org.opencontainers.image.revision" not in target["labels"]
            assert "org.opencontainers.image.version" not in target["labels"]

    def test_uses_no_remote_cache_by_default(self) -> None:
        for target in _plan()["target"].values():
            assert not target.get("cache-from")
            assert not target.get("cache-to")

    def test_keeps_the_layer_cache_of_each_architecture_apart(self) -> None:
        targets = _plan(CACHE_ARCH="arm64")["target"]

        written = {
            cache["scope"]
            for target in targets.values()
            for cache in target.get("cache-to", [])
        }
        assert written == {
            "printstash-api-arm64",
            "printstash-api-lite-arm64",
            "printstash-unified-arm64",
        }
        for target in targets.values():
            assert {cache["scope"] for cache in target["cache-from"]} == written


@pytest.fixture
def script(monkeypatch: pytest.MonkeyPatch) -> ModuleType:
    for name in VARIABLES:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("REGISTRY", "localhost:5000/Example")
    spec = importlib.util.spec_from_file_location("container_images", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def pulled(script: ModuleType, monkeypatch: pytest.MonkeyPatch) -> list[str]:
    references: list[str] = []
    monkeypatch.setattr(script, "run", lambda *command: references.append(command[-1]))
    return references


def _metadata() -> dict[str, dict[str, str]]:
    return {
        target: {"containerimage.digest": f"sha256:{str(index) * 64}"}
        for index, target in enumerate(PUBLISHED)
    }


def _exported(root: Path) -> set[str]:
    return {str(path.relative_to(root)) for path in root.rglob("*") if path.is_file()}


class TestReleaseScript:
    def test_lists_the_published_images(
        self,
        script: ModuleType,
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        monkeypatch.setattr("sys.argv", ["container_images.py", "names"])

        assert script.main() == 0
        assert json.loads(capsys.readouterr().out) == list(PUBLISHED.values())

    def test_has_a_smoke_test_for_every_published_image(
        self, script: ModuleType
    ) -> None:
        assert script.SMOKES.keys() == PUBLISHED.keys()

    def test_smokes_every_image_by_digest_before_it_exports_any(
        self,
        script: ModuleType,
        monkeypatch: pytest.MonkeyPatch,
        pulled: list[str],
        tmp_path: Path,
    ) -> None:
        smoked: list[str] = []
        for name in PUBLISHED:

            def smoke(references: dict[str, str], target: str = name) -> None:
                assert not _exported(tmp_path)
                smoked.append(references[target])

            monkeypatch.setitem(script.SMOKES, name, smoke)

        script.verify(_metadata(), "arm64", tmp_path)

        assert smoked == [
            f"localhost:5000/example/{image}@sha256:{str(index) * 64}"
            for index, image in enumerate(PUBLISHED.values())
        ]
        assert pulled == smoked
        assert _exported(tmp_path) == {
            f"{image}/arm64--{str(index) * 64}"
            for index, image in enumerate(PUBLISHED.values())
        }

    def test_exports_nothing_when_a_smoke_test_fails(
        self,
        script: ModuleType,
        monkeypatch: pytest.MonkeyPatch,
        pulled: list[str],
        tmp_path: Path,
    ) -> None:
        def fail(references: dict[str, str]) -> None:
            raise subprocess.CalledProcessError(1, "smoke")

        for name in PUBLISHED:
            monkeypatch.setitem(script.SMOKES, name, lambda references: None)
        monkeypatch.setitem(script.SMOKES, "unified", fail)

        with pytest.raises(subprocess.CalledProcessError):
            script.verify(_metadata(), "amd64", tmp_path)

        assert _exported(tmp_path) == set()

    def test_refuses_an_image_without_a_smoke_test(
        self,
        script: ModuleType,
        monkeypatch: pytest.MonkeyPatch,
        pulled: list[str],
        tmp_path: Path,
    ) -> None:
        monkeypatch.delitem(script.SMOKES, "frontend")

        with pytest.raises(SystemExit, match="No smoke test in SMOKES for: frontend"):
            script.verify(_metadata(), "amd64", tmp_path)

        assert pulled == []

    @pytest.mark.parametrize(
        "metadata",
        [
            {},
            {"containerimage.digest": ""},
            {"containerimage.digest": "sha256:abc"},
            {"containerimage.digest": f"sha256:{'a' * 64} --privileged"},
        ],
        ids=["absent", "empty", "short", "trailing-text"],
    )
    def test_refuses_a_build_without_a_digest(
        self,
        script: ModuleType,
        pulled: list[str],
        tmp_path: Path,
        metadata: dict[str, str],
    ) -> None:
        with pytest.raises(SystemExit, match="no digest for unified"):
            script.verify(_metadata() | {"unified": metadata}, "amd64", tmp_path)

        assert pulled == []
