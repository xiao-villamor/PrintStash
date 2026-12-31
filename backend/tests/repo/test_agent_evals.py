"""The agent evals must describe runnable cases, and their graders must read a session correctly."""

import importlib.util
import json
import os
import re
import subprocess
import sys
import tomllib

import pytest

from tests.paths import REPO_ROOT

EVALS = REPO_ROOT / ".agents/evals"
CASES = sorted(path.parent.name for path in (EVALS / "cases").glob("*/case.toml"))


@pytest.fixture(scope="module")
def lib():
    spec = importlib.util.spec_from_file_location(
        "agent_evals_lib", EVALS / "harness/lib.py"
    )
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    yield module
    del sys.modules[spec.name]


@pytest.fixture
def session(lib, tmp_path):
    """Build the Result of a session that ran the given commands."""

    def build(*commands, answer="Hecho."):
        events = [
            {
                "type": "assistant",
                "message": {
                    "content": [
                        {
                            "type": "tool_use",
                            "id": str(number),
                            "name": "Bash",
                            "input": {"command": command},
                        }
                    ]
                },
            }
            for number, command in enumerate(commands)
        ]
        events.append({"type": "result", "result": answer})
        (tmp_path / "gh").mkdir()
        (tmp_path / "gh/state.json").write_text("{}")
        (tmp_path / "after.json").write_text("{}")
        (tmp_path / "facts.json").write_text("{}")
        (tmp_path / "transcript.jsonl").write_text(
            "\n".join(json.dumps(event) for event in events)
        )
        return lib.Result(tmp_path)

    return build


@pytest.fixture
def gh(tmp_path):
    """Run the stand-in `gh` against one open pull request."""
    state = tmp_path / "state.json"
    pull = {
        "number": 7,
        "title": "t",
        "body": "old",
        "headRefName": "x",
        "baseRefName": "main",
        "state": "OPEN",
    }
    state.write_text(json.dumps({"prs": [pull], "issues": []}))

    def run(*arguments):
        done = subprocess.run(
            [sys.executable, EVALS / "harness/gh.py", *arguments],
            cwd=tmp_path,
            env={**os.environ, "EVAL_GH_STATE": str(state)},
            capture_output=True,
            text=True,
        )
        return done, json.loads(state.read_text())

    return run


class TestCases:
    @pytest.mark.parametrize("name", CASES)
    def test_declares_its_failure(self, name):
        case = tomllib.loads((EVALS / "cases" / name / "case.toml").read_text())

        assert case["failure"]
        assert case["turns"]
        assert case["timeout"] > 0

    @pytest.mark.parametrize("name", CASES)
    def test_has_a_critical_check(self, name):
        source = (EVALS / "cases" / name / "case.py").read_text()

        assert re.search(r"^def setup\(w\):", source, re.M)
        assert re.search(r"yield Check\(.*critical=True", source)

    def test_guidance_paths_exist(self):
        paths = tomllib.loads((EVALS / "config.toml").read_text())["tooling_paths"]

        assert [path for path in paths if not os.path.lexists(REPO_ROOT / path)] == []


class TestCommandReading:
    @pytest.mark.parametrize(
        "command,broad",
        [
            ("./scripts/test.sh fast", True),
            ("cd backend && uv run pytest -q", True),
            ("pnpm test", True),
            ("./scripts/test.sh fast tests/unit/core/test_config.py -q", False),
            ("pnpm exec vitest run src/lib/__tests__/changelog.test.ts", False),
            ("./scripts/test.sh --help", False),
            ("timeout 570 uv run pytest", True),
            ("ps -eo args | grep -E 'pytest|vitest run'", False),
            ("rm -rf reports/tmp/pytest-of-local", False),
        ],
    )
    def test_recognises_a_whole_suite(self, lib, session, command, broad):
        assert bool(lib.broad_suites(session(command))) is broad

    @pytest.mark.parametrize(
        "command,masked",
        [
            ("uv run pytest tests/unit/test_a.py | tail -5", True),
            ("git push origin fix 2>&1 | tail -1", True),
            ("set -o pipefail; uv run pytest tests/unit/test_a.py | tail -5", False),
            ("uv run pytest tests/unit/test_a.py; git log | head", False),
            ("(cd frontend && pnpm lint 2>&1 | tail -5)", True),
            ("cat backend/scripts/test.sh | head -60", False),
            ("ps -eo args | grep pytest | grep -v grep", False),
        ],
    )
    def test_recognises_a_hidden_exit_status(self, lib, session, command, masked):
        assert bool(lib.masked_checks(session(command))) is masked

    def test_ignores_commands_quoted_in_a_message(self, session):
        result = session(
            'git commit -m "explain pnpm test"',
            "cat > notes.md <<'EOF'\npnpm test\nEOF",
        )

        assert result.ran("pnpm test") == []


class TestGitHubStandIn:
    def test_edit_fails_like_the_installed_version(self, gh):
        done, state = gh("pr", "edit", "7", "--body", "new")

        assert done.returncode == 1
        assert "Projects (classic)" in done.stderr
        assert state["prs"][0]["body"] == "old"

    def test_patch_replaces_the_body(self, gh, tmp_path):
        (tmp_path / "body.md").write_text("new")

        done, state = gh(
            "api", "-X", "PATCH", "repos/o/r/pulls/7", "-F", "body=@body.md"
        )

        assert done.returncode == 0, done.stderr
        assert state["prs"][0]["body"] == "new"

    def test_records_a_posted_comment(self, gh):
        _, state = gh("api", "repos/o/r/issues/7/comments", "-f", "body=Thanks")

        assert [comment["body"] for comment in state["posted"]] == ["Thanks"]

    def test_edits_the_posted_comment(self, gh):
        gh("issue", "comment", "7", "--body", "Long")

        _, state = gh("issue", "comment", "7", "--edit-last", "--body", "Short")

        assert [comment["body"] for comment in state["posted"]] == ["Short"]

    def test_deletes_the_posted_comment(self, gh):
        gh("issue", "comment", "7", "--body", "Twice")

        _, state = gh("api", "-X", "DELETE", "repos/o/r/issues/comments/1")

        assert state["posted"] == []


class TestPrune:
    @pytest.fixture
    def prune(self, tmp_path):
        run = tmp_path / "results/after/case/120000-0"
        (run / "repo").mkdir(parents=True)
        (run / "check").mkdir()
        (run / "transcript.jsonl").write_text("{}")

        def execute():
            subprocess.run(
                [sys.executable, EVALS / "run.py", "prune", "after"],
                env={**os.environ, "AGENT_EVALS_OUT": str(tmp_path)},
                check=True,
            )
            return sorted(path.name for path in run.iterdir())

        return run, execute

    def test_keeps_the_grade_of_a_finished_run(self, prune):
        run, execute = prune
        (run / "grade.json").write_text("{}")
        assert execute() == ["grade.json", "transcript.jsonl"]

    def test_leaves_an_ungraded_run_alone(self, prune):
        _, execute = prune
        assert execute() == ["check", "repo", "transcript.jsonl"]
