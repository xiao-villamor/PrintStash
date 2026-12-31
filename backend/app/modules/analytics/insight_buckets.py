"""Daily counts captured from the same observations as an insight."""

from dataclasses import dataclass
from datetime import date

from pydantic import TypeAdapter


@dataclass(frozen=True)
class InsightDay:
    bucket: date
    n: int
    flagged: int


DAILY_EVIDENCE: TypeAdapter[tuple[InsightDay, ...]] = TypeAdapter(
    tuple[InsightDay, ...]
)


def daily_counts(
    population: dict[date, int] | None, flagged: dict[date, int] | None
) -> tuple[InsightDay, ...]:
    flags = flagged or {}
    return tuple(
        InsightDay(bucket, count, flags.get(bucket, 0))
        for bucket, count in sorted((population or {}).items())
    )


def encode_daily_evidence(days: tuple[InsightDay, ...]) -> str | None:
    return DAILY_EVIDENCE.dump_json(days).decode() if days else None
