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
from fnmatch import fnmatchcase
from functools import cache
from pathlib import Path
from types import ModuleType
from typing import NamedTuple

import pytest

from tests.paths import REPO_ROOT
from tests.repo._job_reads import Sources

SCRIPT = REPO_ROOT / "scripts/ci_selection.py"


def _load() -> ModuleType:
    spec = importlib.util.spec_from_file_location("ci_selection", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


selection = _load()
NOTHING_PROVEN = {"run": None, "targets": []}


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


class Job(NamedTuple):
    """Where the steps of a job in `ci.yml` start reading."""

    entries: tuple[str, ...]
    stops: dict[str, str] = {}
    """What the job reaches without depending on it, and why."""


E2E = "frontend/tests/e2e-real/"
APPLICATION = (
    "frontend/index.html",
    "frontend/vite.config.ts",
    "frontend/src/routes/*",
)
"""What Vite serves. The router finds the routes by itself and writes an ignored tree."""

INSTALLED = (
    "The installations it starts are a fixture here. Every product change starts the same"
    " ones in browser-smoke and installations, which fail when the product does not start."
)
READERS = {
    "printer-core": Job(
        (
            "backend/packages/printstash-core/pyproject.toml",
            "backend/packages/printstash-core/src/*",
            "backend/packages/printstash-core/tests/*",
            "backend/scripts/check_pyright.py",
            "frontend/src/generated/printer-contracts.ts",
        )
    ),
    "native-kernels": Job(("backend/rust/*", "backend/packages/printstash-3mf/*")),
    "frontend": Job(
        (*APPLICATION, "frontend/packages/*", "frontend/scripts/startup-budget.ts")
    ),
    "frontend-tests": Job(
        (
            "frontend/vite.config.ts",
            "frontend/vitest.*.ts",
            "frontend/src/*.test.ts*",
            "frontend/tests/repo/*.ts*",
        ),
        {
            "frontend/playwright.*": "Vitest reads these files and runs none of their tests.",
            f"{E2E}harness/installation.ts": (
                "The tests of the explorer give it a stand-in and start no installation."
            ),
            "frontend/scripts/*-servers.ts": "Vitest starts none of these servers.",
        },
    ),
    "browser-smoke": Job(
        (
            *APPLICATION,
            "frontend/playwright.real.config.ts",
            "frontend/playwright.pr-journeys.config.ts",
        )
    ),
    "browser-viewer": Job(
        (
            "frontend/vite.config.ts",
            "frontend/playwright.mesh.config.ts",
            "frontend/scripts/capture.ts",
            "frontend/scripts/motion-audit/*",
            "frontend/tests/browser/*",
            "frontend/tests/browser-fixtures/*",
            "frontend/scripts/viewer-representation-pilot*",
        )
    ),
    "browser-harness": Job(
        (
            "frontend/vite.config.ts",
            "frontend/playwright.harness.config.ts",
        ),
        {
            "backend/app/*": INSTALLED,
            "backend/alembic/*": INSTALLED,
            "frontend/src/*": INSTALLED,
            "frontend/public/*": INSTALLED,
            "frontend/scripts/*": INSTALLED,
            "frontend/playwright.workflows.config.ts": (
                "The command line can start a workflow. Its test, act.spec.ts, runs in"
                " browser-smoke."
            ),
        },
    ),
    "installations": Job(
        (
            *APPLICATION,
            "frontend/playwright.installations.config.ts",
            f"{E2E}installations/*",
        )
    ),
    "browser-extension": Job(("browser-extension/*",)),
}
CHECKED = {"frontend": "frontend/*", "frontend-tests": "frontend/*"}
"""Directories a formatter, a linter or a repository test reads whole."""


@cache
def _sources() -> Sources:
    present = [path for path in _tracked() if (REPO_ROOT / path).is_file()]
    return Sources(REPO_ROOT, present)


def _entries(job: str) -> list[str]:
    sources = _sources()
    suite = job.removeprefix("backend:")
    if suite != job:
        tests = [path for path in _tracked() if selection.suite_of(path) == suite]
        above = {
            f"{parent}/conftest.py" for path in tests for parent in Path(path).parents
        }
        return [*tests, *sorted(above & set(_tracked()))]
    entries = sources.files(READERS[job].entries)
    if job == "browser-harness":
        ignored = re.findall(r'testIgnore: "([^"]+)"', sources.text(entries[1]))
        specs = sources.files([f"{E2E}harness/*.spec.ts"])
        entries += [path for path in specs if Path(path).name not in ignored]
    if job == "browser-smoke":
        specs = sources.files([f"{E2E}*.spec.ts"])
        entries += [path for path in specs if "@pr-smoke" in sources.text(path)]
    return entries


def _reads(job: str, *, without: Iterable[str] = ()) -> dict[str, str]:
    stops = [*(READERS[job].stops if job in READERS else ()), *without]
    return _sources().reads(
        _entries(job),
        follows=lambda path: not any(fnmatchcase(path, stop) for stop in stops),
    )


def _missed(job: str, reads: dict[str, str]) -> dict[str, str]:
    """What a job reads although changing it leaves the job out, with its reader."""
    return {
        path: reader
        for path, reader in reads.items()
        if job not in selection.targets(path)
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


class TestReaders:
    def test_every_job_declares_where_it_starts(self) -> None:
        assert set(READERS) == set(selection.JOBS) - {"backend"}

    def test_every_job_is_selected_by_what_it_reads(self) -> None:
        missed = {
            f"{job} reads {path}, named in {reader}"
            for job in sorted(selection.EVERYTHING - selection.REPOSITORY)
            for path, reader in _missed(job, _reads(job)).items()
        }

        assert missed == set()

    @pytest.mark.parametrize("job", CHECKED)
    def test_a_job_that_checks_a_directory_is_selected_by_all_of_it(
        self, job: str
    ) -> None:
        checked = _sources().files([CHECKED[job]])

        assert [path for path in checked if job not in selection.targets(path)] == []

    def test_every_stop_names_a_tracked_path(self) -> None:
        stops = [stop for job in READERS.values() for stop in job.stops]

        assert _sources().files(stops)

    @pytest.mark.parametrize(
        ("job", "rule", "found"),
        [
            (
                "browser-smoke",
                "frontend/tests/e2e/_library.ts",
                "frontend/tests/e2e/_library.ts",
            ),
            (
                "installations",
                "frontend/tests/e2e/_library.ts",
                "frontend/tests/e2e/_library.ts",
            ),
            (
                "native-kernels",
                "backend/benchmarks/mesh/rust-3mf-contract.json",
                "backend/benchmarks/mesh/rust-3mf-contract.json",
            ),
            ("browser-harness", f"{E2E}helpers.ts", f"{E2E}helpers.ts"),
            (
                "browser-smoke",
                "frontend/scripts/playwright-*",
                "frontend/scripts/playwright-installation.ts",
            ),
            (
                "browser-smoke",
                "frontend/scripts/startup-preload.ts",
                "frontend/scripts/startup-preload.ts",
            ),
            ("frontend-tests", "browser-extension/icon*", "browser-extension/icon.svg"),
        ],
    )
    def test_finds_what_a_removed_rule_would_leave_out(
        self, monkeypatch: pytest.MonkeyPatch, job: str, rule: str, found: str
    ) -> None:
        kept = tuple(entry for entry in selection.RULES if entry[0] != rule)
        assert len(kept) == len(selection.RULES) - 1
        monkeypatch.setattr(selection, "RULES", kept)

        assert found in _missed(job, _reads(job, without=["backend/app/*"]))

    @pytest.mark.parametrize(
        "found",
        [
            f"{E2E}util.ts",
            f"{E2E}observer/judge.ts",
            f"{E2E}workflows/upload.spec.ts",
            "backend/app/main.py",
        ],
    )
    def test_the_test_of_act_depends_on_the_product(self, found: str) -> None:
        act = f"{E2E}harness/act.spec.ts"
        reads = _sources().reads(
            [act], follows=lambda path: path == found or "backend/app/" not in path
        )

        assert act in _entries("browser-smoke")
        assert act not in _entries("browser-harness")
        assert found in reads
        assert "browser-smoke" in selection.targets(found)


class TestSelection:
    def test_checks_the_optional_runner_with_the_backend_contract(self) -> None:
        assert selection.select(["integrations/orca-engine/printstash-orca"]) == {
            "backend:repository",
            "backend:contract",
        }

    def test_checks_the_optional_companion_with_the_backend_contract(self) -> None:
        assert selection.select(["integrations/orca-companion/companion.py"]) == {
            "backend:repository",
            "backend:contract",
        }

    def test_exercises_the_engine_setup_link_when_its_guide_changes(self) -> None:
        assert selection.select(["docs/slicers.md"]) == {
            "backend:repository",
            "frontend-tests",
        }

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

    @pytest.mark.parametrize(
        ("path", "required"),
        [
            (
                "frontend/pnpm-lock.yaml",
                {"frontend", "frontend-tests", "browser-smoke"},
            ),
            ("browser-extension/pnpm-lock.yaml", {"browser-extension"}),
            ("backend/rust/Cargo.lock", {"native-kernels"}),
            ("backend/packages/printstash-3mf/Cargo.lock", {"native-kernels"}),
        ],
    )
    def test_locked_dependencies_select_their_consumers(self, path, required):
        assert (REPO_ROOT / path).is_file()
        assert required <= selection.select([path])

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
        "path",
        [
            ".github/workflows/ci.yml",
            "scripts/ci_selection.py",
            "scripts/ci_proven.py",
        ],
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


def _outputs(repository: Path) -> dict[str, list | bool]:
    lines = (repository / "output").read_text().splitlines()
    return {name: json.loads(value) for name, value in (x.split("=", 1) for x in lines)}


class TestCommand:
    def test_rejects_an_unknown_backend_suite(self, repository: Path):
        result = _run(repository, "--backend-paths", "unknown")

        assert result.returncode == 2
        assert not result.stdout
        assert "unknown" in result.stderr
        assert not (repository / "output").exists()

    def test_refuses_partial_backend_suite(self, tmp_path: Path):
        backend = tmp_path / "backend"
        (backend / "tests/e2e/scripts").mkdir(parents=True)

        with pytest.raises(ValueError, match="Empty test pattern"):
            selection.backend_paths(backend, "e2e-b")

    def test_a_pull_request_writes_what_its_paths_select(self, repository: Path):
        result = _run(
            repository, "--event", "pull_request", "--into", "main", "--base", "HEAD^1"
        )

        assert result.returncode == 0, result.stderr
        assert _outputs(repository) == {
            "jobs": ["backend"],
            "workflows": False,
            "backend": [{"suite": "repository"}],
            "proven": NOTHING_PROVEN,
        }

    @pytest.mark.parametrize(
        "path",
        [
            "APP-MAP.md",
            "scripts/first_test.py",
            "scripts/check_workflow_tests.py",
            "frontend/scripts/vitest-compact.mjs",
            "backend/tests/_workflow.py",
            "backend/tests/integration/modules/search/test_passages.py",
            "frontend/src/lib/__tests__/artifact-upload.test.ts",
            "frontend/packages/domain/src/__tests__/last-collection.test.ts",
            "backend/tests/integration/conftest.py",
            "backend/scripts/test.sh",
            "frontend/vitest.setup.ts",
            "frontend/packages/domain/vitest.config.ts",
        ],
    )
    def test_runs_mapped_assertions_when_their_inputs_change(
        self, repository: Path, path: str
    ):
        (repository / path).parent.mkdir(parents=True, exist_ok=True)
        _git(repository, "mv", "docs/guide.md", path)
        _git(repository, "commit", "-qm", "change a workflow input")

        result = _run(
            repository, "--event", "pull_request", "--into", "main", "--base", "HEAD^1"
        )

        assert result.returncode == 0, result.stderr
        assert _outputs(repository)["workflows"] is True

    @pytest.mark.parametrize("event", ["push", "merge_group", "workflow_dispatch"])
    def test_any_other_event_runs_everything(self, repository: Path, event: str):
        result = _run(repository, "--event", event, "--base", "HEAD^1")

        assert result.returncode == 0, result.stderr
        written = _outputs(repository)
        assert written["workflows"] is True
        assert written["jobs"] == list(selection.JOBS)
        assert written["backend"] == [
            {"suite": suite} for suite in selection.BACKEND_SUITES
        ]

    def test_a_push_leaves_out_what_its_pull_request_proved(self, repository: Path):
        proven = {"run": "https://run", "targets": ["backend:unit", "installations"]}

        result = _run(repository, "--event", "push", "--proven", json.dumps(proven))

        assert result.returncode == 0, result.stderr
        written = _outputs(repository)
        assert set(selection.JOBS) - set(written["jobs"]) == {"installations"}
        assert set(selection.BACKEND_SUITES) - {
            row["suite"] for row in written["backend"]
        } == {"unit"}
        assert written["proven"] == proven

    def test_a_push_always_runs_the_repository_checks(self, repository: Path):
        proven = {"run": "https://run", "targets": sorted(selection.EVERYTHING)}

        _run(repository, "--event", "push", "--proven", json.dumps(proven))

        written = _outputs(repository)
        assert written["jobs"] == ["backend"]
        assert [row["suite"] for row in written["backend"]] == ["repository"]

    def test_a_pull_request_leaves_out_what_its_earlier_run_proved(
        self, repository: Path
    ):
        (repository / "backend/app").mkdir(parents=True)
        (repository / "backend/app/main.py").touch()
        _git(repository, "add", ".")
        _git(repository, "commit", "-qm", "application")
        proven = {"run": "https://run", "targets": ["backend:unit", "installations"]}
        event = ("--event", "pull_request", "--into", "main", "--base", "HEAD^1")

        result = _run(repository, *event, "--proven", json.dumps(proven))

        assert result.returncode == 0, result.stderr
        written = _outputs(repository)
        suites = {row["suite"] for row in written["backend"]}
        assert set(selection.BACKEND_SUITES) - suites == {"unit"}
        assert "installations" not in written["jobs"]
        assert "browser-smoke" in written["jobs"]
        assert written["proven"] == proven

    @pytest.mark.parametrize("event", ["pull_request", "merge_group"])
    def test_a_run_for_another_branch_accepts_no_proof(
        self, repository: Path, event: str
    ):
        proven = {"run": "https://run", "targets": ["installations"]}
        arguments = ("--event", event, "--into", "feat/base", "--base", "HEAD^1")

        _run(repository, *arguments, "--proven", json.dumps(proven))

        written = _outputs(repository)
        assert written["jobs"] == list(selection.JOBS)
        assert written["proven"] == NOTHING_PROVEN

    @pytest.mark.parametrize(
        "proven",
        [
            {"run": "https://run", "targets": ["unknown"]},
            {"run": None, "targets": ["installations"]},
        ],
        ids=["unknown-target", "no-run"],
    )
    def test_refuses_an_unusable_proof(self, repository: Path, proven: dict):
        result = _run(repository, "--event", "push", "--proven", json.dumps(proven))

        assert result.returncode != 0
        assert not (repository / "output").exists()

    def test_a_pull_request_into_another_branch_runs_everything(
        self, repository: Path
    ) -> None:
        event = ("--event", "pull_request", "--into", "feat/base")

        result = _run(repository, *event, "--base", "HEAD^1")

        assert result.returncode == 0, result.stderr
        assert _outputs(repository)["jobs"] == list(selection.JOBS)

    def test_a_moved_file_selects_what_read_its_old_name(self, repository: Path):
        (repository / "frontend/src").mkdir(parents=True)
        _git(repository, "mv", "docs/guide.md", "frontend/src/guide.md")
        _git(repository, "commit", "-qm", "into the application")
        _git(repository, "mv", "frontend/src/guide.md", "docs/guide.md")
        _git(repository, "commit", "-qm", "out of the application")

        _run(
            repository, "--event", "pull_request", "--into", "main", "--base", "HEAD^1"
        )

        assert "frontend-tests" in _outputs(repository)["jobs"]

    @pytest.mark.parametrize(
        "arguments",
        [
            ["--into", "main", "--base", "missing"],
            ["--into", "main"],
            ["--base", "HEAD^1"],
        ],
        ids=["unknown-base", "no-base", "no-branch"],
    )
    def test_fails_when_the_change_cannot_be_read(
        self, repository: Path, arguments: list[str]
    ):
        result = _run(repository, "--event", "pull_request", *arguments)

        assert result.returncode != 0
        assert not (repository / "output").exists()
