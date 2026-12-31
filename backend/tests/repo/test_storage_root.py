"""Two test runs at once never share a storage root.

Every test empties the root before it starts. When runs without xdist shared
`tests/_data`, each deleted the other's files, and unrelated storage tests failed.
"""

import os
import subprocess
import sys
from pathlib import Path

from tests._storage_root import owned_storage_root
from tests.paths import BACKEND_DIR

HOLD_ROOT = (
    "import os, sys\n"
    "from pathlib import Path\n"
    "from tests._storage_root import owned_storage_root\n"
    "print(owned_storage_root(Path(sys.argv[1]), os.environ), flush=True)\n"
    "input()\n"
)


def _start_run(shared: Path, *, worker: bool = False) -> subprocess.Popen[str]:
    return subprocess.Popen(
        [sys.executable, "-c", HOLD_ROOT, str(shared)],
        cwd=BACKEND_DIR,
        env=dict(
            os.environ,
            PYTEST_XDIST_WORKER="gw0" if worker else "",
            PYTEST_XDIST_TESTRUNUID="original",
        ),
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
    )


class TestPrivateStorageRoot:
    def test_concurrent_runs_own_a_root_each_until_they_end(
        self, tmp_path: Path
    ) -> None:
        shared = tmp_path / "_data"

        with _start_run(shared) as first, _start_run(shared) as second:
            assert first.stdout and second.stdout
            roots = [Path(run.stdout.readline().strip()) for run in (first, second)]
            held = set(shared.iterdir())
            for run in (first, second):
                run.communicate("\n", timeout=60)

        assert roots[0] != roots[1]
        assert held == set(roots)
        assert list(shared.iterdir()) == []

    def test_the_suite_runs_below_the_shared_directory(self) -> None:
        root = Path(os.environ["VAULT_DATA_ROOT"])

        assert root.parent == BACKEND_DIR / "tests/_data"


class TestOwnedStorageRoot:
    def test_worker_restarts_use_fresh_storage(self, tmp_path: Path) -> None:
        shared = tmp_path / "_data"
        shared.mkdir()
        existing = shared / "original-gw0"
        existing.mkdir()
        marker = existing / "keep"
        marker.write_text("unrelated")

        with (
            _start_run(shared, worker=True) as first,
            _start_run(shared, worker=True) as second,
        ):
            assert first.stdout and second.stdout
            roots = [Path(run.stdout.readline().strip()) for run in (first, second)]
            present = set(shared.iterdir())
            for run in (first, second):
                run.communicate("\n", timeout=60)

        assert len({*roots, existing}) == 3
        assert present == {*roots, existing}
        assert list(shared.iterdir()) == [existing]
        assert marker.read_text() == "unrelated"

    def test_a_run_without_xdist_gets_a_root_of_its_own(self, tmp_path: Path) -> None:
        """The gate runs under xdist, so its own root never takes this path."""
        roots = [owned_storage_root(tmp_path, {}) for _ in range(2)]

        assert roots[0] != roots[1]
        assert {root.parent for root in roots} == {tmp_path}

    def test_every_worker_of_every_run_gets_its_own(self, tmp_path: Path) -> None:
        roots = {
            owned_storage_root(
                tmp_path,
                {"PYTEST_XDIST_WORKER": worker, "PYTEST_XDIST_TESTRUNUID": run},
            )
            for run in ("one", "two")
            for worker in ("gw0", "gw1")
        }

        assert len(roots) == 4
        assert {root.parent for root in roots} == {tmp_path}
