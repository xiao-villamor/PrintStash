"""The workflow check requires a passing result from every named assertion."""

import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from tests.paths import REPO_ROOT


@pytest.fixture
def project(tmp_path):
    scripts = tmp_path / "scripts"
    scripts.mkdir()
    for filename in ("first_test.py", "check_workflow_tests.py"):
        shutil.copyfile(REPO_ROOT / "scripts" / filename, scripts / filename)
    (tmp_path / "APP-MAP.md").write_text(
        "### First tests by workflow\n"
        "- **Save** — [save](backend/app/store.py). "
        "Start with [test_save](backend/tests/unit/store/test_store.py).\n"
        "- **Read** — [read](frontend/src/read.ts). "
        "Start with [reads value](frontend/src/read.test.ts).\n"
    )
    for path, data in (
        ("backend/app/store.py", "def save(): pass"),
        (
            "backend/tests/unit/store/test_store.py",
            "class TestStore:\n    def test_save(self): pass",
        ),
        ("frontend/src/read.ts", "export function read() {}"),
        ("frontend/src/read.test.ts", 'describe("reads value", () => {});'),
    ):
        file = tmp_path / path
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(data)
    runner = tmp_path / "backend/scripts/test.sh"
    runner.parent.mkdir()
    runner.write_text(
        f"#!{sys.executable}\n"
        "import os, sys, pathlib\n"
        "assert sys.argv[1:3] == ['fast','tests/unit/store/test_store.py::TestStore::test_save']\n"
        "report = next(a.split('=',1)[1] for a in sys.argv if a.startswith('--junitxml='))\n"
        "pathlib.Path(report).write_text(os.environ['PYTHON_REPORT'])\n"
    )
    runner.chmod(0o700)
    vitest = tmp_path / "pnpm"
    vitest.write_text(
        f"#!{sys.executable}\n"
        "import os, sys, pathlib\n"
        "assert sys.argv[1:4] == ['exec', 'node', 'scripts/vitest-compact.mjs']\n"
        "assert 'src/read.test.ts' in sys.argv\n"
        "if os.environ.get('FAIL'): print('runner diagnostic', file=sys.stderr); sys.exit(17)\n"
        "report = next(a.split('=',1)[1] for a in sys.argv if a.startswith('--outputFile.json='))\n"
        "pathlib.Path(report).write_text(os.environ['WEB_REPORT'])\n"
    )
    vitest.chmod(0o700)
    return tmp_path


def run_check(
    project: Path,
    *,
    cls="TestStore",
    child="",
    name="reads value",
    status="passed",
    title="a reading",
    path="read.test.ts",
    fail="",
    extra_xml="",
    extra_cases=(),
):
    case = {"ancestorTitles": [name], "title": title, "status": status}
    suite = {
        "name": str(project / "frontend/src" / path),
        "assertionResults": [case, *extra_cases],
    }
    return subprocess.run(
        [sys.executable, project / "scripts/check_workflow_tests.py"],
        cwd=project,
        env={
            "PATH": str(project),
            "TMPDIR": str(project),
            "PYTHON_REPORT": f'<testsuite><testcase classname="tests.unit.store.test_store.{cls}" name="test_save[7]">{child}</testcase>{extra_xml}</testsuite>',
            "WEB_REPORT": json.dumps({"testResults": [suite]}),
            "FAIL": fail,
        },
        capture_output=True,
        text=True,
    )


class TestWorkflowEvidence:
    def test_refuses_a_variant_excluded_before_execution(self, project):
        backend = project / "backend"
        (backend / "tests/__init__.py").touch()
        shutil.copyfile(
            REPO_ROOT / "backend/tests/_workflow.py", backend / "tests/_workflow.py"
        )
        (backend / "tests/unit/store/test_store.py").write_text(
            "import pytest\n"
            "class TestStore:\n"
            "    @pytest.mark.parametrize('value', [1, pytest.param(2, marks=pytest.mark.slow)])\n"
            "    def test_save(self, value): assert value > 0\n"
        )
        (backend / "scripts/test.sh").write_text(
            f"#!{sys.executable}\n"
            "import os, sys, pytest\n"
            "os.environ['PYTEST_DISABLE_PLUGIN_AUTOLOAD'] = '1'\n"
            "args = sys.argv[2:]\n"
            "i = args.index('-n')\n"
            "del args[i:i+2]\n"
            "sys.exit(pytest.main(['-m', 'not slow', *args]))\n"
        )

        result = run_check(project)

        assert result.returncode != 0
        assert "test_save[2]" in result.stderr

    def test_accepts_complete_workflow_results(self, project):
        result = run_check(project)
        assert result.returncode == 0, result.stderr
        assert "2 workflows passed" in result.stdout

    def test_accepts_all_reported_passes(self, project):
        result = run_check(
            project,
            extra_xml='<testcase classname="tests.unit.store.test_store.TestStore" name="test_save[8]"/>',
            extra_cases=[
                {
                    "ancestorTitles": ["reads value", "nested"],
                    "title": "second",
                    "status": "passed",
                }
            ],
        )
        assert result.returncode == 0, result.stderr
        assert "2 workflows passed" in result.stdout

    def test_ignores_filtered_homonyms(self, project):
        result = run_check(
            project,
            extra_xml='<testcase classname="tests.unit.store.test_store.Other" name="test_save[8]"><skipped/></testcase>',
            extra_cases=[
                {
                    "ancestorTitles": ["other"],
                    "title": "reads value",
                    "status": "pending",
                }
            ],
        )
        assert result.returncode == 0, result.stderr

    @pytest.mark.parametrize("outcome", ["skipped", "failure", "error"])
    def test_requires_every_python_variant(self, project, outcome):
        result = run_check(
            project,
            child=f"<{outcome}/>",
            extra_xml='<testcase classname="tests.unit.store.test_store.TestStore" name="test_save[8]"/>',
        )
        assert result.returncode == 1
        assert "Missing pass for Save" in result.stderr

    @pytest.mark.parametrize("status", ["pending", "skipped", "failed", "todo"])
    def test_requires_every_suite_descendant(self, project, status):
        result = run_check(
            project,
            extra_cases=[
                {
                    "ancestorTitles": ["reads value", "nested"],
                    "title": "second",
                    "status": status,
                }
            ],
        )
        assert result.returncode == 1
        assert "Missing pass for Read" in result.stderr

    def test_requires_every_matching_title(self, project):
        (project / "frontend/src/read.test.ts").write_text(
            'it("reads value", () => {});'
        )
        result = run_check(
            project,
            name="other",
            title="reads value",
            extra_cases=[
                {
                    "ancestorTitles": ["other"],
                    "title": "reads value",
                    "status": "pending",
                }
            ],
        )
        assert result.returncode == 1
        assert "Missing pass for Read" in result.stderr

    def test_rejects_malformed_subsection_rows(self, project):
        with (project / "APP-MAP.md").open("a") as out:
            print("#### Storage\n- Start with [broken]", file=out)
        result = run_check(project, fail="yes")
        assert result.returncode == 2
        assert "Malformed first test" in result.stderr

    @pytest.mark.parametrize(
        "marker",
        [
            "Start with  ",
            "Start  with ",
            "Start\twith\t",
            "Start\n  with ",
            "Start with\n  ",
        ],
    )
    def test_preserves_spaced_markers(self, project, marker):
        source = project / "APP-MAP.md"
        source.write_text(source.read_text().replace("Start with ", marker, 1))

        result = run_check(project)
        assert result.returncode == 0, result.stderr
        assert "2 workflows passed" in result.stdout

    @pytest.mark.parametrize("marker", ["Start with:", "Start wit ", ""])
    def test_names_a_broken_marker(self, project, marker):
        source = project / "APP-MAP.md"
        source.write_text(source.read_text().replace("Start with ", marker, 1))

        result = run_check(project, fail="yes")
        assert result.returncode == 2, result.stderr
        assert "Save" in result.stderr
        assert "Start with" in result.stderr
        assert not result.stdout

    @pytest.mark.parametrize(
        "change,missing",
        [
            ({"cls": "OtherClass"}, "Save"),
            ({"child": "<skipped/>"}, "Save"),
            ({"child": "<failure/>"}, "Save"),
            ({"child": "<error/>"}, "Save"),
            ({"name": "reads values"}, "Read"),
            ({"status": "pending"}, "Read"),
            ({"path": "other.test.ts"}, "Read"),
        ],
    )
    def test_requires_exact_passes(self, project, change, missing):
        result = run_check(project, **change)
        assert result.returncode == 1
        assert f"Missing pass for {missing}" in result.stderr

    def test_requires_a_passing_descendant(self, project):
        result = run_check(project, name="different suite", title="reads value")
        assert result.returncode == 1
        assert "Missing pass for Read" in result.stderr

    def test_requires_a_passing_case(self, project):
        (project / "frontend/src/read.test.ts").write_text(
            'it("reads value", () => {});'
        )
        result = run_check(project)
        assert result.returncode == 1
        assert "Missing pass for Read" in result.stderr

    def test_rejects_mixed_quote_duplicates(self, project):
        (project / "frontend/src/read.test.ts").write_text(
            """describe("reads value", () => {});
it('reads value', () => {});"""
        )
        result = run_check(project)
        assert result.returncode == 2
        assert "Missing unique test" in result.stderr

    def test_propagates_runner_failure(self, project):
        result = run_check(project, fail="yes")
        assert result.returncode == 17
        assert "runner diagnostic" in result.stderr

    def test_rejects_an_empty_map(self, project):
        (project / "APP-MAP.md").write_text("### First tests by workflow\n")
        result = run_check(project)
        assert result.returncode == 2
        assert "No workflows" in result.stderr

    @pytest.mark.parametrize(
        "line",
        [
            "- Start with [broken]",
            "- **Save** — [save](backend/app/store.py). Start with [test_save](backend/tests/unit/store/test_store.py).",
        ],
    )
    def test_refuses_incomplete_inventory(self, project, line):
        with (project / "APP-MAP.md").open("a") as out:
            print(line, file=out)
        result = run_check(project)
        assert result.returncode == 2
        assert "Cannot verify APP-MAP.md" in result.stderr
