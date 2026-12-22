"""A green Pyright run means Pyright analyzed every file it was asked to.

Pyright prints a message and exits 0 when an include path is gone or a setting
is misspelled, so a typo could switch the required check off without a red run.

Each case runs the real command and the real Pyright in a throwaway project.
"""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from tests.paths import BACKEND_DIR

SCRIPT = BACKEND_DIR / "scripts/check_pyright.py"


@pytest.fixture
def project(tmp_path: Path) -> Path:
    (tmp_path / "src").mkdir()
    (tmp_path / "src/sound.py").write_text("value: int = 1\n")
    (tmp_path / "src/untyped.py").write_text("def same(value):\n    return value\n")
    (tmp_path / "empty").mkdir()
    return tmp_path


def _check(
    project: Path, settings: dict, *arguments: str
) -> subprocess.CompletedProcess[str]:
    (project / "pyrightconfig.json").write_text(json.dumps(settings))
    return subprocess.run(
        [sys.executable, str(SCRIPT), *arguments],
        cwd=project,
        capture_output=True,
        text=True,
        timeout=60,
    )


class TestMain:
    def test_passes_a_clean_selection(self, project):
        result = _check(project, {"include": ["src"]})

        assert result.returncode == 0, result.stdout + result.stderr
        assert result.stdout == "0 errors, 0 warnings in 2 files\n"

    def test_reports_a_type_error_where_it_is(self, project):
        (project / "src/broken.py").write_text('value: int = "text"\n')

        result = _check(project, {"include": ["src"]})

        assert result.returncode == 1, result.stdout + result.stderr
        assert f"{os.sep}broken.py:1:14 - error: " in result.stdout
        assert "(reportAssignmentType)" in result.stdout
        assert "1 errors, 0 warnings in 3 files" in result.stdout

    def test_reads_the_settings_of_a_package(self, project):
        """The core package keeps its strict configuration in pyproject.toml."""
        (project / "pyproject.toml").write_text(
            '[tool.pyright]\ninclude = ["src"]\ntypeCheckingMode = "strict"\n'
        )
        (project / "unrelated").mkdir()

        result = subprocess.run(
            [sys.executable, str(SCRIPT), "--config", "pyproject.toml"],
            cwd=project,
            capture_output=True,
            text=True,
            timeout=60,
        )

        assert result.returncode == 1, result.stdout + result.stderr
        assert "(reportMissingParameterType)" in result.stdout

    @pytest.mark.parametrize(
        ("settings", "message"),
        [
            pytest.param({"include": ["srcc"]}, "'srcc' does not exist", id="path"),
            pytest.param(
                {"include": ["src", "empty"]},
                "'empty' contains no Python files",
                id="empty-folder",
            ),
            pytest.param({"include": []}, "the selection is empty", id="no-entries"),
            pytest.param(
                {"include": ["src"], "exclude": ["src"]}, "uses exclude", id="exclude"
            ),
            pytest.param(
                {
                    "include": ["src"],
                    "executionEnvironments": [
                        {"root": "src", "reportAssignmentType": False}
                    ],
                },
                "uses executionEnvironments",
                id="environment",
            ),
            pytest.param(
                {"include": ["src"], "defineConstant": {"TYPE_CHECKING": False}},
                "uses defineConstant",
                id="constant",
            ),
            pytest.param(
                {"include": ["src"], "typeCheckingMode": "strictt"},
                'Config "typeCheckingMode" entry must contain',
                id="mode",
            ),
            pytest.param(
                {"include": ["src"], "reportFoo": True},
                'unrecognized setting "reportFoo"',
                id="rule",
            ),
        ],
    )
    def test_refuses_a_configuration_that_checks_less(self, project, settings, message):
        result = _check(project, settings)

        assert result.returncode == 2, result.stdout + result.stderr
        assert message in result.stderr

    def test_refuses_an_analysis_that_skipped_a_file(self, project):
        """Pyright ignores a hidden folder that the selection does include."""
        (project / "src/.hidden").mkdir()
        (project / "src/.hidden/broken.py").write_text('value: int = "text"\n')

        result = _check(project, {"include": ["src"]})

        assert result.returncode == 2, result.stdout + result.stderr
        assert "selects 3 files, Pyright analyzed 2" in result.stderr
