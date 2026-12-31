"""Insufficient scratch space must stop the controller before SQLite or xdist starts."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

from app.core.config import _overlay
from tests._scratch_capacity import check_scratch, needs_scratch, preflight_scratch
from tests.paths import BACKEND_DIR


class TestScratchPreflight:
    @pytest.mark.parametrize("redirect", ["basetemp", "PYTEST_DEBUG_TEMPROOT"])
    def test_measures_the_selected_volume(
        self,
        tmp_path: Path,
        pytestconfig: pytest.Config,
        monkeypatch: pytest.MonkeyPatch,
        redirect: str,
    ) -> None:
        target = tmp_path / "pytest-scratch"
        monkeypatch.setattr(pytestconfig, "args", [str(BACKEND_DIR / "tests/e2e")])
        monkeypatch.delattr(pytestconfig, "workerinput", raising=False)
        monkeypatch.setattr(pytestconfig.option, "basetemp", None)
        if redirect == "basetemp":
            monkeypatch.setattr(pytestconfig.option, "basetemp", str(target))
        else:
            monkeypatch.setenv(redirect, str(tmp_path))
        usage = shutil.disk_usage(tmp_path)

        def measure(path: Path):
            assert Path(path) == tmp_path
            return usage._replace(free=0)

        monkeypatch.setattr(shutil, "disk_usage", measure)
        with pytest.raises(pytest.UsageError, match=redirect):
            preflight_scratch(pytestconfig)
        assert not target.exists()

    def test_stops_before_workers(self, tmp_path: Path) -> None:
        scratch = tmp_path / "private-token"
        scratch.mkdir()
        (tmp_path / "low_space.py").write_text(
            "import shutil, tempfile, pytest\n"
            "from pathlib import Path\n"
            "usage = shutil.disk_usage\n"
            "def measure(path):\n"
            "    result = usage(path)\n"
            "    if Path(path) == Path(tempfile.gettempdir()):\n"
            "        return result._replace(free=17)\n"
            "    return result\n"
            "shutil.disk_usage = measure\n"
            "@pytest.hookimpl(tryfirst=True)\n"
            "def pytest_sessionstart(session):\n"
            "    raise pytest.UsageError('reached worker startup')\n"
        )
        result = subprocess.run(
            [
                sys.executable,
                "-m",
                "pytest",
                "-p",
                "low_space",
                "-p",
                "xdist.plugin",
                "-n",
                "2",
                "tests/integration/modules/storage",
            ],
            cwd=BACKEND_DIR,
            env={
                **{k: v for k, v in os.environ.items() if not k.startswith("PYTEST_")},
                "PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1",
                "PYTHONPATH": str(tmp_path),
                "TMPDIR": str(scratch),
            },
            capture_output=True,
            text=True,
            timeout=180,
            check=False,
        )

        output = result.stdout + result.stderr
        assert result.returncode == 4, output
        assert output.count("free=17") == 1, output
        assert "required=" in output
        assert "TMPDIR" in output
        assert "private-token" not in output
        assert "reached worker startup" not in output


@pytest.fixture
def scratch_usage(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    usage = shutil.disk_usage(tmp_path)

    def set_free(free: int, percent: float) -> None:
        monkeypatch.setitem(_overlay, "storage_min_free_bytes", 100)
        monkeypatch.setitem(_overlay, "storage_min_free_percent", percent)
        monkeypatch.setattr(
            shutil, "disk_usage", lambda path: usage._replace(total=1001, free=free)
        )

    return set_free


class TestScratchCapacity:
    @pytest.mark.parametrize(("free", "percent"), [(100, 0), (101, 0), (201, 20)])
    def test_accepts_headroom(self, scratch_usage, free: int, percent: float) -> None:
        scratch_usage(free, percent)
        check_scratch()

    @pytest.mark.parametrize(("free", "percent"), [(99, 0), (200, 20)])
    def test_reports_shortfall(self, scratch_usage, free: int, percent: float) -> None:
        scratch_usage(free, percent)
        with pytest.raises(pytest.UsageError) as error:
            check_scratch()
        assert f"free={free} bytes, required={free + 1} bytes" in str(error.value)
        assert "device " in str(error.value)
        assert "TMPDIR" in str(error.value)

    def test_reports_unavailable_volume(self, monkeypatch: pytest.MonkeyPatch) -> None:
        def unavailable(path: Path) -> None:
            raise OSError("private-token")

        monkeypatch.setattr(shutil, "disk_usage", unavailable)
        with pytest.raises(pytest.UsageError, match="Cannot measure.*TMPDIR") as error:
            check_scratch()
        assert "private-token" not in str(error.value)


class TestScratchSelection:
    @pytest.mark.parametrize(
        "targets",
        [
            ("tests",),
            (".",),
            (
                "tests/integration/modules/storage/test_artifact_content.py::TestContent",
            ),
            ("tests/unit", "tests/integration"),
            ("tests/contract/modules/storage",),
            ("tests/e2e",),
        ],
    )
    def test_checks_storage_runs(self, targets: tuple[str, ...]) -> None:
        assert needs_scratch([str(BACKEND_DIR / target) for target in targets])

    def test_exempts_unaffected_runs(self) -> None:
        assert not needs_scratch(
            [str(BACKEND_DIR / "tests" / tier) for tier in ("unit", "repo")]
        )

    def test_allows_a_focused_authorization_check(self) -> None:
        node = BACKEND_DIR / "tests/integration/core/test_browser_device_auth.py"
        assert not needs_scratch(
            [
                f"{node}::TestBrowserCredentialConfinement::test_a_paired_browser_cannot_read_the_account"
            ]
        )

    @pytest.mark.parametrize("mode", ["collection", "worker"])
    def test_exempts_noncontrollers(
        self,
        mode: str,
        scratch_usage,
        pytestconfig: pytest.Config,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        scratch_usage(0, 0)
        monkeypatch.setattr(pytestconfig, "args", [str(BACKEND_DIR / "tests")])
        monkeypatch.setattr(pytestconfig.option, "collectonly", mode == "collection")
        if mode == "worker":
            monkeypatch.setattr(pytestconfig, "workerinput", {}, raising=False)
        else:
            monkeypatch.delattr(pytestconfig, "workerinput", raising=False)

        preflight_scratch(pytestconfig)
