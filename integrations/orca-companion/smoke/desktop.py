"""Opt-in real desktop round trip, including an isolated loopback SSH daemon.

The test owns every key and listener. The original engine stays behind its
normal isolation, and only the disposable client workspace receives G-code.
"""

import hashlib
import json
import os
import pwd
import shutil
import socket
import subprocess
import tempfile
import time
from contextlib import ExitStack, contextmanager
from pathlib import Path

import pytest
from smoke.native import CONFIG, IDENTIFIERS, descendants, running_native_process, stage

ROOT = Path(__file__).resolve().parents[1]
CLI = ROOT / "printstash-orca-companion"
CLIENT = ROOT.parent / "orca-engine" / "printstash-orca-client"


def _wait_for(check, *, timeout=10):
    deadline = time.monotonic() + timeout
    while not check() and time.monotonic() < deadline:
        time.sleep(0.05)
    assert check()


def _stop(process):
    if process.poll() is None:
        process.terminate()
        try:
            process.wait(timeout=12)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()
            raise


def _spawn(command, **kwargs):
    process = subprocess.Popen(
        command, stdin=subprocess.DEVNULL, start_new_session=True, **kwargs
    )
    print(Path(command[0]).name, process.pid, flush=True)
    return process


@contextmanager
def _ssh(root, trust):
    host, identity = root / "host", root / "identity"
    known, authorized = root / "known", root / "allowed"
    user = pwd.getpwuid(os.geteuid()).pw_name
    for key in (host, identity):
        subprocess.run(
            ["/usr/bin/ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", key],
            check=True,
            timeout=10,
        )
    with socket.socket() as available:
        available.bind(("127.0.0.1", 0))
        port = available.getsockname()[1]
    authorized.write_text(
        "restrict,port-forwarding " + identity.with_suffix(".pub").read_text()
    )
    authorized.chmod(0o600)
    answer = (
        f"[127.0.0.1]:{port} " + host.with_suffix(".pub").read_text() if trust else ""
    )
    known.write_text(answer)
    known.chmod(0o600)
    config = root / "sshd_config"
    config.write_text(
        f"""Port {port}
ListenAddress 127.0.0.1
HostKey {host}
PidFile {root}/pid
AuthorizedKeysFile {authorized}
AllowUsers {user}
AuthenticationMethods publickey
PasswordAuthentication no
KbdInteractiveAuthentication no
UsePAM no
PermitRootLogin no
AllowAgentForwarding no
AllowTcpForwarding remote
PermitListen none
AllowStreamLocalForwarding remote
StreamLocalBindMask 0177
StreamLocalBindUnlink no
X11Forwarding no
PermitTunnel no
PermitTTY no
MaxSessions 0
StrictModes no
"""
    )
    print("loopback port", port, flush=True)
    daemon = _spawn(["/usr/sbin/sshd", "-e", "-D", "-f", config])
    try:
        _wait_for(lambda: (root / "pid").is_file())
        yield [
            "--ssh",
            f"{user}@127.0.0.1",
            "--port",
            str(port),
            "--identity",
            identity,
            "--known-hosts",
            known,
            "--remote-socket",
            root / "server",
        ]
    finally:
        _stop(daemon)
        with socket.socket() as released:
            released.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            released.bind(("127.0.0.1", port))
    assert known.read_text() == answer


@contextmanager
def _desktop(*, remote, trust=True):
    if os.geteuid() == 0:
        raise RuntimeError("Run as a non-root desktop user")
    with tempfile.TemporaryDirectory() as private, ExitStack() as cleanup:
        root = Path(private)
        config = root / "config.json"
        shutil.copyfile(CONFIG, config)
        config.chmod(0o600)
        local = root / "desktop"
        endpoint = root / "server" if remote else local
        tunnel = cleanup.enter_context(_ssh(root, trust)) if remote else []
        client = root / "client.json"
        client.write_text(json.dumps({"socket": str(endpoint)}))
        process = _spawn([CLI, "--config", config, "--socket", local, *tunnel])
        cleanup.callback(_stop, process)
        if trust:
            _wait_for(lambda: endpoint.is_socket() or process.poll() is not None)
            assert process.poll() is None
            print("bridge children", list(descendants(process.pid)), flush=True)
        yield process, [CLIENT, "--config", client], endpoint
        _stop(process)
        assert not local.exists()
        assert not any(path.is_dir() for path in root.iterdir())
    assert not root.exists()


def _request(command, operation, work):
    process = _spawn([*command, operation], cwd=work, stdout=subprocess.PIPE)
    try:
        output, _ = process.communicate(timeout=135)
    finally:
        _stop(process)
    assert process.returncode == 0, output
    return json.loads(output)


class TestDesktop:
    @pytest.mark.parametrize("remote", [False, True], ids=["local", "ssh"])
    def test_slices_the_same_approved_project(self, tmp_path, remote):
        with _desktop(remote=remote) as (_, command, _):
            catalog = _request(command, "catalog", tmp_path)
            request = stage(tmp_path, catalog, IDENTIFIERS[0])

            assert _request(command, "validate", tmp_path) == {"valid": True}
            receipt = _request(command, "slice", tmp_path)

        assert receipt["engine"] == "OrcaSlicer"
        assert receipt["version"] == "2.5.3"
        assert receipt["binary_sha256"] == request["binary_sha256"]
        assert receipt["profile_sha256"] == request["profile_sha256"]
        assert (
            receipt["sha256"]
            == hashlib.sha256((tmp_path / "result.gcode").read_bytes()).hexdigest()
        )
        assert min(receipt[key] for key in ("seconds", "grams", "layers")) > 0
        print(
            "3DBenchy",
            *(receipt[key] for key in ("seconds", "grams", "layers", "sha256")),
        )

    def test_stopping_the_desktop_cancels_the_native_slice(self, tmp_path):
        with _desktop(remote=True) as (desktop, command, _):
            catalog = _request(command, "catalog", tmp_path)
            stage(tmp_path, catalog, IDENTIFIERS[0])
            client = _spawn([*command, "slice"], cwd=tmp_path, stdout=subprocess.PIPE)
            try:
                running_native_process(desktop)
                children = tuple(descendants(desktop.pid))
                print("cancelled descendants", children)
                _stop(desktop)
                client.wait(timeout=10)
            finally:
                _stop(client)

        assert desktop.returncode == 0
        assert client.returncode != 0
        assert not (tmp_path / "result.gcode").exists()
        assert not (tmp_path / "settings.json").exists()
        _wait_for(lambda: not any(Path(f"/proc/{pid}").exists() for pid in children))

    def test_rejects_an_unverified_host(self):
        with _desktop(remote=True, trust=False) as (process, _, endpoint):
            assert process.wait(timeout=10) == 1
            assert not endpoint.exists()
