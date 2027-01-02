"""Choose the jobs of the pull request workflow from the paths a change touches.

    python scripts/ci_selection.py --event pull_request --into main --base HEAD^1
    python scripts/ci_selection.py --explain frontend/src/main.tsx README.md

`RULES` is the declared map. The first rule that matches a path decides it, and a path
without a rule selects every job. Only a pull request into `main` is selected by its
paths: a merge group and a manual run select everything. So does a pull request into
another branch, whose checks stay when its base becomes `main` and its change grows.
Neither the title, the labels nor the author of a change is read.

Both a pull request into `main` and a push to it leave out what an earlier run already
passed on the same files, which `scripts/ci_proven.py` names and `--proven` receives.

A rule may leave a job out only when nothing that job runs can read the path.
`backend/tests/repo/test_ci_selection.py` compares the map with the tree.
"""

import argparse
import json
import os
import re
import subprocess
import sys
from collections.abc import Iterable
from fnmatch import fnmatchcase
from glob import glob
from pathlib import Path

WORKFLOW_INPUTS = {
    "APP-MAP.md",
    "scripts/first_test.py",
    "scripts/check_workflow_tests.py",
    "frontend/scripts/vitest-compact.mjs",
    "backend/scripts/test.sh",
    "backend/tests/_workflow.py",
    "backend/pyproject.toml",
    "backend/uv.lock",
    "frontend/vite.config.ts",
    "frontend/package.json",
    "frontend/pnpm-lock.yaml",
    "scripts/ci_selection.py",
    ".github/workflows/ci.yml",
}

BACKEND_SUITES = {
    "e2e-a": "tests/e2e/test_[a-hj-m]*.py",
    "e2e-b": "tests/e2e/test_[in-z]*.py tests/e2e/scripts",
    "integration-domains-b": (
        "tests/integration/modules/notifications tests/integration/modules/printing"
        " tests/integration/modules/slicing"
        " tests/integration/modules/sources tests/integration/modules/storage"
        " tests/integration/modules/telegram"
        " tests/integration/modules/work"
    ),
    "contract": "tests/contract",
    "integration-library-media": (
        "tests/integration/modules/library tests/integration/modules/media"
        " tests/integration/modules/derivatives"
    ),
    "repository": "tests/repo",
    "integration-administration": (
        "tests/integration/modules/administration tests/integration/modules/analytics"
        " tests/integration/modules/backups tests/integration/modules/identity"
        " tests/integration/modules/sharing"
        " tests/integration/modules/inference"
    ),
    "integration-migrations-b": (
        "tests/integration/db/migrations/test_m[!i]*.py"
        " tests/integration/db/migrations/test_[n-ps-z]*.py"
    ),
    "integration-migrations-a": (
        "tests/integration/db/migrations/test_[a-lqr]*.py"
        " tests/integration/db/migrations/test_mi*.py"
    ),
    "integration-platform": (
        "tests/integration/bootstrap tests/integration/core"
        " tests/integration/db/test_*.py tests/integration/db/models"
        " tests/integration/db/derived_objects tests/integration/main"
        " tests/integration/postgres tests/integration/runtime"
        " tests/integration/scripts tests/integration/worker"
    ),
    "unit": "tests/unit",
    "integration-api-domains": (
        "tests/integration/api/v1/auth tests/integration/api/v1/config"
        " tests/integration/api/v1/failure_alerts"
        " tests/integration/api/v1/files tests/integration/api/v1/fleet"
        " tests/integration/api/v1/inbox"
        " tests/integration/api/v1/ingest tests/integration/api/v1/models"
        " tests/integration/api/v1/printers"
        " tests/integration/api/v1/provider_connections"
        " tests/integration/api/v1/spoolman tests/integration/api/v1/storage"
        " tests/integration/api/v1/taxonomy tests/integration/modules/ingestion"
    ),
    "integration-api-routes": (
        "tests/integration/api/test_*.py tests/integration/api/v1/test_*.py"
        " tests/integration/modules/search tests/integration/modules/similarity"
    ),
}
"""The backend matrix: each suite is one job, and its paths are relative to `backend/`.

The longest come first. More jobs than runners start at once, and one of the longest
left for last decides when the whole result arrives.

The ingestion recovery processes stay in another suite than the job engine.
"""

JOBS = (
    "backend",
    "printer-core",
    "native-kernels",
    "frontend",
    "frontend-tests",
    "browser-smoke",
    "browser-viewer",
    "browser-harness",
    "installations",
    "browser-extension",
)
"""Every job the gate requires, apart from the selection itself."""

BACKEND = frozenset(f"backend:{suite}" for suite in BACKEND_SUITES)
EVERYTHING = BACKEND | (frozenset(JOBS) - {"backend"})

REPOSITORY = frozenset({"backend:repository"})
"""`tests/repo` reads the whole tree, documentation included. Every change runs it."""

WEB = REPOSITORY | {"frontend", "frontend-tests"}
JOURNEYS = frozenset({"browser-smoke", "installations"})
SERVER = BACKEND | JOURNEYS
NATIVE = SERVER | {"native-kernels"}
PYTHON = NATIVE | {"printer-core", "browser-harness"}

RULES: tuple[tuple[str, frozenset[str]], ...] = (
    (".github/workflows/ci.yml", EVERYTHING),
    ("scripts/ci_selection.py", EVERYTHING),
    ("scripts/ci_proven.py", EVERYTHING),
    (".python-version", EVERYTHING),
    ("backend/.python-version", EVERYTHING),
    ("testdata/*", EVERYTHING),
    ("README.md", REPOSITORY | {"frontend-tests"}),
    ("screenshots/*", REPOSITORY | {"frontend-tests"}),
    (".github/workflows/*", REPOSITORY | {"frontend-tests"}),
    ("scripts/ci_timings.py", REPOSITORY | {"backend:e2e-b"}),
    ("scripts/backup_compatibility.py", REPOSITORY | {"backend:unit"}),
    ("scripts/printstash_orca_push.py", REPOSITORY | {"backend:unit"}),
    (
        "integrations/orcaslicer/*",
        REPOSITORY
        | {"backend:unit", "backend:contract", "backend:e2e-b", "frontend-tests"},
    ),
    ("integrations/orca-companion/*", REPOSITORY | {"backend:contract"}),
    ("integrations/orca-engine/*", REPOSITORY | {"backend:contract"}),
    ("scripts/install-rustic.sh", BACKEND | {"browser-smoke"}),
    (".agents/*", REPOSITORY),
    (".claude/*", REPOSITORY),
    (".githooks/*", REPOSITORY),
    (".github/*", REPOSITORY),
    ("catalogues/*", REPOSITORY),
    ("deploy/*", REPOSITORY),
    ("docs/slicers.md", REPOSITORY | {"frontend-tests"}),
    ("docs/*", REPOSITORY),
    ("scripts/*", REPOSITORY),
    ("templates/*", REPOSITORY),
    ("unraid/*", REPOSITORY),
    ("AGENTS.md", REPOSITORY),
    ("APP-MAP.md", REPOSITORY),
    ("CHANGELOG.md", REPOSITORY),
    ("CLAUDE.md", REPOSITORY),
    ("CONTEXT.md", REPOSITORY),
    ("CONTRIBUTING.md", REPOSITORY),
    ("DESIGN.md", REPOSITORY),
    ("LICENSE", REPOSITORY),
    ("SECURITY.md", REPOSITORY),
    ("TRADEMARKS.md", REPOSITORY),
    ("UPGRADE.md", REPOSITORY),
    (".env.example", REPOSITORY),
    (".gitignore", REPOSITORY),
    (".mise.toml", REPOSITORY),
    (".node-version", REPOSITORY),
    ("ca_profile.xml", REPOSITORY),
    ("critical-capabilities.json", BACKEND | WEB | {"browser-smoke"}),
    ("dev_start.sh", REPOSITORY),
    ("docker-bake.hcl", REPOSITORY | {"frontend"}),
    ("docker-compose*.yml", REPOSITORY),
    ("icon.svg", REPOSITORY),
    ("skills-lock.json", REPOSITORY),
    ("browser-extension/icon*", WEB | {"browser-extension"}),
    ("browser-extension/*", REPOSITORY | {"browser-extension"}),
    (
        "frontend/src/generated/printer-contracts.ts",
        WEB | JOURNEYS | {"browser-viewer", "printer-core"},
    ),
    (
        "frontend/src/lib/thumbnail-profile.generated.ts",
        WEB | JOURNEYS | {"browser-viewer", "printer-core"},
    ),
    (
        "frontend/src/lib/__tests__/fixtures/tetrahedron.psvm",
        WEB | {"native-kernels"},
    ),
    ("frontend/nginx.conf", WEB | {"backend:e2e-a", "backend:e2e-b"}),
    ("frontend/security-headers.conf", WEB | {"backend:e2e-a", "backend:e2e-b"}),
    ("frontend/scripts/real-servers.ts", WEB | JOURNEYS),
    ("frontend/scripts/capture.ts", WEB | {"browser-viewer"}),
    ("frontend/scripts/motion-audit/*", WEB | {"browser-viewer"}),
    ("frontend/tests/browser/*", WEB | {"browser-viewer"}),
    ("frontend/tests/browser-fixtures/*", WEB | {"browser-viewer"}),
    ("frontend/tests/e2e-real/harness/*", WEB | JOURNEYS | {"browser-harness"}),
    ("frontend/tests/e2e-real/helpers.ts", WEB | JOURNEYS | {"browser-harness"}),
    ("frontend/tests/e2e-real/workflows/*", WEB | JOURNEYS | {"browser-harness"}),
    ("frontend/tests/e2e-real/*", WEB | JOURNEYS),
    ("frontend/tests/e2e/_library.ts", WEB | JOURNEYS),
    ("frontend/tests/e2e/*", WEB),
    ("frontend/tests/performance/*", WEB),
    ("frontend/tests/repo/*", WEB),
    ("frontend/scripts/viewer-representation-pilot*", WEB | {"browser-viewer"}),
    ("frontend/scripts/*-assets.ts", WEB | JOURNEYS | {"browser-viewer"}),
    ("frontend/scripts/startup-preload.ts", WEB | JOURNEYS | {"browser-viewer"}),
    ("frontend/scripts/playwright-*", WEB | JOURNEYS),
    ("frontend/scripts/*", WEB),
    ("frontend/tools/*", WEB),
    ("frontend/src/*/__tests__/*", WEB),
    ("frontend/src/__tests__/*", WEB),
    ("frontend/packages/*/__tests__/*", WEB),
    ("frontend/src/*", WEB | JOURNEYS | {"browser-viewer"}),
    ("frontend/packages/*", WEB | JOURNEYS | {"browser-viewer"}),
    ("frontend/public/*", WEB | JOURNEYS | {"browser-viewer"}),
    ("frontend/*", WEB | JOURNEYS | {"browser-viewer", "browser-harness"}),
    ("backend/packages/printstash-core/tests/fixtures/*", BACKEND | {"printer-core"}),
    ("backend/packages/printstash-core/tests/*", REPOSITORY | {"printer-core"}),
    ("backend/packages/printstash-core/*", PYTHON),
    ("backend/packages/printstash-3mf/*", BACKEND | {"native-kernels"}),
    ("backend/rust/*", BACKEND | {"native-kernels"}),
    ("backend/benchmarks/mesh/rust-3mf-contract.json", NATIVE),
    ("backend/tests/*/test_*.py", REPOSITORY),
    ("backend/tests/repo/*", REPOSITORY),
    ("backend/tests/__init__.py", BACKEND | JOURNEYS | {"browser-harness"}),
    (
        "backend/tests/fixtures/openapi_contract.json",
        BACKEND | {"frontend", "frontend-tests"},
    ),
    ("backend/tests/fork_server.py", BACKEND | JOURNEYS | {"browser-harness"}),
    ("backend/tests/fakes/*", BACKEND | JOURNEYS | {"browser-harness"}),
    ("backend/tests/fixtures/*", BACKEND | JOURNEYS | {"printer-core"}),
    ("backend/tests/*", BACKEND | JOURNEYS),
    ("backend/pyproject.toml", PYTHON | {"frontend-tests"}),
    ("backend/uv.lock", PYTHON),
    ("backend/scripts/check_pyright.py", BACKEND | {"printer-core"}),
    ("backend/scripts/type_selection.py", BACKEND | {"printer-core"}),
    ("backend/app/core/config.py", NATIVE | {"frontend-tests", "browser-harness"}),
    ("backend/app/__init__.py", NATIVE),
    ("backend/app/core/*", NATIVE),
    ("backend/app/modules/__init__.py", NATIVE),
    ("backend/app/modules/media/*", NATIVE),
    ("backend/app/db/migrate.py", SERVER | {"browser-harness"}),
    ("backend/alembic/env.py", SERVER | {"browser-harness"}),
    ("backend/*", SERVER),
)
"""The map, first match first. What a test reads outside its own directory comes before
the directory. The native kernels follow what their parity check imports. A backend test
file also selects its suite, which `targets` adds.
"""


def suite_of(path: str) -> str | None:
    """The backend suite that collects a test file, or None when it is not one."""
    if not re.search(r"^backend/tests/.*/(test_[^/]*|[^/]*_test)\.py$", path):
        return None
    relative = path.removeprefix("backend/")
    for suite, paths in BACKEND_SUITES.items():
        for pattern in paths.split():
            if relative.startswith(f"{pattern}/") or (
                fnmatchcase(relative, pattern)
                and relative.count("/") == pattern.count("/")
            ):
                return suite
    return None


def rule_for(path: str) -> tuple[str, frozenset[str]] | None:
    """The first rule that matches a path."""
    return next((rule for rule in RULES if fnmatchcase(path, rule[0])), None)


def targets(path: str) -> frozenset[str]:
    """What one changed path selects."""
    rule = rule_for(path)
    if rule is None:
        return EVERYTHING
    if rule[0] != "backend/tests/*/test_*.py":
        return rule[1]
    suite = suite_of(path)
    return EVERYTHING if suite is None else rule[1] | {f"backend:{suite}"}


def select(paths: Iterable[str]) -> frozenset[str]:
    """What a change selects. A change without paths is not understood: run everything."""
    changed = list(paths)
    if not changed:
        return EVERYTHING
    return frozenset().union(*(targets(path) for path in changed)) | REPOSITORY


def workflow_tests_changed(paths: list[str]) -> bool:
    if not paths or not WORKFLOW_INPUTS.isdisjoint(paths):
        return True
    if any(
        path.startswith("backend/tests/")
        and path.endswith("/conftest.py")
        or path.startswith("frontend/")
        and "/vitest." in path
        for path in paths
    ):
        return True
    from first_test import workflow_pairs

    changed = set(paths)
    return any(row.owner in changed or row.test in changed for row in workflow_pairs())


def without_proven(selected: frozenset[str], proven: dict) -> frozenset[str]:
    """What is left to run. The repository checks never count as proven."""
    unknown = set(proven["targets"]) - EVERYTHING
    if unknown or (proven["targets"] and not proven["run"]):
        raise ValueError(f"unusable proof: {proven}")
    return selected - set(proven["targets"]) | REPOSITORY


def outputs(
    selected: frozenset[str], proven: dict | None = None, *, workflows: bool = True
) -> dict[str, str]:
    """The step outputs: the jobs to run, and the rows of the backend matrix."""
    jobs = [job for job in JOBS if job in selected or job == "backend"]
    rows = [{"suite": name} for name in BACKEND_SUITES if f"backend:{name}" in selected]
    return {
        "jobs": json.dumps(jobs),
        "backend": json.dumps(rows),
        "workflows": json.dumps(workflows),
        "proven": json.dumps(proven or {"run": None, "targets": []}),
    }


def backend_paths(backend: Path, suite: str) -> list[str]:
    targets = []
    for pattern in BACKEND_SUITES[suite].split():
        matched = sorted(glob(pattern, root_dir=backend))
        if not matched:
            raise ValueError(f"Empty test pattern in {suite}: {pattern}")
        targets.extend(matched)
    if not targets:
        raise ValueError(f"Empty backend suite: {suite}")
    return targets


def changed_paths(base: str) -> list[str]:
    """Both names of a renamed file, so what stops reading the old one is selected."""
    listed = subprocess.run(
        ["git", "diff", "--name-only", "--no-renames", "-z", base, "HEAD"],
        capture_output=True,
        check=True,
        text=True,
    )
    return [path for path in listed.stdout.split("\0") if path]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--event", help="the event that started the workflow")
    parser.add_argument("--into", help="the branch a pull request merges into")
    parser.add_argument("--base", help="the commit a pull request starts from")
    parser.add_argument("--proven", type=json.loads, help="what ci_proven.py wrote")
    parser.add_argument("--explain", nargs="+", metavar="PATH", help="paths to look up")
    parser.add_argument("--backend-paths", choices=BACKEND_SUITES)
    args = parser.parse_args()
    if args.backend_paths:
        try:
            paths = backend_paths(
                Path(__file__).resolve().parents[1] / "backend", args.backend_paths
            )
        except ValueError as exc:
            parser.error(str(exc))
        print(*paths, sep="\n")
        return 0
    workflows = True
    if args.explain:
        for path in args.explain:
            rule = rule_for(path)
            print(f"{path}: {rule[0] if rule else 'no rule, everything'}")
        selected = select(args.explain)
        workflows = workflow_tests_changed(args.explain)
    elif args.event == "pull_request":
        if not args.base or not args.into:
            parser.error("--into and --base are required for a pull request")
        changed = changed_paths(args.base)
        selected = select(changed) if args.into == "main" else EVERYTHING
        if args.into == "main":
            workflows = workflow_tests_changed(changed)
            if args.proven:
                selected = without_proven(selected, args.proven)
    elif args.event == "push" and args.proven:
        selected = without_proven(EVERYTHING, args.proven)
    elif args.event:
        selected = EVERYTHING
    else:
        parser.error("--event or --explain is required")

    accepted = args.event == "push" or (
        args.event == "pull_request" and args.into == "main"
    )
    values = outputs(selected, args.proven if accepted else None, workflows=workflows)
    print(f"Run mapped assertions: {workflows}")
    print(f"Runs: {', '.join(sorted(selected))}")
    print(f"Leaves out: {', '.join(sorted(EVERYTHING - selected)) or 'nothing'}")
    if destination := os.environ.get("GITHUB_OUTPUT"):
        with open(destination, "a", encoding="utf-8") as file:
            file.writelines(f"{name}={value}\n" for name, value in values.items())
    return 0


if __name__ == "__main__":
    sys.exit(main())
