"""List the functions with the most branches and the least testing.

    uv run python scripts/untested_complexity.py coverage.json --limit 30

``coverage.json`` is the report of a branch-coverage run, such as the
``backend-coverage-report`` artifact of a Deep CI run. Each function is scored
with the CRAP metric: its complexity, squared and scaled by how much of it no
test runs, plus its complexity. A long simple function scores low, and so does
a tangled one whose branches are all tried.

The list says where to look, not what is wrong. Read a function before writing a
test for it, and break it afterwards with ``mutate.py`` to see the test fail.
"""

import argparse
import ast
import json
import sys
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

BACKEND = Path(__file__).resolve().parents[1]
PRODUCTION = ("app/", "packages/")
BRANCHES = (
    ast.If,
    ast.For,
    ast.AsyncFor,
    ast.While,
    ast.ExceptHandler,
    ast.IfExp,
    ast.comprehension,
    ast.match_case,
)
type FunctionNode = ast.FunctionDef | ast.AsyncFunctionDef


@dataclass(frozen=True)
class Finding:
    location: str
    name: str
    complexity: int
    coverage: float

    @property
    def score(self) -> float:
        return self.complexity**2 * (1 - self.coverage) ** 3 + self.complexity


def complexity(function: FunctionNode) -> int:
    """Independent paths through *function*, without the functions inside it."""
    paths = 1
    pending = list(ast.iter_child_nodes(function))
    while pending:
        node = pending.pop()
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
            continue
        if isinstance(node, BRANCHES):
            paths += 1
        elif isinstance(node, ast.BoolOp):
            paths += len(node.values) - 1
        pending.extend(ast.iter_child_nodes(node))
    return paths


def functions(source: str) -> Iterator[tuple[str, FunctionNode]]:
    """Every function by the dotted name coverage gives it."""

    def walk(node: ast.AST, prefix: str) -> Iterator[tuple[str, FunctionNode]]:
        for child in ast.iter_child_nodes(node):
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                yield prefix + child.name, child
                yield from walk(child, f"{prefix}{child.name}.")
            elif isinstance(child, ast.ClassDef):
                yield from walk(child, f"{prefix}{child.name}.")
            else:
                yield from walk(child, prefix)

    return walk(ast.parse(source), "")


def rank(report: Mapping[str, Any], backend: Path = BACKEND) -> list[Finding]:
    """Score every measured function that the checkout still has, worst first."""
    findings = []
    for file, measured in report["files"].items():
        path = backend / file
        if not file.startswith(PRODUCTION) or not path.is_file():
            continue
        for name, function in functions(path.read_text()):
            summary = measured["functions"].get(name, {}).get("summary")
            if summary is None:
                continue
            total = summary["num_statements"] + summary["num_branches"]
            covered = summary["covered_lines"] + summary["covered_branches"]
            findings.append(
                Finding(
                    location=f"{file}:{function.lineno}",
                    name=name,
                    complexity=complexity(function),
                    coverage=covered / total if total else 1.0,
                )
            )
    return sorted(findings, key=lambda finding: finding.score, reverse=True)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("report", type=Path, help="a coverage.json with branches")
    parser.add_argument("--limit", type=int, default=30)
    options = parser.parse_args(argv)
    report = json.loads(options.report.read_text())
    if not report["meta"]["branch_coverage"]:
        print("the report has no branch coverage", file=sys.stderr)
        return 2
    for finding in rank(report)[: options.limit]:
        print(
            f"{finding.score:6.0f}  {finding.complexity:3d} paths  "
            f"{finding.coverage:4.0%} tested  {finding.location}  {finding.name}"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
