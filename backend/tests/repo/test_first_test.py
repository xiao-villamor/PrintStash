"""The workflow map must lead to a runnable first assertion without executing it."""

import subprocess
import sys
import tomllib

import pytest

from tests.paths import REPO_ROOT


class TestMiseTasks:
    @pytest.mark.parametrize(
        "task,expected",
        [
            (
                "lint",
                [
                    "backend uv run ruff check .",
                    "backend uv run ruff format --check .",
                    "frontend pnpm lint",
                    "frontend pnpm format:check",
                ],
            ),
            (
                "lint:fix",
                [
                    "backend uv run ruff check --fix .",
                    "backend uv run ruff format .",
                    "frontend pnpm lint:fix",
                    "frontend pnpm format",
                ],
            ),
            ("test", ["backend uv run pytest", "frontend pnpm test:e2e"]),
        ],
    )
    def test_runs_each_command_from_its_project(self, tmp_path, task, expected):
        tasks = tomllib.loads((REPO_ROOT / ".mise.toml").read_text())["tasks"]
        (tmp_path / "backend").mkdir()
        (tmp_path / "frontend").mkdir()
        stubs = """
        uv() { echo "${PWD##*/} uv $*"; }
        pnpm() { echo "${PWD##*/} pnpm $*"; }
        """

        result = subprocess.run(
            ["/bin/sh", "-ec", stubs + tasks[task]["run"]],
            cwd=tmp_path,
            env={"PATH": ""},
            capture_output=True,
            text=True,
        )

        assert result.returncode == 0, result.stderr
        assert result.stdout.splitlines() == expected


class TestMiseEnvironment:
    def test_a_caller_value_wins_over_the_development_default(self):
        environment = tomllib.loads((REPO_ROOT / ".mise.toml").read_text())["env"]

        fixed = {
            name: value
            for name, value in environment.items()
            if not value.startswith(f"{{{{ get_env(name='{name}', default=")
        }

        assert fixed == {}


def lookup(root, *query):
    return subprocess.run(
        [sys.executable, root / "scripts/first_test.py", *query],
        cwd=root.parent,
        text=True,
        capture_output=True,
        env={"PATH": ""},
    )


class TestFirstTest:
    @pytest.mark.parametrize(
        "query,owner,command",
        [
            (
                "Library collection filter",
                "backend/app/modules/library/model_views/browse.py",
                "cd backend && ./scripts/test.sh fast tests/integration/api/v1/models/test_browse.py -k test_filters_collection_before_pagination -q",
            ),
            (
                "storage quota",
                "backend/app/modules/storage/capacity_policy.py",
                "cd backend && ./scripts/test.sh fast tests/unit/modules/storage/test_capacity_policy.py -k test_allows_exact_remaining_capacity -q",
            ),
            (
                "model detail edit unconfirmed",
                "frontend/src/components/model-detail/index.tsx",
                "cd frontend && pnpm exec vitest run src/components/model-detail/__tests__/index.test.tsx -t 'keeps an unconfirmed draft blocked when review fails'",
            ),
            (
                "shared last-collection vaultHref",
                "frontend/packages/domain/src/last-collection.ts",
                "cd frontend/packages/domain && pnpm exec vitest run src/__tests__/last-collection.test.ts -t vaultHref",
            ),
            (
                "printer sendToPrinter contract",
                "frontend/src/lib/api/printers.ts",
                "cd frontend && pnpm exec vitest run src/lib/api/__tests__/printers.test.ts -t 'sends a library file'",
            ),
            (
                "backend/app/modules/library/document_creation.py",
                "backend/app/modules/library/document_creation.py",
                "cd backend && ./scripts/test.sh fast tests/integration/api/v1/test_documents.py -k test_returns_the_document_it_already_created -q",
            ),
        ],
    )
    def test_prints_the_scoped_command(self, query, owner, command):
        result = lookup(REPO_ROOT, *query.split())

        assert result.returncode == 0, result.stderr
        heading, run = result.stdout.splitlines()
        assert owner in heading
        assert run == command

    def test_narrows_a_filename_by_action(self):
        result = lookup(REPO_ROOT, "document_creation.py lost reply")

        assert result.returncode == 0, result.stderr
        assert "-k test_returns_the_document_it_already_created" in result.stdout

    @pytest.mark.parametrize(
        "query,error",
        [
            ("", "No matching"),
            ("unknown action", "No matching"),
            ("missing/document_creation.py", "No matching"),
            ("library", "Ambiguous"),
        ],
    )
    def test_refuses_uncertain_queries(self, query, error):
        result = lookup(REPO_ROOT, query)

        assert result.returncode == 2
        assert error in result.stderr
        assert not result.stdout

    @pytest.mark.parametrize(
        "target",
        [
            "missing.py",
            "backend/tests/unit/example/test_missing.py",
            "backend/tests/unit/example/test_stale.py",
            "../outside.py",
            "broken(",
        ],
    )
    def test_rejects_broken_links(self, tmp_path, target):
        script = tmp_path / "scripts/first_test.py"
        script.parent.mkdir()
        script.write_bytes((REPO_ROOT / "scripts/first_test.py").read_bytes())
        owner = tmp_path / "backend/app/example.py"
        owner.parent.mkdir(parents=True)
        owner.write_text("def example(): pass")
        stale = tmp_path / "backend/tests/unit/example/test_stale.py"
        stale.parent.mkdir(parents=True)
        stale.write_text("def test_other(): pass")
        (tmp_path / "APP-MAP.md").write_text(
            "### First tests by workflow\n"
            "- **Example** — [example](backend/app/example.py). "
            f"Start with [test_example]({target}).\n"
        )

        result = lookup(tmp_path, "example")

        assert result.returncode == 2
        assert "error:" in result.stderr
        assert not result.stdout
