"""The supported Python runtime and numeric dependency floor agree across builds.

Retired interpreter pins must not survive in a CI lane or a native image while
project metadata promises a different supported runtime.
"""

from __future__ import annotations

import json
import re
import runpy
import tomllib
from pathlib import Path

import pytest
import yaml
from packaging.requirements import Requirement

from tests.paths import REPO_ROOT

CURRENT_PYTHON = "3.14.10"
PROJECT_PATHS = (
    "backend/pyproject.toml",
    "backend/packages/printstash-core/pyproject.toml",
)
MESH_VERSIONS = {
    "numpy": "2.5.5",
    "scipy": "1.18.1",
    "trimesh": "5.2.6",
    "pillow": "13.0.0",
    "lxml": "6.2.1",
}


def _toml(path: str) -> dict:
    return tomllib.loads((REPO_ROOT / path).read_text())


def _workflow(path: Path) -> dict:
    return yaml.safe_load(path.read_text())


def _python_steps() -> list[dict]:
    return [
        step
        for path in (REPO_ROOT / ".github/workflows").glob("*.yml")
        for job in _workflow(path)["jobs"].values()
        for step in job.get("steps", [])
        if step.get("uses", "").startswith("actions/setup-python@")
    ]


class TestPythonRuntime:
    @pytest.mark.parametrize("project_path", PROJECT_PATHS, ids=("backend", "core"))
    def test_declares_current_python_floor(self, project_path: str) -> None:
        project = _toml(project_path)

        assert project["project"]["requires-python"] == ">=3.14"
        assert not any(
            "python_version" in dependency
            for dependencies in project["project"]["optional-dependencies"].values()
            for dependency in dependencies
        )

    def test_pins_developer_runtime(self) -> None:
        mise = _toml(".mise.toml")

        assert mise["tools"]["python"] == CURRENT_PYTHON
        assert (REPO_ROOT / ".python-version").read_text().strip() == CURRENT_PYTHON

    def test_pins_the_backend_project_runtime(self) -> None:
        """uv stops looking for a pin at the project root, which is `backend/`.

        Without this one it takes the newest installed interpreter, and the full
        dependency set has no wheels for a newer one.
        """
        pin = REPO_ROOT / "backend/.python-version"

        assert pin.is_file(), "Copy the root .python-version into backend/."
        assert pin.read_text().strip() == CURRENT_PYTHON

    def test_targets_current_python_in_static_tools(self) -> None:
        backend = _toml(PROJECT_PATHS[0])
        core = _toml(PROJECT_PATHS[1])
        backend_types = json.loads(
            (REPO_ROOT / "backend/pyrightconfig.json").read_text()
        )

        assert backend["tool"]["ruff"]["target-version"] == "py314"
        assert core["tool"]["ruff"]["target-version"] == "py314"
        assert backend_types["pythonVersion"] == "3.14"
        assert core["tool"]["pyright"]["pythonVersion"] == "3.14"

    @pytest.mark.parametrize("project_path", PROJECT_PATHS, ids=("backend", "core"))
    def test_excludes_retired_numpy_type_checker(self, project_path: str) -> None:
        requirements = (
            Requirement(value)
            for value in _toml(project_path)["project"]["optional-dependencies"]["dev"]
        )
        checker = next(value for value in requirements if value.name == "pyright")

        assert not checker.specifier.contains("1.1.403")
        assert checker.specifier.contains("1.1.414")

    def test_runs_ci_with_current_python(self) -> None:
        steps = _python_steps()
        deep = _workflow(REPO_ROOT / ".github/workflows/deep-ci.yml")
        normal_source = (REPO_ROOT / ".github/workflows/ci.yml").read_text()

        assert steps
        assert {step["with"]["python-version"] for step in steps} == {
            CURRENT_PYTHON,
            "${{ matrix.python }}",
        }
        assert deep["jobs"]["printer-core"]["strategy"]["matrix"]["python"] == [
            CURRENT_PYTHON
        ]
        assert f"uv venv --python {CURRENT_PYTHON}" in normal_source

    def test_keeps_normal_check_topology(self) -> None:
        jobs = _workflow(REPO_ROOT / ".github/workflows/ci.yml")["jobs"]

        assert set(jobs) == {
            "select",
            "static-python",
            "static-web",
            "first-tests",
            "backend",
            "printer-core",
            "native-kernels",
            "frontend",
            "frontend-tests",
            "browser-smoke",
            "browser-viewer",
            "browser-harness",
            "installations",
            "browser-extension",
            "gate",
        }
        selection = runpy.run_path(str(REPO_ROOT / "scripts/ci_selection.py"))
        backend_partitions = selection["BACKEND_SUITES"]
        shards = {
            name: jobs[name]["strategy"]["matrix"]["shard"]
            for name in ("frontend-tests", "installations")
        }
        assert len(backend_partitions) == 13
        assert shards == {"frontend-tests": [1, 2], "installations": [1, 2]}

    @pytest.mark.parametrize("job", ["static-python", "first-tests"])
    def test_early_jobs_use_the_current_python(self, job: str) -> None:
        declared = _workflow(REPO_ROOT / ".github/workflows/ci.yml")["jobs"][job]
        places = [declared, *declared["steps"]]

        assert [
            place["env"]["UV_PYTHON"]
            for place in places
            if "UV_PYTHON" in place.get("env", {})
        ] == [CURRENT_PYTHON]

    @pytest.mark.parametrize(
        "dockerfile",
        ("backend/Dockerfile", "deploy/manual-testing/emulators/Dockerfile"),
        ids=("backend", "emulator"),
    )
    def test_uses_current_python_images(self, dockerfile: str) -> None:
        source = (REPO_ROOT / dockerfile).read_text()
        python_images = re.findall(r"^FROM (python:[^\s]+)", source, flags=re.MULTILINE)

        assert python_images
        assert {image.partition("@")[0] for image in python_images} == {
            f"python:{CURRENT_PYTHON}-slim-trixie"
        }
        # The all-in-one image runs on the API image's Python, never its own.
        unified = (REPO_ROOT / "backend/unified/Dockerfile").read_text()
        assert re.findall(r"^FROM (\S+)", unified, flags=re.MULTILINE)[-1] == (
            "api-image"
        )

    @pytest.mark.parametrize("package_name", MESH_VERSIONS, ids=MESH_VERSIONS)
    def test_pins_current_mesh_dependencies(self, package_name: str) -> None:
        lock = _toml("backend/uv.lock")
        packages = [
            package for package in lock["package"] if package["name"] == package_name
        ]

        assert lock["requires-python"] == ">=3.14"
        assert [package["version"] for package in packages] == [
            MESH_VERSIONS[package_name]
        ]

    @pytest.mark.parametrize("scope", ["default", "full", "dev"], ids=str)
    def test_keeps_gpu_research_dependencies_optional(self, scope: str) -> None:
        metadata = _toml(PROJECT_PATHS[0])
        requirements = {
            "default": metadata["project"]["dependencies"],
            "full": metadata["project"]["optional-dependencies"]["full"],
            "dev": metadata["project"]["optional-dependencies"]["dev"],
        }
        research = {"moderngl", "glcontext", "wgpu"}

        assert not research.intersection(
            Requirement(value).name.lower() for value in requirements[scope]
        )
        assert {
            Requirement(value).name.lower()
            for value in metadata["project"]["optional-dependencies"]["gpu-pilot"]
        } == {"moderngl", "glcontext"}
        assert (
            "gpu-pilot"
            in metadata["tool"]["deptry"]["optional_dependencies_dev_groups"]
        )

    def test_declares_basic_geometry_runtime_dependencies(self) -> None:
        metadata = _toml(PROJECT_PATHS[0])
        requirements = {
            Requirement(value).name: Requirement(value)
            for value in metadata["project"]["dependencies"]
        }

        for package in ("numpy", "scipy"):
            assert package in requirements
            assert requirements[package].specifier.contains(MESH_VERSIONS[package])

    def test_pins_current_optional_webgpu_library(self) -> None:
        metadata = _toml(PROJECT_PATHS[0])
        assert metadata["project"]["optional-dependencies"]["webgpu-pilot"] == [
            "wgpu==0.33.0"
        ]
        packages = [
            p for p in _toml("backend/uv.lock")["package"] if p["name"] == "wgpu"
        ]
        assert [p["version"] for p in packages] == ["0.33.0"]
        assert (
            "webgpu-pilot"
            in metadata["tool"]["deptry"]["optional_dependencies_dev_groups"]
        )
