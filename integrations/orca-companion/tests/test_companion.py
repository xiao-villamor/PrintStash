"""The desktop listener grants local access only to the engine wire protocol.

An unsafe SSH option or stale endpoint must fail before accepting work.
Disconnects must leave neither a running handler nor a reusable desktop socket.
"""

import json
import select
import socket
import stat
import subprocess
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path

import pytest

import companion

ROOT = Path(__file__).resolve().parents[1]
CLI = ROOT / "printstash-orca-companion"
CLIENT = ROOT.parent / "orca-engine" / "printstash-orca-client"


@pytest.fixture
def desktop():
    with tempfile.TemporaryDirectory() as private:
        root = Path(private)
        config = root / "orca.json"
        config.write_text("{}")
        config.chmod(0o600)
        yield root, config, root / "desk"


def _arguments(config, endpoint):
    return ["--config", str(config), "--socket", str(endpoint)]


@contextmanager
def _listening(config, endpoint):
    process = subprocess.Popen(
        [CLI, *_arguments(config, endpoint)],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    try:
        assert select.select([process.stdout], [], [], 8)[0]
        assert process.stdout.readline(), process.stderr.read()
        yield process
    finally:
        if process.poll() is None:
            process.terminate()
        try:
            out, err = process.communicate(timeout=8)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()
            raise
        assert process.returncode == 0, (out, err)


def _child(pid):
    children = Path(f"/proc/{pid}/task/{pid}/children")
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        current = children.read_text().split()
        if current:
            return int(current[0])
        time.sleep(0.01)
    raise AssertionError("The handler did not accept the request")


class TestCompanion:
    def test_bridges_an_installed_engine_refusal(self, desktop):
        root, config, endpoint = desktop
        client = root / "client.json"
        client.write_text(json.dumps({"socket": str(endpoint)}))

        with _listening(config, endpoint):
            assert endpoint.is_socket()
            assert stat.S_IMODE(endpoint.stat().st_mode) == 0o600
            for _ in range(2):
                reply = subprocess.run(
                    [CLIENT, "--config", client, "catalog"],
                    cwd=root,
                    check=False,
                    capture_output=True,
                    timeout=12,
                )
                assert reply.returncode == 1
                refusal = json.loads(reply.stdout)
                assert refusal["code"] == "unavailable"
                assert "installation path" in refusal["error"]

        assert set(root.iterdir()) == {client, config}

    def test_reaps_a_half_open_connection(self, desktop):
        root, config, endpoint = desktop

        with socket.socket(socket.AF_UNIX) as connection:
            connection.settimeout(4)
            with _listening(config, endpoint) as process:
                connection.connect(str(endpoint))
                handler = _child(process.pid)

            assert connection.recv(1) == b""
            assert not Path(f"/proc/{handler}").exists()
        assert list(root.iterdir()) == [config]

    def test_preserves_a_replaced_socket_name(self, desktop):
        root, config, endpoint = desktop

        with _listening(config, endpoint):
            endpoint.unlink()
            endpoint.write_bytes(b"keep")

        assert endpoint.read_bytes() == b"keep"
        assert set(root.iterdir()) == {config, endpoint}

    @pytest.mark.parametrize(
        "case", ["shared", "symlink", "write", "existing", "occupied"]
    )
    def test_rejects_untrusted_paths(self, desktop, case):
        root, config, endpoint = desktop
        with socket.socket(socket.AF_UNIX) as owner:
            if case == "shared":
                root.chmod(0o750)
            elif case == "symlink":
                link = root / "alias"
                link.symlink_to(config)
                config = link
            elif case == "write":
                config.chmod(0o620)
            elif case == "existing":
                endpoint.write_bytes(b"preserve")
            elif case == "occupied":
                owner.bind(str(endpoint))
                owner.listen(1)
            before = {path.name: path.lstat().st_ino for path in root.iterdir()}

            reply = subprocess.run(
                [CLI, *_arguments(config, endpoint)],
                check=False,
                capture_output=True,
                timeout=5,
            )

            assert reply.returncode != 0
            assert b"Traceback" not in reply.stderr
            assert {path.name: path.lstat().st_ino for path in root.iterdir()} == before

    @pytest.mark.parametrize(
        "options",
        [
            ["--ssh", "operator@nas"],
            ["--remote-socket", "/run/desk"],
            ["--port", "22"],
            ["--ssh", "operator@nas", "--remote-socket", "localhost:8080"],
            ["--ssh", "operator@nas", "--remote-socket", "/run/../outside"],
            ["--ssh", "operator@nas", "--remote-socket", "/run/%h"],
            ["--ssh", "operator@nas", "--remote-socket", "/run/name:123"],
            ["--ssh", "operator@nas -oX", "--remote-socket", "/run/desk"],
            ["--ssh", "-ProxyCommand=test", "--remote-socket", "/run/desk"],
            [
                "--ssh",
                "operator@nas",
                "--remote-socket",
                "/run/desk",
                "--identity",
                "relative",
            ],
            [
                "--ssh",
                "operator@nas",
                "--remote-socket",
                "/run/desk",
                "--port",
                "65536",
            ],
        ],
    )
    def test_prevents_ambiguous_forwarding(self, desktop, options):
        root, config, endpoint = desktop

        reply = subprocess.run(
            [CLI, *_arguments(config, endpoint), *options],
            check=False,
            capture_output=True,
            timeout=5,
        )

        assert reply.returncode == 2, reply.stderr
        assert not reply.stdout
        assert list(root.iterdir()) == [config]

    def test_requests_only_verified_remote_unix_forwarding(self, desktop):
        _, config, endpoint = desktop
        args = _arguments(config, endpoint) + [
            "--ssh",
            "operator@nas",
            "--remote-socket",
            "/run/operator/desk",
            "--identity",
            str(config),
            "--known-hosts",
            str(config),
            "--port",
            "2022",
        ]

        options = companion.parse_args(args)
        binary, *tunnel = options.tunnel
        report = subprocess.check_output([binary, "-G", *tunnel], text=True, timeout=5)

        assert binary == "/usr/bin/ssh"
        assert "sessiontype none" in report
        assert "stricthostkeychecking true" in report
        assert "exitonforwardfailure yes" in report
        assert "forwardagent no" in report
        assert "batchmode yes" in report
        assert "port 2022" in report
        assert f"userknownhostsfile {config}" in report
        assert report.count("remoteforward ") == 1
        assert "/run/operator/desk" in report
        assert str(endpoint) in report
        assert "localforward " not in report
        assert "dynamicforward " not in report

    def test_releases_local_state_when_ssh_exits(self, desktop):
        root, config, endpoint = desktop
        with socket.socket() as reserved:
            reserved.bind(("127.0.0.1", 0))
            args = _arguments(config, endpoint) + [
                "--ssh",
                "operator@127.0.0.1",
                "--remote-socket",
                "/run/operator/desk",
                "--port",
                str(reserved.getsockname()[1]),
                "--known-hosts",
                str(config),
            ]

            reply = subprocess.run(
                [CLI, *args], check=False, capture_output=True, timeout=12
            )

        assert reply.returncode == 1
        assert b"Traceback" not in reply.stderr
        assert list(root.iterdir()) == [config]
