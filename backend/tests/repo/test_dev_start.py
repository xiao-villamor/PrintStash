"""The local launcher owns its two children and leaves existing services alone."""

import os
import signal
import subprocess
import time
from pathlib import Path

import pytest

from tests.paths import REPO_ROOT


@pytest.fixture
def launch(tmp_path: Path):
    bindir = tmp_path / "bin"
    bindir.mkdir()

    def stub(path, body):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("#!/bin/bash\nset -eu\n" + body)
        path.chmod(0o700)

    origin = tmp_path / "dev_start.sh"
    origin.write_bytes((REPO_ROOT / "dev_start.sh").read_bytes())
    stub(bindir / "pkill", 'echo "$*" >> "$OUT/unowned"')
    stub(bindir / "sleep", "exec /bin/sleep 0.02")
    stub(
        bindir / "curl",
        """
        test -f "$OUT/backend.pid"
        echo check >> "$OUT/probes"
        test "$(wc -l < "$OUT/probes")" -gt "$PENDING"
    """,
    )
    backend = tmp_path / "backend/.venv/bin/python"
    stub(
        backend,
        """
        case "$*" in
          -) exit "$PORT_CHECK" ;;
          "-m app.db.migrate") touch "$OUT/prepared"; exit 0 ;;
          "-m uvicorn "*)
            if [ "$API_EXIT" != 0 ]; then exit "$API_EXIT"; fi
            echo $$ > "$OUT/backend.pid"
            exec /bin/sleep 30 ;;
          *) exit 99 ;;
        esac
        """,
    )
    frontend = """
        echo "$*" > "$OUT/frontend.args"
        echo $$ > "$OUT/frontend.pid"
        if [ "$VITE_EXIT" != 0 ]; then exit "$VITE_EXIT"; fi
        exec /bin/sleep 30
    """
    stub(bindir / "pnpm", frontend)
    stub(tmp_path / "frontend/node_modules/.bin/vite", frontend)
    children = []

    def start(*, port_check=0, vite_exit=0, api_exit=0, pending=0):
        proc = subprocess.Popen(
            ["/bin/bash", origin],
            cwd=tmp_path,
            start_new_session=True,
            env={
                "PATH": f"{bindir}:/bin:/usr/bin",
                "OUT": str(tmp_path),
                "PORT_CHECK": str(port_check),
                "API_EXIT": str(api_exit),
                "PENDING": str(pending),
                "VITE_EXIT": str(vite_exit),
            },
        )
        children.append(proc)
        return proc

    yield start

    for child in children:
        try:
            os.killpg(child.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        child.wait(timeout=5)


class TestDevStart:
    def test_refuses_a_busy_port_before_setup(self, launch, tmp_path):
        process = launch(port_check=19, vite_exit=2)
        assert process.wait(timeout=8) == 19
        assert not (tmp_path / "prepared").exists()
        assert not (tmp_path / "unowned").exists()

    def test_propagates_server_failure(self, launch, tmp_path):
        process = launch(vite_exit=7)
        assert process.wait(timeout=8) == 7
        assert (tmp_path / "prepared").is_file()
        assert not (tmp_path / "unowned").exists()
        with pytest.raises(ProcessLookupError):
            os.kill(int((tmp_path / "backend.pid").read_text()), 0)

    def test_stops_before_vite_if_the_backend_exits(self, launch, tmp_path):
        process = launch(api_exit=23)
        assert process.wait(timeout=5) == 23
        assert not (tmp_path / "frontend.pid").exists()

    @pytest.mark.parametrize("pending", [0, 16])
    def test_stops_only_its_servers(self, launch, tmp_path, pending):
        process = launch(pending=pending)
        deadline = time.monotonic() + 8
        while not (tmp_path / "frontend.pid").exists():
            assert process.poll() is None and time.monotonic() < deadline
            time.sleep(0.02)

        process.terminate()
        assert process.wait(timeout=5) == 143
        assert not (tmp_path / "unowned").exists()
        assert len((tmp_path / "probes").read_text().splitlines()) == pending + 1
        assert "--strictPort" in (tmp_path / "frontend.args").read_text().split()
        for server in ("backend", "frontend"):
            with pytest.raises(ProcessLookupError):
                os.kill(int((tmp_path / f"{server}.pid").read_text()), 0)
