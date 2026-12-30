"""Make a checkout for one task that is ready to run tests in.

    python3 scripts/worktree.py fix/123-spool-weight
    python3 scripts/worktree.py feat/x --base feat/y --path ../PrintStash-x

It adds a Git worktree beside the main one on a new branch from `origin/main`, installs the
backend and the frontend side by side, and generates the routes the type checks read. It
also creates `reports/tmp` for temporary files, downloads the test map of `main` when there
is one, and declares the hook of `scripts/agent_hooks/` in the ignored local settings of
Claude Code. If something fails, the checkout stays as it is, so the step can be repeated.
"""

from __future__ import annotations

import argparse
import json
import re
import shlex
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

INSTALLS = (
    ("backend", "uv sync --locked --extra dev --extra full"),
    ("frontend", "pnpm install --frozen-lockfile && pnpm exec tsr generate"),
)


def slug(branch: str) -> str:
    """The last part of a branch name, safe as part of a directory name."""
    name = re.sub(r"[^A-Za-z0-9._-]+", "-", branch.rpartition("/")[2]).strip("-.")
    if not name:
        raise ValueError(f"no directory name in {branch!r}")
    return name


def main_checkout() -> Path:
    shared = subprocess.run(
        ["git", "rev-parse", "--path-format=absolute", "--git-common-dir"],
        cwd=ROOT,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()
    return Path(shared).parent


def install(checkout: Path) -> list[str]:
    """Run every install at once and return the ones that failed."""
    running = [
        (
            directory,
            command,
            subprocess.Popen(
                ["bash", "-c", command],
                cwd=checkout / directory,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
            ),
        )
        for directory, command in INSTALLS
    ]
    failed = []
    for directory, command, process in running:
        output, _ = process.communicate()
        if process.returncode:
            print(output.rstrip(), file=sys.stderr)
            failed.append(f"cd {checkout / directory} && {command}")
    return failed


def declare_hook(checkout: Path) -> None:
    """Add the hook to the local settings, unless the checkout already has some.

    A branch without the script allows every command. Python would exit with 2, which
    Claude Code reads as a refusal.
    """
    settings = checkout / ".claude" / "settings.local.json"
    if settings.exists():
        return
    script = shlex.quote(str(checkout / "scripts" / "agent_hooks" / "refuse_sleep.py"))
    command = f"[ ! -f {script} ] || python3 {script}"
    hook = {"type": "command", "command": command, "timeout": 10}
    declared = {"hooks": {"PreToolUse": [{"matcher": "Bash", "hooks": [hook]}]}}
    settings.parent.mkdir(exist_ok=True)
    settings.write_text(json.dumps(declared, indent=2) + "\n", encoding="utf-8")


def main() -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("branch", help="the new branch, such as fix/123-spool-weight")
    parser.add_argument("--base", default="origin/main", help="where the branch starts")
    parser.add_argument("--path", type=Path, help="where the checkout goes")
    arguments = parser.parse_args()
    started = time.monotonic()
    main = main_checkout()
    checkout = (
        arguments.path or main.with_name(f"{main.name}-{slug(arguments.branch)}")
    ).resolve()
    if checkout.exists():
        parser.error(f"{checkout} already exists")
    if arguments.base.startswith("origin/"):
        subprocess.run(["git", "fetch", "--quiet", "origin"], cwd=main, check=True)
    added = subprocess.run(
        ["git", "worktree", "add", "--quiet", "--no-track", "-b", arguments.branch]
        + [str(checkout), arguments.base],
        cwd=main,
    )
    if added.returncode:
        return added.returncode
    scratch = checkout / "reports" / "tmp"
    scratch.mkdir(parents=True, exist_ok=True)
    declare_hook(checkout)
    failed = install(checkout)
    mapped = subprocess.run(
        [sys.executable, "scripts/test_map.py"], cwd=checkout, capture_output=True
    )
    if mapped.returncode:
        print("No test map: the first `affected` run will be the complete suite.")
    for command in failed:
        print(f"Repeat what failed: {command}", file=sys.stderr)
    print(f"Ready in {time.monotonic() - started:.0f} s. Start with:")
    print(
        f"cd {shlex.quote(str(checkout))} && export TMPDIR={shlex.quote(str(scratch))}"
    )
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
