"""The published statecharts are the ones the application enforces.

A failure means a guide shows an old lifecycle, a state was added without saying
how a record enters and leaves it, or a write skips the check.
"""

import ast
from enum import EnumType
from pathlib import Path

import pytest
from sqlmodel import SQLModel

from app.core.lifecycle import Lifecycle
from scripts.lifecycles import CHARTS, GUIDE, guide
from tests.paths import REPO_ROOT

APP = REPO_ROOT / "backend" / "app"
CHECKED = {"PrintJobState", "InboxItemState"}


def _unchecked_writes(source: str) -> list[int]:
    """Lines that assign a state of a checked lifecycle to an attribute."""
    return [
        node.lineno
        for node in ast.walk(ast.parse(source))
        if isinstance(node, ast.Assign)
        and any(isinstance(target, ast.Attribute) for target in node.targets)
        and any(
            isinstance(value, ast.Attribute)
            and isinstance(value.value, ast.Name)
            and value.value.id in CHECKED
            and value.attr.isupper()
            for value in (
                [node.value.body, node.value.orelse]
                if isinstance(node.value, ast.IfExp)
                else [node.value]
            )
        )
    ]


class TestLifecycles:
    def test_the_guide_matches_the_code(self) -> None:
        assert GUIDE.read_text(encoding="utf-8") == guide(), (
            "run `uv run python -m scripts.lifecycles` in backend/"
        )

    @pytest.mark.parametrize(
        ("model", "chart"), CHARTS.items(), ids=[model.__name__ for model in CHARTS]
    )
    def test_covers_every_state(
        self, model: type[SQLModel], chart: Lifecycle[str]
    ) -> None:
        states = model.model_fields["state"].annotation

        assert isinstance(states, EnumType)
        assert chart.states == set(states)

    def test_every_assignment_is_checked(self) -> None:
        unchecked = [
            f"{path.relative_to(APP)}:{line}"
            for path in sorted(Path(APP).rglob("*.py"))
            for line in _unchecked_writes(path.read_text(encoding="utf-8"))
        ]

        assert not unchecked, f"use the lifecycle's enter(): {unchecked}"

    @pytest.mark.parametrize(
        "source",
        [
            "job.state = PrintJobState.FAILED",
            "job.state = PrintJobState.FAILED if lost else PrintJobState.CANCELLED",
        ],
        ids=["plain", "conditional"],
    )
    def test_recognizes_an_unchecked_assignment(self, source: str) -> None:
        assert _unchecked_writes(source) == [1]
