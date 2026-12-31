"""The static checks run at the same time, and none of them can fail in silence.

`scripts/ci_checks.py` holds what used to be steps of several jobs. A check dropped from
its table, or a failure hidden behind another one, would leave the gate green over a
defect a reviewer trusts it to find.
"""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path
from types import ModuleType

import pytest
import yaml

from tests.paths import REPO_ROOT

SCRIPT = REPO_ROOT / "scripts/ci_checks.py"
BASE = "HEAD^1"


COMMENT_TOOLS = (
    "uv run --no-project --python 3.14"
    " --with-requirements scripts/comment-requirements.txt python"
)
EXPECTED = {
    "python": [
        f"{COMMENT_TOOLS} scripts/test_check_comments.py"
        f" && {COMMENT_TOOLS} scripts/check_comments.py --base 'HEAD^1'",
        f"{COMMENT_TOOLS} scripts/test_check_sizes.py"
        f" && {COMMENT_TOOLS} scripts/check_sizes.py --base 'HEAD^1'",
        f"{COMMENT_TOOLS} scripts/test_check_effects.py"
        f" && {COMMENT_TOOLS} scripts/check_effects.py --base 'HEAD^1'",
        "cd backend && uv run --locked python"
        " scripts/check_migrations.py --base 'HEAD^1'",
        "cd backend && uv run --locked python"
        " scripts/check_type_scope.py --base 'HEAD^1'",
        "cd backend && uv run --locked python scripts/architecture.py --base 'HEAD^1'",
        "cd backend && bash ../scripts/check_optional_dependencies.sh",
        "cd backend && uv run ruff check app/ tests/",
        "cd backend && uv run ruff format --check app/core app/db app/schemas"
        " packages/printstash-core/src",
        "cd backend && uv run deptry app/",
        "cd backend && uv run --locked python scripts/check_pyright.py",
        "cd backend && env UV_PROJECT_ENVIRONMENT=.venv-ty uv run --locked"
        " --extra dev --extra full --extra gpu python scripts/check_ty.py --required",
    ],
    "web": [
        "cd frontend && pnpm format:check",
        "cd frontend && pnpm exec oxlint --deny-warnings",
        "cd frontend && pnpm lint:types",
        "cd frontend && pnpm typecheck",
        "cd frontend && pnpm exec vite build && pnpm budget:startup",
    ],
}


def _load() -> ModuleType:
    spec = importlib.util.spec_from_file_location("ci_checks", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


checks = _load()


def _lines(group: str) -> list[str]:
    return [checks.command_line(check, BASE) for check in checks.GROUPS[group]]


def _check(name: str, *commands: str) -> object:
    return checks.Check(name, ".", commands)


class TestGroups:
    @pytest.mark.parametrize("group", ["python", "web"])
    def test_runs_exactly_the_checks_of_the_gate(self, group: str) -> None:
        assert _lines(group) == EXPECTED[group]

    @pytest.mark.parametrize(
        ("script", "parts"),
        [
            ("lint", ["oxlint --deny-warnings", "pnpm lint:types"]),
            ("build", ["pnpm run typecheck", "vite build"]),
        ],
    )
    def test_covers_all_a_split_package_script_runs(
        self, script: str, parts: list[str]
    ) -> None:
        package = json.loads((REPO_ROOT / "frontend/package.json").read_text())

        assert package["scripts"][script].split(" && ") == parts

    @pytest.mark.parametrize(
        ("job", "command"),
        [
            ("static-python", "python3 scripts/ci_checks.py python --base HEAD^1"),
            ("static-web", "python3 scripts/ci_checks.py web"),
        ],
    )
    def test_the_workflow_runs_each_group(self, job: str, command: str) -> None:
        workflow = yaml.safe_load(
            (REPO_ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8")
        )
        steps = workflow["jobs"][job]["steps"]

        assert steps[0]["with"]["fetch-depth"] == 2
        assert steps[-1]["run"] == command
        assert not any("continue-on-error" in step for step in steps)


class TestRunAll:
    def test_reports_every_failure(self, tmp_path: Path, capsys) -> None:
        planted = [
            _check("first", "echo broken-one; exit 3"),
            _check("fine", "true"),
            _check("second", "echo broken-two >&2; exit 4"),
        ]

        status = checks.exit_status(checks.run_all(planted, BASE, tmp_path))

        printed = capsys.readouterr().out
        assert status == 1
        assert "broken-one\nRepeat it: echo broken-one; exit 3" in printed
        assert "broken-two\nRepeat it: echo broken-two >&2; exit 4" in printed

    def test_prints_a_failure_before_a_slower_check_ends(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        printed = tmp_path / "printed"
        monkeypatch.setattr(checks, "announce", lambda result, base: printed.touch())
        slow = "timeout 20 bash -c 'until [ -e printed ]; do sleep 0.05; done'"

        results = checks.run_all(
            [_check("slow", slow), _check("broken", "exit 3")], BASE, tmp_path
        )

        assert [(result.check.name, result.status) for result in results] == [
            ("broken", 3),
            ("slow", 0),
        ]

    def test_passes_when_every_check_passes(self, tmp_path: Path) -> None:
        results = checks.run_all([_check("fine", "true")], BASE, tmp_path)

        assert checks.exit_status(results) == 0

    def test_stops_a_check_at_its_first_failed_command(self, tmp_path: Path) -> None:
        planted = _check("two steps", "exit 5", "touch reached")

        [result] = checks.run_all([planted], BASE, tmp_path)

        assert result.status == 5
        assert not (tmp_path / "reached").exists()

    def test_refuses_an_empty_group(self, tmp_path: Path) -> None:
        with pytest.raises(ValueError, match="no checks"):
            checks.run_all([], BASE, tmp_path)
