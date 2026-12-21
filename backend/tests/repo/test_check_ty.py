"""The ty command checks the files it was given and never reports an empty success.

ty exits 0 with "All checks passed!" for a directory without Python files, and
checks the whole project when a shell expansion leaves it an empty argument.
Either would turn a renamed module into a green check that covers nothing. When
this goes red, a clean result may no longer mean the selection was analyzed.

Each case runs the real command and the real ty in a throwaway project.
"""

import json
import subprocess
import sys
import venv
from pathlib import Path

import pytest

from tests.paths import BACKEND_DIR

SCRIPT = BACKEND_DIR / "scripts/check_ty.py"
VALID = "value: int = 1\n"
INVALID = 'value: int = "text"\n'


@pytest.fixture
def project(tmp_path: Path) -> Path:
    (tmp_path / "pyproject.toml").write_text(
        '[project]\nname = "sample"\nversion = "0"\nrequires-python = ">=3.14"\n'
    )
    (tmp_path / "valid.py").write_text(VALID)
    (tmp_path / "invalid.py").write_text(INVALID)
    (tmp_path / "package").mkdir()
    (tmp_path / "package/member.py").write_text(INVALID)
    (tmp_path / "empty").mkdir()
    (tmp_path / "notes.txt").write_text("not Python\n")
    return tmp_path


def _check(
    project: Path, *paths: str, python: str = sys.executable
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [python, str(SCRIPT), *paths],
        cwd=project,
        capture_output=True,
        text=True,
        timeout=60,
    )


class TestMain:
    def test_passes_a_clean_selection(self, project):
        result = _check(project, "valid.py")

        assert result.returncode == 0, result.stdout + result.stderr
        assert "Selected 1 files" in result.stderr

    def test_defaults_to_the_pyright_selection(self, project):
        (project / "pyrightconfig.json").write_text(
            json.dumps({"include": ["valid.py", "package"]})
        )

        result = _check(project)

        assert result.returncode == 1, result.stdout + result.stderr
        assert "Selected 2 files" in result.stderr
        assert "package/member.py:1:14: error[invalid-assignment]" in result.stdout
        assert "Found 1 diagnostic" in result.stdout

    def test_counts_overlapping_entries_once(self, project):
        result = _check(project, "package", "package/member.py")

        assert "Selected 1 files" in result.stderr, result.stderr

    def test_leaves_imported_files_out_of_the_report(self, project):
        (project / "consumer.py").write_text(
            "from invalid import value\n\ncopied: int = value\n"
        )

        result = _check(project, "consumer.py")

        assert result.returncode == 0, result.stdout + result.stderr

    def test_reads_types_from_imported_files(self, project):
        (project / "consumer.py").write_text(
            "from valid import value\n\ncopied: str = value\n"
        )

        result = _check(project, "consumer.py")

        assert result.returncode == 1, result.stdout + result.stderr
        assert "consumer.py:3:15: error[invalid-assignment]" in result.stdout

    @pytest.mark.parametrize(
        ("paths", "message"),
        [
            pytest.param(["gone.py"], "'gone.py' does not exist", id="missing"),
            pytest.param(
                ["valid.py", "gone.py"],
                "'gone.py' does not exist",
                id="missing-beside-valid",
            ),
            pytest.param(["empty"], "'empty' contains no Python files", id="empty"),
            pytest.param(
                ["valid.py", "empty"],
                "'empty' contains no Python files",
                id="empty-beside-valid",
            ),
            pytest.param(
                ["notes.txt"], "'notes.txt' contains no Python files", id="not-python"
            ),
            pytest.param([""], "'' does not exist", id="blank"),
        ],
    )
    def test_refuses_an_entry_without_python_files(self, project, paths, message):
        result = _check(project, *paths)

        assert result.returncode == 2, result.stdout + result.stderr
        assert message in result.stderr
        assert result.stdout == ""

    @pytest.mark.parametrize(
        ("settings", "message"),
        [
            pytest.param({"include": []}, "the selection is empty", id="empty"),
            pytest.param({}, "the selection is empty", id="absent"),
            pytest.param(
                {"include": ["valid.py"], "exclude": ["package"]},
                "pyrightconfig.json uses exclude",
                id="unsupported",
            ),
        ],
    )
    def test_refuses_a_pyright_selection_it_cannot_reproduce(
        self, project, settings, message
    ):
        (project / "pyrightconfig.json").write_text(json.dumps(settings))

        result = _check(project)

        assert result.returncode == 2, result.stdout + result.stderr
        assert message in result.stderr
        assert result.stdout == ""

    @pytest.mark.parametrize(
        "raw",
        [
            pytest.param("{", id="broken-json"),
            pytest.param("[]", id="array"),
            pytest.param('{"include": "valid.py"}', id="scalar-include"),
            pytest.param('{"include": ["valid.py", null]}', id="invalid-path"),
        ],
    )
    def test_reports_malformed_configuration_before_analysis(self, project, raw):
        (project / "pyrightconfig.json").write_text(raw)

        result = _check(project)

        assert result.returncode == 2, result.stderr
        assert "pyrightconfig.json" in result.stderr
        assert "Traceback" not in result.stderr
        assert result.stdout == ""

    def test_refuses_to_run_without_a_pyright_configuration(self, project):
        result = _check(project)

        assert result.returncode == 2, result.stdout + result.stderr
        assert "pyrightconfig.json" in result.stderr

    def test_fails_when_ty_is_not_installed(self, project):
        venv.create(project / "bare", with_pip=False, symlinks=True)

        result = _check(project, "valid.py", python=str(project / "bare/bin/python"))

        assert result.returncode != 0, result.stdout + result.stderr
        assert "No module named ty" in result.stderr
