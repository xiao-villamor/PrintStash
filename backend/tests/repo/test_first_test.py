"""The workflow map must lead to a runnable first assertion without executing it."""

import ast
import json
import re
import runpy
import shlex
import subprocess
import sys
import tomllib
from pathlib import Path

import pytest

from tests.paths import REPO_ROOT


class TestMiseTasks:
    @pytest.mark.parametrize(
        "task,expected",
        [
            (
                "install",
                [
                    "frontend pnpm install",
                    "backend uv sync --all-extras",
                    "frontend pnpm exec playwright install chromium",
                ],
            ),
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

    def test_stops_install_after_a_failed_step(self, tmp_path):
        body = tomllib.loads((REPO_ROOT / ".mise.toml").read_text())["tasks"][
            "install"
        ]["run"]
        (tmp_path / "backend").mkdir()
        (tmp_path / "frontend").mkdir()
        stubs = """
        uv() { return 17; }
        pnpm() { echo "$*"; }
        """

        result = subprocess.run(
            ["/bin/sh", "-c", stubs + body],
            cwd=tmp_path,
            env={"PATH": ""},
            capture_output=True,
            text=True,
        )

        assert result.returncode == 17
        assert result.stdout.splitlines() == ["install"]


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


def workflow_lines(markdown):
    body = markdown.split("### First tests by workflow", 1)[1]
    section = re.split(r"(?m)^ {0,3}#{1,3}(?=\s|$)", body, maxsplit=1)[0]
    rows = [
        line
        for line in re.sub(r"(?<=Start)\s+with\s+", " with ", section).splitlines()
        if "start with [" in " ".join(line.lower().split())
    ]
    assert len(rows) == " ".join(section.lower().split()).count("start with [")
    return rows


def workflow_rows():
    rows = workflow_lines((REPO_ROOT / "APP-MAP.md").read_text())
    assert len(rows) >= 50
    return [
        pytest.param(line, id=line.partition("**")[2].partition("**")[0] or line)
        for line in rows
    ]


class TestFirstTest:
    @pytest.mark.parametrize(
        "query,assertion",
        [
            ("printer_files.py", "test_refuses_unconfirmed_provider_inventory"),
            ("sync_printer_files", "test_refuses_unconfirmed_provider_inventory"),
            ("delete_file_on_printer", "test_rejects_a_recycled_file_selection"),
            ("require_deletion_tag", "test_rejects_a_recycled_file_selection"),
            ("PrusaLinkClient", "test_deletion_is_bound_to_the_listed_storage"),
            ("prusalink.py", "test_deletion_is_bound_to_the_listed_storage"),
            ("fences.py", "test_consumes_only_the_latest_read"),
            ("consume_read", "test_consumes_only_the_latest_read"),
            (
                "remote_start.py",
                "test_records_the_remote_start_before_contacting_the_provider",
            ),
            ("read_configuration", "test_rejects_an_invalid_configuration_document"),
            ("model listing pagination", "test_continues_across_equal_names"),
            (
                "materials version conflict",
                "test_rejects_different_instant_without_writing",
            ),
            (
                "artifact uncertain commit",
                "test_unknown_commit_resolution_keeps_the_published_blob",
            ),
            (
                "search visibility member",
                "test_scopes_multipart_subjects_to_the_current_member",
            ),
            (
                "delete recommended revision",
                "test_promotes_the_newest_surviving_revision",
            ),
            ("ADMIN DELETE RECOMMENDED", "test_promotes_the_newest_live_revision"),
            ("reset model cover", "test_reset_exposes_the_latest_automatic_thumbnail"),
            ("purge multipart guides", "test_purge_detaches_guides"),
            ("model document access", "test_model_document_access_follows_model"),
        ],
    )
    def test_separates_adjacent_conditions(self, query, assertion):
        result = lookup(REPO_ROOT, query)

        assert result.returncode == 0, result.stderr
        assert result.stdout.splitlines()[-1].endswith(f"::{assertion} -q")

    @pytest.mark.parametrize("directory", ["tests", "src/printstash_core_extra"])
    def test_refuses_a_nonproduction_core_owner(self, manifest_root, directory):
        test = python_example(manifest_root)
        test.write_text("def test_it(): pass")
        path = f"backend/packages/printstash-core/{directory}/example.py"
        owner = manifest_root / path
        owner.parent.mkdir(parents=True)
        owner.write_text("def example(): pass")
        guide = manifest_root / "APP-MAP.md"
        guide.write_text(guide.read_text().replace("backend/app/example.py", path))

        result = lookup(manifest_root, "Example")

        assert result.returncode == 2
        assert "Unsupported test target" in result.stderr
        assert not result.stdout

    def test_suggests_related_headings_without_guessing_an_assertion(self):
        result = lookup(REPO_ROOT, "materials version offset")

        assert result.returncode == 2
        assert not result.stdout
        assert "Printer materials → version check" in result.stderr
        assert "Materials → version conflict" in result.stderr
        assert "test.sh" not in result.stderr

    def test_shows_the_verified_condition(self):
        result = lookup(REPO_ROOT, "printer materials")

        assert result.returncode == 0, result.stderr
        heading, command = result.stdout.splitlines()
        assert "same instant" in heading
        assert "version conflict" in heading
        assert "test_accepts_returned_version_in_equivalent_timezones" in command

    @pytest.mark.parametrize("query", ["search access", "persist_artifact"])
    def test_offers_nearby_assertions_without_a_command(self, query):
        result = lookup(REPO_ROOT, query)

        assert result.returncode == 2
        assert "Ambiguous" in result.stderr
        assert not result.stdout

    @pytest.mark.parametrize(
        ("query", "choices"),
        [
            ("shared link", ("Shared link → public Model", "Shared last-collection")),
            ("delete file", ("Delete a Revision file", "Admin trash")),
        ],
    )
    def test_distinguishes_public_actions_from_adjacent_workflows(self, query, choices):
        result = lookup(REPO_ROOT, query)

        assert result.returncode == 2
        assert not result.stdout
        assert all(choice in result.stderr for choice in choices)

    @pytest.mark.parametrize(
        "query,owner,command",
        [
            (
                "Library collection filter",
                "backend/app/modules/library/model_views/browse.py",
                "cd backend && ./scripts/test.sh fast tests/integration/api/v1/models/test_browse.py::TestBrowseModels::test_filters_collection_before_pagination -q",
            ),
            (
                "storage quota",
                "backend/app/modules/storage/capacity_policy.py",
                "cd backend && ./scripts/test.sh fast tests/unit/modules/storage/test_capacity_policy.py::TestCapacityPolicy::test_allows_exact_remaining_capacity -q",
            ),
            (
                "saved views",
                "backend/app/api/v1/saved_views.py",
                "cd backend && ./scripts/test.sh fast tests/integration/api/v1/test_saved_views.py::TestCreateSavedView::test_persists_the_view_for_the_caller -q",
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
                "cd backend && ./scripts/test.sh fast tests/integration/api/v1/printers/test_dispatch_sequences.py::TestDispatchSequences::test_dispatch_sequence -q",
            ),
            (
                "printer readiness",
                "backend/app/modules/printing/dispatch_readiness.py",
                "cd backend && ./scripts/test.sh fast tests/integration/modules/printing/test_dispatch_readiness.py::TestDispatchReadiness::test_http_refuses_a_busy_printer -q",
            ),
            (
                "bed release",
                "backend/app/modules/printing/fleet.py",
                "cd backend && ./scripts/test.sh fast tests/integration/modules/printing/fleet/test_operator_decision.py::TestOperatorDecision::test_releases_the_gate_when_the_operator_says_the_machine_is_ready -q",
            ),
            (
                "notification delivery",
                "backend/app/modules/notifications/notifications.py",
                "cd backend && ./scripts/test.sh fast tests/integration/modules/notifications/test_notifications.py::TestDeliveryJob::test_an_enqueued_event_is_delivered_once_its_transaction_commits -q",
            ),
            (
                "backend/app/modules/library/document_creation.py",
                "backend/app/modules/library/document_creation.py",
                "cd backend && ./scripts/test.sh fast tests/integration/api/v1/test_documents.py::TestRepeatedCreateRequest::test_returns_the_document_it_already_created -q",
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
            (
                "backend/app/api/v1/saved_views.py",
                "test_persists_the_view_for_the_caller",
            ),
            ("upload cancel", "test_records_the_terminal_instant_once"),
            ("terminal upload", "test_records_the_terminal_instant_once"),
            ("provider cache", "test_invalidation_during_provider_fetch"),
            ("similarity scope", "test_rejects_unknown_stored_scope"),
            ("document timezone", "test_preserves_the_utc_instant_on_readback"),
            (
                "printer materials",
                "test_accepts_returned_version_in_equivalent_timezones",
            ),
            ("upload abort", "test_abort_preserves_staging_during_ingestion"),
            ("upload target", "test_finalize_rechecks_ingest_target"),
            ("upload transition", "test_upload_protocol"),
            ("printer busy start", "test_http_refuses_a_busy_printer"),
            (
                "printer chamber history",
                "test_preserves_chamber_temperature_in_history",
            ),
            (
                "notification commit",
                "test_an_enqueued_event_is_delivered_once_its_transaction_commits",
            ),
        ],
    )
    def test_finds_the_assertion_by_its_outcome(self, query, test):
        result = lookup(REPO_ROOT, query)

        assert result.returncode == 0, result.stderr
        assert result.stdout.splitlines()[-1].endswith(f"::{test} -q")

    @pytest.mark.parametrize(
        ("query", "expected"),
        [
            ("chamber elegoo", "test_preserves_chamber_temperature_in_history"),
            (
                "retry document idempotency",
                "test_returns_the_document_it_already_created",
            ),
            ("upload staged bytes", "test_abort_preserves_staging_during_ingestion"),
            ("storage reservations headroom", "test_allows_exact_remaining_capacity"),
            (
                "upload missing parts",
                "resumes from a fresh plan without repeating received parts",
            ),
        ],
    )
    def test_discovers_the_assertion_from_its_description(self, query, expected):
        result = lookup(REPO_ROOT, query)

        assert result.returncode == 0, result.stderr
        assert expected in result.stdout.splitlines()[-1]

    def test_refuses_case_collisions(self, vitest_root):
        source = vitest_root / "APP-MAP.md"
        row = next(
            line for line in source.read_text().splitlines() if "**Quota**" in line
        )
        source.write_text(
            source.read_text() + "\n" + row.replace("**Quota**", "**QUOTA**") + "\n"
        )

        result = lookup(vitest_root, "quota")

        assert result.returncode == 2
        assert "Ambiguous query" in result.stderr
        assert not result.stdout

    @pytest.mark.parametrize("query", ["upload byte range", "send_upload"])
    def test_refuses_ambiguous_description_matches(self, manifest_root, query):
        write_manifest(manifest_root, BROWSER)
        (manifest_root / "APP-MAP.md").write_text(
            "### First tests by workflow\n"
            + "".join(
                f"- **Upload {stage}** — [send_upload](backend/app/store.py) validates a byte range. "
                "Start with [test_upload](backend/tests/unit/uploads/test_store.py).\n"
                for stage in ("start", "finish")
            )
        )

        result = lookup(manifest_root, query)

        assert result.returncode == 2
        assert "Ambiguous query: Upload start, Upload finish" in result.stderr
        assert not result.stdout

    @pytest.mark.parametrize("boundary", ["### Next", "## Next", "# Next"])
    def test_inventory_includes_subsections(self, boundary):
        row = "- **Quota** — [quota](quota.ts). Start with [quota ok](quota.test.ts)."
        markdown = (
            f"### First tests by workflow\n#### Storage\n{row}\n"
            f"{boundary}\n- Start with [outside]\n"
        )
        assert workflow_lines(markdown) == [row]

    @pytest.mark.parametrize("boundary", ["### Next", "## Next", "# Next"])
    def test_looks_up_subsection_rows(self, vitest_root, boundary):
        source = vitest_root / "APP-MAP.md"
        source.write_text(
            source.read_text().replace("- **Quota", "#### Storage\n- **Quota")
            + f"{boundary}\n- Start with [outside]\n"
        )
        result = lookup(vitest_root, "Quota")
        assert result.returncode == 0, result.stderr
        assert "src/quota.test.ts -t 'quota ok'" in result.stdout

    @pytest.mark.parametrize("line", workflow_rows())
    def test_accepts_the_literal_workflow_headings(self, line):
        pair = runpy.run_path(str(REPO_ROOT / "scripts/first_test.py"))["PAIR"]
        assert " ".join(line.split()).count("Start with [") == 1
        match = pair.fullmatch(line)
        assert match, line
        heading, symbol, owner, _, name, test = match.groups()

        result = lookup(REPO_ROOT, heading)

        assert result.returncode == 0, (heading, result.stderr)
        title, command = result.stdout.splitlines()
        assert title == f"{heading} — {owner} ({symbol})"
        args = shlex.split(command)
        path = test.removeprefix(f"{args[1]}/")
        if args[1] == "backend":
            assert args[4] == "fast"
            assert args[5].split("::")[0] == path
            assert args[5].split("::")[-1] == name
        else:
            assert name in args
            assert path in args

    def test_locates_the_preview_settings_session_proof(self):
        result = lookup(
            REPO_ROOT, "frontend/src/components/settings/previews-settings.tsx"
        )
        assert result.returncode == 0, result.stderr
        assert result.stdout.splitlines()[-1] == (
            "cd frontend && pnpm exec vitest run src/components/__tests__/settings-panel.test.tsx "
            "-t 'Model image recreation across sessions'"
        )

    @pytest.mark.parametrize(
        ("marker", "body"),
        [
            ("skip", "@{mark}\nclass TestGroup:\n    def test_it(self): pass"),
            ("skip(reason='disabled')", "@{mark}\ndef test_it(): pass"),
            ("skipif(True, reason='disabled')", "@{mark}\nasync def test_it(): pass"),
            ("xfail(run=False)", "@{mark}\ndef test_it(): pass"),
            ("skip", "def test_it(): pass\n@{mark}\ndef test_it(): pass"),
            (
                "skip",
                "class TestGroup:\n    def test_it(self): pass\n"
                "    @{mark}\n    def test_it(self): pass",
            ),
            (
                "skip",
                "class TestGroup:\n    def test_it(self): pass\n"
                "@{mark}\nclass TestGroup:\n    def test_it(self): pass",
            ),
            ("skip", "pytestmark = {mark}\ndef test_it(): pass"),
            ("skip", "skip = {mark}\n@skip(reason='off')\ndef test_it(): pass"),
            ("skip", "disabled = {mark}(reason='off')\n@disabled\ndef test_it(): pass"),
            ("skip", "from pytest import mark\n@mark.{method}\ndef test_it(): pass"),
            ("skip", "import pytest as pt\n@pt.mark.{method}\ndef test_it(): pass"),
            (
                "skip",
                "from pytest import mark as m\n"
                "@m.skipif(True, reason='disabled')\nclass TestGroup:\n"
                "    def test_it(self): pass",
            ),
            (
                "skip",
                "from pytest import mark as m\n"
                "pytestmark = [m.xfail(run=False)]\ndef test_it(): pass",
            ),
        ],
    )
    def test_rejects_disabled_python_tests(self, manifest_root, marker, body):
        target = python_example(manifest_root)
        target.write_text(
            "import pytest\n" + body.format(mark=f"pytest.mark.{marker}", method=marker)
        )

        result = lookup(manifest_root, "example")

        assert result.returncode == 2
        assert "test_it" in result.stderr
        assert not result.stdout

    @pytest.mark.parametrize(
        "prefix",
        [
            "from pytest import mark as m\n@m.parametrize('x', [1])",
            "from other import mark as m\n@m.skip",
        ],
    )
    def test_keeps_other_decorators(self, manifest_root, prefix):
        target = python_example(manifest_root)
        target.write_text(f"{prefix}\ndef test_it(x): pass")

        result = lookup(manifest_root, "example")

        assert result.returncode == 0, result.stderr
        assert "test_example.py::test_it" in result.stdout

    def test_narrows_a_filename_by_action(self):
        result = lookup(REPO_ROOT, "document_creation.py lost reply")

        assert result.returncode == 0, result.stderr
        assert (
            "::TestRepeatedCreateRequest::test_returns_the_document_it_already_created"
            in result.stdout
        )

    @pytest.mark.parametrize(
        "query,error",
        [
            ("", "No matching"),
            ("unknown action", "No matching"),
            ("elegoo", "No matching"),
            ("→", "No matching"),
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
            ("backend/tests/unit/example/test_doc.py", "example"),
            ("backend/tests/unit/example/test_nested.py", "example"),
            ("backend/tests/unit/example/test_helper.py", "example"),
            ("backend/tests/unit/example/test_disabled.py", "example"),
            ("backend/tests/unit/example/test_init.py", "example"),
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
        stale.with_name("test_doc.py").write_text('"""\ndef test_example(): pass\n"""')
        stale.with_name("test_nested.py").write_text(
            "def helper():\n    def test_example(): pass"
        )
        stale.with_name("test_helper.py").write_text(
            "class Helper:\n    def test_example(self): pass"
        )
        stale.with_name("test_disabled.py").write_text(
            "class TestDisabled:\n    __test__ = False\n    def test_example(self): pass"
        )
        stale.with_name("test_init.py").write_text(
            "class TestInit:\n    def __init__(self): pass\n    def test_example(self): pass"
        )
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


@pytest.fixture
def manifest_root(tmp_path):
    script = tmp_path / "scripts/first_test.py"
    script.parent.mkdir()
    script.write_bytes((REPO_ROOT / "scripts/first_test.py").read_bytes())
    (tmp_path / "APP-MAP.md").write_text("### First tests by workflow\n")
    spec = tmp_path / "frontend/tests/e2e-real/example.spec.ts"
    spec.parent.mkdir(parents=True)
    spec.write_text("""test("@critical user's $(echo .*)", async () => {});""")
    (tmp_path / "frontend/playwright.real.config.ts").write_text(
        'export default defineConfig({ testDir: "./tests/e2e-real" });'
    )
    module = tmp_path / "backend/tests/e2e/test_example.py"
    module.parent.mkdir(parents=True)
    module.write_text(
        "class TestExample:\n    @pytest.mark.critical\n    def test_it(self): pass"
    )
    return tmp_path


def python_example(manifest_root):
    (manifest_root / "APP-MAP.md").write_text(
        "### First tests by workflow\n"
        "- **Example** — [example](backend/app/example.py). "
        "Start with [test_it](backend/tests/unit/example/test_example.py).\n"
    )
    owner = manifest_root / "backend/app/example.py"
    owner.parent.mkdir()
    owner.write_text("def example(): pass")
    target = manifest_root / "backend/tests/unit/example/test_example.py"
    target.parent.mkdir(parents=True)
    return target


@pytest.fixture
def vitest_root(manifest_root):
    root = manifest_root
    (root / "APP-MAP.md").write_text(
        "### First tests by workflow\n"
        "- **Quota** — [quota](frontend/src/quota.ts). "
        "Start with [quota ok](frontend/src/quota.test.ts).\n"
    )
    (root / "frontend/src").mkdir()
    (root / "frontend/src/quota.ts").write_text("export const quota = 1;")
    (root / "frontend/src/quota.test.ts").write_text('it("quota ok", () => {});')
    return root


class TestTypeScriptLookup:
    @pytest.mark.parametrize(
        "file, text",
        [
            ("quota.ts", "/*\nexport const quota = 1;\n*/"),
            ("quota.ts", "const doc = `\nexport const quota = 1;\n`;"),
            ("quota.test.ts", '/*\nit("quota ok", () => {});\n*/'),
            ("quota.test.ts", 'const doc = `\nit("quota ok", () => {});\n`;'),
            ("quota.test.ts", 'const doc = `${`\nit("quota ok", () => {});\n`}`;'),
            ("quota.test.ts", 'it.skip("quota ok", () => {});'),
            (
                "quota.test.ts",
                'describe.skip("ignored", () => {\nit("quota ok", () => {});\n});',
            ),
            (
                "quota.test.ts",
                'describe.skip.each([1])("group", () => {\nit("quota ok", () => {});\n});',
            ),
            (
                "quota.test.ts",
                'describe.skip("ignored", () => {\nconst re = /\\)\\)/;\nit("quota ok", () => {});\n});',
            ),
            (
                "quota.test.ts",
                'suite.skip(")", () => {\ndescribe("nested", () => {\nit("quota ok", () => {});\n});\n});',
            ),
            ("quota.test.ts", 'it("quota ok", () => {});\ntest("quota ok", () => {});'),
        ],
    )
    def test_rejects_inactive_typescript(self, vitest_root, file, text):
        (vitest_root / "frontend/src" / file).write_text(text)

        result = lookup(vitest_root, "quota")

        assert result.returncode == 2
        assert not result.stdout
        assert "Missing" in result.stderr

    def test_keeps_active_typescript(self, vitest_root):
        (vitest_root / "frontend/src/quota.test.ts").write_text(
            'const url = "https://example.test/*";\n'
            'const doc = "describe.skip(";\n'
            'describe.skip("ignored", () => {\nit("quota ok", () => {});\n});\n'
            'describe.skip.each([fn(")")])("table", () => {\nit("quota ok", () => {});\n});\n'
            'it("quota ok", () => {});\n'
            'const closing = "*/";\n'
            '/*\nit("quota ok", () => {});\n*/'
        )

        result = lookup(vitest_root, "quota")

        assert result.returncode == 0, result.stderr
        assert result.stdout.splitlines()[-1] == (
            "cd frontend && pnpm exec vitest run src/quota.test.ts -t 'quota ok'"
        )


def write_manifest(root, *targets):
    document = {
        "schema_version": 1,
        "lane": "scripts/test-critical.sh",
        "capabilities": [{"id": "sample", "required": True, "tests": targets}],
    }
    (root / "critical-capabilities.json").write_text(json.dumps(document))


BROWSER = {
    "runtime": "playwright",
    "path": "frontend/tests/e2e-real/example.spec.ts",
    "config": "playwright.real.config.ts",
    "title": "@critical user's $(echo .*)",
}
API = {
    "runtime": "pytest",
    "path": "backend/tests/e2e/test_example.py",
    "node": "TestExample::test_it",
    "suites": ["e2e-a"],
}


class TestCandidateSearch:
    @pytest.fixture
    def project(self, manifest_root):
        write_manifest(manifest_root, BROWSER)
        finder = REPO_ROOT / "scripts/find_tests.py"
        (manifest_root / "scripts/find_tests.py").write_bytes(finder.read_bytes())
        return manifest_root

    @pytest.mark.parametrize("runner", ["it", "test"])
    def test_suggests_a_parameterized_case_by_literal_title(self, project, runner):
        case = project / "frontend/tests/summary.test.ts"
        case.write_text(
            'describe("Filament", () => {\n'
            f"  {runner}.each([\n"
            '    ["Archive (old)", { available: false }], // previous state\n'
            "    /* active state */\n"
            '    ["Select", { available: true }],\n'
            '  ])("applies %s to the selected revision", (action, patch) => {\n'
            "    expect(patch.available).toBeDefined();\n"
            "  });\n"
            "});\n"
        )

        for query in (
            "applies selected revision",
            "filament revision",
            "revision available",
        ):
            result = lookup(project, "--find", query)

            assert result.returncode == 0, result.stderr
            assert result.stdout.splitlines() == [
                "frontend/tests/summary.test.ts:2  applies %s to the selected revision"
            ]

    @pytest.mark.parametrize(
        "declaration",
        [
            'it.skip.each([1])("selects revision", fn);',
            'describe.skip("group", () => {\n  it.each([1])("selects revision", fn);\n});',
            'it.each([])("selects revision", fn);',
            'const rows = [];\nit.each([...rows])("selects revision", fn);',
            'it.each([/* no rows */])("selects revision", fn);',
            'it.each([1])("selects " + revision + " value", fn);',
            'it.each([1])("selects revision", fn);\nit("selects revision", fn);',
            '/*\nit.each([1])("selects revision", fn);\n*/',
        ],
    )
    def test_omits_uncertain_parameterized_cases(self, project, declaration):
        (project / "frontend/tests/summary.test.ts").write_text(declaration)

        result = lookup(project, "--find", "selects revision")

        assert result.returncode == 2
        assert not result.stdout

    @pytest.mark.parametrize("suffix", ["test.ts", "e2e.ts"])
    def test_includes_extension_tests_among_reading_candidates(self, project, suffix):
        root = project / "browser-extension/tests"
        root.mkdir(parents=True)
        path = root / f"site-settings.{suffix}"
        path.write_text(
            'it("keeps the enabled indicator", () => {});\n'
            'it.skip("resets the enabled indicator", () => {});\n'
        )
        (root / f"site-settings-copy.{suffix}").symlink_to(path)

        result = lookup(project, "--find", "site settings indicator")

        assert result.returncode == 0, result.stderr
        assert result.stdout.splitlines() == [
            f"browser-extension/tests/site-settings.{suffix}:1  keeps the enabled indicator"
        ]

    def test_suggests_unmapped_assertions(self, project):
        case = project / "backend/tests/unit/test_inventory.py"
        case.parent.mkdir()
        case.write_text(
            "raise AssertionError('must never import tests')\n"
            "class TestInventory:\n"
            "    async def test_reserves_last_spool(self): pass\n"
        )
        web = project / "frontend/src/inventory.test.tsx"
        web.parent.mkdir()
        web.write_text("it('reserves the last spool', () => {});")

        result = lookup(project, "inventory reserve spool")

        assert result.returncode == 2
        assert not result.stdout
        assert "test_inventory.py:3" in result.stderr
        assert "test_reserves_last_spool" in result.stderr
        assert "inventory.test.tsx:1" in result.stderr
        assert "reserves the last spool" in result.stderr
        assert "test.sh" not in result.stderr
        assert "pnpm" not in result.stderr

    @pytest.mark.parametrize(
        "payload", [b"def test_quota_reserved(): pass", b"\xff"], ids=["code", "binary"]
    )
    def test_ignores_test_storage(self, project, payload):
        stored = project / "backend/tests/_data/upload/test_quota.py"
        stored.parent.mkdir(parents=True)
        stored.write_bytes(payload)
        source = project / "backend/tests/unit/test_quota.py"
        source.parent.mkdir()
        source.write_text("def test_quota_reserved_live(): pass")

        result = lookup(project, "--find", "quota reserved")

        assert result.returncode == 0, result.stderr
        assert result.stdout.splitlines() == [
            "backend/tests/unit/test_quota.py:1  test_quota_reserved_live"
        ]

    def test_omits_inactive_candidates(self, project):
        root = project / "backend/tests/unit"
        root.mkdir()
        (root / "test_quota.py").write_text(
            "from pytest import mark as marks\n"
            "@marks.skip(reason='example')\ndef test_quota_reserved(): pass\n"
            "class TestHidden:\n    __test__ = False\n"
            "    def test_quota_reserved_hidden(self): pass\n"
            "def test_quota_reserved_live(): pass\n"
        )
        external = project / "local.py"
        external.write_text("def test_quota_reserved_foreign(): pass")
        (root / "test_foreign.py").symlink_to(external)
        (project / "frontend/tests/quota.test.ts").write_text(
            'describe.skip("examples", () => {\nit("quota reserved", () => {});\n});\n'
            '/*\nit("quota reserved example", () => {});\n*/\n'
            "it('quota reserved', () => {});\n"
        )

        result = lookup(project, "--find", "quota reserved")

        assert result.returncode == 0, result.stderr
        [line] = result.stdout.splitlines()
        assert "test_quota_reserved_live" in line

    def test_suggests_tests_by_enclosing_class(self, project):
        case = project / "backend/tests/e2e/test_stock.py"
        case.write_text(
            "class TestFilamentReceipt:\n"
            "    def test_rejects_duplicates(self): pass\n"
            "class TestInventory:\n"
            "    def test_rejects_duplicates(self): pass\n"
            "def test_duplicates_ignored(): pass\n"
        )

        result = lookup(project, "--find", "filament duplicate")

        assert result.returncode == 0, result.stderr
        [line] = result.stdout.splitlines()
        assert "test_stock.py:2" in line
        assert "TestFilamentReceipt::test_rejects_duplicates" in line

    @pytest.mark.parametrize("suite", ["describe", "test.describe", "suite"])
    def test_suggests_tests_by_enclosing_suite(self, project, suite):
        case = project / "frontend/tests/summary.spec.ts"
        case.write_text(
            f'{suite}("Filament", () => {{\n'
            "  describe('Receipts', () => {\n"
            '    const explain = "end )";\n'
            '    it("rejects duplicate entries", () => {});\n'
            "  });\n"
            '  it("rejects duplicate tags", () => {});\n'
            "});\n"
            'it("rejects duplicate orders", () => {});\n'
        )

        result = lookup(project, "--find", "receipt duplicate")

        assert result.returncode == 0, result.stderr
        assert result.stdout.splitlines() == [
            "frontend/tests/summary.spec.ts:4  rejects duplicate entries"
        ]
        result = lookup(project, "--find", "filament duplicate")
        assert result.returncode == 0, result.stderr
        assert set(result.stdout.splitlines()) == {
            "frontend/tests/summary.spec.ts:4  rejects duplicate entries",
            "frontend/tests/summary.spec.ts:6  rejects duplicate tags",
        }

    def test_ignores_calculated_suite_titles(self, project):
        case = project / "frontend/tests/summary.spec.ts"
        case.write_text(
            'describe("Stock " + filament + " reports", () => {\n'
            '  it("rejects duplicate orders", () => {});\n'
            "});\n"
            r'describe("Filament \"receipts\"", () => {'
            "\n"
            '  it("rejects duplicate entries", () => {});\n'
            "});\n"
        )

        result = lookup(project, "--find", "filament duplicate")

        assert result.returncode == 0, result.stderr
        assert result.stdout.splitlines() == [
            "frontend/tests/summary.spec.ts:5  rejects duplicate entries"
        ]

    def test_ignores_inactive_suite_titles(self, project):
        case = project / "frontend/tests/summary.spec.ts"
        case.write_text(
            'describe.skip("Filament", () => {\n'
            '  it("rejects duplicate entries", () => {});\n'
            "});\n"
            '/* describe("Filament", () => { */\n'
            'it("rejects duplicate orders", () => {});\n'
            "/* }); */\n"
        )

        result = lookup(project, "--find", "filament duplicate")

        assert result.returncode == 2
        assert not result.stdout

    def test_finds_asserted_field_in_a_python_test(self, project):
        case = project / "backend/tests/e2e/test_stock.py"
        case.write_text(
            "raise AssertionError('must never import tests')\n"
            "class TestInventory:\n"
            "    def test_reads_the_summary(self):\n"
            "        assert actual.reserved_grams == 40\n"
            "    def test_reads_the_totals(self):\n"
            "        assert actual.spool_count == 3\n"
        )

        result = lookup(project, "--find", "inventory reserved grams")

        assert result.returncode == 0, result.stderr
        assert result.stdout.splitlines() == [
            "backend/tests/e2e/test_stock.py:3  TestInventory::test_reads_the_summary"
        ]

    def test_finds_asserted_field_in_a_browser_test(self, project):
        case = project / "frontend/tests/inventory.spec.ts"
        case.write_text(
            'test("shows the balance", async () => {\n'
            "  await expect(page.reservedGrams).toHaveText('40');\n"
            "});\n"
            'test("lists the spools", () => {\n'
            "  expect(spoolCount).toBe(3);\n"
            "});\n"
        )

        result = lookup(project, "--find", "inventory reserved grams")

        assert result.returncode == 0, result.stderr
        assert result.stdout.splitlines() == [
            "frontend/tests/inventory.spec.ts:1  shows the balance"
        ]

    @pytest.mark.parametrize(
        ("query", "name"),
        [
            ("retry entry", "test_retries_the_entries"),
            ("retried box", "test_retrying_boxes"),
            ("stop archive", "test_stopped_archiving"),
            ("save draft", "test_saving_drafts"),
            ("g-code artifact", "test_reads_gcode_files"),
            ("file checksum", "test_checks_artifact_checksums"),
            ("gcode file", "test_reads_g_code_artifacts"),
        ],
    )
    def test_recognizes_related_word_forms(self, project, query, name):
        case = project / "backend/tests/e2e/test_examples.py"
        case.write_text(f"def {name}(): pass\n")

        result = lookup(project, "--find", query)

        assert result.returncode == 0, result.stderr
        assert result.stdout.splitlines() == [
            f"backend/tests/e2e/test_examples.py:1  {name}"
        ]

    @pytest.mark.parametrize("query", ["what does stock do", "file artifact"])
    def test_requires_distinct_subject_words(self, project, query):
        case = project / "frontend/tests/summary.test.ts"
        case.write_text('it("what stock does for each file artifact", () => {});\n')

        result = lookup(project, "--find", query)

        assert result.returncode == 2
        assert not result.stdout

    def test_uses_assertions_to_distinguish_named_matches(self, project):
        case = project / "frontend/tests/stock.test.ts"
        case.write_text(
            'it("reads entry", () => {\n'
            "  /*\n  expect(reservedGrams).toBe(40);\n  */\n"
            "});\n"
            'it("reads entry details", () => {\n'
            "  expect(reservedGrams).toBe(40);\n"
            "});\n"
        )

        result = lookup(project, "--find", "stock entry reserved grams")

        assert result.returncode == 0, result.stderr
        assert result.stdout.splitlines() == [
            "frontend/tests/stock.test.ts:6  reads entry details",
            "frontend/tests/stock.test.ts:1  reads entry",
        ]

    def test_ignores_example_assertions_when_ranking_matches(self, project):
        case = project / "backend/tests/e2e/test_stock.py"
        source = (
            "def test_stock_entry():\n"
            '    """Example\n    placeholder\n    """\n'
            "def test_stock_balance(): pass\n"
        )
        case.write_text(source)
        before = lookup(project, "--find", "stock entry balance reserved")
        assert before.returncode == 0, before.stderr
        assert len(before.stdout.splitlines()) == 2
        case.write_text(source.replace("placeholder", "assert reserved"))

        after = lookup(project, "--find", "stock entry balance reserved")

        assert after.returncode == 0, after.stderr
        assert after.stdout == before.stdout

    def test_keeps_named_locations_ahead_of_assertion_matches(self, project):
        case = project / "backend/tests/e2e/test_stock.py"
        case.write_text(
            "".join(f"def test_stock_entry_{i}(): pass\n" for i in range(5))
            + "def test_totals():\n"
            + "    assert stock.entry.reserved_grams == 40\n"
        )

        result = lookup(project, "--find", "stock entry reserved grams")

        assert result.returncode == 0, result.stderr
        assert result.stdout.splitlines() == [
            f"backend/tests/e2e/test_stock.py:{i + 1}  test_stock_entry_{i}"
            for i in range(5)
        ]

    def test_finds_assertion_after_multiline_signature(self, project):
        case = project / "backend/tests/e2e/test_stock.py"
        case.write_text(
            "def test_skips_inaccessible_records(\n"
            "    page,\n"
            ") -> None:\n"
            "    assert page.next_cursor is not None\n"
        )

        result = lookup(project, "--find", "inaccessible cursor")

        assert result.returncode == 0, result.stderr
        assert result.stdout.splitlines() == [
            "backend/tests/e2e/test_stock.py:1  test_skips_inaccessible_records"
        ]

    def test_rejects_redundant_assertion_evidence(self, project):
        case = project / "backend/tests/e2e/test_stock_entry.py"
        case.write_text("def test_totals():\n    assert stock.count == 0\n")

        result = lookup(project, "--find", "stock entry reserved")

        assert result.returncode == 2
        assert not result.stdout

    @pytest.mark.parametrize(
        ("path", "text"),
        [
            (
                "backend/tests/e2e/test_stock.py",
                'def test_reads_stock():\n    """\n    assert reserved_grams == 40\n    """\n',
            ),
            (
                "frontend/tests/stock.test.ts",
                'it("reads stock", () => {\n  /*\n  expect(reservedGrams).toBe(40);\n  */\n});\n',
            ),
            (
                "frontend/tests/stock.test.ts",
                'it("reads stock", () => {\n  const sample = `\n  expect(reservedGrams).toBe(40);\n  `;\n});\n',
            ),
        ],
    )
    def test_ignores_inactive_assertion_text(self, project, path, text):
        (project / path).write_text(text)

        result = lookup(project, "--find", "stock reserved grams")

        assert result.returncode == 2
        assert not result.stdout

    def test_prefers_an_explicit_test_name(self, project):
        case = project / "backend/tests/e2e/test_stock.py"
        case.write_text(
            "def test_totals():\n"
            "    assert stock.reserved_grams == 40\n"
            "def test_stock_reserved_grams_after_refill(): pass\n"
        )

        result = lookup(project, "--find", "stock reserved grams")

        assert result.returncode == 0, result.stderr
        first, second = result.stdout.splitlines()
        assert first.endswith("  test_stock_reserved_grams_after_refill")
        assert second.endswith("  test_totals")

    @pytest.mark.parametrize(
        ("path", "text"),
        [
            (
                "backend/tests/e2e/test_stock.py",
                "def test_stock():\n"
                "    assert count == 0\n"
                "def helper():\n"
                "    assert reserved_grams == 40\n",
            ),
            (
                "frontend/tests/stock.test.ts",
                'it("reads stock", () => {\n'
                "  expect(count).toBe(0);\n"
                "});\n"
                'it.skip("balance", () => {\n'
                "  expect(reservedGrams).toBe(40);\n"
                "});\n",
            ),
        ],
    )
    def test_ignores_assertions_outside_the_case(self, project, path, text):
        (project / path).write_text(text)

        result = lookup(project, "--find", "stock reserved grams")

        assert result.returncode == 2
        assert not result.stdout

    @pytest.mark.parametrize("size", [5, 80])
    def test_opens_only_suites_with_two_possible_terms(
        self, project, monkeypatch, size
    ):
        folder = project / "frontend/tests"
        for number in range(size):
            (folder / f"case-{number}.spec.ts").write_text(
                'describe("Stock", () => {\n  it("reads items", () => {});\n});\n'
            )
        (folder / "items.spec.ts").write_text(
            'describe("Stock", () => {\n  it("reads entries", () => {});\n});\n'
        )
        monkeypatch.syspath_prepend(str(project / "scripts"))
        lookup = runpy.run_path(str(project / "scripts/first_test.py"))
        opened = []
        scopes = lookup["web_test_scopes"]

        def record(path):
            opened.append(path)
            return scopes(path)

        search = lookup["candidate_locations"]
        monkeypatch.setitem(search.__globals__, "web_test_scopes", record)

        assert search("stock entry") == [
            "frontend/tests/items.spec.ts:2  reads entries"
        ]
        assert opened == ["frontend/tests/items.spec.ts"]

    @pytest.mark.parametrize("size", [5, 80])
    def test_reads_named_matches_before_opening_assertion_candidates(
        self, project, monkeypatch, size
    ):
        folder = project / "backend/tests/e2e"
        (folder / "test_stock.py").write_text(
            "".join(f"def test_entry_{i}(): pass\n" for i in range(5))
        )
        (folder / "test_stock_totals.py").write_text(
            "".join(
                f"def test_balance_{i}():\n    assert entry == 1\n" for i in range(size)
            )
        )
        parsed = []
        parse = ast.parse

        def record(source, filename="<unknown>", *args, **kwargs):
            if str(filename).startswith("backend/tests/"):
                parsed.append(filename)
            return parse(source, filename, *args, **kwargs)

        with monkeypatch.context() as patch:
            patch.syspath_prepend(str(project / "scripts"))
            patch.setattr(ast, "parse", record)
            search = runpy.run_path(str(project / "scripts/first_test.py"))[
                "candidate_locations"
            ]
            rows = search("stock entry")

        assert len(rows) == 5
        assert all("test_stock.py:" in row for row in rows)
        assert parsed == ["backend/tests/e2e/test_stock.py"]

    def test_reads_the_current_source_on_every_lookup(self, project, monkeypatch):
        case = project / "backend/tests/e2e/test_stock.py"
        case.write_text(
            "from pytest import mark as marks\n@marks.unit\ndef test_entry(): pass\n"
        )
        monkeypatch.syspath_prepend(str(project / "scripts"))
        search = runpy.run_path(str(project / "scripts/first_test.py"))[
            "candidate_locations"
        ]
        assert search("stock entry") == [
            "backend/tests/e2e/test_stock.py:3  test_entry"
        ]

        case.write_text(
            "from pytest import mark as marks\n@marks.skip\ndef test_entry(): pass\n"
        )

        assert search("stock entry") == []

    def test_reads_fallback_matches_when_named_cases_are_disabled(self, project):
        folder = project / "backend/tests/e2e"
        (folder / "test_stock.py").write_text(
            "from pytest import mark as marks\n"
            + "".join(f"@marks.skip\ndef test_entry_{i}(): pass\n" for i in range(5))
        )
        (folder / "test_stock_totals.py").write_text(
            "def test_balance():\n    assert entry == 1\n"
        )

        result = lookup(project, "--find", "stock entry")

        assert result.returncode == 0, result.stderr
        assert result.stdout.splitlines() == [
            "backend/tests/e2e/test_stock_totals.py:1  test_balance"
        ]

    def test_limits_candidate_output(self, project):
        case = project / "backend/tests/e2e/test_stock.py"
        case.write_text(
            "".join(f"def test_stock_entry_{i}(): pass\n" for i in range(10))
            + "def test_stock_entry_depleted(): pass\n"
        )

        result = lookup(project, "--find", "stock entry depleted")

        assert result.returncode == 0, result.stderr
        rows = result.stdout.splitlines()
        assert len(rows) == 5
        assert "test_stock_entry_depleted" in rows[0]
        assert (
            rows
            == lookup(project, "--find", "stock entry depleted").stdout.splitlines()
        )

    def test_includes_distinct_matches_before_repeated_terms(self, project):
        examples = project / "backend/tests/e2e/test_labels.py"
        examples.write_text(
            "def test_stock_entry_repair(): pass\n"
            + "".join(f"def test_label_entry_{i}(): pass\n" for i in range(8))
        )
        other = project / "backend/tests/e2e/test_stock.py"
        other.write_text(
            "".join(f"def test_stock_repair_{i}(): pass\n" for i in range(8))
        )

        result = lookup(project, "--find", "stock label entry repair")

        assert result.returncode == 0, result.stderr
        rows = result.stdout.splitlines()
        assert len(rows) == 5
        assert rows[0].endswith("  test_stock_entry_repair")
        assert any("test_label_entry_" in row for row in rows[1:3])
        assert any("test_stock_repair_" in row for row in rows[1:3])

    def test_skipped_declarations_do_not_hide_a_match(self, project):
        case = project / "backend/tests/e2e/test_stock.py"
        case.write_text(
            "from pytest import mark as marks\n"
            + "".join(
                f"@marks.skip\ndef test_stock_entry_{i}(): pass\n" for i in range(25)
            )
            + "def test_stock_entry_available(): pass\n"
        )

        result = lookup(project, "--find", "stock entry")

        assert result.returncode == 0, result.stderr
        [line] = result.stdout.splitlines()
        assert "test_stock_entry_available" in line

    def test_prefers_declared_proof(self, project):
        python_example(project).write_text("def test_it(): pass")
        (project / "backend/tests/e2e/test_other.py").write_text(
            "def test_example_test_it_again(): pass"
        )

        result = lookup(project, "example test_it")

        assert result.returncode == 0
        assert "test_example.py::test_it" in result.stdout
        assert not result.stderr


class TestCriticalLookup:
    @pytest.mark.parametrize(
        "query,capability,path,config",
        [
            ("backup recovery", "backup-browser-recovery", "backup-recovery", "real"),
            (
                "backup-remote-only-browser",
                "backup-remote-only-browser",
                "critical/remote-backup",
                "critical-backup",
            ),
            (
                "remote-storage-lifecycle playwright",
                "remote-storage-lifecycle",
                "storage/storage-provider",
                "storage",
            ),
        ],
    )
    def test_selects_browser_spec(self, query, capability, path, config):
        result = lookup(REPO_ROOT, *query.split())

        assert result.returncode == 0, result.stderr
        heading, run = result.stdout.splitlines()
        assert capability in heading
        assert "ports" in heading
        args = shlex.split(run)
        assert args[:6] == ["cd", "frontend", "&&", "pnpm", "exec", "playwright"]
        assert args[6] == "test"
        assert f"--config=playwright.{config}.config.ts" in args
        assert any(
            re.search(arg, f"/tests/e2e-real/{path}.spec.ts")
            for arg in args
            if "spec" in arg
        )
        grep = args[args.index("--grep") + 1]
        assert "@critical" in grep
        if query == "backup recovery":
            assert re.search(
                grep,
                "backup recovery @critical restores a purged model with its Artifact bytes @critical @pr-smoke",
            )

    @pytest.mark.parametrize(
        "query", ["backup-local-api", "test_backup.py", "backup wipe restore"]
    )
    def test_selects_exact_e2e_node(self, query):
        result = lookup(REPO_ROOT, query)

        assert result.returncode == 0, result.stderr
        assert result.stdout.splitlines()[-1] == (
            "cd backend && ./scripts/test.sh e2e tests/e2e/test_backup.py::"
            "TestBackupRestore::test_backup_wipe_restore_round_trips_through_the_real_api -q"
        )

    @pytest.mark.parametrize(
        "query", ["restore queue", "restored queue", "backup-restored-queue"]
    )
    def test_selects_the_queue_release_proof(self, query):
        result = lookup(REPO_ROOT, query)

        assert result.returncode == 0, result.stderr
        assert result.stdout.splitlines()[-1] == (
            "cd backend && ./scripts/test.sh e2e tests/e2e/test_restored_queue.py::"
            "TestRestoredQueue::test_prints_only_what_the_operator_releases -q"
        )

    @pytest.mark.parametrize("action", [None, 42, "restore;something"])
    def test_rejects_malformed_actions(self, manifest_root, action):
        write_manifest(manifest_root, API)
        manifest = manifest_root / "critical-capabilities.json"
        document = json.loads(manifest.read_text())
        document["capabilities"][0]["action"] = action
        manifest.write_text(json.dumps(document))

        result = lookup(manifest_root, "sample")
        assert result.returncode == 2
        assert "Invalid action for sample" in result.stderr
        assert not result.stdout

    def test_exact_id_distinguishes_printer_e2e_from_mapped_words(self):
        result = lookup(REPO_ROOT, "printer-lost-start-reply")

        assert result.returncode == 0, result.stderr
        assert (
            "test.sh e2e tests/e2e/test_printer_lost_start_reply.py::TestLostStartReply::test_refuses_to_retry_a_queued_start"
            in result.stdout
        )

    @pytest.mark.parametrize(
        "query",
        [
            "backup-s3-only-recovery",
            "backup-remote-only-api",
            "library-scan-remote contract",
        ],
    )
    def test_warns_about_service_resources(self, query):
        result = lookup(REPO_ROOT, query)

        assert result.returncode == 0, result.stderr
        heading, run = result.stdout.splitlines()
        assert "Docker" in heading
        assert "services-" in heading
        assert "./scripts/test.sh full-resources tests/" in run

    @pytest.mark.parametrize(
        "query,choices",
        [
            ("backup-restore-interruption", ["swap_intent", "vanished_publication"]),
            ("model-gcode-ingestion", ["pytest", "playwright"]),
            ("backup", ["backup-browser-recovery", "backup-s3-only-recovery"]),
        ],
    )
    def test_suggests_specific_alternatives(self, query, choices):
        result = lookup(REPO_ROOT, query)

        assert result.returncode == 2
        assert not result.stdout
        assert "Ambiguous" in result.stderr
        assert all(choice in result.stderr for choice in choices)

    def test_narrows_same_file_by_node(self):
        result = lookup(
            REPO_ROOT,
            "backup-restore-interruption",
            "test_restore_retracts_a_vanished_publication_generation",
        )

        assert result.returncode == 0, result.stderr
        assert (
            "::TestRestoreDatabase::test_restore_retracts_a_vanished_publication_generation -q"
            in result.stdout
        )

    def test_quotes_literal_title(self, manifest_root):
        write_manifest(manifest_root, BROWSER)
        result = lookup(manifest_root, "sample")

        assert result.returncode == 0, result.stderr
        args = shlex.split(result.stdout.splitlines()[-1])
        grep = args[args.index("--grep") + 1]
        assert re.search(grep, BROWSER["title"])
        assert not re.search(grep, "@critical user's echo anything")

    @pytest.mark.parametrize(
        "target",
        [
            API | {"node": "TestWrong::test_it"},
            API | {"node": "TestExample::test_it;echo"},
            API | {"path": "backend/tests/e2e/../e2e/test_example.py"},
            API | {"suites": "services-s3"},
            API | {"runtime": "unknown"},
            BROWSER | {"config": "../playwright.real.config.ts"},
            BROWSER | {"config": "playwright.missing.config.ts"},
            BROWSER | {"title": "@critical user"},
            BROWSER | {"title": "@critical .*"},
            BROWSER | {"title": "@critical bad\ncommand"},
            BROWSER | {"path": "frontend/tests/e2e-real/missing.spec.ts"},
            None,
        ],
    )
    def test_rejects_broken_targets(self, manifest_root, target):
        write_manifest(manifest_root, target)
        result = lookup(manifest_root, "sample")

        assert result.returncode == 2
        assert "critical-capabilities.json" in result.stderr
        assert "Traceback" not in result.stderr
        assert not result.stdout

    @pytest.mark.parametrize(
        "raw", ["{", "null", '{"capabilities":[]}', '{"capabilities":[{}]}']
    )
    def test_rejects_malformed_manifest(self, manifest_root, raw):
        (manifest_root / "critical-capabilities.json").write_text(raw)
        result = lookup(manifest_root, "sample")

        assert result.returncode == 2
        assert "critical-capabilities.json" in result.stderr
        assert "Traceback" not in result.stderr
        assert not result.stdout

    @pytest.mark.parametrize("target", [API, BROWSER])
    def test_rejects_duplicate_targets(self, manifest_root, target):
        write_manifest(manifest_root, target, target)
        result = lookup(manifest_root, "sample")

        assert result.returncode == 2
        assert "Duplicate test" in result.stderr
        assert not result.stdout

    @pytest.mark.parametrize(
        "source",
        [
            """// test("@critical user's $(echo .*)", async () => {});""",
            """/*\ntest("@critical user's $(echo .*)", async () => {});\n*/""",
            """const fixture = `\ntest("@critical user's $(echo .*)", async () => {});\n`;""",
            """test.describe("@critical user's $(echo .*)", () => {});""",
            """test.describe.skip("ignored", () => {\ntest("@critical user's $(echo .*)", async () => {});\n});""",
        ],
    )
    def test_requires_a_test_declaration(self, manifest_root, source):
        write_manifest(manifest_root, BROWSER)
        (manifest_root / BROWSER["path"]).write_text(source)
        result = lookup(manifest_root, "sample")

        assert result.returncode == 2
        assert "Playwright" in result.stderr
        assert not result.stdout

    @pytest.mark.parametrize(
        "selection",
        [
            'testDir: "./tests/e2e-real/storage"',
            'testDir: "./tests/e2e-real", testIgnore: ["critical/**/*.spec.ts"]',
            'testDir: "./tests/e2e-real", testMatch: "**/another.spec.ts"',
        ],
    )
    def test_rejects_an_excluded_browser_spec(self, manifest_root, selection):
        spec = Path(BROWSER["path"])
        nested = spec.parent / "critical" / spec.name
        (manifest_root / nested.parent).mkdir()
        (manifest_root / spec).rename(manifest_root / nested)
        write_manifest(manifest_root, BROWSER | {"path": nested.as_posix()})
        (manifest_root / "frontend" / BROWSER["config"]).write_text(
            "export default defineConfig({" + selection + "});"
        )
        result = lookup(manifest_root, "sample")
        assert result.returncode == 2
        assert BROWSER["config"] in result.stderr
        assert not result.stdout

    def test_preserves_map_ambiguity_before_manifest_lookup(self, manifest_root):
        (manifest_root / "APP-MAP.md").write_bytes(
            (REPO_ROOT / "APP-MAP.md").read_bytes()
        )
        result = lookup(manifest_root, "lost reply")

        assert result.returncode == 2
        assert "Ambiguous" in result.stderr
        assert "Lost start reply" in result.stderr
        assert not result.stdout

    def test_narrows_by_literal_title(self, manifest_root):
        write_manifest(manifest_root, API, BROWSER)
        result = lookup(manifest_root, "sample", BROWSER["title"])

        assert result.returncode == 0, result.stderr
        assert "pnpm exec playwright test" in result.stdout

    def test_refuses_duplicate_capability_ids(self, manifest_root):
        write_manifest(manifest_root, API)
        manifest = manifest_root / "critical-capabilities.json"
        document = json.loads(manifest.read_text())
        document["capabilities"] *= 2
        manifest.write_text(json.dumps(document))
        result = lookup(manifest_root, "sample")

        assert result.returncode == 2
        assert "Duplicate capability" in result.stderr
        assert not result.stdout
