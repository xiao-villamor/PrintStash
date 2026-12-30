"""A push leaves out only the jobs its pull request passed on the very same files.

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
    spec.loader.exec_module(module)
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
