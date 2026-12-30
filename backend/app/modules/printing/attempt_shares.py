"""Give each attempt of a print only what it added to it.

A print that its printer resumed after a power cut is one job with several
attempts. The printer's counters can go on from before the cut, and then a later
attempt reports the whole print. The job holds the whole print, and an attempt
holds the job's figure less those of the attempts before it, so that cost
reports and cost lots can add up attempts.

The interrupted attempt keeps the counters its printer resumed with. They tell
it from an attempt that was retried from the start, and a counter that was
restored from one that starts again.
"""

from __future__ import annotations

from collections.abc import Collection, Mapping, Sequence
from enum import StrEnum
from itertools import takewhile
from math import isclose

from sqlmodel import Session, col, select

from app.db.models import PrintJob
from app.db.models.production_attempts import TERMINAL, ProductionAttempt
from app.modules.printing import print_results, production_costing
from app.schemas.production_costing import JobProductionCost

_RESUMED_WITH = "resumed_with"
# No extruder feeds filament this fast, so a counter that does was restored.
_FASTEST_FEED_MM_S = 50


class Counter(StrEnum):
    """What a printer counts during a print, by its name on jobs and attempts."""

    DURATION = "actual_duration_s"
    FILAMENT = "filament_used_mm"


type Readings = Mapping[Counter, float | None]


def _figure(row: PrintJob | ProductionAttempt, counter: Counter) -> float | None:
    return (
        row.actual_duration_s if counter is Counter.DURATION else row.filament_used_mm
    )


def _set_figure(
    row: PrintJob | ProductionAttempt, counter: Counter, value: float
) -> None:
    if counter is Counter.DURATION:
        row.actual_duration_s = round(value)
    else:
        row.filament_used_mm = value


def _resumed_with(attempt: ProductionAttempt) -> Mapping[str, float | None] | None:
    return (attempt.material_evidence or {}).get(_RESUMED_WITH)


def was_resumed(attempt: ProductionAttempt) -> bool:
    return _resumed_with(attempt) is not None


def mark_resumed(attempt: ProductionAttempt, readings: Readings) -> None:
    """Keep the counters with which the printer went on after this attempt."""
    attempt.material_evidence = {
        **(attempt.material_evidence or {}),
        _RESUMED_WITH: {counter.value: readings[counter] for counter in Counter},
    }


def _was_restored(first: Readings, now: Readings) -> bool:
    """Whether the filament counter moved further than an extruder can feed."""
    length, seconds = now[Counter.FILAMENT], now[Counter.DURATION]
    first_length, first_seconds = first[Counter.FILAMENT], first[Counter.DURATION]
    if length is None or first_length is None:
        return length is not None
    if seconds is None or first_seconds is None or seconds < first_seconds:
        return False
    return length - first_length > (seconds - first_seconds + 1) * _FASTEST_FEED_MM_S


def follow_restored_length(
    earlier: Sequence[ProductionAttempt], readings: Readings
) -> bool:
    """Take a filament counter the printer restored after its first report."""
    if not earlier or (said := _resumed_with(earlier[-1])) is None:
        return False
    first = {counter: said[counter] for counter in Counter}
    if not _was_restored(first, readings):
        return False
    mark_resumed(earlier[-1], {**first, Counter.FILAMENT: readings[Counter.FILAMENT]})
    return True


def before_current(
    session: Session, job_ids: Collection[int]
) -> dict[int, list[ProductionAttempt]]:
    """The attempts each job's current one goes on from, the first one first."""
    if not job_ids:
        return {}
    retired: dict[int, list[ProductionAttempt]] = {}
    for row in session.exec(
        select(ProductionAttempt)
        .where(
            col(ProductionAttempt.job_id).in_(job_ids),
            ~col(ProductionAttempt.is_current),
        )
        .order_by(col(ProductionAttempt.job_id), col(ProductionAttempt.ordinal).desc())
    ):
        assert row.job_id is not None
        retired.setdefault(row.job_id, []).append(row)
    return {
        job_id: list(takewhile(was_resumed, rows))[::-1]
        for job_id, rows in retired.items()
    }


def _used(attempts: Sequence[ProductionAttempt], counter: Counter) -> float:
    return sum(_figure(row, counter) or 0 for row in attempts)


def _restored(
    earlier: Sequence[ProductionAttempt], counter: Counter, used: float
) -> float:
    """How much of what the earlier attempts used the printer still counts."""
    resumed_with = _resumed_with(earlier[-1]) if earlier else None
    reading = resumed_with[counter.value] if resumed_with is not None else None
    return used if reading is None else min(used, reading)


def whole_print(
    earlier: Sequence[ProductionAttempt], counter: Counter, reading: float
) -> float:
    """The figure of the whole print when its printer now counts ``reading``."""
    used = _used(earlier, counter)
    return used + max(reading - _restored(earlier, counter, used), 0)


def _added(whole: float | None, earlier: float) -> float | None:
    return None if whole is None else max(whole - earlier, 0)


def _receipt(row: PrintJob | ProductionAttempt) -> JobProductionCost | None:
    if row.production_cost is None:
        return None
    return JobProductionCost.model_validate(row.production_cost)


def _added_cost(job: PrintJob, earlier: Sequence[ProductionAttempt]) -> dict | None:
    whole = _receipt(job)
    if whole is None:
        return None
    receipts = [cost for row in earlier if (cost := _receipt(row)) is not None]
    machine = _added(whole.machine, sum(cost.machine or 0 for cost in receipts))
    material = _added(whole.material, sum(cost.material or 0 for cost in receipts))
    return whole.model_copy(
        update={
            "machine": None if machine is None else round(machine, 4),
            "material": None if material is None else round(material, 4),
            "total": round((machine or 0) + (material or 0), 4),
            "estimated": whole.estimated or any(cost.estimated for cost in receipts),
        }
    ).model_dump()


def _catalog_cost(attempt: ProductionAttempt) -> float:
    if attempt.cost is not None:
        return attempt.cost
    receipt = _receipt(attempt)
    return (receipt.material if receipt is not None else None) or 0


def take_share(
    attempt: ProductionAttempt, job: PrintJob, earlier: Sequence[ProductionAttempt]
) -> None:
    """Leave the attempt what the job holds beyond the attempts before it."""
    for counter in Counter:
        added = _added(_figure(job, counter), _used(earlier, counter))
        if added is not None:
            _set_figure(attempt, counter, added)
    attempt.filament_used_g = _added(
        job.filament_used_g, sum(row.filament_used_g or 0 for row in earlier)
    )
    attempt.filament_g_effective = _added(
        job.filament_g_effective,
        sum(row.filament_g_effective or row.filament_used_g or 0 for row in earlier),
    )
    attempt.production_cost = _added_cost(job, earlier)
    if attempt.material_extraction_state is None:
        attempt.cost = _added(job.cost, sum(map(_catalog_cost, earlier)))


def _same_print(
    session: Session, attempt: ProductionAttempt
) -> list[ProductionAttempt]:
    """Every attempt of the print this one is part of, the first one first."""
    if attempt.ordinal == 1 and not was_resumed(attempt):
        return [attempt]
    rows = session.exec(
        select(ProductionAttempt)
        .where(ProductionAttempt.historical_job_id == attempt.historical_job_id)
        .order_by(col(ProductionAttempt.ordinal))
    ).all()
    at = next(index for index, row in enumerate(rows) if row.id == attempt.id)
    first = at
    while first > 0 and was_resumed(rows[first - 1]):
        first -= 1
    last = at
    while last + 1 < len(rows) and was_resumed(rows[last]):
        last += 1
    return list(rows[first : last + 1])


def _weight_per_mm(attempts: Sequence[ProductionAttempt]) -> float | None:
    return next(
        (
            row.filament_used_g / row.filament_used_mm
            for row in attempts
            if row.filament_used_g is not None and row.filament_used_mm
        ),
        None,
    )


def _count_again(
    attempts: Sequence[ProductionAttempt],
    filled: ProductionAttempt,
    counter: Counter,
    reading: float,
) -> None:
    """Share a counter again once ``filled`` has its reading."""
    readings = [
        reading
        if row is filled
        else None
        if (figure := _figure(row, counter)) is None
        else figure
        + _restored(attempts[:index], counter, _used(attempts[:index], counter))
        for index, row in enumerate(attempts)
    ]
    weight = _weight_per_mm(attempts) if counter is Counter.FILAMENT else None
    for index, (row, said) in enumerate(zip(attempts, readings, strict=True)):
        if said is None:
            continue
        earlier = attempts[:index]
        added = whole_print(earlier, counter, said) - _used(earlier, counter)
        own_weight = _weight_per_mm([row]) or weight
        _set_figure(row, counter, added)
        if counter is Counter.FILAMENT and own_weight is not None:
            row.filament_used_g = added * own_weight


def _grow(job: PrintJob, counter: Counter, total: float) -> None:
    """Raise the job to what its attempts add up to, at the prices it had.

    It changes only when a counter started again, because then it never held
    the part that arrived late.
    """
    whole = _figure(job, counter)
    if whole is None or total < whole or isclose(total, whole):
        return
    _set_figure(job, counter, total)
    if counter is Counter.FILAMENT and whole and job.filament_used_g is not None:
        ratio = total / whole
        job.filament_used_g *= ratio
        if job.filament_g_effective is not None:
            job.filament_g_effective *= ratio
        if job.cost is not None:
            job.cost *= ratio


def whole_energy(
    earlier: Sequence[ProductionAttempt], added: float | None
) -> float | None:
    """The energy of the whole print, or None while a part of it is unknown.

    Each run meters only itself, so no reading holds the parts before it.
    """
    parts = [*(row.energy_kwh for row in earlier), added]
    known = [part for part in parts if part is not None]
    return sum(known) if len(known) == len(parts) else None


def fill_from_history(
    session: Session, attempt: ProductionAttempt, readings: Readings
) -> bool:
    """Fill the figures a past attempt lacks from what its printer kept.

    A later attempt may have held that part until now.
    """
    missing = {
        counter: reading
        for counter, reading in readings.items()
        if reading is not None and _figure(attempt, counter) is None
    }
    if not missing:
        return False
    attempts = _same_print(session, attempt)
    for counter, reading in missing.items():
        _count_again(attempts, attempt, counter, reading)
    return True


def _weigh_unweighed(
    session: Session, job: PrintJob, attempts: Sequence[ProductionAttempt]
) -> None:
    for row in attempts:
        if row.filament_used_g is None and row.filament_used_mm is not None:
            basis = print_results.filament_mass_basis(session, job)
            if basis is not None:
                row.filament_used_g = basis.grams(row.filament_used_mm)


def total_again(
    session: Session, attempt: ProductionAttempt
) -> Sequence[ProductionAttempt]:
    """Price a print again after one attempt got late figures.

    Answers the other attempts. Those of a job in the trash keep their own
    figures, because its history no longer reaches the job.
    """
    attempts = _same_print(session, attempt)
    if len(attempts) == 1:
        return ()
    *earlier, last = attempts
    job = (
        session.get(PrintJob, last.job_id)
        if last.is_current and last.job_id is not None
        else None
    )
    if job is not None:
        _weigh_unweighed(session, job, earlier)
    for row in attempts:
        production_costing.recost_attempt(row)
    if job is not None and job.deleted_at is None:
        for counter in Counter:
            _grow(job, counter, _used(attempts, counter))
        if job.state in TERMINAL:
            job.energy_kwh = whole_energy(earlier, last.energy_kwh)
            production_costing.finish_job_cost(job)
        session.add(job)
        take_share(last, job, earlier)
    return [row for row in attempts if row is not attempt]
