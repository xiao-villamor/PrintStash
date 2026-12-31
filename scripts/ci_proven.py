"""Name the jobs an earlier run already passed on the files a new run would read.

    python scripts/ci_proven.py --event push
    python scripts/ci_proven.py --event pull_request

A push proves nothing but what its pull request tested on the exact same tree.

Squashing a branch that already holds the tip of `main` creates a commit with the tree
its pull request tested. Running the same jobs on the same files again proves nothing,
so `scripts/ci_selection.py --proven` leaves them out.

The branch must have held the previous tip of `main`. Then every merge its runs tested
was the branch itself, and the pushed tree equals the tree of its head. Anything else,
an unexpected answer or an error of the API included, proves nothing: the push runs
every job, as before. The runs of a fork prove nothing either, because its author could
have written the workflow they ran.

A new push to a pull request compares its merge with the merge each earlier run tested.
A job that passed there is proven when `RULES` in `scripts/ci_selection.py` says it reads
none of the files that differ. So fixing one failed suite does not repeat the others.
Each run publishes the merge it tested as the name of an artifact, which expires after
three days and ends the proof with it. `main` does not accept these: it repeats every
job the last run of the pull request did not run itself.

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
from urllib.parse import quote
from urllib.request import Request, urlopen

from ci_selection import EVERYTHING, select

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
KEPT_FOR_MAIN = {"frontend": ("Frontend checks and packages",)}
"""Proven only between runs of a pull request, which save no cache."""

TESTED = re.compile(r"^tested-merge-([0-9a-f]{40})$")
EARLIER_RUNS = 8

ALWAYS_SUITES = frozenset({"repository"})
"""It saves the Python cache of `main`."""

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
Changes = Callable[[str], list[str]]


def pull_request_number(subject: str) -> int | None:
    """The pull request a squash or a merge commit names."""
    found = re.search(r"\(#(\d+)\)$|^Merge pull request #(\d+) ", subject)
    return int(found[1] or found[2]) if found else None


def passed_targets(
    names: set[str], jobs_by_name: dict[str, tuple[str, ...]] = JOB_NAMES
) -> list[str]:
    """The targets whose every job is among the ones that passed."""
    suites = {found[1] for name in names if (found := SUITE_NAME.match(name))}
    jobs = {job for job, needed in jobs_by_name.items() if names.issuperset(needed)}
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


def unaffected(changed: list[str]) -> frozenset[str]:
    """The targets that read none of the changed files."""
    return EVERYTHING - select(changed) if changed else EVERYTHING


def prove_pull_request(
    repository: str, branch: str, current: int, api: Api, changes: Changes
) -> dict:
    """What earlier runs of a branch already proved about the merge under test."""
    listed = api(
        f"actions/runs?branch={quote(branch, safe='')}&event=pull_request&per_page=30"
    )["workflow_runs"]
    earlier = [
        run
        for run in listed
        if run["path"] == WORKFLOW
        and run["head_branch"] == branch
        and run["head_repository"]["full_name"] == repository
        and run["id"] != current
    ]
    earlier.sort(key=lambda run: run["run_number"], reverse=True)
    proven: set[str] = set()
    newest = None
    for run in earlier[:EARLIER_RUNS]:
        artifacts = api(f"actions/runs/{run['id']}/artifacts?per_page=100")["artifacts"]
        merges = {
            found[1]
            for artifact in artifacts
            if not artifact["expired"] and (found := TESTED.match(artifact["name"]))
        }
        if len(merges) != 1:
            continue
        try:
            still = unaffected(changes(merges.pop()))
        except subprocess.CalledProcessError:
            continue
        jobs = api(f"actions/runs/{run['id']}/jobs?filter=latest&per_page=100")["jobs"]
        passed = {job["name"] for job in jobs if job["conclusion"] == "success"}
        added = still.intersection(passed_targets(passed, JOB_NAMES | KEPT_FOR_MAIN))
        if added - proven:
            newest = newest or run["html_url"]
            proven |= added
    return {"run": newest, "targets": sorted(proven)} if proven else NOTHING


def _changes(merge: str) -> list[str]:
    """What differs between an earlier merge and the checkout."""
    _git("fetch", "--quiet", "--no-tags", "--depth=1", "origin", merge)
    listed = _git("diff", "--name-only", "--no-renames", "-z", merge, "HEAD")
    return [path for path in listed.split("\0") if path]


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
    if args.event in {"push", "pull_request"}:
        try:
            if args.event == "pull_request":
                repository = os.environ["GITHUB_REPOSITORY"]
                proven = prove_pull_request(
                    repository,
                    os.environ["GITHUB_HEAD_REF"],
                    int(os.environ["GITHUB_RUN_ID"]),
                    _api(repository),
                    _changes,
                )
            elif fills_caches(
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
