"""Frozen input to a lot preview or closure, without any UI or ORM state."""

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class AttemptCharge:
    attempt_id: int
    version: int
    currency: str | None
    total_micros: int | None
    estimated: bool
    missing: tuple[str, ...]
    breakdown: dict[str, object]
