"""The ty command checks the files it was given and never reports an empty success.

ty exits 0 with "All checks passed!" for a directory without Python files, and
checks the whole project when a shell expansion leaves it an empty argument.
Either would turn a renamed module into a green check that covers nothing. When
this goes red, a clean result may no longer mean the selection was analyzed.

CI blocks on the registered selection. Its warnings stay visible without failing
the check, while type errors and tool failures still do.

Each case runs the real command and the real ty in a throwaway project.
"""

import importlib
import json
import re
import subprocess
import sys
import venv
from pathlib import Path

import pytest

from tests.paths import BACKEND_DIR

SCRIPT = BACKEND_DIR / "scripts/check_ty.py"
VALID = "value: int = 1\n"
INVALID = 'value: int = "text"\n'
WARNS = """\
from typing import cast


def same(value: int) -> int:
    return cast(int, value)
"""
WARNING = "warns.py:5:12: warning[redundant-cast]"


@pytest.fixture
def project(tmp_path: Path) -> Path:
    tmp_path /= "project"
    tmp_path.mkdir()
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


def _register(project: Path, *paths: str) -> None:
    (project / "ty-required.json").write_text(json.dumps({"include": paths}))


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


class TestRequiredSelection:
    def test_checks_only_the_registered_files(self, project):
        (project / "pyrightconfig.json").write_text(
            json.dumps({"include": ["invalid.py"]})
        )
        _register(project, "valid.py")

        result = _check(project, "--required")

        assert result.returncode == 0, result.stdout + result.stderr
        assert "Selected 1 files" in result.stderr

    @pytest.mark.parametrize(
        ("source", "rule"),
        [
            pytest.param(
                "def lowered(state: str | None) -> str:\n    return state.lower()\n",
                "missing-union-attribute",
                id="nullable-access",
            ),
            pytest.param(
                "def started() -> int:\n    return None\n",
                "invalid-explicit-return",
                id="wrong-return",
            ),
            pytest.param("import absent_package\n", "import-not-found", id="import"),
            pytest.param("def broken(:\n", "invalid-syntax", id="syntax"),
        ],
    )
    def test_blocks_on_an_error_beside_a_warning(self, project, source, rule):
        (project / "warns.py").write_text(WARNS)
        (project / "broken.py").write_text(source)
        _register(project, "warns.py", "broken.py")

        result = _check(project, "--required")

        assert result.returncode == 1, result.stdout + result.stderr
        assert f"error[{rule}]" in result.stdout
        assert WARNING in result.stdout

    @pytest.mark.parametrize(
        ("source", "rule"),
        [
            pytest.param(
                """\
async def ready() -> None: ...


async def send() -> None:
    ready()
""",
                "unused-coroutine",
                id="discarded-coroutine",
            ),
            pytest.param(
                """\
from pydantic import BaseModel


class Job(BaseModel):
    copies: int


Job(copies=1, copy=2)
""",
                "pydantic-discarded-extra-argument",
                id="ignored-argument",
            ),
        ],
    )
    def test_blocks_on_code_that_silently_does_nothing(self, project, source, rule):
        (project / "silent.py").write_text(source)
        _register(project, "silent.py")

        result = _check(project, "--required")

        assert result.returncode == 1, result.stdout + result.stderr
        assert f"error[{rule}]" in result.stdout

    def test_accepts_the_sound_forms(self, project):
        (project / "sound.py").write_text(
            """\
from pydantic import BaseModel


class Job(BaseModel):
    copies: int


async def ready() -> None: ...


async def send() -> Job:
    await ready()
    return Job(copies=1)
"""
        )
        _register(project, "sound.py")

        result = _check(project, "--required")

        assert result.returncode == 0, result.stdout + result.stderr

    @pytest.mark.parametrize(
        ("rule", "message"),
        [
            pytest.param("no-such-rule", "Unknown rule `no-such-rule`", id="unknown"),
            pytest.param(
                "unused-awaitable",
                "ty no longer calls a rule 'unused-awaitable'",
                id="renamed",
            ),
        ],
    )
    def test_refuses_a_rule_the_installed_ty_lacks(self, monkeypatch, rule, message):
        """ty itself only warns, and would go on without checking the rule."""
        monkeypatch.syspath_prepend(str(SCRIPT.parent))
        check_ty = importlib.import_module("check_ty")

        with pytest.raises(check_ty.SelectionError, match=re.escape(message)):
            check_ty.require_rules((rule,))

    def test_reports_warnings_without_blocking(self, project):
        (project / "warns.py").write_text(WARNS)
        _register(project, "warns.py")

        result = _check(project, "--required")

        assert result.returncode == 0, result.stdout + result.stderr
        assert WARNING in result.stdout

    def test_keeps_the_ty_status_for_warnings_outside_the_required_check(self, project):
        (project / "warns.py").write_text(WARNS)

        result = _check(project, "warns.py")

        assert result.returncode == 1, result.stdout + result.stderr
        assert WARNING in result.stdout

    @pytest.mark.parametrize(
        ("paths", "message"),
        [
            pytest.param([], "the selection is empty", id="no-entries"),
            pytest.param(
                ["valid.py", "gone.py"], "'gone.py' does not exist", id="missing"
            ),
            pytest.param(
                ["valid.py", "empty"], "'empty' contains no Python files", id="empty"
            ),
        ],
    )
    def test_refuses_an_incomplete_registry(self, project, paths, message):
        _register(project, *paths)

        result = _check(project, "--required")

        assert result.returncode == 2, result.stdout + result.stderr
        assert message in result.stderr
        assert result.stdout == ""

    def test_never_falls_back_to_the_pyright_selection(self, project):
        (project / "pyrightconfig.json").write_text(
            json.dumps({"include": ["valid.py"]})
        )

        result = _check(project, "--required")

        assert result.returncode == 2, result.stdout + result.stderr
        assert "ty-required.json" in result.stderr

    def test_refuses_paths_that_would_replace_the_registry(self, project):
        _register(project, "invalid.py")

        result = _check(project, "--required", "valid.py")

        assert result.returncode == 2, result.stdout + result.stderr
        assert "not allowed with argument" in result.stderr
        assert result.stdout == ""

    def test_blocks_when_ty_rejects_its_configuration(self, project):
        _register(project, "valid.py")
        with (project / "pyproject.toml").open("a") as settings:
            settings.write('[tool.ty.environment]\npython-version = "unsupported"\n')

        result = _check(project, "--required")

        assert result.returncode == 2, result.stdout + result.stderr
        assert "ty failed" in result.stderr

    @pytest.mark.parametrize(
        ("file", "settings", "message"),
        [
            pytest.param(
                "pyproject.toml",
                '[tool.ty.rules]\ninvalid-assignment = "ignore"\n',
                "pyproject.toml uses tool.ty.rules",
                id="rules",
            ),
            pytest.param(
                "pyproject.toml",
                '[[tool.ty.overrides]]\ninclude = ["invalid.py"]\n'
                '[tool.ty.overrides.rules]\nall = "ignore"\n',
                "pyproject.toml uses tool.ty.overrides",
                id="overrides",
            ),
            pytest.param(
                "pyproject.toml",
                '[tool.ty.analysis]\nreplace-imports-with-any = ["**"]\n',
                "pyproject.toml uses tool.ty.analysis",
                id="analysis",
            ),
            pytest.param(
                "pyproject.toml",
                '[tool.ty]\nbaseline = "ty-baseline.json"\n',
                "pyproject.toml uses tool.ty.baseline",
                id="baseline",
            ),
            pytest.param(
                "ty.toml",
                '[rules]\ninvalid-assignment = "ignore"\n',
                "ty.toml is not supported",
                id="own-file",
            ),
            pytest.param(
                "../ty.toml",
                '[rules]\ninvalid-assignment = "ignore"\n',
                "ty.toml is not supported",
                id="parent-folder",
            ),
        ],
    )
    def test_refuses_a_configuration_that_silences_errors(
        self, project, file, settings, message
    ):
        """Each of these can turn the type error in the selection green."""
        _register(project, "invalid.py")
        with (project / file).open("a") as configuration:
            configuration.write(settings)

        result = _check(project, "--required")

        assert result.returncode == 2, result.stdout + result.stderr
        assert message in result.stderr

    def test_blocks_when_ty_is_not_installed(self, project):
        _register(project, "valid.py")
        venv.create(project / "bare", with_pip=False, symlinks=True)

        result = _check(project, "--required", python=str(project / "bare/bin/python"))

        assert result.returncode != 0, result.stdout + result.stderr
        assert "No module named ty" in result.stderr


class TestPrinterRegistration:
    def test_registration_preserves_the_adapter_type(self, tmp_path: Path) -> None:
        module = tmp_path / "adapter.py"
        module.write_text(
            "from typing import assert_type\n"
            "from app.modules.printing.printer_provider import MoonrakerProvider, register\n"
            "assert_type(register(MoonrakerProvider), type[MoonrakerProvider])\n"
        )

        result = _check(BACKEND_DIR, str(module))

        assert result.returncode == 0, result.stdout + result.stderr

    @pytest.mark.parametrize(
        "body", ["pass", 'provider = "moonraker"'], ids=["missing", "plain-string"]
    )
    def test_registration_requires_a_provider(self, tmp_path: Path, body: str) -> None:
        module = tmp_path / "adapter.py"
        module.write_text(
            "from app.modules.printing.printer_provider import DelegatingProvider, register\n"
            "class Invalid(DelegatingProvider):\n"
            f"    {body}\n"
            "register(Invalid)\n"
        )

        result = _check(BACKEND_DIR, str(module))

        assert result.returncode == 1, result.stdout + result.stderr
        assert "error[invalid-argument-type]" in result.stdout
        assert "DeclaresProvider" in result.stdout
