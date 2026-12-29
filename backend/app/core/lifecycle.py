"""Statecharts declared once, checked on every write and drawn for a reader."""

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from enum import Enum
from typing import Protocol


class LifecycleError(ValueError):
    """A write asked for a step that the lifecycle does not have."""


@dataclass(frozen=True, slots=True)
class Step[S: str]:
    """What moves a record out of any of ``sources`` and into ``target``."""

    event: str
    sources: frozenset[S]
    target: S


class Stateful[S: str](Protocol):
    state: S


def _name(state: str) -> str:
    return str(state.value) if isinstance(state, Enum) else state


class Lifecycle[S: str]:
    """The states of one kind of record and every step between them.

    A state that nothing reaches, or that a record can enter and never leave
    without being declared an end, is refused when the lifecycle is built.
    ``starts`` says how a record can be created in each of its first states.
    ``groups`` names states that behave alike, drawn as one enclosing state.
    """

    def __init__(
        self,
        name: str,
        *,
        starts: Mapping[S, str],
        ends: Iterable[S],
        steps: Iterable[Step[S]],
        groups: Mapping[str, frozenset[S]] | None = None,
    ) -> None:
        self.name = name
        self.starts = dict(starts)
        self.ends = frozenset(ends)
        self.steps = tuple(steps)
        self.groups = dict(groups or {})
        self._targets: dict[S, set[S]] = {}
        for step in self.steps:
            for source in step.sources:
                self._targets.setdefault(source, set()).add(step.target)
        self.states = frozenset(
            {*self.starts, *self.ends, *self._targets}
            | {step.target for step in self.steps}
        )
        self._refuse_traps()

    def _refuse_traps(self) -> None:
        reached = set(self.starts)
        pending = list(self.starts)
        while pending:
            for target in self._targets.get(pending.pop(), set()) - reached:
                reached.add(target)
                pending.append(target)
        for problem, states in (
            ("unreachable", self.states - reached),
            ("cannot be left", self.states - self.ends - self._targets.keys()),
            ("ends but can be left", self.ends & self._targets.keys()),
        ):
            if states:
                names = ", ".join(sorted(_name(state) for state in states))
                raise LifecycleError(f"{self.name}: {problem}: {names}")

    def allows(self, source: S, target: S) -> bool:
        return target in self._targets.get(source, ())

    def require(self, source: S, target: S) -> None:
        """Accept a step of the lifecycle, or a write that changes nothing."""
        if source != target and not self.allows(source, target):
            raise LifecycleError(
                f"{self.name}: {_name(source)} -> {_name(target)} is not a step"
            )

    def enter(self, record: Stateful[S], target: S) -> None:
        self.require(record.state, target)
        record.state = target

    def diagram(self) -> str:
        """The Mermaid source of the statechart."""
        lines = ["stateDiagram-v2"]
        for title, members in self.groups.items():
            lines.append(f'    state "{title}" as {_identifier(title)} {{')
            lines += [f"        {name}" for name in sorted(map(_name, members))]
            lines.append("    }")
        lines += [
            f"    [*] --> {_name(state)}: {event}"
            for state, event in self.starts.items()
        ]
        events: dict[tuple[str, str], list[str]] = {}
        for step in self.steps:
            for source in self._drawn_sources(step):
                events.setdefault((source, _name(step.target)), []).append(step.event)
        lines += [
            f"    {source} --> {target}: {', '.join(labels)}"
            for (source, target), labels in events.items()
        ]
        lines += [f"    {name} --> [*]" for name in sorted(map(_name, self.ends))]
        return "\n".join(lines) + "\n"

    def _drawn_sources(self, step: Step[S]) -> list[str]:
        remaining = set(step.sources)
        drawn = []
        for title, members in self.groups.items():
            if members <= remaining and step.target not in members:
                drawn.append(_identifier(title))
                remaining -= members
        return drawn + sorted(_name(s) for s in remaining if s != step.target)


def _identifier(title: str) -> str:
    return title.lower().replace(" ", "_")
