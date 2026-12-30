"""A focused test never runs against code the checkout no longer has.

`scripts/warm_pytest.py` runs one test file from a process that imported the application
earlier. Serving yesterday's module would turn a red test green, so every doubt about what
the server loaded has to end in a new import or in an ordinary run.
"""

from __future__ import annotations

import os
import shutil
import signal
import subprocess
import sys
import time
from collections.abc import Iterator
from pathlib import Path

import pytest

from tests.paths import BACKEND_DIR, REPO_ROOT

TEST = "tests/unit/test_value.py"
RUN = "scripts/warm_pytest.py"
PATIENCE = 30


class Checkout:
    """A small backend whose ordinary runs leave the word `cold` behind."""

    def __init__(self, root: Path) -> None:
        self.backend = root / "backend"
        self.cache = root / "cache"
        self.write("app/__init__.py", "")
        self.write("app/main.py", "import os\nfrom app.value import VALUE\n")
        self.value("one")
        self.write("tests/__init__.py", "")
        self.write("tests/unit/__init__.py", "")
        self.write("tests/repo/test_rule.py", "def test_rule():\n    pass\n")
        self.write("pyproject.toml", "[tool.pytest.ini_options]\naddopts = '-s'\n")
        self.write("uv.lock", "")
        self.expects("one")
        shutil.copy(BACKEND_DIR / "tests/_storage_root.py", self.backend / "tests")
        for source in (BACKEND_DIR / RUN, REPO_ROOT / "scripts/heavy.py"):
            target = root / source.relative_to(REPO_ROOT)
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy(source, target)
        uv = root / "bin/uv"
        uv.parent.mkdir()
        uv.write_text(
            f'#!/bin/sh\necho cold\nshift 2\nexec {sys.executable} -m pytest "$@"\n'
        )
        uv.chmod(0o755)
        self.environment = {
            "PATH": f"{uv.parent}{os.pathsep}{os.defpath}",
            "HOME": str(root),
            "XDG_CACHE_HOME": str(self.cache),
            "PRINTSTASH_TEST_WARM_IDLE": "60",
            "PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1",
        }

    def write(self, name: str, text: str) -> None:
        path = self.backend / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)

    def value(self, value: str) -> None:
        self.write("app/value.py", f"VALUE = {value!r}\n")

    def expects(self, value: str) -> None:
        self.write(
            TEST,
            "import os, sys\n"
            "loaded = 'app.value' in sys.modules\n"
            "from app.value import VALUE\n\n"
            "def test_value():\n"
            "    print('imported before:', loaded, 'marker:', os.environ.get('MARKER'))\n"
            f"    assert VALUE == {value!r}\n",
        )

    def start(self, *arguments: str, **environment: str) -> subprocess.Popen[str]:
        return subprocess.Popen(
            [sys.executable, RUN, "run", "--", *(arguments or (TEST,))],
            cwd=self.backend,
            env={**self.environment, **environment},
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
        )

    def run(self, *arguments: str, **environment: str) -> tuple[int, str]:
        process = self.start(*arguments, **environment)
        output, _ = process.communicate(timeout=PATIENCE)
        return process.returncode, output

    def sockets(self) -> list[Path]:
        return list(self.cache.glob("printstash/warm/*.sock"))

    def warm(self) -> None:
        self.run()
        self.wait(lambda: bool(self.sockets()))

    def wait(self, happened) -> None:
        deadline = time.monotonic() + PATIENCE
        while not happened():
            assert time.monotonic() < deadline, "it never happened"
            time.sleep(0.05)

    def stop(self) -> None:
        subprocess.run(
            [sys.executable, RUN, "stop"],
            cwd=self.backend,
            env=self.environment,
            check=True,
            timeout=PATIENCE,
        )


@pytest.fixture
def checkout(tmp_path: Path) -> Iterator[Checkout]:
    made = Checkout(tmp_path)
    yield made
    made.stop()


class TestWarmRun:
    def test_the_second_run_starts_with_the_application_loaded(self, checkout):
        _, first = checkout.run()
        checkout.wait(checkout.sockets)

        status, second = checkout.run()

        assert "cold" in first
        assert status == 0, second
        assert "cold" not in second
        assert "imported before: True" in second

    def test_edited_code_is_what_the_next_run_tests(self, checkout):
        checkout.warm()
        checkout.value("another")

        stale, _ = checkout.run()
        checkout.expects("another")
        status, output = checkout.run()

        assert stale == 1
        assert status == 0, output
        assert "cold" not in output

    def test_a_restored_older_file_counts_as_a_change(self, checkout):
        """`git checkout` or `cp -p` can leave a file older than what was loaded."""
        checkout.warm()
        checkout.value("another")
        os.utime(checkout.backend / "app/value.py", (1, 1))

        assert checkout.run()[0] == 1

    def test_a_data_file_read_during_the_import_counts_as_code(self, checkout):
        checkout.write("data.txt", "one")
        checkout.write(
            "app/value.py",
            "from pathlib import Path\n"
            "VALUE = (Path(__file__).parents[1] / 'data.txt').read_text()\n",
        )
        checkout.warm()
        checkout.write("data.txt", "another")

        assert checkout.run()[0] == 1

    def test_code_that_does_not_import_fails_in_an_ordinary_run(self, checkout):
        checkout.warm()
        checkout.write("app/value.py", "raise RuntimeError('broken module')\n")

        status, output = checkout.run()

        assert status not in (0, 5)
        assert "cold" in output
        assert "broken module" in output

    def test_changed_dependencies_go_back_to_uv(self, checkout):
        checkout.warm()
        checkout.write("uv.lock", "another = 1\n")

        assert "cold" in checkout.run()[1]

    def test_a_setting_the_import_reads_gets_its_own_process(self, checkout):
        checkout.warm()

        assert "cold" in checkout.run(VAULT_LOG_LEVEL="DEBUG")[1]

    def test_a_run_sees_its_own_environment(self, checkout):
        checkout.warm()

        output = checkout.run(MARKER="mine")[1]

        assert "marker: mine" in output
        assert "cold" not in output

    def test_a_failure_keeps_its_exit_status(self, checkout):
        checkout.warm()
        checkout.expects("something else")

        assert checkout.run()[0] == 1

    def test_no_run_changes_what_the_next_one_starts_from(self, checkout):
        checkout.write(
            TEST,
            "import app.value\n\n"
            "def test_value():\n"
            "    assert app.value.VALUE == 'one'\n"
            "    app.value.VALUE = 'changed'\n",
        )
        checkout.warm()

        assert [checkout.run()[0] for _ in range(2)] == [0, 0]


class TestInterruption:
    def test_a_run_ends_with_its_client(self, checkout):
        checkout.write(
            TEST,
            "import os, time\nfrom pathlib import Path\n\n"
            "def test_value():\n"
            "    Path('pid.new').write_text(str(os.getpid()))\n"
            "    os.rename('pid.new', 'pid')\n"
            "    time.sleep(60)\n",
        )
        checkout.write("tests/unit/test_quick.py", "def test_quick():\n    pass\n")
        checkout.run("tests/unit/test_quick.py")
        checkout.wait(checkout.sockets)
        client = checkout.start()
        written = checkout.backend / "pid"
        checkout.wait(written.exists)

        client.send_signal(signal.SIGKILL)
        client.communicate(timeout=PATIENCE)

        checkout.wait(lambda: not Path(f"/proc/{written.read_text()}").exists())
        assert "cold" not in checkout.run("tests/unit/test_quick.py")[1]

    def test_a_second_run_does_not_wait_for_the_first(self, checkout):
        checkout.write(
            TEST,
            "import time\nfrom pathlib import Path\n\n"
            "def test_value():\n"
            "    Path('started').touch()\n"
            "    while not Path('finish').exists():\n"
            "        time.sleep(0.05)\n",
        )
        checkout.write("tests/unit/test_quick.py", "def test_quick():\n    pass\n")
        checkout.run("tests/unit/test_quick.py")
        checkout.wait(checkout.sockets)
        first = checkout.start()
        checkout.wait((checkout.backend / "started").exists)

        status, output = checkout.run("tests/unit/test_quick.py")
        checkout.write("finish", "")
        first.communicate(timeout=PATIENCE)

        assert (status, "cold" in output) == (0, True)
        assert first.returncode == 0


class TestOrdinaryRuns:
    @pytest.mark.parametrize(
        "arguments",
        [
            pytest.param(("tests/unit",), id="directory"),
            pytest.param(("tests/repo/test_rule.py",), id="repository-rule"),
            pytest.param((TEST, "tests/repo/test_rule.py"), id="two-files"),
            pytest.param((TEST, "-n", "2"), id="workers"),
            pytest.param((TEST, "--cov"), id="coverage"),
            pytest.param((TEST, "--testmon-forceselect"), id="recording"),
        ],
    )
    def test_leaves_no_server_behind(self, checkout, arguments):
        checkout.run(*arguments)

        assert not checkout.sockets()
        assert not self._servers(checkout)

    @pytest.mark.parametrize(
        "environment",
        [{"PRINTSTASH_TEST_WARM": "0"}, {"CI": "true"}],
        ids=["off", "ci"],
    )
    def test_can_be_turned_off(self, checkout, environment):
        checkout.run(**environment)

        assert not self._servers(checkout)

    def test_a_server_leaves_when_nobody_uses_it(self, checkout):
        checkout.environment["PRINTSTASH_TEST_WARM_IDLE"] = "0.5"
        checkout.warm()

        checkout.wait(lambda: not checkout.sockets() and not self._servers(checkout))

    @staticmethod
    def _servers(checkout: Checkout) -> list[str]:
        found = subprocess.run(
            ["pgrep", "-f", f"{checkout.backend}/{RUN} serve"],
            capture_output=True,
            text=True,
        )
        return found.stdout.split()


class TestLanes:
    def test_the_affected_lane_selects(self) -> None:
        """Testmon silently runs everything when `-m` comes without forced selection."""
        lanes = (BACKEND_DIR / "scripts/test.sh").read_text(encoding="utf-8")
        [lane] = [
            line for line in lanes.splitlines() if "testmon" in line and " -m " in line
        ]

        assert "--testmon-forceselect" in lane.split()
