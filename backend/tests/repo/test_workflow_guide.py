"""An agent follows the guide of `verify-workflow` word by word.

A name that no longer exists stops it, so every command, path, symbol, evidence key and
label in the guide must be found where the guide says it is. The guide names files of the
whole repository, and this suite is the one that every change runs.

In the guide, code in the text of a link is a symbol of the linked file. Other code is a
command, or appears in the workflow, the harness or a file that the page links to. In a
reference, bold is a label of the application.
"""

from __future__ import annotations

import json
import re
from functools import cache
from pathlib import Path

import pytest

from tests.paths import BACKEND_DIR, REPO_ROOT

FRONTEND = REPO_ROOT / "frontend"
SKILL = REPO_ROOT / ".agents/skills/verify-workflow"
REFERENCES = SKILL / "references"
WORKFLOWS = FRONTEND / "tests/e2e-real/workflows"
HARNESS = FRONTEND / "tests/e2e-real/harness"

BINARIES = {"playwright": "@playwright/test"}
"""The package that installs each command `pnpm exec` runs."""

LINK = re.compile(r"\[((?:[^\]`]|`[^`]*`)+)\]\(([^)\s]+)\)")
CODE = re.compile(r"`([^`]+)`")
FENCE = re.compile(r"^ *```bash\n([\s\S]*?)^ *```$", re.MULTILINE)
PLACEHOLDER = "<workflow>"


@cache
def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def _names(directory: Path, suffix: str) -> list[str]:
    return sorted(
        file.name.removesuffix(suffix) for file in directory.glob(f"*{suffix}")
    )


def _manifest() -> dict:
    return json.loads(_read(FRONTEND / "package.json"))


def _headings(markdown: str) -> set[str]:
    return {
        re.sub(r"[^\w\- ]", "", heading.lower(), flags=re.ASCII).replace(" ", "-")
        for heading in re.findall(r"^#+ (.+)$", markdown, re.MULTILINE)
    }


def _holds(source: str, symbol: str) -> bool:
    return bool(re.search(rf"(?<!\w){re.escape(symbol)}(?!\w)", source, re.ASCII))


def _linked(page: Path, target: str) -> Path:
    return (page.parent / target.split("#")[0]).resolve()


def _link_problems(page: Path, text: str, target: str) -> list[str]:
    file, anchor = _linked(page, target), target.partition("#")[2]
    if not file.exists():
        return [f"no file {target}"]
    source = _read(file)
    if anchor and anchor not in _headings(source):
        return [f"no heading {target}"]
    return [
        f"no {symbol} in {target}"
        for symbol in CODE.findall(text)
        if not _holds(source, symbol)
    ]


def _harness_problems(words: list[str]) -> list[str]:
    command, workflow = words[0], words[2] if len(words) > 2 else None
    if f'command === "{command}"' not in _read(HARNESS / "cli.ts"):
        return [f"no harness command {command}"]
    known = [PLACEHOLDER, *_names(WORKFLOWS, ".spec.ts")]
    if command == "act" and workflow not in known:
        return [f"no workflow {workflow}"]
    return []


def _test_problems(words: list[str]) -> list[str]:
    files = [word for word in words if word.startswith("tests/")]
    if not files:
        return ["a test command without a path"]
    chosen = [words[words.index("-k") + 1]] if "-k" in words else []
    problems = []
    for word in files:
        path, *groups = word.split("::")
        if not (BACKEND_DIR / path).exists():
            problems.append(f"no test file {path}")
            continue
        problems += [
            f"no test {name} in {path}"
            for name in [*groups, *chosen]
            if not re.search(rf"(?:class|def) {name}\b", _read(BACKEND_DIR / path))
        ]
    return problems


def _command_problems(line: str) -> list[str] | None:
    """What is wrong with a command, or None when the text is no command."""
    program, *words = line.split()
    if line.startswith("cd backend && ./scripts/test.sh "):
        return _test_problems(words)
    if program != "pnpm":
        return None
    script, *rest = words
    if script == "harness":
        return _harness_problems(rest)
    manifest = _manifest()
    if script == "exec":
        installed = {**manifest["dependencies"], **manifest["devDependencies"]}
        return [] if BINARIES.get(rest[0]) in installed else [f"no {rest[0]}"]
    return [] if script in manifest["scripts"] else [f"no script {script}"]


def _vocabulary(page: Path, markdown: str) -> str:
    """The text where the names that a page does not link must appear."""
    linked = [_linked(page, target) for _, target in LINK.findall(markdown)]
    own = [
        file
        for directory in (WORKFLOWS, HARNESS)
        for file in sorted(directory.iterdir())
        if not file.name.endswith(".spec.ts") or file.name == f"{page.stem}.spec.ts"
    ]
    return "\n".join(_read(file) for file in [*linked, *own] if file.exists())


def _named_problems(code: str, known: str) -> list[str]:
    if code in {PLACEHOLDER, "pnpm"}:
        return []
    if re.fullmatch(r"[0-9]{2}", code):
        steps = len(re.findall(r"workflow\.(?:step|signIn)\(", known))
        return [] if int(code) <= steps else [f"no screenshot {code}"]
    problems = _command_problems(code)
    if problems is not None:
        return problems
    return [] if re.sub(r"^\.\./|….*$", "", code) in known else [f"no {code}"]


def _problems(page: Path, markdown: str) -> list[str]:
    problems = [
        problem
        for text, target in LINK.findall(markdown)
        for problem in _link_problems(page, text, target)
    ]
    for body in FENCE.findall(markdown):
        for line in body.strip().split("\n"):
            found = _command_problems(line.strip())
            problems += (
                [f"not a command that this test knows: {line}"]
                if found is None
                else found
            )
    prose = LINK.sub("", FENCE.sub("", markdown))
    known = _vocabulary(page, markdown)
    for code in CODE.findall(prose):
        problems += _named_problems(code, known)
    if page.parent == REFERENCES:
        labels = json.loads(_read(FRONTEND / "src/locales/en.json")).values()
        problems += [
            f"no label {label} in the application"
            for label in re.findall(r"\*\*([^*]+)\*\*", prose)
            if label not in labels
        ]
    return problems


class TestWorkflowGuide:
    def test_has_one_reference_for_each_workflow(self) -> None:
        assert _names(REFERENCES, ".md") == _names(WORKFLOWS, ".spec.ts")

    @pytest.mark.parametrize(
        "page",
        [SKILL / "SKILL.md", *sorted(REFERENCES.glob("*.md"))],
        ids=lambda page: page.stem,
    )
    def test_names_nothing_that_no_longer_exists(self, page: Path) -> None:
        assert _problems(page, _read(page)) == []

    @pytest.mark.parametrize(
        ("markdown", "problem"),
        [
            pytest.param(
                "[code](../../../../frontend/src/gone.ts)", "no file", id="file"
            ),
            pytest.param(
                "[map](../../../../APP-MAP.md#gone)", "no heading", id="heading"
            ),
            pytest.param(
                "[`goneSymbol`](../../../../frontend/src/lib/api/fleet.ts)",
                "no goneSymbol",
                id="symbol",
            ),
            pytest.param("`pnpm gone`", "no script gone", id="script"),
            pytest.param("`pnpm exec gone`", "no gone", id="binary"),
            pytest.param(
                "`pnpm harness gone x`", "no harness command gone", id="harness-command"
            ),
            pytest.param(
                "```bash\npnpm harness act home gone out\n```",
                "no workflow gone",
                id="workflow",
            ),
            pytest.param(
                "```bash\ngone now\n```", "not a command", id="unknown-command"
            ),
            pytest.param(
                "`cd backend && ./scripts/test.sh fast tests/gone.py`",
                "no test file",
                id="test-file",
            ),
            pytest.param(
                "`cd backend && ./scripts/test.sh fast tests/e2e/test_backup.py::TestGone`",
                "no test TestGone",
                id="test",
            ),
            pytest.param(
                "`gone after the move`", "no gone after the move", id="evidence-key"
            ),
            pytest.param("`42`", "no screenshot 42", id="screenshot"),
            pytest.param("**Gone label**", "no label Gone label", id="label"),
        ],
    )
    def test_reports_what_is_gone(self, markdown: str, problem: str) -> None:
        [found] = _problems(REFERENCES / "organise.md", f"{markdown}\n")

        assert problem in found
