"""Run Pyright over a project and fail when it did not check what it was told to.

    uv run --locked python scripts/check_pyright.py
    .venv/bin/python ../../scripts/check_pyright.py --config pyproject.toml

Pyright exits 0 when an include path does not exist, when a setting is unknown
and when a mode is misspelled; it only prints a message. Any message about the
configuration fails here, and so does an analysis of fewer files than the
registry selects. Run it from the project's own directory and environment.
"""

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path

from type_selection import SelectionError, configured_entries, select


def pyright(*arguments: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "pyright", *arguments],
        env={**os.environ, "PYRIGHT_PYTHON_IGNORE_WARNINGS": "1"},
        capture_output=True,
        text=True,
    )


def describe(diagnostic: dict) -> str:
    start = diagnostic["range"]["start"]
    location = f"{diagnostic['file']}:{start['line'] + 1}:{start['character'] + 1}"
    rule = f" ({diagnostic['rule']})" if "rule" in diagnostic else ""
    return f"{location} - {diagnostic['severity']}: {diagnostic['message']}{rule}"


def main() -> None:
    parser = argparse.ArgumentParser(description="Run Pyright over its registry.")
    parser.add_argument("--config", type=Path, default=Path("pyrightconfig.json"))
    config = parser.parse_args().config
    try:
        files = select(configured_entries(config))
    except (OSError, SelectionError) as error:
        parser.error(str(error))

    installed = pyright("--version")
    if installed.returncode:
        parser.error(installed.stderr.strip())
    result = pyright("--project", str(config), "--outputjson")
    if result.stderr.strip():
        parser.error(result.stderr.strip())
    try:
        report = json.loads(result.stdout)
    except ValueError:
        parser.error(f"Pyright returned no report:\n{result.stdout.strip()}")

    for diagnostic in report["generalDiagnostics"]:
        print(describe(diagnostic))
    summary = report["summary"]
    print(
        f"{summary['errorCount']} errors, {summary['warningCount']} warnings"
        f" in {summary['filesAnalyzed']} files"
    )
    if summary["filesAnalyzed"] != len(files):
        parser.error(
            f"{config} selects {len(files)} files, Pyright analyzed"
            f" {summary['filesAnalyzed']}"
        )
    sys.exit(result.returncode)


if __name__ == "__main__":
    main()
