"""Read a page of Moonraker's job list, and tell which jobs in it are over.

A history job can say that it ended while its print goes on, and before 0.9 it
can say ``in_progress`` for good. Moonraker 0.8 closes only the job it is
following, so a crash or a power cut leaves that one open. Later versions mark
it ``interrupted`` when they start.

Jobs come in the order of their IDs, which a change of the printer's clock does
not affect. A printer runs one job at a time, so any job with another behind it
has ended.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from .history import ProviderRun
from .moonraker_errors import MoonrakerError
from .moonraker_runs import IN_PROGRESS, HistoryEntryError, run_from_history_job


def listed_jobs(payload: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    result = payload.get("result")
    jobs = result.get("jobs") if isinstance(result, Mapping) else None
    if not isinstance(jobs, list):
        raise MoonrakerError("invalid Moonraker history: expected a job list")
    if not all(isinstance(job, Mapping) for job in jobs):
        raise MoonrakerError("invalid Moonraker history: expected job objects")
    return jobs


def is_open(job: Mapping[str, Any]) -> bool:
    return job.get("status") == IN_PROGRESS


def is_same_job(job: Mapping[str, Any], other: Mapping[str, Any]) -> bool:
    return (job.get("job_id"), job.get("start_time")) == (
        other.get("job_id"),
        other.get("start_time"),
    )


def ended_runs(jobs: Sequence[Mapping[str, Any]]) -> tuple[ProviderRun, ...]:
    """The runs of jobs whose prints are over, by the start the printer noted.

    An open job among them was abandoned, which later versions call
    ``interrupted``.
    """
    runs: list[tuple[float, ProviderRun]] = []
    for job in jobs:
        ended = {**job, "status": "interrupted"} if is_open(job) else job
        try:
            run = run_from_history_job(ended)
        except HistoryEntryError as exc:
            raise MoonrakerError(str(exc)) from exc
        if run is not None:
            runs.append((job["start_time"], run))
    runs.sort(key=lambda entry: entry[0])
    return tuple(run for _, run in runs)
