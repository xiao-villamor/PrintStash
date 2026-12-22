"""Two test runs at once never share a storage root.

Every test empties the root before it starts. When runs without xdist shared
`tests/_data`, each deleted the other's files, and unrelated storage tests failed.
"""

import os
import subprocess
import sys
from pathlib import Path

from tests.paths import BACKEND_DIR

HOLD_ROOT = (
    "import sys\n"
    "from pathlib import Path\n"
    "from tests._storage_root import private_storage_root\n"
    "print(private_storage_root(Path(sys.argv[1])), flush=True)\n"
    "input()\n"
)
REPORT_ROOT = (
    "import os\n"
    "import tests.conftest\n"
    "print(os.environ['VAULT_DATA_ROOT'], flush=True)\n"
)


def _start_run(shared: Path) -> subprocess.Popen[str]:
    return subprocess.Popen(
        [sys.executable, "-c", HOLD_ROOT, str(shared)],
        cwd=BACKEND_DIR,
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

    def test_a_run_without_xdist_gets_one(self) -> None:
        """The gate runs under xdist, so only a separate process takes this path."""
        environment = {
            name: value
            for name, value in os.environ.items()
            if not name.startswith("PYTEST_")
        }

        result = subprocess.run(
            [sys.executable, "-c", REPORT_ROOT],
            cwd=BACKEND_DIR,
            env=environment,
            capture_output=True,
            text=True,
            timeout=120,
            check=True,
        )

        root = Path(result.stdout.splitlines()[-1])
        assert root.parent == BACKEND_DIR / "tests/_data"
        assert root.name.startswith("serial-")

    def test_the_suite_runs_below_the_shared_directory(self) -> None:
        root = Path(os.environ["VAULT_DATA_ROOT"])

        assert root.parent == BACKEND_DIR / "tests/_data"
