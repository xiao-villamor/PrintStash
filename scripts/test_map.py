"""Download which backend tests run which code, as the last run on `main` recorded it.

    python3 scripts/test_map.py
    cd backend && uv sync --locked --extra dev --extra full
    ./scripts/test.sh affected tests/unit tests/integration -q

The `affected` lane selects tests by the code they executed last time, and without a record
the first run is the complete suite. The workflow **Test map** records it on `main` once a
day. A test the record does not know runs, and so does every test when the installed
packages differ from the ones of the record, which are those of both extras.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = "test-map.yml"
ARTIFACT = "test-map"
RECORD = ".testmondata"


def _gh(*arguments: str) -> str:
    return subprocess.run(
        ["gh", *arguments], cwd=ROOT, check=True, capture_output=True, text=True
    ).stdout


def latest_run() -> str | None:
    fields = ("--json", "databaseId", "--limit", "1", "--status", "success")
    runs = json.loads(
        _gh("run", "list", "--workflow", WORKFLOW, "--branch", "main", *fields)
    )
    return str(runs[0]["databaseId"]) if runs else None


def fetch(backend: Path = ROOT / "backend") -> bool:
    """Replace the record of a checkout. False when there is none to download."""
    run = latest_run()
    if run is None:
        return False
    with tempfile.TemporaryDirectory(dir=backend) as directory:
        _gh("run", "download", run, "--name", ARTIFACT, "--dir", directory)
        for leftover in (f"{RECORD}-wal", f"{RECORD}-shm"):
            (backend / leftover).unlink(missing_ok=True)
        shutil.move(Path(directory) / RECORD, backend / RECORD)
    return True


def main() -> int:
    try:
        found = fetch()
    except FileNotFoundError:
        print("The GitHub CLI (gh) is not installed.", file=sys.stderr)
        return 1
    except subprocess.CalledProcessError as error:
        print(error.stderr.strip(), file=sys.stderr)
        return 1
    if not found:
        print("No run on main has recorded a test map yet.", file=sys.stderr)
        return 1
    print("It selects with the packages of: uv sync --locked --extra dev --extra full")
    print("Now run: ./scripts/test.sh affected tests/unit tests/integration -q")
    return 0


if __name__ == "__main__":
    sys.exit(main())
