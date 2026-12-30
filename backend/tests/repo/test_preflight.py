"""The check before a push finds what CI would refuse, and skips what a change cannot break.

A check that `scripts/ci_checks.py` renames, or a rule file that moves, would leave the
preflight silently: it would pass while CI fails.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

from tests.paths import BACKEND_DIR, REPO_ROOT

sys.path.insert(0, str(REPO_ROOT / "scripts"))
try:
    import ci_checks
    import preflight
finally:
    sys.path.remove(str(REPO_ROOT / "scripts"))


def _names(*changed: str, types: bool = False) -> set[str]:
    return {check.name for check in preflight.plan([*changed], types=types)}


class TestPlan:
    def test_a_document_runs_the_rules_without_a_linter(self) -> None:
        names = _names("docs/README.md")

        assert "Repository rules" in names
        assert not names & {"Ruff", "Lint", "Frontend rules and edited tests"}

    def test_each_side_runs_its_own_checks(self) -> None:
        assert "Ruff" in _names("backend/app/main.py")
        assert "Lint" not in _names("backend/app/main.py")
        assert "Lint" in _names("frontend/src/main.tsx")
        assert "Ruff" not in _names("frontend/src/main.tsx")

    def test_edited_tests_run(self) -> None:
        backend, web = (
            "tests/unit/core/test_body_limit.py",
            "src/lib/__tests__/analytics-values.test.ts",
        )
        checks = preflight.plan([f"backend/{backend}", f"frontend/{web}"])
        commands = {check.name: check.commands[0] for check in checks}

        assert backend in commands["Edited backend tests"]
        assert web in commands["Frontend rules and edited tests"]

    def test_a_rule_waits_for_the_files_it_reads(self) -> None:
        def rules(*changed: str) -> str:
            [found] = [
                c for c in preflight.plan([*changed]) if c.name == "Repository rules"
            ]
            return found.commands[0]

        assert "test_first_test.py" in rules("APP-MAP.md")
        assert "test_first_test.py" not in rules("docs/README.md")
        assert "test_test_hygiene.py" in rules("backend/tests/unit/test_new.py")
        assert "test_test_hygiene.py" not in rules("backend/app/main.py")
        assert "test_forbidden_imports.py" in rules("backend/app/main.py")
        assert "test_forbidden_imports.py" not in rules("frontend/src/main.tsx")

    def test_type_checks_run_on_request(self) -> None:
        changed = ("backend/app/main.py", "frontend/src/main.tsx")
        every = {check.name for group in ci_checks.GROUPS.values() for check in group}

        assert not _names(*changed) & preflight.SLOW
        assert _names(*changed, types=True) >= every


class TestDeclarations:
    def test_the_slow_checks_exist(self) -> None:
        every = {check.name for group in ci_checks.GROUPS.values() for check in group}

        assert preflight.SLOW <= every

    @pytest.mark.parametrize(
        ("root", "rules"),
        [
            (
                BACKEND_DIR,
                [
                    *preflight.RULES,
                    *preflight.PYTHON_RULES,
                    *preflight.TEST_RULES,
                    *preflight.MAP_RULES,
                ],
            ),
            (REPO_ROOT / "frontend", preflight.FRONTEND_RULES),
        ],
        ids=["backend", "frontend"],
    )
    def test_the_rules_exist(self, root: Path, rules: tuple[str, ...]) -> None:
        assert [
            path for path in rules if not (root / path.partition("::")[0]).is_file()
        ] == []


class Push:
    """A push from a linked checkout, where Git names the repository to its hooks."""

    def __init__(self, root: Path) -> None:
        self.remote, self.main, self.checkout = (
            root / name for name in ("remote", "main", "checkout")
        )
        subprocess.run(["git", "init", "-q", "--bare", self.remote], check=True)
        subprocess.run(["git", "init", "-q", "-b", "main", self.main], check=True)
        self._git(self.main, "commit", "-q", "--allow-empty", "-m", "x")
        self._git(self.main, "worktree", "add", "-q", "-b", "work", str(self.checkout))
        (self.checkout / "scripts").mkdir()

    def run(self, preflight: str) -> int:
        (self.checkout / "scripts/preflight.py").write_text(preflight)
        hooks = f"core.hooksPath={REPO_ROOT / '.githooks'}"
        command = ("-c", hooks, "push", "-q", str(self.remote), "work")
        return self._git(self.checkout, *command, check=False).returncode

    def pushed(self) -> str:
        return self._git(self.remote, "branch").stdout

    def setting(self, name: str) -> str:
        return self._git(self.main, "config", name).stdout.strip()

    @staticmethod
    def _git(directory: Path, *arguments: str, check: bool = True):
        identity = ("-c", "user.name=a", "-c", "user.email=a@example.com")
        return subprocess.run(
            ["git", "-C", directory, *identity, *arguments],
            check=check,
            capture_output=True,
            text=True,
        )


@pytest.fixture
def push(tmp_path: Path) -> Push:
    return Push(tmp_path)


class TestHook:
    def test_a_push_stops_at_a_failed_preflight(self, push: Push) -> None:
        assert push.run("raise SystemExit(3)\n") != 0
        assert push.pushed() == ""

    def test_a_push_continues_after_a_green_preflight(self, push: Push) -> None:
        assert push.run("") == 0
        assert "work" in push.pushed()

    def test_a_repository_the_checks_create_is_not_the_one_pushed(
        self, push: Push, tmp_path: Path
    ) -> None:
        """Git names its repository to a hook, and a test then turned that one bare."""
        made = tmp_path / "made"
        made.mkdir()

        push.run(
            f"import subprocess\nsubprocess.run(['git', 'init', '-q'], cwd={str(made)!r})\n"
        )

        assert push.setting("core.bare") == "false"
        assert (made / ".git/HEAD").is_file()
