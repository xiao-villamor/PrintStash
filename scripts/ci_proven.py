"""Name the jobs a merged pull request already passed on the exact tree of a push.

    python scripts/ci_proven.py --event push

Squashing a branch that already holds the tip of `main` creates a commit with the tree
its pull request tested. Running the same jobs on the same files again proves nothing,
so `scripts/ci_selection.py --proven` leaves them out.

The branch must have held the previous tip of `main`. Then every merge its runs tested
was the branch itself, and the pushed tree equals the tree of its head. Anything else,
an unexpected answer or an error of the API included, proves nothing: the push runs
every job, as before. The runs of a fork prove nothing either, because its author could
have written the workflow they ran.

It writes `{"run": <url or null>, "targets": [...]}` to standard output, with the
target names of `scripts/ci_selection.py`.
"""

import argparse
import json
import os
import re
import subprocess
import sys
from collections.abc import Callable
from fnmatch import fnmatchcase
from urllib.request import Request, urlopen

WORKFLOW = ".github/workflows/ci.yml"

JOB_NAMES = {
    "printer-core": ("Printer core quick",),
    "native-kernels": ("Native kernels",),
    "frontend-tests": ("Frontend tests (1/2)", "Frontend tests (2/2)"),
    "browser-smoke": ("Real-browser smoke",),
    "browser-viewer": ("Viewer in a real browser",),
    "browser-harness": ("Installation harness",),
    "installations": (
        "Restore between installations (1/2)",
        "Restore between installations (2/2)",
    ),
    "browser-extension": ("Browser extension",),
}
"""The names GitHub reports for each job a push may leave out.

`frontend` is absent because it saves the package cache pull requests read from `main`.
"""

SUITE_NAME = re.compile(r"^Backend quick \(([a-z0-9-]+)\)$")
ALWAYS_SUITES = frozenset({"repository"})
"""It compares the push with its parent, and saves the Python cache of `main`."""

CACHE_SOURCES = (
    "*/uv.lock",
    "*/pyproject.toml",
    "*/pnpm-lock.yaml",
    "backend/rust/*",
    "backend/packages/printstash-3mf/*",
)
"""A push that changes one runs everything, so every cache of `main` is filled again."""

NOTHING = {"run": None, "targets": []}

Api = Callable[[str], dict]


def pull_request_number(subject: str) -> int | None:
    """The pull request a squash or a merge commit names."""
    found = re.search(r"\(#(\d+)\)$|^Merge pull request #(\d+) ", subject)
    return int(found[1] or found[2]) if found else None


def passed_targets(names: set[str]) -> list[str]:
    """The targets whose every job is among the ones that passed."""
    suites = {found[1] for name in names if (found := SUITE_NAME.match(name))}
    jobs = {job for job, needed in JOB_NAMES.items() if names.issuperset(needed)}
    return sorted(jobs | {f"backend:{suite}" for suite in suites - ALWAYS_SUITES})


def prove(
    repository: str, commit: str, parent: str, tree: str, subject: str, api: Api
) -> dict:
    """What the pull request of a pushed commit already proved about its tree."""
    number = pull_request_number(subject)
    if number is None:
        return NOTHING
    pull = api(f"pulls/{number}")
    head = pull["head"]["sha"]
    if (
        pull["merge_commit_sha"] != commit
        or not pull["merged"]
        or pull["base"]["ref"] != "main"
        or pull["head"]["repo"] is None
        or pull["head"]["repo"]["full_name"] != repository
        or api(f"compare/{parent}...{head}")["behind_by"] != 0
        or api(f"git/commits/{head}")["tree"]["sha"] != tree
    ):
        return NOTHING
    runs = [
        run
        for run in api(f"actions/runs?head_sha={head}&event=pull_request&per_page=100")[
            "workflow_runs"
        ]
        if run["path"] == WORKFLOW
        and run["head_sha"] == head
        and run["head_repository"]["full_name"] == repository
    ]
    if not runs:
        return NOTHING
    run = max(runs, key=lambda candidate: candidate["run_number"])
    if run["status"] != "completed" or run["conclusion"] != "success":
        return NOTHING
    jobs = api(f"actions/runs/{run['id']}/jobs?filter=latest&per_page=100")["jobs"]
    passed = {job["name"] for job in jobs if job["conclusion"] == "success"}
    return {"run": run["html_url"], "targets": passed_targets(passed)}


def fills_caches(paths: list[str]) -> bool:
    return any(fnmatchcase(path, source) for path in paths for source in CACHE_SOURCES)


def _git(*arguments: str) -> str:
    return subprocess.run(
        ["git", *arguments], capture_output=True, check=True, text=True
    ).stdout.strip()


def _api(repository: str) -> Api:
    def read(path: str) -> dict:
        request = Request(
            f"https://api.github.com/repos/{repository}/{path}",
            headers={
                "Accept": "application/vnd.github+json",
                "Authorization": f"Bearer {os.environ['GITHUB_TOKEN']}",
                "X-GitHub-Api-Version": "2022-11-28",
            },
        )
        with urlopen(request, timeout=20) as response:
            return json.load(response)

    return read


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--event", required=True, help="what started the workflow")
    args = parser.parse_args()
    proven = NOTHING
    if args.event == "push":
        try:
            if fills_caches(
                _git("diff", "--name-only", "--no-renames", "HEAD^1", "HEAD").split(
                    "\n"
                )
            ):
                print("A locked input changed: every job runs.", file=sys.stderr)
            else:
                repository = os.environ["GITHUB_REPOSITORY"]
                proven = prove(
                    repository,
                    _git("rev-parse", "HEAD"),
                    _git("rev-parse", "HEAD^1"),
                    _git("rev-parse", "HEAD^{tree}"),
                    _git("log", "-1", "--format=%s"),
                    _api(repository),
                )
        except (
            OSError,
            subprocess.CalledProcessError,
            KeyError,
            TypeError,
            ValueError,
        ) as error:
            print(f"Nothing is proven: {error!r}", file=sys.stderr)
    print(f"Proven by {proven['run'] or 'no run'}", file=sys.stderr)
    print(json.dumps(proven))
    return 0


if __name__ == "__main__":
    sys.exit(main())
