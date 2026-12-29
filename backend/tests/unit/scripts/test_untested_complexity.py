"""The ranking must put complex code that no test runs first, and count its paths right."""

import ast
import json
from pathlib import Path

import pytest

from scripts import untested_complexity

TANGLED = """
def tangled(a, b):
    if a and b:
        return [x for x in a if x]
    try:
        return a if b else b
    except ValueError:
        return None

class Shelf:
    def tidy(self):
        def inner():
            if self:
                return 1
        return inner
"""


def _measured(covered: int) -> dict:
    return {
        "summary": {
            "num_statements": 6,
            "num_branches": 4,
            "covered_lines": covered,
            "covered_branches": 0,
        }
    }


@pytest.fixture
def backend(tmp_path: Path) -> Path:
    for name in ("app/tested.py", "app/untested.py", "tests/helper.py"):
        path = tmp_path / name
        path.parent.mkdir(exist_ok=True)
        path.write_text(TANGLED)
    return tmp_path


def _report(**files: dict) -> dict:
    return {"meta": {"branch_coverage": True}, "files": files}


class TestComplexity:
    @pytest.mark.parametrize(
        ("body", "paths"),
        [
            ("return 1", 1),
            ("return 1 if a else 2", 2),
            ("return a and b and c", 3),
            ("return [x for x in a]", 2),
            ("while a: pass", 2),
            ("match a:\n  case 1: pass\n  case _: pass", 3),
            ("def inner():\n  if a: pass", 1),
        ],
    )
    def test_counts_the_paths_of_one_function(self, body: str, paths: int) -> None:
        indented = body.replace("\n", "\n    ")
        function = ast.parse(f"def f(a, b, c):\n    {indented}").body[0]
        assert isinstance(function, ast.FunctionDef)

        assert untested_complexity.complexity(function) == paths


class TestRank:
    def test_puts_the_untested_copy_before_the_tested_one(self, backend: Path) -> None:
        report = _report(
            **{
                "app/tested.py": {"functions": {"tangled": _measured(10)}},
                "app/untested.py": {"functions": {"tangled": _measured(0)}},
            }
        )

        worst, best = untested_complexity.rank(report, backend)

        assert (worst.location, worst.coverage) == ("app/untested.py:2", 0)
        assert best.score == best.complexity == worst.complexity == 6
        assert worst.score == 42

    def test_names_nested_functions_as_coverage_does(self, backend: Path) -> None:
        names = ["Shelf.tidy", "Shelf.tidy.inner"]
        report = _report(
            **{"app/untested.py": {"functions": {name: _measured(0) for name in names}}}
        )

        found = untested_complexity.rank(report, backend)

        assert sorted(finding.name for finding in found) == names

    def test_ranks_only_production_code_still_there(self, backend: Path) -> None:
        report = _report(
            **{
                "tests/helper.py": {"functions": {"tangled": _measured(0)}},
                "app/deleted.py": {"functions": {"tangled": _measured(0)}},
                "app/tested.py": {"functions": {"renamed": _measured(0)}},
            }
        )

        assert untested_complexity.rank(report, backend) == []


class TestMain:
    def test_refuses_a_report_without_branches(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        path = tmp_path / "coverage.json"
        path.write_text(json.dumps({"meta": {"branch_coverage": False}, "files": {}}))

        assert untested_complexity.main([str(path)]) == 2
        assert "no branch coverage" in capsys.readouterr().err
