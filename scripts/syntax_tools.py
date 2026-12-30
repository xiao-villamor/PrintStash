"""Run a script that parses source with the parsers it needs.

Importing this module from `scripts/check_*.py` starts the script again through `uv` when the
interpreter lacks `tree_sitter`, so a plain `python3 scripts/check_comments.py` works.
"""

import importlib.util
import os
import sys
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent
STARTED = "PRINTSTASH_SYNTAX_TOOLS"
RUNNER = ("uv", "run", "--no-project", "--python", "3.14", "--with-requirements")


def missing() -> bool:
    return importlib.util.find_spec("tree_sitter") is None


def start_again(arguments: list[str]) -> None:
    os.environ[STARTED] = "1"
    requirements = str(SCRIPTS / "comment-requirements.txt")
    os.execvp(RUNNER[0], [*RUNNER, requirements, "python", *arguments])


if (
    missing()
    and STARTED not in os.environ
    and Path(sys.argv[0]).resolve().parent == SCRIPTS
):
    start_again(sys.argv)
