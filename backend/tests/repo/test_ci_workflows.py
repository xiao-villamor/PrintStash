"""CI keeps a short required gate and fails closed before image promotion."""

from __future__ import annotations

import importlib.util
import json
import os
import re
import runpy
import shlex
import subprocess
import sys
import tomllib
from collections import Counter, defaultdict
from fnmatch import fnmatch
from glob import glob
from io import BytesIO
from itertools import product
from pathlib import Path
from types import ModuleType

import pytest
import yaml
from _pytest.mark.expression import Expression

from tests.native_build import cache_directory
from tests.paths import REPO_ROOT

LAYER_CACHE = "ghcr.io/${{ github.repository_owner }}/printstash-cache"


def _workflow(name: str) -> dict:
    return yaml.safe_load((REPO_ROOT / ".github/workflows" / name).read_text())


def _selection() -> dict:
    return runpy.run_path(str(REPO_ROOT / "scripts/ci_selection.py"))


def _backend_rows() -> list[dict[str, str]]:
    """The complete backend matrix, which `main` always runs."""
    module = _selection()
    rows = json.loads(module["outputs"](module["EVERYTHING"])["backend"])
    return [dict(row, paths=module["BACKEND_SUITES"][row["suite"]]) for row in rows]


def _selected(job: str) -> str:
    return f"contains(fromJSON(needs.select.outputs.jobs), '{job}')"


def _commands(job: dict) -> str:
    return "\n".join(str(step.get("run", "")) for step in job["steps"])


_IMMUTABLE_REFERENCE = re.compile(
    r"""
    \./.*                                    # checked-out repository
    | \$/.*                                   # this repository, running commit
    | [^@\s]+/[^@\s]+@[0-9a-f]{40}            # action or reusable workflow
    | docker://[^@\s]+@sha256:[0-9a-f]{64}    # container image
    """,
    re.VERBOSE,
)


def _action_sources(root: Path) -> list[Path]:
    """Workflows, plus the action definitions they can reach from anywhere in the tree."""
    listed = subprocess.check_output(
        [
            "git",
            "ls-files",
            "-z",
            "--cached",
            "--others",
            "--exclude-standard",
            "--",
            ":(glob).github/workflows/*.yml",
            ":(glob).github/workflows/*.yaml",
            ":(glob)**/action.yml",
            ":(glob)**/action.yaml",
        ],
        cwd=root,
        text=True,
    )
    paths = (root / name for name in listed.split("\0") if name)
    return sorted(path for path in paths if path.exists())


def _external_references(node: object) -> list[str]:
    """Actions, workflows, container images and repositories that a definition runs."""
    if isinstance(node, list):
        return [found for item in node for found in _external_references(item)]
    if not isinstance(node, dict):
        return []
    own = []
    uses, image, inputs = node.get("uses"), node.get("image"), node.get("with")
    if isinstance(uses, str):
        own.append(uses)
        if uses.startswith("actions/checkout@") and "repository" in (inputs or {}):
            own.append(
                "@".join(
                    str(inputs[key]) for key in ("repository", "ref") if key in inputs
                )
            )
    if node.get("using") == "docker" and str(image).startswith("docker://"):
        own.append(image)
    return own + [
        found for value in node.values() for found in _external_references(value)
    ]


def _mutable_references(root: Path) -> list[str]:
    return [
        f"{path.relative_to(root)}: {reference}"
        for path in _action_sources(root)
        for reference in _external_references(
            yaml.safe_load(path.read_text(encoding="utf-8"))
        )
        if not _IMMUTABLE_REFERENCE.fullmatch(reference)
    ]


def _credential_keepers(root: Path) -> set[tuple[str, str]]:
    """Jobs and composite actions whose checkout leaves the token on disk."""
    keepers = set()
    for path in _action_sources(root):
        definition = yaml.safe_load(path.read_text(encoding="utf-8"))
        owners = {**definition.get("jobs", {}), "runs": definition.get("runs", {})}
        for name, owner in owners.items():
            for step in owner.get("steps", []):
                if (
                    step.get("uses", "").startswith("actions/checkout@")
                    and step.get("with", {}).get("persist-credentials") is not False
                ):
                    keepers.add((str(path.relative_to(root)), name))
    return keepers


def _verifier_module():
    path = REPO_ROOT / "scripts/verify-ci-run.py"
    spec = importlib.util.spec_from_file_location("verify_ci_run", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _api_run(
    sha: str, status: str, conclusion: str | None, *, workflow: str = "ci.yml"
) -> dict:
    return {
        "head_sha": sha,
        "head_branch": "main",
        "event": "push" if workflow == "ci.yml" else "workflow_dispatch",
        "run_started_at": "2026-09-28T01:00:00Z",
        "created_at": "2026-09-28T01:00:00Z",
        "run_number": 1,
        "run_attempt": 1,
        "status": status,
        "conclusion": conclusion,
        "html_url": "https://github.com/example/PrintStash/actions/runs/1",
    }


class TestBrowserRunners:
    @pytest.mark.parametrize(
        ("workflow", "job_name"),
        [
            ("ci.yml", "browser-smoke"),
            ("ci.yml", "browser-viewer"),
            ("ci.yml", "browser-harness"),
            ("ci.yml", "installations"),
            ("deep-ci.yml", "browser-mock"),
            ("deep-ci.yml", "browser-real"),
            ("deep-ci.yml", "browser-extension"),
            ("deep-ci.yml", "library-startup"),
        ],
    )
    def test_uses_a_playwright_supported_runner(
        self, workflow: str, job_name: str
    ) -> None:
        job = _workflow(workflow)["jobs"][job_name]

        # Playwright 1.60 cannot provision Chromium on Ubuntu 26.04.
        assert job["runs-on"] == "ubuntu-24.04"


class TestInstallationNamespaces:
    @pytest.mark.parametrize(
        ("workflow", "job", "first_use"),
        [
            ("ci.yml", "browser-smoke", "Verify printing and session journeys"),
            ("ci.yml", "browser-harness", "Verify the installation harness"),
            ("ci.yml", "installations", "Restore backups into other installations"),
            ("deep-ci.yml", "browser-real", "Run isolated browser suite"),
        ],
    )
    def test_installations_get_a_namespace_before_they_start(
        self, workflow: str, job: str, first_use: str
    ) -> None:
        names = [step.get("name") for step in _workflow(workflow)["jobs"][job]["steps"]]

        allow = names.index("Allow installations their own mount namespace")
        assert allow < names.index(first_use)


class TestOptionalDependencyBoundary:
    @staticmethod
    def _step() -> dict:
        job = _workflow("ci.yml")["jobs"]["backend"]
        [step] = [
            item
            for item in job["steps"]
            if item.get("name") == "Verify optional dependency boundary"
        ]
        return step

    def test_runs_in_unit(self) -> None:
        job = _workflow("ci.yml")["jobs"]["backend"]
        step = self._step()

        assert step["if"] == "matrix.suite == 'unit'"
        assert not step.get("continue-on-error")
        assert (
            step.get("working-directory", job["defaults"]["run"]["working-directory"])
            == "backend"
        )

    def _run(
        self, tmp_path: Path, *, export: str = "idna==3.10", status: int = 0
    ) -> subprocess.CompletedProcess[str]:
        uv = tmp_path / "uv"
        uv.write_text(
            "#!/bin/sh\n"
            'printf "%s\\n" "$@" > arguments\n'
            'printf "%s" "$EXPORT"\n'
            'exit "$STATUS"\n'
        )
        uv.chmod(0o755)
        result = subprocess.run(
            ["bash", "-e", "-c", self._step()["run"]],
            cwd=tmp_path,
            env={
                **os.environ,
                "PATH": f"{tmp_path}{os.pathsep}{os.environ['PATH']}",
                "EXPORT": export,
                "STATUS": str(status),
            },
            capture_output=True,
            text=True,
        )
        assert (tmp_path / "arguments").read_text().splitlines() == [
            "export",
            "--no-dev",
            "--frozen",
        ]
        return result

    def test_allows_optional_aiosqlite(self, tmp_path: Path) -> None:
        (tmp_path / "uv.lock").write_text('[[package]]\nname = "aiosqlite"\n')

        result = self._run(tmp_path)

        assert result.returncode == 0, result.stderr

    @pytest.mark.parametrize("export", ["", "idna==3.10"], ids=["empty", "partial"])
    def test_propagates_export_failure(self, tmp_path: Path, export: str) -> None:
        (tmp_path / "uv.lock").write_text('[[package]]\nname = "idna"\n')

        result = self._run(tmp_path, export=export, status=2)

        assert result.returncode == 2

    def test_rejects_core_aiosqlite(self, tmp_path: Path) -> None:
        (tmp_path / "uv.lock").write_text('[[package]]\nname = "aiosqlite"\n')

        result = self._run(tmp_path, export="aiosqlite==0.22.0")

        assert result.returncode == 1
        assert "aiosqlite leaked" in result.stdout

    @pytest.mark.parametrize("driver", ["asyncpg", "psycopg2-binary"])
    def test_rejects_retired_driver(self, tmp_path: Path, driver: str) -> None:
        (tmp_path / "uv.lock").write_text(f'[[package]]\nname = "{driver}"\n')

        result = self._run(tmp_path)

        assert result.returncode == 1
        assert "retired PostgreSQL" in result.stdout

    @pytest.mark.parametrize("directory", [False, True], ids=["missing", "directory"])
    def test_rejects_unreadable_lock(self, tmp_path: Path, directory: bool) -> None:
        if directory:
            (tmp_path / "uv.lock").mkdir()

        result = self._run(tmp_path)

        assert result.returncode != 0
        assert "uv.lock" in result.stderr


def _pr_owners(backend: Path, rows: list[dict[str, str]]) -> dict[Path, str]:
    def tests(target: Path):
        for path in target.rglob("*.py") if target.is_dir() else [target]:
            if path.is_file() and (path.match("test_*.py") or path.match("*_test.py")):
                yield path.relative_to(backend)

    tiers = ("unit", "integration", "contract", "e2e", "repo")
    expected = {p for tier in tiers for p in tests(backend / "tests" / tier)}
    owners = defaultdict(list)
    for row in rows:
        patterns = row["paths"].split()
        assert patterns, row["suite"]
        for pattern in patterns:
            paths = [
                p
                for arg in glob(pattern, root_dir=backend)
                for p in tests(backend / arg)
            ]
            assert paths, f"Empty test pattern: {pattern}"
            for path in paths:
                owners[path].append(row["suite"])

    assert set(owners) == expected, expected ^ set(owners)
    duplicates = {path: names for path, names in owners.items() if len(names) != 1}
    assert not duplicates, duplicates
    return {path: names[0] for path, names in owners.items()}


def _test_file(root: Path, path: str) -> None:
    file = root / path
    file.parent.mkdir(parents=True, exist_ok=True)
    file.touch()


def _registered(name: str) -> list[str]:
    return json.loads((REPO_ROOT / "backend" / name).read_text())["include"]


CHECK_PYRIGHT = "uv run --locked python scripts/check_pyright.py"


class TestRequiredTypeCheck:
    @staticmethod
    def _step() -> dict:
        [step] = [
            item
            for job in _workflow("ci.yml")["jobs"].values()
            for item in job["steps"]
            if "check_ty.py" in item.get("run", "")
        ]
        return step

    def test_runs_beside_pyright_in_one_partition(self) -> None:
        steps = _workflow("ci.yml")["jobs"]["backend"]["steps"]
        [pyright] = [step for step in steps if step.get("run") == CHECK_PYRIGHT]
        step = self._step()

        assert steps.index(step) == steps.index(pyright) + 1
        assert step["if"] == pyright["if"] == "matrix.suite == 'unit'"
        assert not step.get("continue-on-error")
        assert not pyright.get("continue-on-error")

    @pytest.mark.parametrize("status", [0, 1, 2, 101], ids=str)
    def test_returns_the_status_of_the_registered_check(
        self, tmp_path: Path, status: int
    ) -> None:
        uv = tmp_path / "uv"
        uv.write_text('#!/bin/sh\nprintf "%s\\n" "$*"\nexit "$STATUS"\n')
        uv.chmod(0o755)

        result = subprocess.run(
            ["bash", "-e", "-c", self._step()["run"]],
            cwd=tmp_path,
            env={
                **os.environ,
                "PATH": f"{tmp_path}{os.pathsep}{os.environ['PATH']}",
                "STATUS": str(status),
            },
            capture_output=True,
            text=True,
        )

        assert result.returncode == status, result.stderr
        assert result.stdout == (
            "run --locked --extra dev --extra full --extra gpu "
            "python scripts/check_ty.py --required\n"
        )

    def test_core_is_checked_from_its_own_environment(self) -> None:
        for workflow in ("ci.yml", "deep-ci.yml"):
            runs = [
                step["run"]
                for job in _workflow(workflow)["jobs"].values()
                if job.get("defaults", {}).get("run", {}).get("working-directory")
                == "backend/packages/printstash-core"
                for step in job["steps"]
                if "pyright" in step.get("run", "")
            ]

            assert runs == [
                ".venv/bin/python ../../scripts/check_pyright.py --config pyproject.toml"
            ], workflow

    @pytest.mark.parametrize("workflow", ["ci.yml", "deep-ci.yml"])
    def test_core_type_check_uses_an_older_numpy_than_its_tests(
        self, workflow: str
    ) -> None:
        [steps] = [
            [step.get("run", "") for step in job["steps"]]
            for job in _workflow(workflow)["jobs"].values()
            if any(
                "check_pyright.py --config pyproject.toml" in step.get("run", "")
                for step in job["steps"]
            )
        ]
        pin = steps.index('uv pip install --python .venv/bin/python "numpy<2.6"')
        tests = [index for index, run in enumerate(steps) if ".venv/bin/pytest" in run]

        assert max(tests) < pin
        assert "check_pyright.py" in steps[pin + 1]

    @pytest.mark.parametrize(
        "script",
        [
            "scripts/check_migrations.py",
            "scripts/check_type_scope.py",
            "scripts/architecture.py",
            "scripts/check_sizes.py",
            "scripts/check_effects.py",
        ],
        ids=["migrations", "type-scope", "private-names", "sizes", "effects"],
    )
    def test_ratchet_is_compared_with_the_commit_a_change_starts_from(
        self, script: str
    ) -> None:
        backend = _workflow("ci.yml")["jobs"]["backend"]
        checkout = backend["steps"][0]
        [step] = [item for item in backend["steps"] if script in str(item)]

        assert step["run"].strip().endswith(f"{script} --base HEAD^1")
        assert step["if"] == "matrix.suite == 'repository'"
        assert "matrix.suite == 'repository' && 2" in checkout["with"]["fetch-depth"]
        assert not step.get("continue-on-error")


class TestQuickGate:
    def test_publishes_only_the_zip_that_passed_packaged_capture(self) -> None:
        steps = _workflow("ci.yml")["jobs"]["browser-extension"]["steps"]
        build = next(step for step in steps if step.get("id") == "chrome-package")
        verify = next(
            step for step in steps if "pnpm test:store-capture" in step.get("run", "")
        )
        upload = next(
            step
            for step in steps
            if step.get("name") == "Upload verified Chrome Web Store ZIP"
        )

        assert steps.index(build) < steps.index(verify) < steps.index(upload)
        assert verify["env"]["STORE_ZIP"] == "${{ steps.chrome-package.outputs.path }}"
        assert verify["run"] == 'pnpm test:store-capture "$STORE_ZIP"'
        assert (
            upload["with"]["path"]
            == "browser-extension/${{ steps.chrome-package.outputs.path }}"
        )
        assert upload["with"]["archive"] is False
        assert not verify.get("if")
        assert not verify.get("continue-on-error")
        assert not upload.get("if")

    def test_qualifies_viewer_pilot_in_browser_gate(self) -> None:
        job = _workflow("ci.yml")["jobs"]["browser-viewer"]
        step = next(
            step
            for step in job["steps"]
            if step.get("name") == "Verify representation pilot safety contracts"
        )

        assert (
            "npm ci --prefix frontend/scripts/viewer-representation-pilot"
            in step["run"]
        )
        assert (
            "node --test frontend/scripts/viewer-representation-pilot.test.mjs"
            in step["run"]
        )
        assert "playwright/cli.js install chromium" in step["run"]
        assert step["env"]["PLAYWRIGHT_SKIP_BROWSER_GC"] == "1"
        assert not step.get("continue-on-error", False)
        assert not job.get("continue-on-error", False)

    def test_pull_request_browsers_need_no_package_mirror(self) -> None:
        """The runner image has the libraries; a slow mirror cancelled the gate."""
        commands = "\n".join(
            step.get("run", "")
            for job in _workflow("ci.yml")["jobs"].values()
            for step in job["steps"]
        )

        assert "playwright install chromium" in commands
        assert "--with-deps" not in commands
        assert "apt-get" not in commands

    def test_provisions_real_pid_namespace_qualification(self) -> None:
        steps = _workflow("ci.yml")["jobs"]["backend"]["steps"]
        provision = next(
            step
            for step in steps
            if step.get("name") == "Prepare PID namespace qualification"
        )
        assert provision["if"] == "matrix.suite == 'integration-platform'"
        assert "kernel.apparmor_restrict_unprivileged_userns=0" in provision["run"]
        assert (
            "unshare --user --map-root-user --pid --fork /usr/bin/true"
            in provision["run"]
        )
        assert not provision.get("continue-on-error", False)
        test_index = next(
            index
            for index, step in enumerate(steps)
            if step.get("name") == "Test backend once without external resources"
        )
        assert steps.index(provision) < test_index

    def test_gate_needs_every_other_job(self) -> None:
        jobs = _workflow("ci.yml")["jobs"]
        gate = jobs["gate"]

        assert set(gate["needs"]) == set(jobs) - {"gate"}
        assert set(gate["needs"]) == {"select", *_selection()["JOBS"]}
        assert gate["if"] == "${{ always() }}"
        assert gate["env"] == {"NEEDS_JSON": "${{ toJSON(needs) }}"}
        assert all(
            jobs[name].get("continue-on-error") is not True for name in gate["needs"]
        )

    def test_every_job_runs_unless_the_selection_left_it_out(self) -> None:
        jobs = _workflow("ci.yml")["jobs"]
        module = _selection()

        assert not jobs["select"].get("needs") and not jobs["select"].get("if")
        assert jobs["select"]["outputs"] == {
            name: f"${{{{ steps.select.outputs.{name} }}}}"
            for name in module["outputs"](module["EVERYTHING"])
        }
        assert not jobs["backend"].get("if"), "The repository suite always runs."
        for name in module["JOBS"]:
            assert jobs[name]["needs"] == "select", name
            if name != "backend":
                assert jobs[name]["if"] == _selected(name)

    def test_selection_compares_the_change_with_its_base(self) -> None:
        checkout, proof, step = _workflow("ci.yml")["jobs"]["select"]["steps"]

        assert checkout["with"]["fetch-depth"] == 2
        assert proof["id"] == "proven"
        assert 'scripts/ci_proven.py --event "$GITHUB_EVENT_NAME"' in proof["run"]
        assert step["env"] == {"PROVEN": "${{ steps.proven.outputs.proven }}"}
        assert step["id"] == "select"
        assert step["run"] == (
            'python3 scripts/ci_selection.py --event "$GITHUB_EVENT_NAME"'
            ' --into "$GITHUB_BASE_REF" --base HEAD^1 --proven "$PROVEN"'
        )
        assert not step.get("continue-on-error")

    @staticmethod
    def _gate(needs: dict, *, event: str = "pull_request") -> bool:
        result = subprocess.run(
            ["bash", "-ec", _commands(_workflow("ci.yml")["jobs"]["gate"])],
            env={
                **os.environ,
                "NEEDS_JSON": json.dumps(needs),
                "GITHUB_EVENT_NAME": event,
            },
            capture_output=True,
        )
        return result.returncode == 0

    @staticmethod
    def _needs(*paths: str) -> dict:
        """What GitHub reports when every job a change selects has passed."""
        module = _selection()
        outputs = module["outputs"](module["select"](paths))
        selected = json.loads(outputs["jobs"])
        return {
            "select": {"result": "success", "outputs": outputs},
            **{
                job: {
                    "result": "success" if job in selected else "skipped",
                    "outputs": {},
                }
                for job in module["JOBS"]
            },
        }

    @pytest.mark.parametrize(
        "path", ["docs/README.md", "frontend/src/main.tsx", "backend/app/main.py", "x"]
    )
    def test_gate_accepts_what_the_selection_left_out(self, path: str) -> None:
        assert self._gate(self._needs(path))

    @pytest.mark.parametrize("event", ["pull_request", "push"])
    def test_gate_refuses_substituted_paths(self, event: str) -> None:
        needs = self._needs(".github/workflows/ci.yml")
        outputs = needs["select"]["outputs"]
        rows = json.loads(outputs["backend"])
        for row in rows:
            row["paths"] = "tests/unit"
        outputs["backend"] = json.dumps(rows)

        assert not self._gate(needs, event=event)

    def test_backend_invocation_resolves_declared_targets(self) -> None:
        backend = REPO_ROOT / "backend"
        steps = _workflow("ci.yml")["jobs"]["backend"]["steps"]
        step = next(s for s in steps if "./scripts/test.sh pr " in s.get("run", ""))
        assert step["env"] == {"SUITE": "${{ matrix.suite }}"}
        command = step["run"].replace("./scripts/test.sh", "printf '%s\\n'")
        for suite, patterns in _selection()["BACKEND_SUITES"].items():
            result = subprocess.run(
                ["bash", "-ec", command],
                cwd=backend,
                env={**os.environ, "SUITE": suite},
                capture_output=True,
                text=True,
            )
            assert result.returncode == 0, (suite, result.stderr)
            targets = [
                path
                for pattern in patterns.split()
                for path in sorted(glob(pattern, root_dir=backend))
            ]
            assert result.stdout.splitlines() == [
                "pr",
                *targets,
                "-q",
                "--durations=20",
                f"--critical-suite={suite}",
            ]

    @pytest.mark.parametrize("result", ["skipped", "cancelled", "failure", None])
    @pytest.mark.parametrize("job", ["select", *_selection()["JOBS"]])
    def test_gate_rejects_a_selected_job_that_did_not_pass(
        self, job: str, result: str | None
    ) -> None:
        needs = self._needs(".github/workflows/ci.yml")
        needs[job]["result"] = result

        assert not self._gate(needs)

    @pytest.mark.parametrize("result", ["cancelled", "failure", None])
    def test_gate_rejects_a_job_left_out_that_did_not_skip(
        self, result: str | None
    ) -> None:
        needs = self._needs("docs/README.md")
        needs["browser-smoke"]["result"] = result

        assert not self._gate(needs)

    @pytest.mark.parametrize("event", ["push", "merge_group", "workflow_dispatch"])
    def test_gate_requires_every_job_outside_a_pull_request(self, event: str) -> None:
        assert not self._gate(self._needs("docs/README.md"), event=event)
        assert self._gate(self._needs(), event=event)

    @pytest.mark.parametrize(
        "value",
        [None, "", "typo", "TRUE", True, False],
        ids=[
            "missing",
            "empty",
            "unknown",
            "uppercase",
            "boolean-true",
            "boolean-false",
        ],
    )
    def test_gate_validates_mapped_test_selection(
        self, value: str | bool | None
    ) -> None:
        needs = self._needs("docs/README.md")
        outputs = needs["select"]["outputs"]
        if value is None:
            del outputs["workflows"]
        else:
            outputs["workflows"] = value

        assert not self._gate(needs)

    @pytest.mark.parametrize(
        "event", ["pull_request", "push", "merge_group", "workflow_dispatch"]
    )
    def test_gate_allows_explicit_map_omission_only_on_pull_requests(
        self, event: str
    ) -> None:
        needs = self._needs()
        needs["select"]["outputs"]["workflows"] = "false"

        assert self._gate(needs, event=event) == (event == "pull_request")

    @pytest.mark.parametrize(
        "jobs",
        ["", "[]", "null", '["frontend"]', '["backend", "other"]'],
        ids=["empty", "none", "null", "no-backend", "unknown"],
    )
    def test_gate_rejects_an_unusable_selection(self, jobs: str) -> None:
        needs = self._needs("docs/README.md")
        needs["select"]["outputs"]["jobs"] = jobs

        assert not self._gate(needs)

    @pytest.mark.parametrize("event", ["push", "merge_group", "workflow_dispatch"])
    @pytest.mark.parametrize(
        "kept", [slice(0), slice(1), slice(1, None)], ids=["none", "one", "all-but-one"]
    )
    def test_gate_requires_every_suite_outside_a_pull_request(
        self, event: str, kept: slice
    ) -> None:
        needs = self._needs()
        rows = json.loads(needs["select"]["outputs"]["backend"])
        needs["select"]["outputs"]["backend"] = json.dumps(rows[kept])

        assert not self._gate(needs, event=event)

    @staticmethod
    def _proven_needs(*targets: str, run: str | None = "https://run") -> dict:
        """What GitHub reports when a push leaves out what its pull request proved."""
        module = _selection()
        proven = {"run": run, "targets": list(targets)}
        outputs = module["outputs"](module["EVERYTHING"] - set(targets), proven)
        selected = json.loads(outputs["jobs"])
        return {
            "select": {"result": "success", "outputs": outputs},
            **{
                job: {"result": "success" if job in selected else "skipped"}
                for job in module["JOBS"]
            },
        }

    def test_gate_accepts_a_push_its_pull_request_proved(self) -> None:
        assert self._gate(
            self._proven_needs("backend:unit", "installations"), event="push"
        )

    @pytest.mark.parametrize("event", ["pull_request", "merge_group"])
    def test_gate_accepts_a_proof_only_for_a_push(self, event: str) -> None:
        assert not self._gate(self._proven_needs("installations"), event=event)

    def test_gate_rejects_a_proof_without_its_run(self) -> None:
        needs = self._proven_needs("installations", run=None)

        assert not self._gate(needs, event="push")

    @pytest.mark.parametrize("missing", ["backend:unit", "installations"])
    def test_gate_rejects_a_push_with_an_unproven_gap(self, missing: str) -> None:
        needs = self._proven_needs("backend:unit", "installations")
        proven = json.loads(needs["select"]["outputs"]["proven"])
        proven["targets"].remove(missing)
        needs["select"]["outputs"]["proven"] = json.dumps(proven)

        assert not self._gate(needs, event="push")

    @pytest.mark.parametrize(
        "suites",
        [
            [],
            ["unit"],
            ["repository", "other"],
            ["repository", "repository"],
        ],
        ids=["none", "no-repository", "unknown", "repeated"],
    )
    def test_gate_rejects_unusable_suites(self, suites: list[str]) -> None:
        needs = self._needs("docs/README.md")
        rows = [{"suite": suite} for suite in suites]
        needs["select"]["outputs"]["backend"] = json.dumps(rows)

        assert not self._gate(needs)

    @pytest.mark.parametrize("change", ["empty", "missing", "substituted"])
    def test_gate_rejects_an_unknown_set_of_jobs(self, change: str) -> None:
        needs = self._needs(".github/workflows/ci.yml")
        if change == "empty":
            needs.clear()
        else:
            removed = needs.pop("browser-smoke")
            if change == "substituted":
                needs["other"] = removed

        assert not self._gate(needs)

    def test_pr_workflow_grants_a_read_only_token(self) -> None:
        workflow = _workflow("ci.yml")
        assert workflow["permissions"] == {"contents": "read"}
        granted = {
            name: job["permissions"]
            for name, job in workflow["jobs"].items()
            if "permissions" in job
        }
        assert granted == {
            "select": {"actions": "read", "contents": "read", "pull-requests": "read"}
        }

    def test_queues_main_runs_without_stopping_the_one_in_progress(self) -> None:
        concurrency = _workflow("ci.yml")["concurrency"]

        assert "github.event_name == 'push' && 'main'" in concurrency["group"]
        assert concurrency["cancel-in-progress"] == (
            "${{ github.event_name == 'pull_request' }}"
        )

    def test_checks_native_kernels_with_the_image_toolchain(self) -> None:
        job = _workflow("ci.yml")["jobs"]["native-kernels"]
        commands = _commands(job)
        dockerfile = (REPO_ROOT / "backend/Dockerfile").read_text()

        toolchains = re.findall(r"^FROM rust:([\d.]+)-", dockerfile, re.MULTILINE)
        assert toolchains == [job["env"]["RUSTUP_TOOLCHAIN"]]
        assert "\nFROM rust-builder AS native-builder\n" in dockerfile
        assert "--features python --lib" in dockerfile
        for command in (
            "cargo fmt --check",
            "cargo clippy --locked --all-targets --features python,prototypes"
            " -- -D warnings",
            "cargo test --locked --features prototypes",
            "tests/smoke_python.py",
            "cargo build --locked --release --features python --lib",
            "rust/tests/render_parity.py rust/target/release/libprintstash_native.so",
        ):
            assert command in commands

    def test_checks_the_canonical_3mf_crate_with_the_image_toolchain(self) -> None:
        job = _workflow("ci.yml")["jobs"]["native-kernels"]
        (step,) = [
            step
            for step in job["steps"]
            if step.get("working-directory") == "backend/packages/printstash-3mf"
        ]

        for command in (
            "cargo fmt --check",
            "cargo clippy --locked --all-targets -- -D warnings",
            "cargo test --locked",
        ):
            assert command in step["run"]

    def test_frontend_app_partitions_cover_every_shard_once(self) -> None:
        job = _workflow("ci.yml")["jobs"]["frontend-tests"]
        commands = _commands(job)

        assert job["strategy"]["matrix"] == {"shard": [1, 2]}
        assert [
            step["run"] for step in job["steps"] if "vitest run" in step.get("run", "")
        ] == ["pnpm exec vitest run --shard=${{ matrix.shard }}/2"]
        assert commands.count("vitest run") == 1
        assert not any(
            option in commands
            for option in ("--changed", "--related", "--passWithNoTests", "--exclude")
        )
        assert job["strategy"]["fail-fast"] is False

    def test_frontend_checks_retain_complete_quality_gate(self) -> None:
        commands = _commands(_workflow("ci.yml")["jobs"]["frontend"])
        package = json.loads((REPO_ROOT / "frontend/package.json").read_text())

        assert "pnpm format:check" in commands
        assert "pnpm lint" in commands
        assert "pnpm build" in commands
        assert package["scripts"]["build"].startswith("pnpm run typecheck && ")
        assert package["scripts"]["test"].split(" && ") == [
            "vitest run",
            "pnpm --filter @printstash/ui test",
            "pnpm --filter @printstash/domain test",
        ]
        assert commands.count("pnpm --filter @printstash/ui test") == 1
        assert commands.count("pnpm --filter @printstash/domain test") == 1
        assert "pnpm test\n" not in commands

    @pytest.mark.parametrize("workflow", ["ci.yml", "deep-ci.yml"])
    def test_gates_the_backend_partition(self, workflow: str) -> None:
        job = _workflow(workflow)["jobs"]["backend"]
        [step] = [
            step for step in job["steps"] if "./scripts/test.sh " in step.get("run", "")
        ]

        assert step["env"]["SUITE"] == "${{ matrix.suite }}"
        assert '--critical-suite="$SUITE"' in step["run"]

    def test_critical_partitions_exist(self) -> None:
        manifest = json.loads((REPO_ROOT / "critical-capabilities.json").read_text())
        rows = _workflow("deep-ci.yml")["jobs"]["backend"]["strategy"]["matrix"][
            "include"
        ]
        suites = {row["suite"] for row in rows}
        ordinary = {row["suite"] for row in _backend_rows()}
        required = {
            target["node"]: set(target["suites"])
            for capability in manifest["capabilities"]
            for target in capability["tests"]
            if target["runtime"] == "pytest"
        }

        assert all(names and names <= suites for names in required.values()), required
        assert {
            name
            for names in required.values()
            for name in names
            if not name.startswith("services-")
        } <= ordinary

    def test_runs_backend_pr_lane_once(self) -> None:
        jobs = _workflow("ci.yml")["jobs"]
        commands = _commands(jobs["backend"])
        assert commands.count('./scripts/test.sh pr "${paths[@]}" -q') == 1
        assert "./scripts/test.sh coverage" not in commands
        runner = (REPO_ROOT / "backend/scripts/test.sh").read_text()
        assert (
            "add_paths tests/unit tests/integration tests/contract tests/e2e tests/repo"
            in runner
        )
        assert (
            "not slow and not coverage_gate and $not_scale and $non_resource_expression"
            in runner
        )
        assert "export PRINTSTASH_TEST_NO_EXTERNAL=1" in runner

    def test_each_static_check_runs_once_wherever_what_it_reads_changes(self) -> None:
        module = _selection()
        reads = {
            "ruff check": ["app", "tests"],
            "ruff format": [
                *("app/core", "app/db", "app/schemas"),
                "packages/printstash-core/src",
            ],
            "deptry": ["app", "pyproject.toml"],
            "check_pyright.py": _registered("pyrightconfig.json"),
            "check_ty.py": _registered("ty-required.json"),
        }
        steps = _workflow("ci.yml")["jobs"]["backend"]["steps"]
        tracked = subprocess.check_output(
            ["git", "ls-files", "backend"], cwd=REPO_ROOT, text=True
        ).splitlines()

        for check, places in reads.items():
            [step] = [step for step in steps if check in step.get("run", "")]
            suite = step["if"].removeprefix("matrix.suite == '").removesuffix("'")
            read = [
                path
                for path in tracked
                if any(
                    path == f"backend/{place}" or path.startswith(f"backend/{place}/")
                    for place in places
                )
            ]
            assert read, check
            assert [
                path
                for path in read
                if f"backend:{suite}" not in module["select"]([path])
            ] == [], check

    def test_backend_shards_cover_every_test_file_once(self) -> None:
        strategy = _workflow("ci.yml")["jobs"]["backend"]["strategy"]
        rows = _backend_rows()

        assert strategy == {
            "fail-fast": False,
            "matrix": {"include": "${{ fromJSON(needs.select.outputs.backend) }}"},
        }
        _pr_owners(REPO_ROOT / "backend", rows)

    def test_keeps_recovery_separate_from_job_engine(self) -> None:
        rows = _backend_rows()
        owners = _pr_owners(REPO_ROOT / "backend", rows)
        e2e = Path("tests/e2e")
        for recovery in ("ingestion_batch", "ingestion_scratch", "preview"):
            assert (
                owners[e2e / f"test_{recovery}_recovery.py"]
                != owners[e2e / "test_job_engine.py"]
            )

    @pytest.mark.parametrize("missing", ["missed_test.py", "test_sub/test_nested.py"])
    def test_rejects_an_omitted_file(self, tmp_path, missing):
        _test_file(tmp_path, "tests/e2e/test_here.py")
        _test_file(tmp_path, "tests/e2e/" + missing)
        with pytest.raises(AssertionError, match=missing):
            _pr_owners(tmp_path, [{"suite": "a", "paths": "tests/e2e/test_*.py"}])

    @pytest.mark.parametrize(
        "pattern", ["tests/e2e/test_z*.py", "tests/e2e/missing.py", "tests/e2e/empty"]
    )
    def test_rejects_unmatched_paths(self, tmp_path, pattern):
        _test_file(tmp_path, "tests/e2e/test_here.py")
        (tmp_path / "tests/e2e/empty").mkdir()
        with pytest.raises(AssertionError, match="Empty test pattern"):
            _pr_owners(tmp_path, [{"suite": "a", "paths": "tests/e2e " + pattern}])

    @pytest.mark.parametrize("same_job", [True, False])
    def test_rejects_duplicate_targets(self, tmp_path, same_job):
        _test_file(tmp_path, "tests/e2e/nested/test_duplicate.py")
        rows = [{"suite": "a", "paths": "tests/e2e"}]
        pattern = "tests/e2e/nested/test_*.py"
        if same_job:
            rows[0]["paths"] += " " + pattern
        else:
            rows.append({"suite": "b", "paths": pattern})
        with pytest.raises(AssertionError, match="test_duplicate.py"):
            _pr_owners(tmp_path, rows)

    def test_pr_selection_excludes_container_backed_e2e(self) -> None:
        result = subprocess.run(
            [
                "bash",
                "scripts/test.sh",
                "pr",
                "-n0",
                "--collect-only",
                "-q",
                "-p",
                "no:randomly",
                "tests/e2e/test_job_engine.py",
                "tests/e2e/test_split_topology.py",
                "tests/contract/runtime/test_realtime.py",
                "tests/integration/db/migrations/test_multipart_guides_migration.py",
                "tests/e2e/test_ingestion_fairness.py",
                "tests/e2e/test_remote_backup.py",
                "tests/contract/modules/printing/test_prusalink.py",
                "tests/repo/test_read_scale_budgets.py",
                "tests/repo/test_coverage_floors.py",
                "tests/e2e/test_frontend_forwarded_proto.py",
            ],
            env={**os.environ, "UV_NO_SYNC": "1"},
            cwd=REPO_ROOT / "backend",
            capture_output=True,
            text=True,
            check=False,
        )
        assert result.returncode == 0, result.stderr
        assert "[sqlite]" in result.stdout
        assert "[postgresql]" not in result.stdout
        assert "test_split_topology.py::" not in result.stdout
        assert "test_realtime.py::" not in result.stdout
        assert "test_postgres_group_delete_detaches_its_guide" not in result.stdout
        assert "test_upgrade_preserves_a_document_before_linking_it" in result.stdout
        assert "test_preview_then_upload_preserves_bgcode_bytes" not in result.stdout
        for excluded in (
            "test_ingestion_fairness",
            "test_remote_backup",
            "test_read_scale_budgets",
            "test_coverage_floors",
            "test_frontend_forwarded_proto",
        ):
            assert f"{excluded}.py::" not in result.stdout

    @pytest.mark.parametrize(
        ("job_name", "script", "folder"),
        [
            ("browser-viewer", "test:mesh", "mesh"),
            ("browser-smoke", "test:e2e:pr", "pr-smoke"),
            ("browser-smoke", "test:e2e:pr:journeys", "pr-journeys"),
            ("browser-harness", "test:e2e:harness", "harness"),
            ("installations", "test:e2e:installations", "installations"),
        ],
    )
    def test_rejects_retry_only_browser_passes(
        self, job_name: str, script: str, folder: str
    ) -> None:
        job = _workflow("ci.yml")["jobs"][job_name]
        [step] = [
            item
            for item in job["steps"]
            if item.get("run", "").split()[:2] == ["pnpm", script]
        ]
        assert step["working-directory"] == "frontend"
        assert step["run"] == (
            f"pnpm {script} --fail-on-flaky-tests --output=test-results/{folder}"
        )
        assert (
            step["env"]["PLAYWRIGHT_HTML_OUTPUT_DIR"] == f"playwright-report/{folder}"
        )
        assert not step.get("continue-on-error")
        assert not step.get("if")

    @pytest.mark.parametrize(
        ("job_name", "script", "config_name", "minutes"),
        [
            ("browser-smoke", "pr:journeys", "pr-journeys", 6),
            ("browser-harness", "harness", "harness", 8),
            ("installations", "installations", "installations", 10),
        ],
    )
    def test_a_hung_suite_leaves_time_to_upload_its_evidence(
        self, job_name: str, script: str, config_name: str, minutes: int
    ) -> None:
        job = _workflow("ci.yml")["jobs"][job_name]
        [step] = [
            item
            for item in job["steps"]
            if item.get("run", "").startswith(f"pnpm test:e2e:{script} ")
        ]

        config = (
            REPO_ROOT / f"frontend/playwright.{config_name}.config.ts"
        ).read_text()
        [limit] = re.findall(r"^  globalTimeout: ([\d_]+),$", config, re.MULTILINE)
        assert step["timeout-minutes"] == minutes
        assert int(limit) <= (step["timeout-minutes"] * 60 - 30) * 1000
        assert step["timeout-minutes"] < job["timeout-minutes"]

    @pytest.mark.parametrize(
        "job_name",
        ["browser-smoke", "browser-viewer", "browser-harness", "installations"],
    )
    def test_uploads_browser_evidence_after_failure(self, job_name: str) -> None:
        job = _workflow("ci.yml")["jobs"][job_name]
        upload = job["steps"][-1]
        assert upload["uses"].startswith("actions/upload-artifact@")
        assert upload["if"] == "${{ !cancelled() }}"
        assert set(upload["with"]["path"].splitlines()) == {
            "frontend/playwright-report/",
            "frontend/test-results/",
        }

    def test_requires_execution_of_changed_workflow_maps(self) -> None:
        steps = _workflow("ci.yml")["jobs"]["backend"]["steps"]
        guarded = [
            step
            for step in steps
            if step.get("if")
            == "matrix.suite == 'repository' && needs.select.outputs.workflows == 'true'"
        ]
        pnpm, node, install, run = guarded
        assert pnpm["uses"].startswith("pnpm/action-setup@")
        assert node["uses"].startswith("actions/setup-node@")
        assert install["working-directory"] == "frontend"
        assert install["run"] == "pnpm install --frozen-lockfile"
        assert run["working-directory"] == "."
        assert run["run"] == "python3 scripts/check_workflow_tests.py"
        assert all(not step.get("continue-on-error") for step in guarded)
        assert run["id"] == "mapped"
        check = steps[steps.index(run) + 1]
        assert check["if"] == "matrix.suite == 'repository'"
        assert check["env"] == {
            "REQUESTED": "${{ needs.select.outputs.workflows }}",
            "RESULT": "${{ steps.mapped.outcome }}",
        }
        assert not check.get("continue-on-error")

    @pytest.mark.parametrize(
        "selection,outcome,accepted",
        [
            ("true", "success", True),
            ("false", "skipped", True),
            ("true", "skipped", False),
            ("true", "failure", False),
            ("true", "", False),
            ("false", "success", False),
            ("", "skipped", False),
        ],
    )
    def test_requires_the_mapped_test_outcome(self, selection, outcome, accepted):
        steps = _workflow("ci.yml")["jobs"]["backend"]["steps"]
        check = next(s for s in steps if s.get("name") == "Check mapped test outcome")
        result = subprocess.run(
            ["bash", "-ec", check["run"]],
            env={"REQUESTED": selection, "RESULT": outcome},
            capture_output=True,
        )

        assert (result.returncode == 0) == accepted

    def test_requires_passing_browser_smokes(self) -> None:
        steps = _workflow("ci.yml")["jobs"]["browser-smoke"]["steps"]
        [step] = [s for s in steps if s.get("run", "").startswith("pnpm test:e2e:pr ")]
        manifest = json.loads((REPO_ROOT / "critical-capabilities.json").read_text())

        assert step["env"]["PRINTSTASH_CRITICAL"] == "pr-smoke"
        assert {
            capability["id"]
            for capability in manifest["capabilities"]
            for test in capability["tests"]
            if test.get("prSmoke")
        } == {
            "backup-browser-recovery",
            "model-lifecycle-browser",
            "document-create-lost-reply",
            "printer-camera-browser",
            "printer-revision-delivery",
        }

    def test_selects_pr_browser_smokes(self) -> None:
        package = json.loads((REPO_ROOT / "frontend/package.json").read_text())
        assert package["scripts"]["test:mesh"] == (
            "playwright test --config=playwright.mesh.config.ts"
        )
        assert package["scripts"]["test:e2e:pr"] == (
            "playwright test --config=playwright.real.config.ts --grep @pr-smoke"
        )
        assert package["scripts"]["test:e2e:pr:journeys"] == (
            "playwright test --config=playwright.pr-journeys.config.ts"
        )
        root = REPO_ROOT / "frontend/tests/e2e-real"
        tagged = {
            path.relative_to(root).as_posix(): count
            for path in root.rglob("*.spec.ts")
            if (count := path.read_text().count("@pr-smoke"))
        }
        assert tagged == {
            "models.spec.ts": 1,
            "backup-recovery.spec.ts": 1,
            "documents.spec.ts": 1,
            "printer-cameras.spec.ts": 1,
            "printer-file-history.spec.ts": 1,
            "share.spec.ts": 3,
            "revisions.spec.ts": 1,
            "library-inspector-send.spec.ts": 1,
            "harness/act.spec.ts": 1,
            "printing/withdrawn-revision.spec.ts": 1,
            "sessions/account-switch.spec.ts": 2,
            "sessions/reconnection.spec.ts": 1,
            "sessions/withdrawn-access.spec.ts": 1,
        }

    def test_keeps_required_check_present_on_every_pr(self) -> None:
        workflow = _workflow("ci.yml")
        assert set(workflow[True]) == {
            "pull_request",
            "push",
            "merge_group",
            "workflow_dispatch",
        }
        assert workflow[True]["pull_request"] is None
        assert workflow["env"]["OPENBLAS_NUM_THREADS"] == "1"
        assert "gate" in workflow["jobs"]


class TestDeepSuite:
    @pytest.mark.parametrize(
        "job_name", ["browser-mock", "browser-real", "library-startup"]
    )
    def test_rejects_retry_only_browser_passes(self, job_name):
        commands = _commands(_workflow("deep-ci.yml")["jobs"][job_name])
        invocations = [
            line.split()
            for line in commands.splitlines()
            if "pnpm test:e2e" in line
            or "pnpm test:startup" in line
            or "pnpm exec playwright test " in line
        ]

        assert invocations
        assert all("--fail-on-flaky-tests" in command for command in invocations)

    def test_mock_browser_partitions_cover_every_shard_once(self) -> None:
        job = _workflow("deep-ci.yml")["jobs"]["browser-mock"]
        partitions = job["strategy"]["matrix"]["partition"]
        assert partitions == [1, 2, 3, 4, 5, 6, "production-pwa"]
        shard = next(
            step
            for step in job["steps"]
            if step.get("name") == "Run Mock-API browser shard"
        )
        assert shard["if"] == "matrix.partition != 'production-pwa'"
        assert shard["env"]["SHARD"] == "${{ matrix.partition }}/6"
        assert '--shard="$SHARD"' in shard["run"]
        assert job["strategy"]["fail-fast"] is False

    def test_production_pwa_runs_independently_from_mock_shards(self) -> None:
        job = _workflow("deep-ci.yml")["jobs"]["browser-mock"]
        production = next(
            step
            for step in job["steps"]
            if step.get("name") == "Verify production PWA cache contracts"
        )
        assert production["if"] == "matrix.partition == 'production-pwa'"
        assert production["env"] == {"PLAYWRIGHT_PRODUCTION_PWA": "1"}

    @pytest.mark.parametrize("job_name", ["browser-mock", "browser-real"])
    def test_browser_jobs_stop_within_their_time_budget(self, job_name: str) -> None:
        job = _workflow("deep-ci.yml")["jobs"][job_name]
        assert job["timeout-minutes"] <= 45
        commands = _commands(job)
        assert "--global-timeout=" in commands

    def test_mock_browser_partitions_publish_distinct_reports(self) -> None:
        job = _workflow("deep-ci.yml")["jobs"]["browser-mock"]
        report = next(
            step
            for step in job["steps"]
            if step.get("name") == "Upload Playwright report"
        )
        assert (
            report["with"]["name"] == "playwright-report-mock-${{ matrix.partition }}"
        )
        assert report["if"] == "${{ !cancelled() }}"

    def test_main_browser_partitions_cover_every_shard_once(self):
        job = _workflow("deep-ci.yml")["jobs"]["browser-real"]
        rows = job["strategy"]["matrix"]["include"]
        main = [row for row in rows if row["suite"] == "main"]
        assert main == [
            dict(suite="main", shard=index, shards=6) for index in range(1, 7)
        ]
        assert [row for row in rows if row["suite"] != "main"] == [
            dict(suite=suite, shard=1, shards=1)
            for suite in (
                "onboarding",
                "environment",
                "storage",
                "sessions",
                "printing",
                "analytics",
            )
        ]
        step = next(
            step
            for step in job["steps"]
            if step.get("name") == "Run isolated browser suite"
        )
        assert step["env"]["SHARD"] == "${{ matrix.shard }}/${{ matrix.shards }}"
        assert (
            '--config=playwright.real.config.ts --shard="$SHARD" --fail-on-flaky-tests'
            in step["run"]
        )
        assert job["strategy"]["fail-fast"] is False
        config = (REPO_ROOT / "frontend/playwright.real.config.ts").read_text()
        assert "workers: 1" in config
        assert "fullyParallel: false" in config

    def test_runs_every_local_browser_configuration(self):
        package = json.loads((REPO_ROOT / "frontend/package.json").read_text())
        local = package["scripts"]["test:e2e:real"]
        expected = Counter()
        for invocation in local.split("&&"):
            command = " ".join(shlex.split(invocation))
            match = re.fullmatch(
                r"(?:(\w+=\S+) )?playwright test (?:--config[= ]|-c )([\w.-]+)", command
            )
            assert match, f"Unaccounted browser invocation: {invocation}"
            expected[match.groups()] += 1
        job = _workflow("deep-ci.yml")["jobs"]["browser-real"]
        suites = {row["suite"] for row in job["strategy"]["matrix"]["include"]}
        run = next(
            step["run"]
            for step in job["steps"]
            if step.get("name") == "Run isolated browser suite"
        )
        commands = re.findall(r"(?ms)^ +([\w-]+)\)\n(.*?)^ +;;", run)
        actual = Counter()
        for suite, body in commands:
            if suite not in suites:
                continue
            for line in body.splitlines():
                if "pnpm exec playwright test" not in line:
                    continue
                command = " ".join(shlex.split(line))
                match = re.fullmatch(
                    r"(?:(\w+=\S+) )?pnpm exec playwright test (?:--config[= ]|-c )([\w.-]+)"
                    r"(?: --shard=\$SHARD)? --fail-on-flaky-tests(?: --global-timeout=\d+)?",
                    command,
                )
                assert match, f"Unaccounted browser invocation in {suite}: {line}"
                mode, config = match.groups()
                actual[
                    None if mode and mode.startswith("PRINTSTASH_CRITICAL=") else mode,
                    config,
                ] += 1

        assert not expected - actual, expected - actual
        assert {key: actual[key] for key in expected} == expected

    def test_deep_browser_requires_actual_pass(self):
        jobs = _workflow("deep-ci.yml")["jobs"]
        job = jobs["browser-real"]
        run = next(
            step
            for step in job["steps"]
            if step.get("name") == "Run isolated browser suite"
        )

        assert {
            line.split("--config=")[1].split()[0]
            for line in run["run"].splitlines()
            if "PRINTSTASH_CRITICAL=" in line
        } == {
            "playwright.real.config.ts",
            "playwright.storage.config.ts",
            "playwright.critical-backup.config.ts",
        }
        [upload] = [
            step
            for step in job["steps"]
            if step.get("name") == "Save critical browser results"
        ]
        assert upload["if"] == "matrix.suite == 'main'"
        assert upload["with"]["if-no-files-found"] == "error"
        assert upload["with"]["name"] == "critical-real-${{ matrix.shard }}"
        assert "PRINTSTASH_CRITICAL_SHARD=" in run["run"]
        assert jobs["browser-critical"]["needs"] == "browser-real"
        assert "verify-critical-shards" in _commands(jobs["browser-critical"])

    def test_browser_shards_publish_distinct_reports(self):
        job = _workflow("deep-ci.yml")["jobs"]["browser-real"]
        rows = job["strategy"]["matrix"]["include"]
        reports = next(
            step
            for step in job["steps"]
            if step.get("name") == "Upload Playwright report"
        )
        template = reports["with"]["name"]
        names = [
            template.replace("${{ matrix.suite }}", row["suite"]).replace(
                "${{ matrix.shard }}", str(row["shard"])
            )
            for row in rows
        ]
        assert len(set(names)) == len(rows)
        assert all("${{" not in name for name in names)
        assert reports["if"] == "${{ !cancelled() }}"

    def test_provisions_a_disposable_root_for_mounted_browser_contracts(self):
        commands = _commands(_workflow("deep-ci.yml")["jobs"]["browser-real"])

        assert (
            'export PLAYWRIGHT_EXTERNAL_LIBRARY_ROOT="$(mktemp -d "${RUNNER_TEMP}/printstash-mounted.XXXXXX")"'
            in commands
        )
        assert commands.index(
            "export PLAYWRIGHT_EXTERNAL_LIBRARY_ROOT="
        ) < commands.index(
            "pnpm exec playwright test --config=playwright.real.config.ts"
        )

    def test_measures_each_backend_partition_under_coverage(self) -> None:
        jobs = _workflow("deep-ci.yml")["jobs"]
        job = jobs["backend"]
        rows = job["strategy"]["matrix"]["include"]
        ordinary = [row for row in rows if row["lane"] == "full-ordinary"]
        quick_rows = _backend_rows()
        assert ordinary == [
            {"suite": row["suite"], "lane": "full-ordinary"} for row in quick_rows
        ]
        assert len({row["suite"] for row in rows}) == len(rows)
        resources = [row for row in rows if row["lane"] == "full-resources"]
        assert {row["suite"] for row in resources} == {
            "services-postgres-migrations-a",
            "services-postgres-migrations-b",
            "services-postgres-migrations-c",
            "services-postgres-platform",
            "services-postgres-domains",
            "services-postgres-flows",
            "services-s3",
            "services-remote-storage",
            "services-bgcode",
            "services-native",
        }
        assert all(
            row["paths"] == "tests" for row in resources if row["markers"] != "postgres"
        )
        test_step = next(
            step for step in job["steps"] if step.get("name") == "Test backend"
        )
        assert (
            test_step["env"]["PRINTSTASH_TEST_RESOURCE_EXPRESSION"]
            == "${{ matrix.markers }}"
        )
        assert all(row["lane"] in {"full-ordinary", "full-resources"} for row in rows)
        assert job["strategy"]["fail-fast"] is False
        assert job["env"]["COVERAGE_FILE"] == ".coverage.${{ matrix.suite }}"
        assert "./scripts/test.sh coverage" not in str(jobs)
        assert not job.get("continue-on-error", False)

    @staticmethod
    def _invoke_partition(row: dict[str, str]) -> subprocess.CompletedProcess[str]:
        job = _workflow("deep-ci.yml")["jobs"]["backend"]
        step = next(step for step in job["steps"] if step.get("name") == "Test backend")
        assert "if" not in step and not step.get("continue-on-error")

        def render(text: str) -> str:
            return re.sub(
                r"\$\{\{ matrix\.(\w+) \}\}",
                lambda match: row.get(match[1], ""),
                text,
            )

        return subprocess.run(
            [
                "bash",
                "-ec",
                render(step["run"]).replace("./scripts/test.sh", "printf '%s\\n'"),
            ],
            cwd=REPO_ROOT / "backend",
            env={**os.environ, **{k: render(v) for k, v in step["env"].items()}},
            capture_output=True,
            text=True,
        )

    def test_ordinary_coverage_partitions_cover_every_file_once(self):
        rows = _workflow("deep-ci.yml")["jobs"]["backend"]["strategy"]["matrix"][
            "include"
        ]
        ordinary = []
        backend = REPO_ROOT / "backend"
        for row in rows:
            result = self._invoke_partition(row)
            assert result.returncode == 0, (row, result.stderr)
            suite = row["suite"]
            if row["lane"] == "full-ordinary":
                patterns = _selection()["BACKEND_SUITES"][suite]
                ordinary.append(dict(suite=suite, paths=patterns))
            else:
                patterns = row["paths"]
            paths = [
                path
                for pattern in patterns.split()
                for path in sorted(glob(pattern, root_dir=backend))
            ]
            assert paths
            assert result.stdout.splitlines() == [
                row["lane"],
                *paths,
                "-q",
                "--cov",
                "--cov-report=",
                "--durations=20",
                f"--critical-suite={suite}",
            ]
        _pr_owners(backend, ordinary)

    def test_rejects_an_unknown_ordinary_partition(self):
        result = self._invoke_partition({"suite": "unknown", "lane": "full-ordinary"})
        assert result.returncode != 0
        assert not result.stdout

    def test_resource_partitions_select_each_file_marker_combination_once(self):
        rows = _workflow("deep-ci.yml")["jobs"]["backend"]["strategy"]["matrix"][
            "include"
        ]
        resource_rows = [row for row in rows if row["lane"] == "full-resources"]
        expressions = {
            row["suite"]: Expression.compile(row["markers"]) for row in resource_rows
        }
        files = [
            path.relative_to(REPO_ROOT / "backend")
            for path in (REPO_ROOT / "backend/tests").rglob("test_*.py")
            if path.relative_to(REPO_ROOT / "backend/tests").parts[0]
            in {"unit", "integration", "contract", "e2e", "repo"}
        ]
        declaration = next(
            line
            for line in (REPO_ROOT / "backend/scripts/test.sh").read_text().splitlines()
            if line.startswith("resource_expression=")
        )
        markers = tuple(declaration.split("=", 1)[1].strip('"').split(" or "))
        # Every file and every resource-marker combination must select exactly
        # one runner, including future multi-marked PostgreSQL tests.
        assert files
        for file in files:
            matching = [
                expressions[row["suite"]]
                for row in resource_rows
                if any(
                    fnmatch(str(file), root)
                    if "*" in root
                    else file.is_relative_to(root)
                    for root in row["paths"].split()
                )
            ]
            for present in product((False, True), repeat=len(markers)):
                active = {
                    marker
                    for marker, enabled in zip(markers, present, strict=True)
                    if enabled
                }
                selected = sum(
                    expression.evaluate(active.__contains__) for expression in matching
                )
                assert selected == int(bool(active)), (file, active)

    @pytest.mark.parametrize(
        "row",
        [
            pytest.param(row, id=row["suite"])
            for row in _workflow("deep-ci.yml")["jobs"]["backend"]["strategy"][
                "matrix"
            ]["include"]
            if row["lane"] == "full-resources"
        ],
    )
    def test_resource_partition_runs_serially_with_its_marker_selection(
        self, tmp_path, row
    ):
        fake_uv = tmp_path / "uv"
        fake_uv.write_text('#!/bin/sh\nprintf "%s\\n" "$@"\n')
        fake_uv.chmod(0o755)
        backend = REPO_ROOT / "backend"
        paths = [
            str(path.relative_to(backend))
            for pattern in row["paths"].split()
            for path in sorted(backend.glob(pattern))
        ]
        assert paths
        result = subprocess.run(
            ["bash", "scripts/test.sh", row["lane"], *paths, "-q"],
            cwd=REPO_ROOT / "backend",
            env={
                **os.environ,
                "PATH": f"{tmp_path}{os.pathsep}{os.environ['PATH']}",
                "PRINTSTASH_TEST_RESOURCE_EXPRESSION": row["markers"],
            },
            capture_output=True,
            text=True,
            check=True,
        )
        assert result.stdout.splitlines() == [
            "run",
            "pytest",
            "-vv",
            "-m",
            f"({row['markers']}) and not coverage_gate and not scale",
            *paths,
            "-q",
        ]

    def test_requires_raw_data_from_every_successful_shard(self):
        jobs = _workflow("deep-ci.yml")["jobs"]
        shard = jobs["backend"]
        upload = next(
            step
            for step in shard["steps"]
            if step.get("name") == "Upload backend coverage data"
        )
        assert upload["with"]["name"] == "backend-coverage-data-${{ matrix.suite }}"
        assert upload["with"]["path"] == "backend/.coverage.${{ matrix.suite }}"
        assert upload["with"]["include-hidden-files"] is True
        assert upload["with"]["if-no-files-found"] == "error"
        assert not upload.get("continue-on-error", False)
        gate = jobs["backend-coverage"]
        assert gate["needs"] == "backend"
        assert "if" not in gate
        assert not gate.get("continue-on-error", False)
        download = next(
            step
            for step in gate["steps"]
            if step.get("name") == "Download every successful shard"
        )
        assert download["with"]["pattern"] == "backend-coverage-data-*"
        assert download["with"]["path"] == "backend/.coverage-inputs"
        assert download["with"]["merge-multiple"] is True

    def test_evaluates_the_floors_only_after_combining_data(self):
        job = _workflow("deep-ci.yml")["jobs"]["backend-coverage"]
        steps = job["steps"]
        combine = next(
            step for step in steps if step.get("name") == "Combine backend coverage"
        )
        reports = next(
            step
            for step in steps
            if step.get("name") == "Write combined coverage reports"
        )
        floors = next(
            step
            for step in steps
            if step.get("name") == "Enforce unchanged coverage floors"
        )
        assert steps.index(combine) < steps.index(reports) < steps.index(floors)
        assert "coverage json" in reports["run"]
        assert "coverage html" in reports["run"]
        assert (
            floors["run"]
            == "uv run pytest tests/repo/test_coverage_floors.py -q --no-cov -p no:randomly"
        )
        assert not any(
            step.get("continue-on-error", False) for step in (combine, reports, floors)
        )
        assert all("if" not in step for step in (combine, reports, floors))

    @pytest.mark.parametrize(
        ("lane", "expected_options", "expression"),
        [
            pytest.param(
                "full-ordinary",
                ["-n", "auto", "--dist", "worksteal"],
                "not coverage_gate and not scale and not postgres and not s3 and not remote_storage and not bgcode and not native_host",
                id="ordinary",
            ),
            pytest.param(
                "full-resources",
                ["-vv"],
                "(postgres or s3 or remote_storage or bgcode or native_host) and not coverage_gate and not scale",
                id="resources",
            ),
        ],
    )
    def test_selects_the_full_phase_in_one_invocation(
        self, tmp_path: Path, lane: str, expected_options: list[str], expression: str
    ) -> None:
        fake_uv = tmp_path / "uv"
        fake_uv.write_text('#!/bin/sh\nprintf "%s\\n" "$@"\n')
        fake_uv.chmod(0o755)

        result = subprocess.run(
            ["bash", "scripts/test.sh", lane, "-q"],
            cwd=REPO_ROOT / "backend",
            env={**os.environ, "PATH": f"{tmp_path}{os.pathsep}{os.environ['PATH']}"},
            capture_output=True,
            text=True,
            check=True,
        )

        assert result.stdout.splitlines() == [
            "run",
            "pytest",
            *expected_options,
            "-m",
            expression,
            "tests",
            "-q",
        ]

    def test_measures_host_native_fairness_in_the_serial_coverage_phase(self, tmp_path):
        fake_uv = tmp_path / "uv"
        record = tmp_path / "commands.jsonl"
        fake_uv.write_text(
            f"#!{sys.executable}\n"
            "import json, os, sys\n"
            "with open(os.environ['UV_RECORD'], 'a') as f:\n"
            "    f.write(json.dumps(sys.argv[1:]) + '\\n')\n"
        )
        fake_uv.chmod(0o755)
        subprocess.run(
            ["bash", "scripts/test.sh", "coverage", "-q"],
            cwd=REPO_ROOT / "backend",
            env={
                **os.environ,
                "PATH": f"{tmp_path}{os.pathsep}{os.environ['PATH']}",
                "UV_RECORD": str(record),
            },
            capture_output=True,
            text=True,
            check=True,
        )
        commands = [json.loads(line) for line in record.read_text().splitlines()]
        assert len(commands) == 3
        ordinary, resources, gate = commands
        assert "not native_host" in ordinary[ordinary.index("-m") + 1]
        assert "native_host" in resources[resources.index("-m") + 1]
        assert "-n" not in resources
        assert "--cov" in resources
        assert "--cov-append" in resources
        assert "tests/repo/test_coverage_floors.py" in gate

    def test_selects_host_native_fairness_by_its_resource_marker(self):
        result = subprocess.run(
            [
                sys.executable,
                "-m",
                "pytest",
                "--collect-only",
                "-q",
                "-p",
                "no:randomly",
                "-m",
                "native_host",
                "tests/e2e/test_ingestion_fairness.py",
            ],
            cwd=REPO_ROOT / "backend",
            capture_output=True,
            text=True,
            check=False,
        )
        assert result.returncode == 0, result.stdout + result.stderr
        assert (
            "TestIngestionFairness::test_backfill_progresses_during_sustained_interactive_arrivals"
            in result.stdout
        )
        assert (
            "TestIngestionFairness::test_full_capacity_backfill_eventually_completes"
            in result.stdout
        )
        assert "2 tests collected" in result.stdout

    def test_provisions_real_pid_namespaces_for_the_full_suite(self) -> None:
        job = _workflow("deep-ci.yml")["jobs"]["backend"]
        expected = [
            "Prepare PID namespace qualification",
            "Test backend",
            "Remove PID namespace qualification",
        ]
        steps = [step for step in job["steps"] if step.get("name") in expected]
        assert [step["name"] for step in steps] == expected
        prepare, _, cleanup = steps

        assert job["runs-on"] == "ubuntu-latest"
        assert job["defaults"]["run"]["working-directory"] == "backend"
        assert prepare["run"] == "bash ../scripts/prepare-ci-pid-namespace.sh prepare"
        assert "if" not in prepare
        assert not prepare.get("continue-on-error", False)
        assert not job.get("continue-on-error", False)
        assert cleanup["if"] == "always()"
        assert cleanup["run"] == "bash ../scripts/prepare-ci-pid-namespace.sh cleanup"
        assert not cleanup.get("continue-on-error", False)

    def test_namespace_preparation_preserves_the_host_restriction(self) -> None:
        script = (REPO_ROOT / "scripts/prepare-ci-pid-namespace.sh").read_text()

        assert "install -D -m 0755 /usr/bin/unshare" in script
        assert 'profile printstash-ci-pid-namespace "$namespace_dir/unshare"' in script
        assert "abi <abi/4.0>," in script
        assert "flags=(unconfined) {\n  userns,\n}" in script
        assert 'sudo apparmor_parser -r "$namespace_profile"' in script
        assert 'sudo apparmor_parser -R "$namespace_profile"' in script
        assert "sysctl" not in script
        assert "aa-disable" not in script

    def test_namespace_preparation_requires_a_successful_probe(self) -> None:
        script = (REPO_ROOT / "scripts/prepare-ci-pid-namespace.sh").read_text()

        assert "set -euo pipefail" in script
        assert "|| true" not in script
        probe = (
            '"$namespace_dir/unshare" --user --map-root-user --pid --fork /usr/bin/true'
        )
        export = 'printf \'%s\\n\' "$namespace_dir" >> "$GITHUB_PATH"'
        assert script.index("    fi\n    # This is mandatory") < script.index(probe)
        assert script.index(probe) < script.index(export)

    def test_gates_mesh_resources_on_both_native_architectures(self):
        job = _workflow("deep-ci.yml")["jobs"]["mesh-resources"]
        rows = job["strategy"]["matrix"]["include"]
        assert rows == [
            {"arch": "amd64", "runner": "ubuntu-latest"},
            {"arch": "arm64", "runner": "ubuntu-24.04-arm"},
        ]
        assert job.get("continue-on-error") is not True
        builds = [
            step
            for step in job["steps"]
            if step.get("uses", "").startswith("docker/bake-action@")
        ]
        assert len(builds) == 1
        build = builds[0]
        assert build["id"] == "image"
        assert build["with"]["targets"] == "api"
        assert build["with"]["set"] == "api.tags=printstash:mesh-resources"
        checks = [
            step
            for step in job["steps"]
            if "scripts/mesh_resource_gate.py" in step.get("run", "")
        ]
        assert len(checks) == 2
        for step, memory in zip(checks, (1, 4), strict=True):
            assert "--image printstash:mesh-resources" in step["run"]
            assert f"--memory-gib {memory}" in step["run"]
            assert (
                f"--report ${{{{ runner.temp }}}}/mesh-resources-{memory}g.json"
                in step["run"]
            )
            assert not step.get("continue-on-error", False)
        assert "if" not in checks[0]
        assert (
            checks[1]["if"] == "${{ !cancelled() && steps.image.outcome == 'success' }}"
        )
        evidence = next(
            step
            for step in job["steps"]
            if step.get("name") == "Publish resource and cleanup evidence"
        )
        assert evidence["if"] == "always()"
        assert evidence["with"]["if-no-files-found"] == "error"
        assert evidence["with"]["path"] == "${{ runner.temp }}/mesh-resources-*g.json"

    def test_keeps_full_startup_sampling_opt_in(self):
        workflow = _workflow("deep-ci.yml")
        option = workflow[True]["workflow_dispatch"]["inputs"]["startup_benchmark"]
        assert option["type"] == "boolean"
        assert option["default"] is False
        job = workflow["jobs"]["library-startup"]
        assert job["strategy"]["matrix"]["distribution"] == ["distributed", "dense"]
        step = next(
            step
            for step in job["steps"]
            if step.get("name") == "Check production startup"
        )
        for variable, full, brief in (
            ("STARTUP_WARM_RUNS", 30, 3),
            ("STARTUP_COLD_RUNS", 20, 2),
        ):
            assert step["env"][variable] == (
                "${{ github.event_name == 'workflow_dispatch' && inputs.startup_benchmark "
                f"&& '{full}' || '{brief}' " + "}}"
            )
        assert step["run"] == "pnpm test:startup --fail-on-flaky-tests"
        assert "if" not in job
        assert "if" not in step
        assert not step.get("continue-on-error", False)

    def test_covers_every_critical_browser_configuration(self) -> None:
        workflow = _workflow("deep-ci.yml")
        browser = workflow["jobs"]["browser-real"]
        commands = _commands(browser)
        manifest = json.loads((REPO_ROOT / "critical-capabilities.json").read_text())
        configs = {
            target["config"]
            for capability in manifest["capabilities"]
            for target in capability["tests"]
            if target["runtime"] == "playwright"
        }
        for config in configs:
            assert f"--config={config}" in commands
        assert "Enforce unchanged coverage floors" in str(
            workflow["jobs"]["backend-coverage"]
        )
        assert all(
            (REPO_ROOT / target["path"]).exists()
            for capability in manifest["capabilities"]
            for target in capability["tests"]
            if target["runtime"] == "pytest"
        )
        assert "./scripts/test-critical.sh" not in str(workflow)

    def test_times_library_reads_at_the_supported_scale(self) -> None:
        job = _workflow("deep-ci.yml")["jobs"]["backend-scale"]

        assert "./scripts/test.sh scale " in _commands(job)

    def test_scale_job_collects_only_its_cases(self) -> None:
        job = _workflow("deep-ci.yml")["jobs"]["backend-scale"]
        scale_file = "tests/repo/test_read_scale_budgets.py"
        marked_files = {
            str(path.relative_to(REPO_ROOT / "backend"))
            for path in (REPO_ROOT / "backend/tests").rglob("test_*.py")
            if "\npytestmark = pytest.mark.scale\n" in path.read_text()
        }

        assert marked_files == {
            scale_file,
            "tests/repo/test_analytics_scale_budgets.py",
        }
        assert f"./scripts/test.sh scale {scale_file}" in _commands(job)

    def test_measures_analytics_at_scale_on_both_native_architectures(self):
        job = _workflow("deep-ci.yml")["jobs"]["backend-analytics-scale"]
        rows = job["strategy"]["matrix"]["include"]

        assert {row["arch"] for row in rows} == {"amd64", "arm64"}
        assert "./scripts/test.sh analytics-scale " in _commands(job)
        assert job["timeout-minutes"] <= 30

    def test_smokes_each_analytics_image_on_both_native_architectures(self):
        job = _workflow("deep-ci.yml")["jobs"]["analytics-runtime-images"]
        rows = job["strategy"]["matrix"]["include"]

        assert {(row["arch"], row["target"], row["variant"]) for row in rows} == {
            ("amd64", "api", "full"),
            ("amd64", "api-lite", "lite"),
            ("arm64", "api", "full"),
            ("arm64", "api-lite", "lite"),
        }
        assert "--analytics-only" in _commands(job)
        assert not any(step.get("with", {}).get("push") for step in job["steps"])

    def test_scale_job_reports_the_case_in_progress(self) -> None:
        job = _workflow("deep-ci.yml")["jobs"]["backend-scale"]
        step = next(
            step
            for step in job["steps"]
            if step.get("name")
            == "Time library reads at 25,000 collections and 100,000 Models"
        )

        assert "-vv -s --durations=0 -o faulthandler_timeout=120" in step["run"]
        assert step["env"]["PYTHONUNBUFFERED"] == "1"

    def test_scale_shards_cover_case_matrix_once(self) -> None:
        job = _workflow("deep-ci.yml")["jobs"]["backend-scale"]
        rows = job["strategy"]["matrix"]["include"]

        assert len(rows) == 4
        assert {(row["test"], row["reader"]) for row in rows} == {
            (test, reader)
            for test in (
                "test_answers_within_budget_at_the_supported_scale",
                "test_grows_no_faster_than_the_library",
            )
            for reader in ("administrator", "granted-viewer")
        }
        assert '-k "${{ matrix.test }} and ${{ matrix.reader }}"' in _commands(job)

    def test_scale_lane_runs_serially(self, tmp_path: Path) -> None:
        fake_uv = tmp_path / "uv"
        fake_uv.write_text(
            '#!/bin/sh\nprintf "%s\\n" "$PRINTSTASH_TEST_NO_EXTERNAL" "$@"\n'
        )
        fake_uv.chmod(0o755)
        result = subprocess.run(
            ["bash", "scripts/test.sh", "scale", "-q"],
            cwd=REPO_ROOT / "backend",
            env={**os.environ, "PATH": f"{tmp_path}{os.pathsep}{os.environ['PATH']}"},
            capture_output=True,
            text=True,
            check=True,
        )

        assert result.stdout.splitlines() == [
            "1",
            "run",
            "pytest",
            "-o",
            "faulthandler_exit_on_timeout=false",
            "-m",
            "scale",
            "tests/repo/test_read_scale_budgets.py",
            "-q",
        ]

    @pytest.mark.parametrize("lane", ["scale", "analytics-scale"])
    def test_a_scale_lane_reports_a_slow_test_without_ending_it(
        self, tmp_path: Path, lane: str
    ) -> None:
        fake_uv = tmp_path / "uv"
        fake_uv.write_text('#!/bin/sh\nprintf "%s\\n" "$@"\n')
        fake_uv.chmod(0o755)

        result = subprocess.run(
            ["bash", "scripts/test.sh", lane, "-q"],
            cwd=REPO_ROOT / "backend",
            env={**os.environ, "PATH": f"{tmp_path}{os.pathsep}{os.environ['PATH']}"},
            capture_output=True,
            text=True,
            check=True,
        )

        assert "faulthandler_exit_on_timeout=false" in result.stdout.splitlines()

    def test_caps_the_scale_run_so_a_quadratic_read_fails(self) -> None:
        job = _workflow("deep-ci.yml")["jobs"]["backend-scale"]

        assert job["timeout-minutes"] <= 30

    def test_runs_expensive_work_only_on_manual_dispatch(self) -> None:
        events = _workflow("deep-ci.yml")[True]
        assert set(events) == {"workflow_dispatch"}
        assert "flaky-detection" not in _workflow("deep-ci.yml")["jobs"]
        assert "sqlite-async" not in _workflow("deep-ci.yml")["jobs"]

    def test_measures_core_only_once_on_primary_matrix_row(self) -> None:
        steps = _workflow("deep-ci.yml")["jobs"]["printer-core"]["steps"]
        regular = next(
            step for step in steps if step.get("name") == "Test autonomous package"
        )
        coverage = next(
            step
            for step in steps
            if step.get("name") == "Coverage gate for the autonomous package"
        )
        assert regular["if"] == "matrix.resolution != 'highest'"
        assert coverage["if"] == "matrix.resolution == 'highest'"


class TestActionSupplyChain:
    @pytest.fixture
    def repository(self, tmp_path: Path) -> Path:
        subprocess.run(["git", "init", "-q", tmp_path], check=True)
        return tmp_path

    def test_every_external_action_is_immutable(self) -> None:
        mutable = _mutable_references(REPO_ROOT)

        assert not mutable, (
            "A tag or branch can be moved to different code after review. Pin "
            "each external action or reusable workflow to the full commit SHA "
            "with its version in a comment (owner/action@<40-hex SHA> # vX.Y.Z), "
            "and each docker:// image to its sha256 digest:\n" + "\n".join(mutable)
        )

    def test_every_pinned_action_names_its_exact_version(self) -> None:
        unnamed = [
            f"{path.relative_to(REPO_ROOT)}:{number}: {line.strip()}"
            for path in _action_sources(REPO_ROOT)
            for number, line in enumerate(
                path.read_text(encoding="utf-8").splitlines(), start=1
            )
            if re.search(r"\buses:.*@[0-9a-f]{40}\b", line)
            and not re.search(r"@[0-9a-f]{40} # v\d+\.\d+\.\d+$", line)
        ]

        assert not unnamed, (
            "End each pinned action with ` # vX.Y.Z`; Dependabot only updates a "
            "comment that names the pinned version:\n" + "\n".join(unnamed)
        )

    @pytest.mark.parametrize(
        "reference",
        [
            "actions/checkout@v6",
            "actions/checkout@v6.1.0",
            "actions/checkout@main",
            "actions/checkout@d23441a",
            "actions/checkout",
            "owner/repo/.github/workflows/build.yml@v1",
            "docker://alpine:3.22",
            "docker://alpine",
            f"actions/checkout@{'a' * 40}-branch",
            "a.sh",
        ],
    )
    def test_rejects_a_mutable_reference(
        self, repository: Path, reference: str
    ) -> None:
        workflow = repository / ".github/workflows/build.yml"
        workflow.parent.mkdir(parents=True)
        workflow.write_text(f"jobs: {{build: {{steps: [{{uses: '{reference}'}}]}}}}")

        assert _mutable_references(repository) == [
            f".github/workflows/build.yml: {reference}"
        ]

    @pytest.mark.parametrize(
        "reference",
        [
            f"actions/checkout@{'a' * 40}",
            f"owner/repo/nested/action@{'a' * 40}",
            f"owner/repo/.github/workflows/build.yml@{'a' * 40}",
            f"docker://ghcr.io/owner/image@sha256:{'a' * 64}",
            "./.github/actions/setup",
            "$/.github/actions/setup",
        ],
    )
    def test_accepts_an_immutable_reference(
        self, repository: Path, reference: str
    ) -> None:
        workflow = repository / ".github/workflows/build.yml"
        workflow.parent.mkdir(parents=True)
        workflow.write_text(f"jobs: {{build: {{steps: [{{uses: '{reference}'}}]}}}}")

        assert _mutable_references(repository) == []

    @pytest.mark.parametrize(
        ("path", "content"),
        [
            (".github/workflows/a.yaml", "jobs: {a: {steps: [{uses: a/b@v1}]}}"),
            (".github/workflows/a.yml", "jobs: {a: {uses: a/b@v1}}"),
            (".github/actions/a/action.yml", "runs: {steps: [{uses: a/b@v1}]}"),
            ("action.yaml", "runs: {steps: [{uses: a/b@v1}]}"),
            (
                ".github/workflows/a.yml",
                f"jobs: {{a: {{steps: [{{uses: actions/checkout@{'a' * 40}, "
                "with: {repository: a/b, ref: v1}}]}}",
            ),
        ],
        ids=[
            "yaml-workflow",
            "reusable-workflow-job",
            "composite",
            "root-composite",
            "checkout-of-another-repository",
        ],
    )
    def test_searches_every_place_that_can_reference_an_action(
        self, repository: Path, path: str, content: str
    ) -> None:
        source = repository / path
        source.parent.mkdir(parents=True, exist_ok=True)
        source.write_text(content)

        assert _mutable_references(repository) == [f"{path}: a/b@v1"]

    @pytest.mark.parametrize(
        ("image", "mutable"),
        [
            ("docker://alpine:3.22", ["action.yml: docker://alpine:3.22"]),
            (f"docker://alpine@sha256:{'a' * 64}", []),
            ("Dockerfile", []),
        ],
        ids=["tag", "digest", "local-dockerfile"],
    )
    def test_requires_a_digest_for_the_image_of_a_docker_action(
        self, repository: Path, image: str, mutable: list[str]
    ) -> None:
        (repository / "action.yml").write_text(
            f"runs: {{using: docker, image: '{image}'}}"
        )

        assert _mutable_references(repository) == mutable

    def test_rejects_another_repository_at_its_default_branch(
        self, repository: Path
    ) -> None:
        (repository / "action.yml").write_text(
            f"runs: {{steps: [{{uses: actions/checkout@{'a' * 40}, "
            "with: {repository: a/b}}]}"
        )

        assert _mutable_references(repository) == ["action.yml: a/b"]

    def test_only_the_release_guard_keeps_checkout_credentials(self) -> None:
        assert _credential_keepers(REPO_ROOT) == {
            (".github/workflows/ghcr.yml", "guard")
        }

    @pytest.mark.parametrize(
        ("inputs", "keepers"),
        [
            ("{}", {("action.yml", "runs")}),
            ("{persist-credentials: true}", {("action.yml", "runs")}),
            ("{persist-credentials: false}", set()),
        ],
        ids=["default", "kept", "dropped"],
    )
    def test_finds_checkout_credentials_kept_by_a_composite_action(
        self, repository: Path, inputs: str, keepers: set[tuple[str, str]]
    ) -> None:
        (repository / "action.yml").write_text(
            f"runs: {{steps: [{{uses: actions/checkout@{'a' * 40}, with: {inputs}}}]}}"
        )

        assert _credential_keepers(repository) == keepers

    @pytest.mark.parametrize("name", ["docker-publish.yml", "ghcr.yml", "nightly.yml"])
    def test_image_publication_receives_no_repository_secrets(self, name: str) -> None:
        assert "secrets" not in _workflow(name)["jobs"]["publish"]


class TestPublicationGuards:
    def test_release_requires_both_results_for_the_tag_commit(self) -> None:
        jobs = _workflow("ghcr.yml")["jobs"]
        guard = _commands(jobs["guard"])
        assert "scripts/verify-release-version.py" in guard
        assert "git merge-base --is-ancestor HEAD origin/main" in guard
        assert 'scripts/verify-ci-run.py ci.yml "$sha"' in guard
        assert 'scripts/verify-ci-run.py deep-ci.yml "$sha"' in guard
        assert jobs["publish"]["needs"] == "guard"
        assert "ci" not in jobs

    def test_nightly_requires_main_ci(self) -> None:
        jobs = _workflow("nightly.yml")["jobs"]
        guard = _commands(jobs["guard"])
        assert '"$REF" != "refs/heads/main"' in guard
        assert 'scripts/verify-ci-run.py ci.yml "$GITHUB_SHA"' in guard
        assert jobs["publish"]["needs"] == "guard"
        assert jobs["publish"]["with"] == {"nightly": True}
        assert "ci" not in jobs

    def test_nightly_images_publish_mutable_tag(self) -> None:
        workflow = _workflow("container-publish.yml")
        metadata = next(
            step
            for step in workflow["jobs"]["merge"]["steps"]
            if step.get("id") == "meta"
        )
        tags = metadata["with"]["tags"]

        assert "type=raw,value=nightly,enable=${{ inputs.nightly }}" in tags
        assert "type=raw,value=canary" not in tags

    def test_nightly_images_publish_commit_tag(self) -> None:
        workflow = _workflow("container-publish.yml")
        metadata = next(
            step
            for step in workflow["jobs"]["merge"]["steps"]
            if step.get("id") == "meta"
        )
        tags = metadata["with"]["tags"]

        assert "type=sha,prefix=nightly-,enable=${{ inputs.nightly }}" in tags

    def test_manual_images_require_main_ci(self) -> None:
        jobs = _workflow("docker-publish.yml")["jobs"]
        guard = _commands(jobs["guard"])
        assert '"$REF" != "refs/heads/main"' in guard
        assert 'scripts/verify-ci-run.py ci.yml "$GITHUB_SHA"' in guard
        assert jobs["publish"]["needs"] == "guard"

    def test_latest_failed_run_cannot_hide_behind_previous_success(self) -> None:
        namespace = runpy.run_path(str(REPO_ROOT / "scripts/verify-ci-run.py"))
        choose = namespace["latest_main_run"]
        sha = "a" * 40
        older = {
            "head_sha": sha,
            "head_branch": "main",
            "event": "push",
            "run_started_at": "2026-09-28T01:00:00Z",
            "created_at": "2026-09-28T01:00:00Z",
            "run_number": 1,
            "run_attempt": 1,
            "status": "completed",
            "conclusion": "success",
        }
        newest = {
            **older,
            "run_started_at": "2026-09-28T02:00:00Z",
            "run_number": 2,
            "conclusion": "failure",
        }
        assert (
            choose({"workflow_runs": [older, newest]}, sha=sha, workflow="ci.yml")
            == newest
        )

    @pytest.mark.parametrize(
        ("runs", "reason"),
        [
            pytest.param([], "No {workflow} run", id="missing"),
            pytest.param([("completed", "failure")], "completed/failure", id="failed"),
            pytest.param([("in_progress", None)], "in_progress/None", id="pending"),
        ],
    )
    @pytest.mark.parametrize("workflow", ["ci.yml", "deep-ci.yml"])
    def test_rejects_untrusted_main_result(
        self, monkeypatch, capsys, runs, reason, workflow
    ) -> None:
        module = _verifier_module()
        sha = "a" * 40
        document = {
            "workflow_runs": [
                _api_run(sha, status, conclusion, workflow=workflow)
                for status, conclusion in runs
            ]
        }
        monkeypatch.setattr(
            module,
            "urlopen",
            lambda request, timeout: BytesIO(json.dumps(document).encode()),
        )
        monkeypatch.setenv("GITHUB_REPOSITORY", "example/PrintStash")
        monkeypatch.setenv("GITHUB_TOKEN", "test-only")
        monkeypatch.setattr(sys, "argv", ["verify-ci-run.py", workflow, sha])

        assert module.main() == 1
        assert reason.format(workflow=workflow) in capsys.readouterr().err

    @pytest.mark.parametrize("workflow", ["ci.yml", "deep-ci.yml"])
    def test_accepts_successful_main_result(
        self, monkeypatch, capsys, workflow
    ) -> None:
        module = _verifier_module()
        sha = "a" * 40
        document = {
            "workflow_runs": [_api_run(sha, "completed", "success", workflow=workflow)]
        }
        monkeypatch.setattr(
            module,
            "urlopen",
            lambda request, timeout: BytesIO(json.dumps(document).encode()),
        )
        monkeypatch.setenv("GITHUB_REPOSITORY", "example/PrintStash")
        monkeypatch.setenv("GITHUB_TOKEN", "test-only")
        monkeypatch.setattr(sys, "argv", ["verify-ci-run.py", workflow, sha])

        assert module.main() == 0
        assert f"Verified {workflow}" in capsys.readouterr().out

    @pytest.mark.parametrize("workflow", ["ci.yml", "deep-ci.yml"])
    def test_does_not_reuse_green_result_from_another_commit(self, workflow) -> None:
        choose = _verifier_module().latest_main_run
        wanted = "a" * 40
        other_commit = _api_run("b" * 40, "completed", "success", workflow=workflow)
        other_branch = {
            **_api_run(wanted, "completed", "success", workflow=workflow),
            "head_branch": "feature",
        }

        assert (
            choose(
                {"workflow_runs": [other_commit, other_branch]},
                sha=wanted,
                workflow=workflow,
            )
            is None
        )

    def test_release_version_guard_accepts_repository_version(self) -> None:
        script = REPO_ROOT / "scripts/verify-release-version.py"
        version = tomllib.loads((REPO_ROOT / "backend/pyproject.toml").read_text())[
            "project"
        ]["version"]
        result = subprocess.run(
            [sys.executable, str(script), f"v{version}"],
            capture_output=True,
            text=True,
            check=False,
        )
        assert result.returncode == 0, result.stderr

    def test_release_version_guard_rejects_wrong_tag(self) -> None:
        result = subprocess.run(
            [
                sys.executable,
                str(REPO_ROOT / "scripts/verify-release-version.py"),
                "v99.0.0",
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        assert result.returncode == 1
        assert "disagrees with" in result.stderr


class TestImageGraph:
    def test_builds_release_images_from_the_checked_out_context(self) -> None:
        steps = _workflow("container-publish.yml")["jobs"]["build"]["steps"]
        checkout = next(
            step
            for step in steps
            if step.get("uses", "").startswith("actions/checkout@")
        )
        bake = next(step for step in steps if step.get("id") == "bake")

        assert steps.index(checkout) < steps.index(bake)
        assert bake["with"].get("source") == "."

    def test_builds_four_targets_on_each_native_architecture(self) -> None:
        workflow = _workflow("container-publish.yml")
        rows = workflow["jobs"]["build"]["strategy"]["matrix"]["include"]
        assert {(row["arch"], row["platform"], row["runner"]) for row in rows} == {
            ("amd64", "linux/amd64", "ubuntu-latest"),
            ("arm64", "linux/arm64", "ubuntu-24.04-arm"),
        }
        bake = next(
            step
            for step in workflow["jobs"]["build"]["steps"]
            if step.get("id") == "bake"
        )
        assert bake["with"]["targets"] == "publish"
        assert bake["env"]["DIGEST_ONLY"] == "true"

    @pytest.mark.parametrize(
        ("workflow", "job", "access"),
        [
            ("container-publish.yml", "build", "write"),
            ("deep-ci.yml", "mesh-resources", "read"),
            ("deep-ci.yml", "analytics-runtime-images", "read"),
        ],
        ids=lambda value: value,
    )
    def test_reads_the_compiled_layers(
        self, workflow: str, job: str, access: str
    ) -> None:
        document = _workflow(workflow)
        definition = document["jobs"][job]
        bake = next(
            step
            for step in definition["steps"]
            if step.get("uses", "").startswith("docker/bake-action@")
        )
        granted = definition.get("permissions", document["permissions"])

        assert bake["env"]["CACHE"] == LAYER_CACHE
        assert "CACHE_PUSH" not in bake["env"]
        assert granted["packages"] == access

    def test_saves_the_compiled_layers_from_main_only(self) -> None:
        document = _workflow("image-layers.yml")
        job = document["jobs"]["save"]

        assert document[True]["push"]["branches"] == ["main"]
        assert job["if"] == "github.ref == 'refs/heads/main'"
        assert job["permissions"] == {"contents": "read", "packages": "write"}
        (save,) = [step for step in job["steps"] if "CACHE_PUSH" in step.get("env", {})]
        assert save["env"] == {"CACHE": LAYER_CACHE, "CACHE_PUSH": "true"}
        assert save["run"] == "docker buildx bake -f docker-bake.hcl layers"

    def test_saves_them_for_every_published_architecture(self) -> None:
        saved = _workflow("image-layers.yml")["jobs"]["save"]["strategy"]["matrix"]
        published = _workflow("container-publish.yml")["jobs"]["build"]["strategy"]

        assert {(row["arch"], row["runner"]) for row in saved["include"]} == {
            (row["arch"], row["runner"]) for row in published["matrix"]["include"]
        }

    def test_saves_them_again_when_an_input_changes(self) -> None:
        paths = _workflow("image-layers.yml")[True]["push"]["paths"]
        below_the_application = (
            (REPO_ROOT / "backend/Dockerfile").read_text().split(" AS runtime\n")[0]
        )

        copied = {
            f"backend/{source}"
            for sources in re.findall(
                r"^COPY (?!--from)(?:--\S+ )*(.+) \S+$", below_the_application, re.M
            )
            for source in sources.split()
        }
        assert "backend/uv.lock" in copied
        for source in copied | {
            "docker-bake.hcl",
            "backend/Dockerfile",
            "backend/unified/Dockerfile",
        }:
            assert any(
                source == path or f"{source}/".startswith(path.removesuffix("**"))
                for path in paths
            ), f"a change to {source} would leave the saved layers behind"

    def test_leaves_the_package_cache_of_main_to_pull_requests(self) -> None:
        for name, job in _workflow("ci.yml")["jobs"].items():
            for step in job.get("steps", []):
                if step.get("uses", "").startswith("astral-sh/setup-uv@"):
                    assert step["with"]["save-cache"] == (
                        "${{ github.ref == 'refs/heads/main' }}"
                    ), f"{name} fills the 10 GB cache with one copy per pull request"

    def test_only_main_keeps_the_native_module(self) -> None:
        steps = _workflow("ci.yml")["jobs"]["backend"]["steps"]
        saves = [
            step for step in steps if "actions/cache/save@" in step.get("uses", "")
        ]

        assert len(saves) == 1
        assert "github.ref == 'refs/heads/main'" in saves[0]["if"]

    def test_takes_the_native_module_it_kept(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.delenv("XDG_CACHE_HOME", raising=False)
        steps = _workflow("ci.yml")["jobs"]["backend"]["steps"]
        restore, save = (
            step["with"] for step in steps if "actions/cache/" in step.get("uses", "")
        )

        assert restore == save
        assert cache_directory().relative_to(Path.home()) == Path(
            save["path"].removeprefix("~/")
        )

    def test_promotes_only_smoked_digests(self) -> None:
        workflow = _workflow("container-publish.yml")
        steps = workflow["jobs"]["build"]["steps"]
        bake = next(step for step in steps if step.get("id") == "bake")
        smoke = next(
            step for step in steps if step.get("name", "").startswith("Smoke every")
        )
        assert bake["env"]["BUILDX_METADATA_PROVENANCE"] == "disabled"
        assert smoke["env"]["METADATA"] == "${{ steps.bake.outputs.metadata }}"
        assert "scripts/container_images.py verify" in smoke["run"]
        upload = next(
            step
            for step in steps
            if str(step.get("uses", "")).startswith("actions/upload-artifact@")
        )
        assert steps.index(smoke) < steps.index(upload)
        merge = workflow["jobs"]["merge"]
        assert merge["needs"] == ["plan", "build"]
        assert 'test "${#files[@]}" -eq 1' in _commands(merge)
        assert "docker buildx imagetools create" in _commands(merge)

    def test_tags_the_images_the_bake_file_lists(self) -> None:
        jobs = _workflow("container-publish.yml")["jobs"]

        assert "scripts/container_images.py names" in _commands(jobs["plan"])
        assert jobs["plan"]["outputs"] == {
            "images": "${{ steps.images.outputs.names }}"
        }
        assert jobs["merge"]["strategy"]["matrix"]["image"] == (
            "${{ fromJSON(needs.plan.outputs.images) }}"
        )

    def test_builds_the_web_image_of_a_pull_request(self) -> None:
        commands = _commands(_workflow("ci.yml")["jobs"]["frontend"])

        assert "docker buildx bake -f docker-bake.hcl frontend" in commands

    def test_defines_every_built_image_in_the_bake_file(self) -> None:
        for name in ("container-publish.yml", "deep-ci.yml", "ci.yml"):
            source = (REPO_ROOT / ".github/workflows" / name).read_text()

            assert "docker/build-push-action@" not in source, name
            assert "PRINTSTASH_VARIANT" not in source, name


def _split_package_gate(
    monkeypatch: pytest.MonkeyPatch, covered: dict[str, int]
) -> ModuleType:
    """The backend coverage gate over a synthetic report of one split package.

    `large.py` has 1,000 statements and the other files 100, so the package total
    can stay healthy while a small file loses its tests.
    """
    path = REPO_ROOT / "backend/tests/repo/test_coverage_floors.py"
    spec = importlib.util.spec_from_file_location("split_coverage_floors", path)
    assert spec is not None and spec.loader is not None
    gate = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(gate)
    files = {
        f"app/split/{name}": {
            "summary": {
                "covered_lines": lines,
                "covered_branches": 0,
                "num_statements": 1000 if name == "large.py" else 100,
                "num_branches": 0,
            }
        }
        for name, lines in covered.items()
    }
    monkeypatch.setattr(gate, "_report", lambda: {"files": files})
    monkeypatch.setattr(gate, "PINNED_BELOW_FLOOR", {"app/split": 84.0})
    monkeypatch.setattr(
        gate,
        "PACKAGE_FILE_FLOORS",
        {"app/split": {"listed.py": 70.0, "large.py": 70.0}},
    )
    return gate


class TestCoveragePolicy:
    @pytest.mark.parametrize(
        ("percentage", "fails"),
        [(100, False), (89, True)],
        ids=["improvement", "regression"],
    )
    def test_backend_floor(self, monkeypatch, percentage: int, fails: bool) -> None:
        path = REPO_ROOT / "backend/tests/repo/test_coverage_floors.py"
        spec = importlib.util.spec_from_file_location("backend_coverage_floors", path)
        assert spec is not None and spec.loader is not None
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        monkeypatch.setattr(
            module, "_report", lambda: {"totals": {"percent_covered": percentage}}
        )

        check = module.TestAggregateFloor().test_total_coverage_holds_its_floor
        if fails:
            with pytest.raises(AssertionError, match="below the 90.0% floor"):
                check()
        else:
            check()

    @pytest.mark.parametrize(
        ("covered", "check", "message"),
        [
            (
                {"listed.py": 69, "unlisted.py": 100, "large.py": 1000},
                "test_every_pinned_module_holds_its_pin",
                r"app/split/listed\.py 69\.00% < 70\.0%",
            ),
            (
                {"listed.py": 100, "unlisted.py": 0, "large.py": 1000},
                "test_every_unpinned_module_clears_the_floor",
                r"app/split/unlisted\.py \(0\.00%\)",
            ),
            (
                {"listed.py": 70, "unlisted.py": 90, "large.py": 700},
                "test_every_pinned_module_holds_its_pin",
                r"app/split 71\.67% < 84\.0%",
            ),
        ],
        ids=["listed_file", "unlisted_file", "package_total"],
    )
    def test_backend_split_package_floor(
        self, monkeypatch, covered: dict[str, int], check: str, message: str
    ) -> None:
        gate = _split_package_gate(monkeypatch, covered)

        with pytest.raises(AssertionError, match=message):
            getattr(gate.TestModuleFloor(), check)()

    def test_backend_split_package_passes_at_its_floors(self, monkeypatch) -> None:
        gate = _split_package_gate(
            monkeypatch, {"listed.py": 70, "unlisted.py": 90, "large.py": 900}
        )

        gate.TestModuleFloor().test_every_pinned_module_holds_its_pin()
        gate.TestModuleFloor().test_every_unpinned_module_clears_the_floor()

    def test_backend_file_floor_needs_a_pinned_package(self, monkeypatch) -> None:
        gate = _split_package_gate(
            monkeypatch, {"listed.py": 70, "unlisted.py": 90, "large.py": 900}
        )
        monkeypatch.setattr(gate, "PINNED_BELOW_FLOOR", {})

        with pytest.raises(AssertionError, match=r"app/split/listed\.py \(70\.00%\)"):
            gate.TestModuleFloor().test_every_unpinned_module_clears_the_floor()

    @pytest.mark.parametrize(
        ("percentage", "fails"),
        [(100, False), (98, True)],
        ids=["improvement", "regression"],
    )
    def test_core_floor(self, monkeypatch, percentage: int, fails: bool) -> None:
        path = (
            REPO_ROOT
            / "backend/packages/printstash-core/tests/repo/test_coverage_floors.py"
        )
        spec = importlib.util.spec_from_file_location("core_coverage_floors", path)
        assert spec is not None and spec.loader is not None
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        monkeypatch.setattr(
            module, "_report", lambda: {"totals": {"percent_covered": percentage}}
        )

        check = module.TestAggregateFloor().test_total_coverage_holds_its_floor
        if fails:
            with pytest.raises(AssertionError, match="below the 99.03% floor"):
                check()
        else:
            check()
