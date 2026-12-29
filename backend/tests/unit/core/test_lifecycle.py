"""A lifecycle refuses undeclared steps and is drawn exactly as it is enforced.

If this fails, a record could move in a way no diagram shows, or a diagram could
promise a step the application rejects.
"""

import re
from collections.abc import Mapping
from types import SimpleNamespace

import pytest
from hypothesis import given
from hypothesis import strategies as st

from app.core.lifecycle import Lifecycle, LifecycleError, Step

_NAMES = ("draft", "open", "held", "closed")


def _lifecycle(
    steps: list[tuple[str, set[str], str]],
    *,
    starts: tuple[str, ...] = ("draft",),
    ends: tuple[str, ...] = ("closed",),
    groups: Mapping[str, set[str]] | None = None,
) -> Lifecycle[str]:
    return Lifecycle(
        "Ticket",
        starts=dict.fromkeys(starts, "created"),
        ends=ends,
        steps=[Step(event, frozenset(sources), to) for event, sources, to in steps],
        groups={name: frozenset(states) for name, states in (groups or {}).items()},
    )


def _ticket(groups: Mapping[str, set[str]] | None = None) -> Lifecycle[str]:
    return _lifecycle(
        [
            ("opened", {"draft"}, "open"),
            ("held", {"open"}, "held"),
            ("resumed", {"held"}, "open"),
            ("closed", {"open", "held"}, "closed"),
        ],
        groups=groups,
    )


def _drawn_steps(lifecycle: Lifecycle[str]) -> set[tuple[str, str, str]]:
    """Every step a reader sees, with an enclosing state read as its members."""
    members = {
        title.lower().replace(" ", "_"): states
        for title, states in lifecycle.groups.items()
    }
    return {
        (event, source, target)
        for origin, target, events in re.findall(
            r"^    (\w+) --> (\w+): (.+)$", lifecycle.diagram(), re.MULTILINE
        )
        for source in members.get(origin, {origin})
        for event in events.split(", ")
    }


class TestEnter:
    def test_moves_along_a_declared_step(self) -> None:
        ticket = SimpleNamespace(state="draft")

        _ticket().enter(ticket, "open")

        assert ticket.state == "open"

    def test_accepts_the_state_it_already_has(self) -> None:
        ticket = SimpleNamespace(state="closed")

        _ticket().enter(ticket, "closed")

        assert ticket.state == "closed"

    @pytest.mark.parametrize(
        ("source", "target"),
        [("draft", "closed"), ("open", "draft"), ("closed", "open")],
        ids=["skips-a-step", "goes-back", "leaves-an-end"],
    )
    def test_refuses_any_other_step(self, source: str, target: str) -> None:
        ticket = SimpleNamespace(state=source)

        with pytest.raises(LifecycleError, match=f"Ticket: {source} -> {target}"):
            _ticket().enter(ticket, target)

        assert ticket.state == source


class TestDeclaration:
    @pytest.mark.parametrize(
        ("steps", "problem"),
        [
            (
                [("closed", {"draft"}, "closed"), ("opened", {"draft"}, "open")],
                "cannot be left: open",
            ),
            (
                [("closed", {"draft"}, "closed"), ("found", {"held"}, "closed")],
                "unreachable: held",
            ),
            (
                [("closed", {"draft"}, "closed"), ("reopened", {"closed"}, "draft")],
                "ends but can be left: closed",
            ),
        ],
        ids=["trap", "unreachable", "end-with-an-exit"],
    )
    def test_refuses_a_broken_chart(
        self, steps: list[tuple[str, set[str], str]], problem: str
    ) -> None:
        with pytest.raises(LifecycleError, match=problem):
            _lifecycle(steps)


class TestDiagram:
    def test_draws_an_enclosing_state_once(self) -> None:
        diagram = _ticket({"In progress": {"open", "held"}}).diagram()

        assert "    in_progress --> closed: closed\n" in diagram
        assert "open --> closed" not in diagram
        assert "held --> closed" not in diagram

    @given(
        extra=st.lists(
            st.tuples(
                st.sampled_from(["approved", "returned", "edited"]),
                st.sets(st.sampled_from(["draft", "open", "held"]), min_size=1),
                st.sampled_from(_NAMES),
            )
        ),
        group=st.sets(st.sampled_from(_NAMES), min_size=2),
    )
    def test_draws_every_step(
        self, extra: list[tuple[str, set[str], str]], group: set[str]
    ) -> None:
        steps = [("moved", set(_NAMES[:-1]), name) for name in _NAMES] + extra
        lifecycle = _lifecycle(steps, groups={"In progress": group})

        assert _drawn_steps(lifecycle) == {
            (event, source, target)
            for event, sources, target in steps
            for source in sources
            if source != target
        }
