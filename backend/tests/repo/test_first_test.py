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
                "frontend/src/components/model-detail/use-model-edit.ts",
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
                "lost start reply",
                "backend/app/modules/printing/printer_jobs.py",
                "cd backend && ./scripts/test.sh fast tests/integration/api/v1/printers/test_dispatch_sequences.py -k test_dispatch_sequence -q",
            ),
            (
                "printer readiness",
                "backend/app/modules/printing/dispatch_readiness.py",
                "cd backend && ./scripts/test.sh fast tests/integration/modules/printing/test_dispatch_readiness.py -k test_http_refuses_a_busy_printer -q",
            ),
            (
                "bed release",
                "backend/app/modules/printing/fleet.py",
                "cd backend && ./scripts/test.sh fast tests/integration/modules/printing/fleet/test_operator_decision.py -k test_releases_the_gate_when_the_operator_says_the_machine_is_ready -q",
            ),
            (
                "notification delivery",
                "backend/app/modules/notifications/notifications.py",
                "cd backend && ./scripts/test.sh fast tests/integration/modules/notifications/test_notifications.py -k test_an_enqueued_event_is_delivered_once_its_transaction_commits -q",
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

    @pytest.mark.parametrize(
        ("query", "test"),
        [
            ("markdown document retry", "test_returns_the_document_it_already_created"),
            ("printer busy start", "test_http_refuses_a_busy_printer"),
            (
                "notification commit",
                "test_an_enqueued_event_is_delivered_once_its_transaction_commits",
            ),
        ],
    )
    def test_finds_the_assertion_by_its_outcome(self, query, test):
        result = lookup(REPO_ROOT, query)

        assert result.returncode == 0, result.stderr
        assert result.stdout.splitlines()[-1].endswith(f" -k {test} -q")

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
            ("lost reply", "Ambiguous"),
        ],
    )
    def test_refuses_uncertain_queries(self, query, error):
        result = lookup(REPO_ROOT, query)

        assert result.returncode == 2
        assert error in result.stderr
        assert not result.stdout

    @pytest.mark.parametrize(
        ("target", "symbol"),
        [
            ("missing.py", "example"),
            ("backend/tests/unit/example/test_missing.py", "example"),
            ("backend/tests/unit/example/test_stale.py", "example"),
            ("backend/tests/unit/example/test_current.py", "removed_owner"),
            ("../outside.py", "example"),
            ("broken(", "example"),
        ],
    )
    def test_rejects_broken_links(self, tmp_path, target, symbol):
        script = tmp_path / "scripts/first_test.py"
        script.parent.mkdir()
        script.write_bytes((REPO_ROOT / "scripts/first_test.py").read_bytes())
        owner = tmp_path / "backend/app/example.py"
        owner.parent.mkdir(parents=True)
        owner.write_text('"""Replaces removed_owner."""\ndef example(): pass')
        stale = tmp_path / "backend/tests/unit/example/test_stale.py"
        stale.parent.mkdir(parents=True)
        stale.write_text("def test_other(): pass")
        stale.with_name("test_current.py").write_text("def test_example(): pass")
        (tmp_path / "APP-MAP.md").write_text(
            "### First tests by workflow\n"
            f"- **Example** — [{symbol}](backend/app/example.py). "
            f"Start with [test_example]({target}).\n"
        )

        result = lookup(tmp_path, "example")

        assert result.returncode == 2
        assert "error:" in result.stderr
        if symbol == "removed_owner":
            assert "Missing owner removed_owner" in result.stderr
        assert not result.stdout
