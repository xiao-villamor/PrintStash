"""A run leaves out only the jobs an earlier one passed on the very same files.

`scripts/ci_proven.py` decides what `main` does not run again, and releases trust a
green run on `main`. A proof taken from another tree, a fork or a failed run would
publish code nobody tested, so every doubt has to run everything.
"""

from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
from copy import deepcopy
from pathlib import Path
from types import ModuleType

import pytest
import yaml

from tests.paths import REPO_ROOT

SCRIPT = REPO_ROOT / "scripts/ci_proven.py"
REPOSITORY = "owner/printstash"
COMMIT, PARENT, HEAD, TREE = "c" * 40, "b" * 40, "a" * 40, "d" * 40
RUN_URL = "https://github.com/owner/printstash/actions/runs/7"
RUNS = f"actions/runs?head_sha={HEAD}&event=pull_request&per_page=100"
JOBS = "actions/runs/7/jobs?filter=latest&per_page=100"


def _load() -> ModuleType:
    spec = importlib.util.spec_from_file_location("ci_proven", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.path.insert(0, str(SCRIPT.parent))
    try:
        spec.loader.exec_module(module)
    finally:
        sys.path.remove(str(SCRIPT.parent))
    return module


proven = _load()


@pytest.fixture
def answers() -> dict:
    """GitHub's answers for a squash of an up-to-date branch with a green run."""
    return {
        "pulls/12": {
            "merged": True,
            "merge_commit_sha": COMMIT,
            "base": {"ref": "main"},
            "head": {"sha": HEAD, "repo": {"full_name": REPOSITORY}},
        },
        f"compare/{PARENT}...{HEAD}": {"behind_by": 0},
        f"git/commits/{HEAD}": {"tree": {"sha": TREE}},
        RUNS: {
            "workflow_runs": [
                {
                    "id": 7,
                    "run_number": 70,
                    "path": ".github/workflows/ci.yml",
                    "head_sha": HEAD,
                    "head_repository": {"full_name": REPOSITORY},
                    "status": "completed",
                    "conclusion": "success",
                    "html_url": RUN_URL,
                }
            ]
        },
        JOBS: {
            "jobs": [
                {"name": "Backend quick (unit)", "conclusion": "success"},
                {"name": "Native kernels", "conclusion": "skipped"},
            ]
        },
    }


def _prove(answers: dict, subject: str = "fix(api): answer once (#12)") -> dict:
    return proven.prove(REPOSITORY, COMMIT, PARENT, TREE, subject, answers.__getitem__)


def _with(answers: dict, path: str, *keys: str | int, value: object) -> dict:
    changed = deepcopy(answers)
    target = changed[path]
    for key in keys[:-1]:
        target = target[key]
    target[keys[-1]] = value
    return changed


class TestPullRequestNumber:
    @pytest.mark.parametrize(
        ("subject", "number"),
        [
            pytest.param("fix(api): answer once (#12)", 12, id="squash"),
            pytest.param("Merge pull request #12 from owner/fix", 12, id="merge"),
            pytest.param("fix: finish #12", None, id="mention"),
            pytest.param("chore: direct push", None, id="direct-push"),
        ],
    )
    def test_reads_only_what_github_writes(self, subject, number):
        assert proven.pull_request_number(subject) == number


class TestPassedTargets:
    def test_a_sharded_job_needs_every_shard(self):
        assert proven.passed_targets({"Frontend tests (1/2)"}) == []

    @pytest.mark.parametrize(
        "name", ["Backend quick (repository)", "Frontend checks and packages"]
    )
    def test_never_counts_what_fills_a_cache_of_main(self, name):
        assert proven.passed_targets({name}) == []

    def test_knows_every_job_of_the_workflow(self):
        """A renamed job would silently never be proven."""
        jobs = yaml.safe_load(
            (REPO_ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8")
        )["jobs"]
        shards = jobs["frontend-tests"]["strategy"]["matrix"]["shard"]
        declared = {
            job: tuple(
                name.replace("${{ matrix.shard }}", str(shard))
                for shard in (shards if "matrix.shard" in name else [0])
            )
            for job, name in ((job, jobs[job]["name"]) for job in jobs)
            if job not in {"select", "gate", "backend", "frontend"}
            and "needs" in jobs[job]
        }

        assert proven.JOB_NAMES == declared
        assert proven.SUITE_NAME.match(
            jobs["backend"]["name"].replace("${{ matrix.suite }}", "e2e-a")
        )


class TestProve:
    def test_names_what_passed_on_the_same_tree(self, answers):
        assert _prove(answers) == {"run": RUN_URL, "targets": ["backend:unit"]}

    @pytest.mark.parametrize(
        ("path", "keys", "value"),
        [
            pytest.param("pulls/12", ["merged"], False, id="not-merged"),
            pytest.param("pulls/12", ["merge_commit_sha"], HEAD, id="another-commit"),
            pytest.param("pulls/12", ["base", "ref"], "feat/x", id="another-base"),
            pytest.param("pulls/12", ["head", "repo"], None, id="deleted-fork"),
            pytest.param(
                "pulls/12", ["head", "repo", "full_name"], "fork/printstash", id="fork"
            ),
            pytest.param(
                f"compare/{PARENT}...{HEAD}", ["behind_by"], 1, id="behind-main"
            ),
            pytest.param(
                f"git/commits/{HEAD}", ["tree", "sha"], "e" * 40, id="another-tree"
            ),
            pytest.param(RUNS, ["workflow_runs"], [], id="no-run"),
            pytest.param(
                RUNS, ["workflow_runs", 0, "conclusion"], "failure", id="failed-run"
            ),
            pytest.param(
                RUNS, ["workflow_runs", 0, "status"], "in_progress", id="running"
            ),
            pytest.param(
                RUNS,
                ["workflow_runs", 0, "path"],
                ".github/workflows/deep-ci.yml",
                id="another-workflow",
            ),
            pytest.param(
                RUNS,
                ["workflow_runs", 0, "head_repository", "full_name"],
                "fork/printstash",
                id="run-of-a-fork",
            ),
        ],
    )
    def test_any_doubt_proves_nothing(self, answers, path, keys, value):
        doubtful = _with(answers, path, *keys, value=value)

        assert _prove(doubtful) == proven.NOTHING

    def test_the_newest_run_decides(self, answers):
        runs = answers[RUNS]["workflow_runs"]
        runs.append({**runs[0], "id": 8, "run_number": 71, "conclusion": "failure"})

        assert _prove(answers) == proven.NOTHING


class PullRequest:
    """GitHub's answers for the earlier runs of a branch, newest last."""

    LIST = "actions/runs?branch=fix%2Fweight&event=pull_request&per_page=30"

    def __init__(self) -> None:
        self.answers: dict = {self.LIST: {"workflow_runs": []}}
        self.changed: dict[str, list[str]] = {}

    def run(self, *passed: str, changed: list[str], **replaced: object) -> dict:
        """A finished run, and what the merge under test changes since."""
        runs = self.answers[self.LIST]["workflow_runs"]
        number = len(runs) + 1
        merge = f"{number:040x}"
        run = {
            "id": number,
            "run_number": number,
            "path": ".github/workflows/ci.yml",
            "head_branch": "fix/weight",
            "head_repository": {"full_name": REPOSITORY},
            "html_url": f"https://run/{number}",
            **replaced,
        }
        runs.append(run)
        self.changed[merge] = changed
        base = f"actions/runs/{run['id']}"
        self.answers[f"{base}/artifacts?per_page=100"] = {
            "artifacts": [{"name": f"tested-merge-{merge}", "expired": False}]
        }
        self.answers[f"{base}/jobs?filter=latest&per_page=100"] = {
            "jobs": [{"name": name, "conclusion": "success"} for name in passed]
            + [{"name": "Browser extension", "conclusion": "failure"}]
        }
        return self.answers[f"{base}/artifacts?per_page=100"]["artifacts"][0]

    def prove(self) -> dict:
        return proven.prove_pull_request(
            REPOSITORY,
            "fix/weight",
            99,
            self.answers.__getitem__,
            self.changed.__getitem__,
        )


@pytest.fixture
def pull_request() -> PullRequest:
    return PullRequest()


class TestProvePullRequest:
    def test_keeps_what_does_not_read_the_change(self, pull_request):
        pull_request.run(
            "Backend quick (unit)",
            "Native kernels",
            "Frontend checks and packages",
            changed=["frontend/src/main.tsx"],
        )

        assert pull_request.prove() == {
            "run": "https://run/1",
            "targets": ["backend:unit", "native-kernels"],
        }

    def test_never_counts_a_job_that_failed(self, pull_request):
        pull_request.run(changed=[])

        assert pull_request.prove() == proven.NOTHING

    def test_adds_up_what_several_runs_passed(self, pull_request):
        pull_request.run("Backend quick (unit)", changed=["docs/README.md"])
        pull_request.run("Native kernels", changed=["docs/README.md"])

        assert pull_request.prove() == {
            "run": "https://run/2",
            "targets": ["backend:unit", "native-kernels"],
        }

    def test_a_change_undone_since_counts_as_none(self, pull_request):
        """Only the files that differ now decide, not the pushes in between."""
        pull_request.run("Backend quick (unit)", changed=[])
        pull_request.run(changed=["backend/app/main.py"])

        assert pull_request.prove()["targets"] == ["backend:unit"]

    @pytest.mark.parametrize(
        "path",
        [".github/workflows/ci.yml", "scripts/ci_proven.py", "services/unknown.py"],
    )
    def test_a_change_that_reaches_every_job_proves_nothing(self, pull_request, path):
        pull_request.run("Backend quick (unit)", changed=["docs/README.md", path])

        assert pull_request.prove() == proven.NOTHING

    @pytest.mark.parametrize(
        "replaced",
        [
            pytest.param({"id": 99}, id="this-run"),
            pytest.param({"head_branch": "fix/other"}, id="another-branch"),
            pytest.param(
                {"head_repository": {"full_name": "fork/printstash"}}, id="fork"
            ),
            pytest.param(
                {"path": ".github/workflows/deep-ci.yml"}, id="another-workflow"
            ),
        ],
    )
    def test_ignores_a_run_that_is_not_an_earlier_one(self, pull_request, replaced):
        pull_request.run("Backend quick (unit)", changed=[], **replaced)

        assert pull_request.prove() == proven.NOTHING

    @pytest.mark.parametrize(
        "replaced",
        [{"expired": True}, {"name": "tested-merge-main"}, {"name": "traces"}],
        ids=["expired", "no-commit", "no-merge"],
    )
    def test_a_run_without_its_merge_proves_nothing(self, pull_request, replaced):
        pull_request.run("Backend quick (unit)", changed=[]).update(replaced)

        assert pull_request.prove() == proven.NOTHING

    def test_a_merge_git_no_longer_has_proves_nothing(self, pull_request):
        pull_request.run("Backend quick (unit)", changed=[])

        def unreachable(merge: str) -> list[str]:
            raise subprocess.CalledProcessError(128, ["git", "fetch", merge])

        assert (
            proven.prove_pull_request(
                REPOSITORY,
                "fix/weight",
                99,
                pull_request.answers.__getitem__,
                unreachable,
            )
            == proven.NOTHING
        )


class TestTestedMerge:
    def test_a_run_publishes_the_name_the_next_one_looks_for(self):
        """Renaming the artifact on one side would repeat every job, in silence."""
        workflow = (REPO_ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8")
        *_, publish = yaml.safe_load(workflow)["jobs"]["select"]["steps"]
        name = publish["with"]["name"].replace("${{ github.sha }}", COMMIT)

        assert publish["if"] == "github.event_name == 'pull_request'"
        assert proven.TESTED.match(name)[1] == COMMIT


class TestFillsCaches:
    @pytest.mark.parametrize(
        ("path", "fills"),
        [
            ("backend/uv.lock", True),
            ("frontend/pnpm-lock.yaml", True),
            ("backend/rust/src/lib.rs", True),
            ("backend/app/main.py", False),
        ],
    )
    def test_follows_what_the_caches_are_keyed_by(self, path, fills):
        assert proven.fills_caches([path]) is fills


class TestCommand:
    @pytest.mark.parametrize("event", ["push", "pull_request", "merge_group"])
    def test_an_unreadable_history_proves_nothing(self, tmp_path: Path, event: str):
        result = subprocess.run(
            [sys.executable, str(SCRIPT), "--event", event],
            cwd=tmp_path,
            env={**os.environ, "GIT_CEILING_DIRECTORIES": str(tmp_path.parent)},
            capture_output=True,
            text=True,
            check=True,
        )

        assert json.loads(result.stdout) == proven.NOTHING
