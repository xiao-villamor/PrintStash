"""Only a passing critical test can satisfy the release manifest, even under xdist."""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from tests.paths import BACKEND_DIR


def _run(
    directory: Path, source: str, *options: str, suites: tuple[str, ...] = ("e2e-b",)
) -> subprocess.CompletedProcess[str]:
    (directory / "pytest.ini").write_text(
        "[pytest]\nmarkers =\n    critical\n    s3\n    remote_storage\n"
    )
    (directory / "conftest.py").write_text(
        "from pathlib import Path\n"
        "from tests import _critical\n"
        "pytest_plugins = ['tests._critical']\n"
        "_critical.MANIFEST = Path(__file__).with_name('manifest.json')\n"
    )
    target = {
        "runtime": "pytest",
        "path": "backend/test_flow.py",
        "node": "TestRestore::test_access",
        "suites": suites,
    }
    (directory / "manifest.json").write_text(
        json.dumps({"capabilities": [{"id": "access", "tests": [target]}]})
    )
    (directory / "test_flow.py").write_text(
        "import pytest\nclass TestRestore:\n"
        "    @pytest.mark.critical\n    def test_extra(self): pass\n"
        + "".join(f"    {line}\n" for line in source.splitlines())
    )
    return subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "-p",
            "xdist.plugin",
            "-q",
            "--critical-suite=e2e-b",
            *options,
        ],
        env={
            **{k: v for k, v in os.environ.items() if not k.startswith("PYTEST_")},
            "PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1",
            "PYTHONPATH": str(BACKEND_DIR),
        },
        cwd=directory,
        capture_output=True,
        text=True,
        timeout=60,
    )


MARKED = "@pytest.mark.critical\ndef test_access(self): pass"


def _marked_case(outcome: str) -> str:
    return (
        f"@pytest.mark.parametrize('case', [1, pytest.param(2, marks=pytest.mark.{outcome})])\n"
        + MARKED.replace("self", "self, case")
    )


class TestCriticalExecution:
    @pytest.mark.parametrize("workers", ["0", "2"])
    def test_proves_the_selected_suite(self, tmp_path: Path, workers: str) -> None:
        result = _run(tmp_path, MARKED, "-n", workers)

        assert result.returncode == 0, result.stdout + result.stderr
        assert "2 passed" in result.stdout

    @pytest.mark.parametrize(
        ("source", "options"),
        [
            pytest.param("", [], id="deleted"),
            pytest.param(MARKED.replace("access", "other"), [], id="renamed"),
            pytest.param("def test_access(self): pass", [], id="unmarked"),
            pytest.param(MARKED, ["-k", "extra"], id="omitted"),
            pytest.param(_marked_case("skip"), ["-n", "2"], id="skipped-parameter"),
            pytest.param(_marked_case("xfail"), [], id="unexpected-pass"),
            pytest.param(MARKED.replace("pass", "assert False"), [], id="failed"),
            pytest.param(MARKED, ["--collect-only"], id="listed"),
        ],
    )
    def test_refuses_incomplete_evidence(
        self, tmp_path: Path, source: str, options: list[str]
    ) -> None:
        result = _run(tmp_path, source, *options)

        assert result.returncode == 1, result.stdout + result.stderr
        assert "access: test_flow.py::TestRestore::test_access" in result.stderr


PROVIDERS = (
    "@pytest.mark.parametrize('case', [pytest.param(1, marks=pytest.mark.s3), "
    "pytest.param(2, marks=pytest.mark.remote_storage)])\n"
    + MARKED.replace("self", "self, case")
)
SERVICES = ("services-s3", "services-remote-storage")


class TestServiceEvidence:
    def test_release_accepts_both_service_partitions(self, tmp_path: Path) -> None:
        result = _run(
            tmp_path, PROVIDERS, "--critical-suite=resources", suites=SERVICES
        )

        assert result.returncode == 0, result.stdout + result.stderr

    @pytest.mark.parametrize(
        ("selected", "missing"),
        [("s3", "services-remote-storage"), ("remote_storage", "services-s3")],
    )
    def test_release_requires_each_service_partition(
        self, tmp_path: Path, selected: str, missing: str
    ) -> None:
        result = _run(
            tmp_path,
            PROVIDERS,
            "--critical-suite=resources",
            "-m",
            selected,
            suites=SERVICES,
        )

        assert result.returncode == 1, result.stdout + result.stderr
        assert "access: test_flow.py::TestRestore::test_access" in result.stderr
        assert missing in result.stderr


class TestReleaseGuard:
    @pytest.mark.parametrize(
        ("args", "expected"),
        [
            pytest.param([], ["ordinary", "resources"], id="split"),
            pytest.param(["tests/repo"], ["all"], id="explicit"),
        ],
    )
    def test_requires_the_complete_backend_run(
        self, tmp_path: Path, args: list[str], expected: list[str]
    ) -> None:
        uv = tmp_path / "uv"
        uv.write_text('#!/bin/sh\nprintf "%s\\n" "$@"\n')
        uv.chmod(0o755)
        result = subprocess.run(
            ["bash", "scripts/test.sh", "critical-release", *args],
            cwd=BACKEND_DIR,
            env={**os.environ, "PATH": f"{tmp_path}{os.pathsep}{os.environ['PATH']}"},
            capture_output=True,
            text=True,
            check=True,
        )

        assert [
            line
            for line in result.stdout.splitlines()
            if line.startswith("--critical-suite=")
        ] == [f"--critical-suite={name}" for name in expected]
