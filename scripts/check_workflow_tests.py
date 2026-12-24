"""Run the initial assertions in APP-MAP and verify each runner's evidence."""

import json
import re
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET
from collections import defaultdict
from pathlib import Path

from first_test import ROOT, WorkflowTest, workflow_pairs, workflow_test


def pytest_passes(targets: list[WorkflowTest], report: Path) -> set[WorkflowTest]:
    nodes = [f"{item.path}::{item.selector}" for item in targets]
    subprocess.run(
        ["./scripts/test.sh", "fast", *nodes, "-q", "-n", "0", f"--junitxml={report}"],
        cwd=ROOT / "backend",
        check=True,
    )
    passed = {
        (case.attrib["classname"], case.attrib["name"].partition("[")[0])
        for case in ET.parse(report).iter("testcase")
        if not any(child.tag in {"failure", "error", "skipped"} for child in case)
    }
    matches = set()
    for target in targets:
        group, _, name = target.selector.rpartition("::")
        module = target.path.removesuffix(".py").replace("/", ".")
        if (f"{module}.{group}" if group else module, name) in passed:
            matches.add(target)
    return matches


def vitest_passes(targets: list[WorkflowTest], report: Path) -> set[WorkflowTest]:
    root = ROOT / targets[0].project
    files = dict.fromkeys(item.path for item in targets)
    pattern = "|".join(re.escape(item.selector) for item in targets)
    runner = (
        ["node", "scripts/vitest-compact.mjs"]
        if targets[0].project == "frontend"
        else ["vitest", "run"]
    )
    subprocess.run(
        [
            "pnpm",
            "exec",
            *runner,
            *files,
            "-t",
            pattern,
            "--maxWorkers=1",
            "--reporter=dot",
            "--reporter=json",
            f"--outputFile.json={report}",
        ],
        cwd=root,
        check=True,
    )
    passed = set()
    for suite in json.loads(report.read_text())["testResults"]:
        file = Path(suite["name"])
        for case in suite["assertionResults"]:
            if case["status"] == "passed":
                passed.add((file, case["title"], False))
                passed.update((file, title, True) for title in case["ancestorTitles"])
    return {t for t in targets if (root / t.path, t.selector, t.suite) in passed}


def verify() -> int:
    workflows = {}
    groups = defaultdict(list)
    for action, symbol, owner, name, test in workflow_pairs():
        if action in workflows:
            raise ValueError(f"Duplicate workflow: {action}")
        target = workflow_test(symbol, owner, name, test)
        workflows[action] = target
        groups[target.project].append(target)
    if not workflows:
        raise ValueError("No workflows in APP-MAP.md")

    passed = set()
    with tempfile.TemporaryDirectory() as directory:
        for index, (project, targets) in enumerate(groups.items()):
            report = Path(directory) / f"results-{index}"
            run = pytest_passes if project == "backend" else vitest_passes
            passed.update(run(targets, report))
    missing = {name: t for name, t in workflows.items() if t not in passed}
    for name, item in missing.items():
        print(f"Missing pass for {name}: {item.command()}", file=sys.stderr)
    if missing:
        return 1
    print(f"{len(workflows)} workflows passed")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(verify())
    except subprocess.CalledProcessError as error:
        sys.exit(error.returncode)
    except (OSError, ValueError, ET.ParseError, KeyError) as error:
        print(f"Cannot verify APP-MAP.md: {error}", file=sys.stderr)
        sys.exit(2)
