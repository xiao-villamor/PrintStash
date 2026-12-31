"""Reject changes to Alembic revisions already committed at the base."""

import argparse
import os
import subprocess
import sys


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base", required=True, help="Base commit, e.g. HEAD^1")
    base = parser.parse_args().base
    try:
        commit = subprocess.check_output(
            ["git", "rev-parse", "--verify", "--end-of-options", f"{base}^{{commit}}"],
            text=True,
        ).strip()
    except subprocess.CalledProcessError:
        parser.error(
            f"Cannot resolve --base {base!r} as a commit. "
            "Check the revision or fetch more history for a shallow checkout."
        )

    try:
        changes = subprocess.check_output(
            [
                "git",
                "diff",
                "--no-relative",
                "--no-renames",
                "--diff-filter=a",
                "--name-only",
                "-z",
                commit,
                "HEAD",
                "--",
                ":(top)backend/alembic/versions/",
            ]
        )
    except subprocess.CalledProcessError:
        parser.error(
            f"Cannot compare --base {base!r} with HEAD. Check the checkout history."
        )

    if not changes:
        return 0

    print(
        "Restore the original migration paths and contents. Add a new revision instead:",
        file=sys.stderr,
    )
    for path in changes.rstrip(b"\0").split(b"\0"):
        print(f"  {os.fsdecode(path)!r}", file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
