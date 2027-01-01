"""Every image is declared once, in `docker-bake.hcl`, and none is tagged unchecked.

The plan comes from the real `docker buildx bake --print`, which needs no daemon. The
release script runs against it with a recorder in place of the container commands.
"""

from __future__ import annotations

import importlib.util
import json
import os
import re
import subprocess
from collections.abc import Callable
from pathlib import Path
from threading import Barrier, Event
from types import ModuleType
from typing import IO, Any

import pytest

from tests.paths import REPO_ROOT

SCRIPT = REPO_ROOT / "scripts/container_images.py"
VARIABLES = (
    "REGISTRY",
    "TAG",
    "DIGEST_ONLY",
    "CACHE",
    "CACHE_PUSH",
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
    return {name: target["tags"] for name, target in _published(plan).items()}


def _published(plan: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """The targets with a name to publish, without the steps they share."""
    return {
        name: target for name, target in plan["target"].items() if target.get("tags")
    }


class TestBakeFile:
    def test_builds_the_single_container_by_default(self) -> None:
        plan = _plan("default")

        assert plan["target"]["unified"]["output"] == [{"type": "docker"}]
        assert plan["target"]["unified"]["contexts"] == {
            "api-image": "target:_api-on-system",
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
        for target in _published(plan).values():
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

        for target in _published(plan).values():
            labels = target["labels"]
            assert labels["org.opencontainers.image.revision"] == "abc"
            assert labels["org.opencontainers.image.version"] == "1.2.3"
            assert labels["org.opencontainers.image.source"] == "https://example.test/r"
            assert labels["org.opencontainers.image.licenses"] == "Elastic-2.0"

    def test_leaves_unknown_facts_out_of_the_labels(self) -> None:
        for target in _published(_plan()).values():
            assert "org.opencontainers.image.revision" not in target["labels"]
            assert "org.opencontainers.image.version" not in target["labels"]

    def test_reads_the_layers_below_the_application(self) -> None:
        for target in _plan(CACHE="ghcr.io/Example/cache")["target"].values():
            assert {
                cache["ref"].rpartition("-")[0] for cache in target["cache-from"]
            } == {"ghcr.io/example/cache:compiled", "ghcr.io/example/cache:system"}

    def test_never_writes_them_from_an_application_build(self) -> None:
        targets = _plan(CACHE_PUSH="true")["target"]

        assert not any(targets[name].get("cache-to") for name in PUBLISHED)

    def test_saves_every_layer_that_builds_read(self) -> None:
        targets = _plan("layers", CACHE_PUSH="true")["target"]

        written = {
            cache["ref"]: cache["mode"]
            for target in targets.values()
            for cache in target.get("cache-to", [])
        }
        read = {cache["ref"] for cache in targets["_compiled"]["cache-from"]}
        assert written == dict.fromkeys(read, "max")

    def test_saves_nothing_unless_asked(self) -> None:
        for target in _plan("layers")["target"].values():
            assert not target.get("cache-to")

    def test_saves_everything_compiled_from_source(self) -> None:
        dockerfile = (REPO_ROOT / "backend/Dockerfile").read_text()
        assert _plan("layers")["target"]["_compiled"]["target"] == "compiled"

        (compiled,) = re.findall(
            r"^FROM scratch AS compiled\n(.*?)\n\n", dockerfile, re.M | re.S
        )
        saved = set(re.findall(r"--from=(\S+)", compiled))
        assert saved == {
            stage
            for builder, stage in re.findall(r"^FROM (\S+) AS (\S+)$", dockerfile, re.M)
            if builder in {"python-builder", "rust-builder"}
        } - {"base", "duckdb-requirement"}

    def test_builds_without_a_remote_cache(self) -> None:
        for target in _plan(CACHE="", CACHE_PUSH="true")["target"].values():
            assert not target.get("cache-from")
            assert not target.get("cache-to")

    def test_keeps_system_packages_below_the_application(self) -> None:
        targets = _plan()["target"]

        assert targets["_system"]["target"] == "system"
        assert targets["_system"]["contexts"] == {
            "dependencies-image": "target:_dependencies"
        }
        assert targets["_api-on-system"]["contexts"] == {
            "dependencies-full": "target:_system"
        }

    @pytest.mark.parametrize(
        ("dockerfile", "stage"),
        [
            ("backend/Dockerfile", "python-builder"),
            ("backend/Dockerfile", "rust-builder"),
            ("frontend/Dockerfile", "base"),
            ("frontend/Dockerfile", "runner"),
        ],
    )
    def test_pins_external_base_images(self, dockerfile: str, stage: str) -> None:
        source = (REPO_ROOT / dockerfile).read_text()

        (image,) = re.findall(rf"^FROM (\S+) AS {stage}$", source, re.M)

        assert re.search(r"@sha256:[0-9a-f]{64}$", image), image

    @pytest.mark.parametrize(
        ("stage", "builder"),
        [
            ("opendal-builder", "rust-builder"),
            ("native-builder", "rust-builder"),
            ("sqlite-builder", "python-builder"),
            ("bgcode-builder", "python-builder"),
            ("rustic-builder", "python-builder"),
            ("duckdb-requirement", "python-builder"),
            ("duckdb-baseline", "python-builder"),
        ],
        ids=lambda value: value,
    )
    def test_compiles_every_native_part_there(self, stage: str, builder: str) -> None:
        dockerfile = (REPO_ROOT / "backend/Dockerfile").read_text()

        assert f"\nFROM {builder} AS {stage}\n" in dockerfile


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
    monkeypatch.setattr(
        script, "run", lambda *command, log: references.append(command[-1])
    )
    return references


def _metadata() -> dict[str, dict[str, str]]:
    return {
        target: {"containerimage.digest": f"sha256:{str(index) * 64}"}
        for index, target in enumerate(PUBLISHED)
    }


def _passes(references: dict[str, str], log: IO[str]) -> None:
    """An image that works."""


def _fails(references: dict[str, str], log: IO[str]) -> None:
    raise subprocess.CalledProcessError(1, "smoke")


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
        smoked: dict[str, str] = {}

        def smoke(target: str) -> Callable[[dict[str, str], IO[str]], None]:
            def check(references: dict[str, str], log: IO[str]) -> None:
                assert not _exported(tmp_path)
                smoked[target] = references[target]

            return check

        for name in PUBLISHED:
            monkeypatch.setitem(script.SMOKES, name, smoke(name))

        script.verify(_metadata(), "arm64", tmp_path)

        assert smoked == {
            target: f"localhost:5000/example/{image}@sha256:{str(index) * 64}"
            for index, (target, image) in enumerate(PUBLISHED.items())
        }
        assert set(pulled) == set(smoked.values())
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
        for name in PUBLISHED:
            monkeypatch.setitem(script.SMOKES, name, _passes)
        monkeypatch.setitem(script.SMOKES, "unified", _fails)

        with pytest.raises(SystemExit, match="Smoke test failed for: unified$"):
            script.verify(_metadata(), "amd64", tmp_path)

        assert _exported(tmp_path) == set()

    def test_smokes_every_image_at_once(
        self, script: ModuleType, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        together = Barrier(len(PUBLISHED), timeout=30)
        for name in PUBLISHED:
            monkeypatch.setitem(
                script.SMOKES, name, lambda references, log: together.wait()
            )

        script.smoke_all(PUBLISHED)

        assert not together.broken

    def test_names_every_image_that_fails(
        self, script: ModuleType, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        for name in PUBLISHED:
            monkeypatch.setitem(script.SMOKES, name, _passes)
        monkeypatch.setitem(script.SMOKES, "unified", _fails)
        monkeypatch.setitem(script.SMOKES, "api", _fails)

        with pytest.raises(SystemExit, match="Smoke test failed for: api, unified$"):
            script.smoke_all(PUBLISHED)

    def test_keeps_the_output_of_each_image_together(
        self,
        script: ModuleType,
        monkeypatch: pytest.MonkeyPatch,
        capfd: pytest.CaptureFixture[str],
    ) -> None:
        other_wrote = Event()

        def api(references: dict[str, str], log: IO[str]) -> None:
            script.run("echo", "api starts", log=log)
            assert other_wrote.wait(30)
            script.run("sh", "-c", "echo api breaks >&2; exit 3", log=log)

        def lite(references: dict[str, str], log: IO[str]) -> None:
            script.run("echo", "lite works", log=log)
            other_wrote.set()

        monkeypatch.setitem(script.SMOKES, "api", api)
        monkeypatch.setitem(script.SMOKES, "api-lite", lite)

        with pytest.raises(SystemExit):
            script.smoke_all({"api": "image-a", "api-lite": "image-b"})

        output = re.sub(r"\d+ s\n", "N s\n", capfd.readouterr().out)
        assert "== api-lite (image-b), N s\nlite works\n== api-lite: passed\n" in output
        assert (
            "== api (image-a), N s\napi starts\napi breaks\n== api: Command" in output
        )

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
