"""How many pytest-xdist workers ``-n auto`` means for one run.

Every worker imports the whole application before its first test: about eight
seconds of processor time and 400 MB. Four of them for one file cost more than the
file, and a development host often runs several checkouts at once.

So the count follows what was asked for and what the host has free. CI owns its
machine and always takes every core, where xdist counts physical ones: two of the four
of a hosted runner. ``-n 4`` and ``PYTEST_XDIST_AUTO_NUM_WORKERS``
stay what the caller wrote.
"""

from __future__ import annotations

import os
from collections.abc import Iterable, Mapping
from pathlib import Path

import pytest

FEWEST_FOR_SEVERAL_FILES = 2


def selected_files(arguments: Iterable[str], enough: int) -> int:
    """The test files behind the arguments, counting no further than ``enough``."""
    files: set[Path] = set()
    for argument in arguments:
        path = Path(argument.partition("::")[0]).resolve()
        for file in [path] if path.is_file() else path.rglob("test_*.py"):
            files.add(file)
            if len(files) >= enough:
                return enough
    return len(files)


def worker_count(files: int, cores: int, load: float) -> int:
    """Zero runs the tests in the pytest process itself, without a worker."""
    if files <= 1:
        return 0
    free = max(FEWEST_FOR_SEVERAL_FILES, cores - round(load))
    return min(files, cores, free)


@pytest.hookimpl(optionalhook=True)
def pytest_xdist_auto_num_workers(config: pytest.Config) -> int | None:
    """None leaves the decision to xdist."""
    return decide(config.args, os.environ)


def decide(arguments: Iterable[str], environment: Mapping[str, str]) -> int | None:
    if "PYTEST_XDIST_AUTO_NUM_WORKERS" in environment:
        return None
    cores = len(os.sched_getaffinity(0)) if hasattr(os, "sched_getaffinity") else None
    cores = cores or os.cpu_count() or 1
    if environment.get("CI"):
        return cores
    return worker_count(
        selected_files(arguments, enough=cores), cores, os.getloadavg()[0]
    )
