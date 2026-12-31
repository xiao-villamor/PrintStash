"""A focused run stays in one process, and CI still uses every core.

One test file used to start four workers that each imported the application. On a
host with several checkouts at work that took three times the processor time of the
file itself. A wrong count here is silent: the tests pass either way, slower.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

from tests._workers import decide, selected_files, worker_count
from tests.paths import BACKEND_DIR


@pytest.fixture
def suite(tmp_path: Path) -> Path:
    for name in ("test_one.py", "nested/test_two.py", "nested/test_three.py"):
        file = tmp_path / name
        file.parent.mkdir(exist_ok=True)
        file.touch()
    (tmp_path / "conftest.py").touch()
    return tmp_path


class TestSelectedFiles:
    def test_counts_the_test_files_of_a_directory(self, suite):
        assert selected_files([str(suite)], enough=8) == 3

    def test_counts_a_file_once_for_all_its_node_ids(self, suite):
        file = suite / "test_one.py"

        assert selected_files([f"{file}::TestA", f"{file}::TestB"], enough=8) == 1

    def test_stops_once_there_is_enough(self, suite):
        assert selected_files([str(suite)], enough=2) == 2


class TestWorkerCount:
    @pytest.mark.parametrize(
        ("files", "load", "expected"),
        [
            pytest.param(0, 0.0, 0, id="nothing-selected"),
            pytest.param(1, 0.0, 0, id="one-file"),
            pytest.param(2, 0.0, 2, id="fewer-files-than-cores"),
            pytest.param(4, 0.0, 4, id="idle-host"),
            pytest.param(4, 1.2, 3, id="one-busy-core"),
            pytest.param(4, 30.0, 2, id="saturated-host"),
        ],
    )
    def test_follows_the_selection_within_the_free_cores(self, files, load, expected):
        assert worker_count(files, cores=4, load=load) == expected

    def test_never_exceeds_a_single_core(self):
        assert worker_count(4, cores=1, load=0.0) == 1


class TestDecide:
    @pytest.mark.parametrize(
        "ci", [pytest.param({}, id="host"), pytest.param({"CI": "true"}, id="ci")]
    )
    def test_leaves_an_explicit_count_to_xdist(self, suite, ci):
        environment = {**ci, "PYTEST_XDIST_AUTO_NUM_WORKERS": "3"}

        assert decide([str(suite)], environment) is None

    def test_takes_every_logical_core_in_ci(self, suite):
        available = len(os.sched_getaffinity(0))

        assert decide([str(suite)], {"CI": "true"}) == available

    def test_a_lane_runs_one_file_without_workers(self):
        environment = {
            name: value
            for name, value in os.environ.items()
            if name != "CI" and not name.startswith("PYTEST_XDIST")
        }

        run = subprocess.run(
            [
                sys.executable,
                "-m",
                "pytest",
                *("-n", "auto", "--dist", "worksteal", "-p", "no:randomly"),
                "tests/unit/core/test_host_cpus.py",
            ],
            cwd=BACKEND_DIR,
            env=environment,
            capture_output=True,
            text=True,
            check=False,
            timeout=300,
        )

        assert run.returncode == 0, run.stdout + run.stderr
        assert "workers [" not in run.stdout
