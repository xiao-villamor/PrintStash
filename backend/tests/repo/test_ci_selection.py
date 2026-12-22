"""A pull request leaves out only the jobs that cannot read what it changes.

`scripts/ci_selection.py` holds a declared map from paths to jobs. A path the map forgot,
or a file a suite reads from another directory, would let a break reach `main` behind a
green gate, so both are checked against the tree here.
"""

from __future__ import annotations

import importlib.util
import json
import os
import re
import subprocess
import sys
from collections.abc import Iterable
from functools import cache
from pathlib import Path
from types import ModuleType

import pytest

from tests.paths import REPO_ROOT

SCRIPT = REPO_ROOT / "scripts/ci_selection.py"


def _load() -> ModuleType:
    spec = importlib.util.spec_from_file_location("ci_selection", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


selection = _load()


@cache
def _tracked() -> tuple[str, ...]:
    listed = subprocess.check_output(
        ["git", "ls-files", "-z", "--cached", "--others", "--exclude-standard"],
        cwd=REPO_ROOT,
        text=True,
    )
    return tuple(path for path in listed.split("\0") if path)


def _unmapped(paths: Iterable[str]) -> list[str]:
    return [path for path in paths if selection.rule_for(path) is None]


def _left_out(*paths: str) -> set[str]:
    return set(selection.EVERYTHING - selection.select(paths))


ANOTHER_DIRECTORY = {
    "frontend-tests": ("frontend/src/", "frontend/tests/repo/", "frontend/packages/"),
    "browser-smoke": ("frontend/tests/e2e-real/",),
    "installations": ("frontend/tests/e2e-real/installations/",),
    "browser-harness": ("frontend/tests/e2e-real/harness/",),
    "browser-viewer": (
        "frontend/tests/browser/",
        "frontend/tests/browser-fixtures/",
        "frontend/scripts/viewer-representation-pilot",
    ),
    "browser-extension": ("browser-extension/",),
    "printer-core": ("backend/packages/printstash-core/",),
    "native-kernels": ("backend/rust/", "backend/packages/printstash-3mf/"),
}
"""Where each job keeps its sources; what they name elsewhere must select the job."""

NAMED_WITHOUT_READING = {
    ("frontend-tests", "docs/storage-providers.md"),
    ("printer-core", "docs/provider-support.md"),
    ("printer-core", "backend/tests/paths.py"),
    ("backend:unit", "docs/provider-support.md"),
    ("backend:e2e-b", "docs/deployment.md"),
    ("browser-smoke", "frontend/nginx.conf"),
}
"""Names that are no reads: an address the interface links to, mentions in a docstring,
and the web server that only the remote MCP suite of Deep CI starts."""

SOURCE = re.compile(r"\.(?:py|tsx?|m?js|sh|rs|json)$")
COMMENT = re.compile(r"^\s*(?://|\*|/\*|#).*$", re.MULTILINE)
JOINED = re.compile(r"""["']\s*[,/]\s*f?["']""")


def _named_paths(text: str, tracked: frozenset[str]) -> set[str]:
    """Tracked files a source names, also when it joins the path from several strings."""
    joined = JOINED.sub("/", COMMENT.sub("", text))
    found = re.findall(r"[\w.@+/-]+(?: [\w.@+/-]+)*", joined)
    names = {re.sub(r"^(?:\.*/)+", "", name) for name in found}
    return {name for name in names if "/" in name and name in tracked}


def _readers() -> Iterable[tuple[str, str]]:
    for path in _tracked():
        if not SOURCE.search(path) or path.endswith("lock.json"):
            continue
        for job, roots in ANOTHER_DIRECTORY.items():
            if path.startswith(roots):
                yield job, path
        suite = selection.suite_of(path)
        if suite is not None:
            yield f"backend:{suite}", path


def _missed_readers(readers: Iterable[tuple[str, str]], root: Path) -> set[str]:
    tracked = frozenset(_tracked())
    return {
        f"{job}: {path} names {named}"
        for job, path in readers
        for named in _named_paths((root / path).read_text(encoding="utf-8"), tracked)
        if job not in selection.targets(named) | selection.REPOSITORY
        and (job, named) not in NAMED_WITHOUT_READING
    }


class TestMap:
    def test_every_tracked_path_has_a_rule(self) -> None:
        assert _unmapped(_tracked()) == []

    @pytest.mark.parametrize(
        "planted", ["services/new.py", "Makefile", "frontend.toml", "backend2/app.py"]
    )
    def test_reports_a_planted_path_without_a_rule(self, planted: str) -> None:
        assert _unmapped([*_tracked(), planted]) == [planted]

    @pytest.mark.parametrize(
        "planted", ["services/new.py", "Makefile", "frontend.toml", "backend2/app.py"]
    )
    def test_a_path_without_a_rule_runs_everything(self, planted: str) -> None:
        assert _left_out("README.md", planted) == set()

    def test_every_rule_decides_a_tracked_path(self) -> None:
        deciding = {
            rule[0] for path in _tracked() if (rule := selection.rule_for(path))
        }

        assert [name for name, _ in selection.RULES if name not in deciding] == []

    def test_every_rule_names_known_jobs(self) -> None:
        named = frozenset().union(*(jobs for _, jobs in selection.RULES))

        assert named == selection.EVERYTHING

    def test_every_backend_test_selects_the_suite_that_collects_it(self) -> None:
        tests = [
            path
            for path in _tracked()
            if re.search(r"^backend/tests/.*/test_[^/]*\.py$", path)
        ]

        assert tests
        assert [path for path in tests if selection.suite_of(path) is None] == []

    @pytest.mark.parametrize(
        "planted",
        ["backend/tests/new_tier/test_x.py", "backend/tests/unit/test_dir/helper.py"],
    )
    def test_a_backend_file_no_suite_collects_runs_everything(
        self, planted: str
    ) -> None:
        assert _left_out(planted) == set()

    def test_no_suite_imports_a_test_file_of_another(self) -> None:
        imported = re.compile(r"^\s*(?:from|import) tests\.[\w.]*\btest_\w+", re.M)
        shared = [
            path
            for path in _tracked()
            if path.startswith("backend/tests/")
            and path.endswith(".py")
            and imported.search((REPO_ROOT / path).read_text(encoding="utf-8"))
        ]

        assert shared == [], "Move what they share out of the test file."

    def test_what_a_suite_names_elsewhere_selects_it(self) -> None:
        assert _missed_readers(_readers(), REPO_ROOT) == set()

    def test_what_the_native_parity_check_imports_selects_it(self) -> None:
        program = (REPO_ROOT / "backend/rust/tests/render_parity.py").read_text()
        imports = re.findall(
            r"^\s+(from (?:app|printstash_core)[\w.]* import .+)$", program, re.M
        )
        listing = "import sys; print(*(m.__file__ for m in list(sys.modules.values())"
        listing += (
            " if m.__name__.split('.')[0] in ('app', 'printstash_core')), sep='\\n')"
        )
        loaded = subprocess.check_output(
            [sys.executable, "-c", "\n".join([*imports, listing])],
            cwd=REPO_ROOT / "backend",
            text=True,
        ).splitlines()
        paths = [Path(line).relative_to(REPO_ROOT).as_posix() for line in loaded]

        assert "backend/app/modules/media/native_render.py" in paths
        assert [
            path for path in paths if "native-kernels" not in selection.targets(path)
        ] == []

    @pytest.mark.parametrize(
        "source",
        [
            'readFileSync("../../../backend/rust/src/viewer_mesh.rs")',
            'join(process.cwd(), "..", "backend", "rust", "src", "viewer_mesh.rs")',
            'REPO_ROOT / "backend" / "rust/src/viewer_mesh.rs"',
        ],
        ids=["path", "join", "pathlib"],
    )
    def test_reports_a_planted_reader(self, tmp_path: Path, source: str) -> None:
        (tmp_path / "planted.test.ts").write_text(source)

        assert _missed_readers([("frontend-tests", "planted.test.ts")], tmp_path) == {
            "frontend-tests: planted.test.ts names backend/rust/src/viewer_mesh.rs"
        }


class TestSelection:
    def test_a_backend_change_runs_every_backend_suite(self) -> None:
        assert _left_out("backend/app/modules/library/models.py") == {
            "frontend",
            "frontend-tests",
            "printer-core",
            "native-kernels",
            "browser-viewer",
            "browser-harness",
            "browser-extension",
        }

    def test_a_web_change_leaves_out_the_backend(self) -> None:
        assert _left_out("frontend/src/main.tsx") == (
            selection.BACKEND - selection.REPOSITORY
        ) | {"printer-core", "native-kernels", "browser-harness", "browser-extension"}

    def test_a_document_runs_only_the_repository_checks(self) -> None:
        assert selection.select(["docs/README.md", "CHANGELOG.md"]) == {
            "backend:repository"
        }

    def test_a_locked_python_dependency_leaves_out_what_runs_no_python(self) -> None:
        assert _left_out("backend/uv.lock") == {
            "frontend",
            "frontend-tests",
            "browser-viewer",
            "browser-extension",
        }

    def test_a_test_file_runs_its_own_suite(self) -> None:
        changed = "backend/tests/contract/runtime/test_realtime.py"

        assert selection.select([changed]) == {
            "backend:contract",
            "backend:repository",
        }

    def test_a_shared_test_helper_runs_every_backend_suite(self) -> None:
        assert selection.select(["backend/tests/conftest.py"]) >= selection.BACKEND

    def test_a_change_runs_what_each_of_its_paths_needs(self) -> None:
        both = ["frontend/src/main.tsx", "backend/app/main.py"]

        assert selection.select(both) == selection.select(both[:1]) | selection.select(
            both[1:]
        )

    @pytest.mark.parametrize(
        "path", [".github/workflows/ci.yml", "scripts/ci_selection.py"]
    )
    def test_a_change_to_the_selection_runs_everything(self, path: str) -> None:
        assert _left_out(path) == set()

    def test_an_empty_change_runs_everything(self) -> None:
        assert _left_out() == set()


def _git(repository: Path, *arguments: str) -> None:
    subprocess.run(
        ["git", "-c", "user.name=ci", "-c", "user.email=ci@example.com", *arguments],
        cwd=repository,
        check=True,
        capture_output=True,
    )


@pytest.fixture
def repository(tmp_path: Path) -> Path:
    """A checkout whose last commit is a change to one document."""
    root = tmp_path / "checkout"
    (root / "docs").mkdir(parents=True)
    _git(tmp_path, "init", "-q", str(root))
    (root / "docs/guide.md").write_text("a guide that keeps its content\n" * 5)
    _git(root, "add", ".")
    _git(root, "commit", "-qm", "base")
    (root / "docs/other.md").write_text("change\n")
    _git(root, "add", ".")
    _git(root, "commit", "-qm", "change")
    return root


def _run(repository: Path, *arguments: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(SCRIPT), *arguments],
        cwd=repository,
        env={**os.environ, "GITHUB_OUTPUT": str(repository / "output")},
        capture_output=True,
        text=True,
    )


def _outputs(repository: Path) -> dict[str, list]:
    lines = (repository / "output").read_text().splitlines()
    return {name: json.loads(value) for name, value in (x.split("=", 1) for x in lines)}


class TestCommand:
    def test_a_pull_request_writes_what_its_paths_select(self, repository: Path):
        result = _run(repository, "--event", "pull_request", "--base", "HEAD^1")

        assert result.returncode == 0, result.stderr
        assert _outputs(repository) == {
            "jobs": ["backend"],
            "backend": [{"suite": "repository", "paths": "tests/repo"}],
        }

    @pytest.mark.parametrize("event", ["push", "merge_group", "workflow_dispatch"])
    def test_any_other_event_runs_everything(self, repository: Path, event: str):
        result = _run(repository, "--event", event, "--base", "HEAD^1")

        assert result.returncode == 0, result.stderr
        written = _outputs(repository)
        assert written["jobs"] == list(selection.JOBS)
        assert {row["suite"]: row["paths"] for row in written["backend"]} == (
            selection.BACKEND_SUITES
        )

    def test_a_moved_file_selects_what_read_its_old_name(self, repository: Path):
        (repository / "frontend/src").mkdir(parents=True)
        _git(repository, "mv", "docs/guide.md", "frontend/src/guide.md")
        _git(repository, "commit", "-qm", "into the application")
        _git(repository, "mv", "frontend/src/guide.md", "docs/guide.md")
        _git(repository, "commit", "-qm", "out of the application")

        _run(repository, "--event", "pull_request", "--base", "HEAD^1")

        assert "frontend-tests" in _outputs(repository)["jobs"]

    @pytest.mark.parametrize(
        "arguments",
        [["--base", "missing"], []],
        ids=["unknown-base", "no-base"],
    )
    def test_fails_when_the_change_cannot_be_read(
        self, repository: Path, arguments: list[str]
    ):
        result = _run(repository, "--event", "pull_request", *arguments)

        assert result.returncode != 0
        assert not (repository / "output").exists()
