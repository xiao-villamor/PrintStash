"""A change cannot stop type checking a file that it keeps, nor check it less.

Deleting an entry from a registry leaves every checker green, because it has
less to check. The comparison is with the registry the change started from, so
no second list of files needs maintenance. The same comparison covers how strictly
Pyright checks them: switching a rule off is as quiet as dropping a file.
"""

import importlib
import json
import subprocess
import sys
from pathlib import Path

import pytest

from tests.paths import BACKEND_DIR

SCRIPT = BACKEND_DIR / "scripts/check_type_scope.py"
CORE = "backend/packages/printstash-core"
SOURCE = "".join(f"value_{number}: int = {number}\n" for number in range(20))


def _git(repository: Path, *arguments: str) -> None:
    subprocess.run(
        [
            "git",
            "-c",
            "user.name=Test",
            "-c",
            "user.email=test@example.invalid",
            *arguments,
        ],
        cwd=repository,
        check=True,
        capture_output=True,
    )


def _register(repository: Path, registry: str, *entries: str) -> None:
    (repository / "backend" / registry).write_text(json.dumps({"include": entries}))


@pytest.fixture
def repository(tmp_path: Path) -> Path:
    for file in (
        "backend/app/jobs.py",
        "backend/app/work/one.py",
        "backend/app/work/two.py",
        f"{CORE}/src/core.py",
    ):
        path = tmp_path / file
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f"# {file}\n{SOURCE}")
    _register(tmp_path, "pyrightconfig.json", "app/jobs.py", "app/work")
    _register(tmp_path, "ty-required.json", "app/jobs.py")
    (tmp_path / CORE / "pyproject.toml").write_text(
        '[tool.pyright]\ninclude = ["src"]\n'
    )
    _git(tmp_path, "init", "-q")
    _git(tmp_path, "add", ".")
    _git(tmp_path, "commit", "-qm", "base")
    _git(tmp_path, "tag", "base")
    return tmp_path


def _check(repository: Path, base: str = "base") -> subprocess.CompletedProcess[str]:
    _git(repository, "add", "-A")
    _git(repository, "commit", "-qm", "change", "--allow-empty")
    return subprocess.run(
        [sys.executable, str(SCRIPT), "--base", base],
        cwd=repository / "backend",
        capture_output=True,
        text=True,
        timeout=60,
    )


class TestMain:
    @pytest.mark.parametrize(
        ("registry", "kept", "lost"),
        [
            ("ty-required.json", ["app/work"], ["app/jobs.py"]),
            (
                "pyrightconfig.json",
                ["app/jobs.py", "app/work/one.py"],
                ["app/work/two.py"],
            ),
        ],
        ids=["dropped-file", "narrowed-folder"],
    )
    def test_names_what_a_smaller_registry_stops_checking(
        self, repository, registry, kept, lost
    ):
        _register(repository, registry, *kept)

        result = _check(repository)

        assert result.returncode == 1, result.stdout + result.stderr
        assert result.stdout.splitlines() == [
            f"backend/{registry} no longer covers backend/{file}" for file in lost
        ]

    def test_the_core_package_answers_to_the_same_rule(self, repository):
        (repository / CORE / "pyproject.toml").write_text(
            '[tool.pyright]\ninclude = ["other"]\n'
        )

        result = _check(repository)

        assert result.returncode == 1, result.stdout + result.stderr
        assert f"no longer covers {CORE}/src/core.py" in result.stdout

    def test_a_deleted_registry_covers_nothing(self, repository):
        (repository / "backend/ty-required.json").unlink()

        result = _check(repository)

        assert result.returncode == 1, result.stdout + result.stderr
        assert "no longer covers backend/app/jobs.py" in result.stdout

    def test_a_deleted_module_leaves_with_its_entry(self, repository):
        (repository / "backend/app/jobs.py").unlink()
        _register(repository, "ty-required.json", "app/work")
        _register(repository, "pyrightconfig.json", "app/work")

        result = _check(repository)

        assert result.returncode == 0, result.stdout + result.stderr

    @pytest.mark.parametrize(
        ("entry", "status"),
        [("app/queue.py", 0), ("app/work/one.py", 1)],
        ids=["registered", "forgotten"],
    )
    def test_a_renamed_module_stays_checked(self, repository, entry, status):
        (repository / "backend/app/jobs.py").rename(repository / "backend/app/queue.py")
        _register(repository, "ty-required.json", entry)
        _register(repository, "pyrightconfig.json", "app/queue.py", "app/work")

        result = _check(repository)

        assert result.returncode == status, result.stdout + result.stderr

    def test_accepts_a_larger_registry(self, repository):
        _register(repository, "ty-required.json", "app/jobs.py", "app/work")

        result = _check(repository)

        assert result.returncode == 0, result.stdout + result.stderr

    def test_fails_without_the_commit_to_compare_with(self, repository):
        result = _check(repository, base="absent")

        assert result.returncode == 2, result.stdout + result.stderr
        assert "Traceback" not in result.stderr


def _configure(repository: Path, settings: dict) -> None:
    (repository / "backend/pyrightconfig.json").write_text(
        json.dumps({"include": ["app"]} | settings)
    )


STRICT = {"typeCheckingMode": "strict"}
BASIC = {"typeCheckingMode": "basic"}


class TestStrictness:
    @pytest.mark.parametrize(
        ("before", "after", "lowered"),
        [
            pytest.param(
                STRICT, BASIC, "typeCheckingMode from strict to basic", id="mode"
            ),
            pytest.param(
                BASIC,
                {"typeCheckingMode": "off"},
                "typeCheckingMode from basic to off",
                id="mode-off",
            ),
            pytest.param(
                {}, BASIC, "typeCheckingMode from standard to basic", id="implicit-mode"
            ),
            pytest.param(
                BASIC,
                BASIC | {"reportAssignmentType": False},
                "reportAssignmentType from error to none",
                id="rule-off",
            ),
            pytest.param(
                BASIC,
                BASIC | {"reportAssignmentType": "warning"},
                "reportAssignmentType from error to warning",
                id="rule-warning",
            ),
            pytest.param(
                BASIC | {"reportUnusedImport": True},
                BASIC,
                "reportUnusedImport from error to none",
                id="extra-rule-dropped",
            ),
            pytest.param(
                BASIC,
                STRICT | {"reportAssignmentType": False},
                "reportAssignmentType from error to none",
                id="rule-off-behind-a-stricter-mode",
            ),
            *(
                pytest.param(
                    BASIC, BASIC | {name: False}, f"{name} from true to false", id=name
                )
                for name in (
                    "analyzeUnannotatedFunctions",
                    "disableBytesTypePromotions",
                    "strictParameterNoneValue",
                )
            ),
        ],
    )
    def test_names_the_setting_a_change_lowers(
        self, repository, before, after, lowered
    ):
        _configure(repository, before)
        _check(repository)
        _git(repository, "tag", "-f", "base")
        _configure(repository, after)

        result = _check(repository)

        assert result.returncode == 1, result.stdout + result.stderr
        assert (
            result.stdout
            == f"backend/pyrightconfig.json lowers {lowered}: restore the earlier level\n"
        )

    @pytest.mark.parametrize(
        ("before", "after"),
        [
            pytest.param(BASIC, STRICT, id="mode"),
            pytest.param(
                BASIC, STRICT | {"reportUnknownMemberType": False}, id="partly-strict"
            ),
            pytest.param(BASIC, BASIC | {"reportMissingTypeStubs": False}, id="no-op"),
            pytest.param(BASIC, BASIC | {"reportUnusedImport": "warning"}, id="rule"),
            pytest.param(
                BASIC | {"reportAssignmentType": False}, BASIC, id="exemption-dropped"
            ),
            pytest.param(
                BASIC | {"analyzeUnannotatedFunctions": False},
                BASIC,
                id="unannotated-functions",
            ),
        ],
    )
    def test_accepts_a_stricter_configuration(self, repository, before, after):
        _configure(repository, before)
        _check(repository)
        _git(repository, "tag", "-f", "base")
        _configure(repository, after)

        result = _check(repository)

        assert result.returncode == 0, result.stdout + result.stderr

    def test_the_core_package_keeps_its_mode(self, repository):
        registry = repository / CORE / "pyproject.toml"
        registry.write_text(registry.read_text() + 'typeCheckingMode = "off"\n')

        result = _check(repository)

        assert result.returncode == 1, result.stdout + result.stderr
        assert result.stdout == (
            f"{CORE}/pyproject.toml lowers typeCheckingMode from standard to off: "
            "restore the earlier level\n"
        )

    @pytest.mark.parametrize(
        "settings",
        [{"typeCheckingMode": "strictt"}, {"reportAssignmentType": "eror"}],
        ids=["mode", "rule"],
    )
    def test_refuses_a_level_it_cannot_compare(self, repository, settings):
        _configure(repository, settings)

        result = _check(repository)

        assert result.returncode == 2, result.stdout + result.stderr
        assert "Traceback" not in result.stderr

    @pytest.mark.parametrize("bundle", [None, "renamed"], ids=["moved", "reformatted"])
    def test_says_what_to_adapt_when_pyright_changes_shape(
        self, tmp_path, monkeypatch, bundle
    ):
        monkeypatch.syspath_prepend(str(BACKEND_DIR / "scripts"))
        strictness = importlib.import_module("type_strictness")
        monkeypatch.setattr(strictness, "files", lambda _: tmp_path)
        if bundle is not None:
            (tmp_path / "dist/dist").mkdir(parents=True)
            (tmp_path / "dist/dist/pyright-internal.js").write_text(bundle)

        with pytest.raises(strictness.SelectionError, match="adapt mode_levels"):
            strictness.lowered("settings", {}, BASIC)
