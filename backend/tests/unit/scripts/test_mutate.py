"""The mutation command must break the named module only, in a copy, with its own tests."""

import configparser
import subprocess
from pathlib import Path

import pytest

from scripts import mutate

ARCHIVES = "packages/printstash-core/src/printstash_core/files/archives.py"


@pytest.fixture
def backend(tmp_path: Path) -> Path:
    for name in (
        "app/share.py",
        "alembic.ini",
        "scripts/tool.py",
        "tests/test_share.py",
        ARCHIVES,
        "packages/printstash-core/README.md",
        "packages/printstash-core/tests/test_archives.py",
    ):
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(name)
    return tmp_path


def _options(config: str) -> dict[str, list[str]]:
    parsed = configparser.ConfigParser()
    parsed.read_string(config)
    return {name: value.split() for name, value in parsed["mutmut"].items()}


class TestSelect:
    def test_mutates_only_the_named_module(self, backend: Path) -> None:
        project, config = mutate.select(
            "app/share.py", ["tests/test_share.py"], backend
        )

        assert project.root == Path()
        assert _options(config) == {
            "source_paths": ["app"],
            "only_mutate": ["app/share.py"],
            "pytest_add_cli_args_test_selection": ["tests/test_share.py"],
            "also_copy": ["alembic.ini", "packages", "scripts"],
        }

    def test_runs_a_shared_package_from_its_own_root(self, backend: Path) -> None:
        project, config = mutate.select(
            ARCHIVES, ["packages/printstash-core/tests/test_archives.py"], backend
        )

        assert project.root == Path("packages/printstash-core")
        assert _options(config) == {
            "source_paths": ["src"],
            "only_mutate": ["src/printstash_core/files/archives.py"],
            "pytest_add_cli_args_test_selection": ["tests/test_archives.py"],
            "also_copy": ["README.md"],
        }

    @pytest.mark.parametrize(
        ("module", "test", "reason"),
        [
            pytest.param("app/gone.py", "tests", "not a Python module", id="missing"),
            pytest.param("app", "tests", "not a Python module", id="directory"),
            pytest.param("scripts/tool.py", "tests", "not production", id="script"),
            pytest.param("app/share.py", "tests/gone.py", "no such tests", id="tests"),
            pytest.param(ARCHIVES, "tests", "another package", id="package"),
        ],
    )
    def test_refuses_what_it_cannot_judge(
        self, backend: Path, module: str, test: str, reason: str
    ) -> None:
        with pytest.raises(mutate.SelectionError, match=reason):
            mutate.select(module, [test], backend)


class TestCopyCheckout:
    def test_copies_the_working_tree_without_ignored_files(
        self, backend: Path, tmp_path_factory: pytest.TempPathFactory
    ) -> None:
        subprocess.run(["git", "init", "-q"], cwd=backend, check=True)
        (backend / ".gitignore").write_text("secret.env\n")
        subprocess.run(["git", "add", "."], cwd=backend, check=True)
        (backend / "app/share.py").write_text("edited")
        (backend / "app/new.py").write_text("untracked")
        (backend / "secret.env").write_text("ignored")
        (backend / "alembic.ini").unlink()
        destination = tmp_path_factory.mktemp("copy")

        mutate.copy_checkout(backend, destination)

        assert (destination / "app/share.py").read_text() == "edited"
        assert (destination / "app/new.py").read_text() == "untracked"
        assert not (destination / "secret.env").exists()
        assert not (destination / "alembic.ini").exists()


class TestMissed:
    def test_separates_survivors_from_lines_no_test_ran(self) -> None:
        results = (
            "    app.share.x_open__mutmut_1: survived\n"
            "    app.share.x_open__mutmut_2: killed\n"
            "    app.share.x_close__mutmut_1: no tests\n"
        )

        assert mutate.missed(results) == {
            "survived": ["app.share.x_open__mutmut_1"],
            "no tests": ["app.share.x_close__mutmut_1"],
        }
