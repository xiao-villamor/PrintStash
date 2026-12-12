"""Service tests against the compiled executables and a recording Moonraker HTTP peer."""

import base64
import contextlib
import hashlib
import json
import os
import socket
import subprocess
import tempfile
import threading
import time
import unittest
from email.parser import BytesParser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

BINARY = os.environ.get("CONNECT_BINARY", "target/debug/printstash-connect")
BLOCK = 96 * 1024


class Moonraker(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def send(self, value):
        data = value if isinstance(value, bytes) else json.dumps(value).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if self.path.startswith("/printer/objects/query?"):
            return self.send(
                {
                    "result": {
                        "status": {
                            "print_stats": {"state": "standby"},
                            "webhooks": {"state": "ready"},
                        }
                    }
                }
            )
        name = self.path.rsplit("/", 1)[-1]
        if name in self.server.files:
            return self.send(self.server.files[name])
        self.send_error(404)

    def do_POST(self):
        if self.path == "/server/files/upload":
            body = self.rfile.read(int(self.headers["Content-Length"]))
            parts = (
                BytesParser()
                .parsebytes(
                    b"Content-Type: "
                    + self.headers["Content-Type"].encode()
                    + b"\r\n\r\n"
                    + body
                )
                .get_payload()
            )
            (file,) = [part for part in parts if part.get_filename()]
            name = file.get_filename()
            self.server.files[name] = file.get_payload(decode=True)
            return self.send({"item": {"path": name}, "print_started": False})
        if urlparse(self.path).path == "/printer/print/start":
            self.server.starts += 1
            if self.server.drop_reply:
                self.close_connection = True
                return
            return self.send({"result": "ok"})
        self.send_error(404)


def wait_for(get, expected, seconds=45):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        actual = get()
        if actual == expected:
            return
        time.sleep(0.05)
    raise AssertionError(f"expected {expected!r}, last observed {actual!r}")


def stop(process):
    if process.poll() is None:
        process.terminate()
    process.wait(10)


class Service(unittest.TestCase):
    def launch(self, *args):
        process = subprocess.Popen(
            [BINARY, *args], stdin=subprocess.PIPE, stdout=subprocess.DEVNULL
        )
        self.addCleanup(process.stdin.close)
        self.addCleanup(stop, process)
        return process

    def setUp(self):
        self.home = Path(
            self.enterContext(tempfile.TemporaryDirectory(dir="/tmp"))
        ).resolve()
        self.sock = self.home / "lab.sock"
        self.device = self.home / "device"
        self.config = self.home / "printers.json"
        printer = ThreadingHTTPServer(("127.0.0.1", 0), Moonraker)
        printer.files = {}
        printer.starts = 0
        printer.drop_reply = False
        self.printer = printer
        threading.Thread(target=printer.serve_forever, daemon=True).start()
        self.addCleanup(printer.server_close)
        self.addCleanup(printer.shutdown)
        driver = {
            "provider": "moonraker",
            "base_url": f"http://127.0.0.1:{printer.server_port}",
        }
        params = [
            {"id": "p1", "name": "K", "upload": True, "start": True, "driver": driver},
            {
                "id": "p2",
                "name": "View",
                "driver": {**driver, "base_url": "http://127.0.0.1:1"},
            },
        ]
        self.config.write_text(json.dumps({"printers": params}))
        self.config.chmod(0o600)
        self.site = self.home / "site"
        with socket.socket() as reserve:
            reserve.bind(("127.0.0.1", 0))
            self.addr = f"127.0.0.1:{reserve.getsockname()[1]}"
        self.data = b"; layer\n" * 28000
        self.manifest = {
            "name": "sample.gcode",
            "sha256": hashlib.sha256(self.data).hexdigest(),
            "size": len(self.data),
        }

    def setup_site(self, relay=False):
        subprocess.run(
            [BINARY, "setup", self.site, "--relay" if relay else "--direct", self.addr],
            check=True,
        )
        self.gateway_args = ["serve", self.site / "gateway", "--socket", self.sock]
        if relay:
            self.relay = self.launch("relay", self.site / "relay", self.addr)
        else:
            self.gateway_args.extend(["--listen", self.addr])
        self.gateway = self.launch(*self.gateway_args)
        wait_for(self.sock.exists, True)
        self.invite = self.ask("invite")["invitation"]
        self.pair = self.launch("pair", self.device)
        self.pair.stdin.write(self.invite.encode() + b"\n")
        self.pair.stdin.close()
        wait_for(self.state, "pending")
        self.key = self.ask("site")["fingerprint"]

    def run_agent(self):
        self.agent = self.launch("run", self.device, "--config", self.config)
        wait_for(self.state, "online")
        rows = self.ask("site")["printers"]
        self.targets = [
            {"printer": p["id"], "generation": p["generation"], "fingerprint": self.key}
            for p in rows
        ]
        self.target = self.targets[0]

    def enroll(self, relay=False):
        self.setup_site(relay)
        self.ask("approve", fingerprint=self.key)
        self.assertEqual(self.pair.wait(10), 0)
        self.run_agent()

    def state(self):
        return self.ask("site")["state"]

    @contextlib.contextmanager
    def open(self, op, **args):
        with socket.socket(socket.AF_UNIX) as sock:
            sock.settimeout(20)
            sock.connect(str(self.sock))
            sock.sendall(json.dumps({"op": op, **args}).encode() + b"\n")
            with sock.makefile("rb") as stream:
                yield sock, stream

    def ask(self, op, *, error=None, **args):
        with self.open(op, **args) as (_, stream):
            result = json.loads(stream.readline())
        if error:
            self.assertEqual(result, {"ok": False, "error": error})
            return
        self.assertTrue(result["ok"], result.get("error"))
        return result["data"]

    def publish(self, expected_offset=0):
        with self.open("upload", **self.target, **self.manifest) as (sock, stream):
            offset = json.loads(stream.readline())["data"]["offset"]
            self.assertEqual(offset, expected_offset)
            sock.sendall(self.data[offset:])
            self.assertTrue(json.loads(stream.readline())["data"]["staged"])
            self.assertFalse(self.printer.files)
            sock.sendall(b'{"op":"publish"}\n')
            self.assertTrue(json.loads(stream.readline())["ok"])
        self.assertEqual(self.printer.files, {"sample.gcode": self.data})
        self.assertEqual(self.printer.starts, 0)

    def start_file(self, op, error=None):
        self.ask("start", **self.target, **self.manifest, operation=op, error=error)

    def test_direct_inventory(self):
        self.enroll()
        self.assertEqual(
            self.ask("status", **self.target)["print_stats"]["state"], "standby"
        )

    def test_private_policy(self):
        self.config.chmod(0o644)
        result = subprocess.run(
            [BINARY, "doctor", "--config", self.config],
            capture_output=True,
            check=False,
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn(b"127.0.0.1", result.stderr)

    def test_private_state(self):
        self.enroll()
        stop(self.agent)
        self.device.chmod(0o755)
        result = subprocess.run(
            [BINARY, "run", self.device, "--config", self.config],
            timeout=3,
            capture_output=True,
            check=False,
        )
        self.assertNotEqual(result.returncode, 0)

    def test_truncated_ledger(self):
        self.enroll()
        stop(self.agent)
        (self.device / "receipts.db").write_bytes(b"")
        result = subprocess.run(
            [BINARY, "run", self.device, "--config", self.config],
            timeout=3,
            capture_output=True,
            check=False,
        )
        self.assertNotEqual(result.returncode, 0)

    def test_offline_neighbor(self):
        self.enroll()
        self.ask("status", **self.targets[1], error="connect_printer_unavailable")
        self.assertEqual(
            self.ask("status", **self.target)["print_stats"]["state"], "standby"
        )

    def test_policy_change_invalidates_old_target(self):
        self.enroll()
        old = self.target
        stop(self.agent)
        wait_for(self.state, "offline")
        policy = json.loads(self.config.read_text())
        policy["printers"][0]["start"] = False
        self.config.write_text(json.dumps(policy))
        self.run_agent()
        self.ask("upload", **old, **self.manifest, error="connect_stale")
        self.start_file("first", "connect_denied")

    def test_recover_lost_approval(self):
        self.setup_site()
        stop(self.pair)
        self.ask("approve", fingerprint=self.key)
        retry = subprocess.run(
            [BINARY, "pair", self.device],
            input=self.invite.encode(),
            capture_output=True,
            check=False,
            timeout=10,
        )
        self.assertEqual(retry.returncode, 0)
        self.run_agent()
        self.assertEqual(self.state(), "online")

    def test_unpair_keeps_receipts(self):
        self.enroll()
        self.publish()
        stop(self.agent)
        evidence = (self.device / "receipts.db").read_bytes()
        subprocess.run([BINARY, "unpair", self.device], check=True)
        self.assertFalse((self.device / "device.connect-key").exists())
        self.assertFalse((self.device / "device.json").exists())
        self.assertEqual((self.device / "receipts.db").read_bytes(), evidence)

    def test_duplicate_with_changed_fields(self):
        self.enroll()
        self.publish()
        self.start_file("first")
        self.manifest["sha256"] = "0" * 64
        self.start_file("first", "connect_conflict")
        self.assertEqual(self.printer.starts, 1)

    def test_prepare(self):
        for _ in range(2):
            subprocess.run([BINARY, "prepare", self.device], check=True)
        self.assertGreater((self.device / "receipts.db").stat().st_size, 0)
        self.assertFalse((self.device / "device.connect-key").exists())

    def test_local_reconciliation(self):
        self.enroll()
        self.publish()
        self.printer.drop_reply = True
        self.start_file("first", "dispatch_outcome_unknown")
        stop(self.agent)
        wait_for(self.state, "offline")
        command = [BINARY, "reconcile", self.device]
        pending = subprocess.check_output(command)
        self.assertIn(b"p1 first", pending)
        refused = subprocess.run(
            [*command, "--printer", "p1", "--operation", "first"],
            capture_output=True,
            check=False,
        )
        self.assertNotEqual(refused.returncode, 0)
        self.assertEqual(pending, subprocess.check_output(command))
        subprocess.run(
            [*command, "--printer", "p1", "--operation", "first", "--verified"],
            check=True,
        )
        self.assertNotIn(b"p1 first", subprocess.check_output(command))
        self.assertEqual(self.printer.starts, 1)

    def test_rotate_servers(self):
        self.enroll(relay=True)
        stop(self.gateway)
        stop(self.relay)
        new = self.home / "rotated"
        subprocess.run([BINARY, "rotate", self.site / "gateway", new], check=True)
        for role in ["gateway", "relay"]:
            self.assertNotEqual(
                (new / role / "identity.connect-key").read_bytes(),
                (self.site / role / "identity.connect-key").read_bytes(),
            )
        self.sock.unlink(missing_ok=True)
        self.launch("relay", new / "relay", self.addr)
        self.launch("serve", new / "gateway", "--socket", self.sock)
        wait_for(self.sock.exists, True)
        wait_for(self.state, "online")
        self.assertEqual(self.ask("site")["fingerprint"], self.key)

    def invalid_invitation(self, **fields):
        invitation = json.loads(base64.urlsafe_b64decode(self.invite + "==="))
        invalid = base64.urlsafe_b64encode(
            json.dumps({**invitation, **fields}).encode()
        ).rstrip(b"=")
        other = self.home / "other"
        invalid_result = subprocess.run(
            [BINARY, "pair", other],
            input=invalid,
            capture_output=True,
            check=False,
            timeout=5,
        )
        self.assertNotEqual(invalid_result.returncode, 0)
        self.assertFalse(other.exists())

    def test_reject_expired_invitation(self):
        self.setup_site()
        self.invalid_invitation(expires=int(time.time()) - 1)

    def test_unknown_protocol_version(self):
        self.setup_site()
        self.invalid_invitation(version=2)

    def test_revocation_releases_slot(self):
        self.enroll(relay=True)
        self.ask("revoke", fingerprint=self.key)
        self.assertEqual(self.agent.wait(15), 0)
        self.assertEqual(self.state(), "revoked")

    def test_tampered_file_denied(self):
        self.enroll()
        self.publish()
        self.printer.files["sample.gcode"] = b"changed"
        self.start_file("changed", "printer_not_ready")
        self.assertEqual(self.printer.starts, 0)

    def test_oversized_manifest(self):
        self.enroll()
        self.manifest["size"] = (4 << 30) + 1
        self.ask("upload", **self.target, **self.manifest, error="connect_invalid")
        self.assertFalse((self.device / "transfer.part").exists())

    def test_gateway_requires_exact_fingerprint(self):
        self.setup_site()
        self.ask("approve", fingerprint="0" * 64, error="connect_stale")
        self.assertEqual(self.state(), "pending")

    def test_invite_is_single_use(self):
        self.setup_site()
        self.ask("approve", fingerprint=self.key)
        self.assertEqual(self.pair.wait(10), 0)
        replay = subprocess.run(
            [BINARY, "pair", self.home / "other"],
            input=self.invite.encode(),
            capture_output=True,
            check=False,
            timeout=10,
        )
        self.assertNotEqual(replay.returncode, 0)
        self.assertFalse((self.home / "other/device.json").exists())

    def test_revocation_survives_restart(self):
        self.enroll()
        self.ask("revoke", fingerprint=self.key)
        stop(self.gateway)
        self.sock.unlink(missing_ok=True)
        self.gateway = self.launch(*self.gateway_args)
        wait_for(self.sock.exists, True)
        self.assertEqual(self.state(), "revoked")
        self.ask("status", **self.target, error="connect_denied")

    def test_stale_binding_denied(self):
        self.enroll()
        for key in ["generation", "printer"]:
            self.ask("status", **{**self.target, key: "unknown"}, error="connect_stale")

    def test_local_policy_blocks_upload(self):
        self.enroll()
        self.ask("upload", **self.targets[1], **self.manifest, error="connect_denied")

    def test_relay_restores_session(self):
        self.enroll(relay=True)
        stop(self.relay)
        wait_for(self.state, "offline")
        self.relay = self.launch("relay", self.site / "relay", self.addr)
        wait_for(self.state, "online")
        self.publish()

    def test_resume_partial(self):
        self.enroll()
        with self.open("upload", **self.target, **self.manifest) as (sock, stream):
            self.assertEqual(json.loads(stream.readline())["data"]["offset"], 0)
            sock.sendall(self.data[:BLOCK])
        partial = self.device / "transfer.part"
        wait_for(lambda: partial.stat().st_size, BLOCK)
        stop(self.agent)
        wait_for(self.state, "offline")
        self.run_agent()
        self.publish(BLOCK)

    def test_corruption_stops_publish(self):
        self.enroll()
        with self.open("upload", **self.target, **self.manifest) as (sock, stream):
            self.assertTrue(json.loads(stream.readline())["ok"])
            sock.sendall(b"?" * len(self.data))
            self.assertFalse(json.loads(stream.readline())["ok"])
        self.assertFalse(self.printer.files)

    def test_missing_receipt_blocks_start(self):
        self.enroll()
        self.start_file("first", "connect_conflict")
        self.assertEqual(self.printer.starts, 0)

    def test_duplicate_start(self):
        self.enroll()
        self.publish()
        self.start_file("first")
        self.start_file("first")
        self.assertEqual(self.printer.starts, 1)

    def test_uncertainty_survives_restart(self):
        self.enroll()
        self.publish()
        self.printer.drop_reply = True
        self.start_file("first", "dispatch_outcome_unknown")
        stop(self.agent)
        wait_for(self.state, "offline")
        self.run_agent()
        self.start_file("first", "dispatch_outcome_unknown")
        self.start_file("second", "connect_conflict")
        self.assertEqual(self.printer.starts, 1)
        self.ask("resolve", **self.target, operation="first")
        self.assertEqual(
            self.ask("lookup", **self.target, operation="first")["state"], "resolved"
        )
        self.assertEqual(self.printer.starts, 1)


if __name__ == "__main__":
    unittest.main()
