"""The Orca project transport uses authenticated PrintStash wire contracts."""

from __future__ import annotations

import importlib
import sys

import pytest

from tests.paths import REPO_ROOT


@pytest.fixture
def project_sync(monkeypatch):
    monkeypatch.syspath_prepend(str(REPO_ROOT / "scripts"))
    module = importlib.import_module("printstash_orca_project_sync")
    yield module
    sys.modules.pop(module.__name__, None)


@pytest.fixture
def project_server():
    import json
    import threading
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    received = []
    response = {
        "job": {"state": "completed", "completion": "complete", "file_id": 21},
        "post_status": 202,
        "download_name": "attachment; filename=working.3mf",
    }

    class Handler(BaseHTTPRequestHandler):
        def reply(self, data, status=200):
            self.send_response(status)
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            received.append((self.path, self.headers.get("Authorization"), b""))
            match self.path:
                case "/api/v1/files/7/project-versions":
                    self.reply(b'{"latest_file_id":21,"file_ids":[21,17]}')
                case "/api/v1/files/21/download":
                    self.send_response(200)
                    self.send_header("Content-Disposition", response["download_name"])
                    self.end_headers()
                    self.wfile.write(b"working 3MF")
                case "/api/v1/jobs/upload-job":
                    self.reply(json.dumps(response["job"]).encode())
                case _:
                    self.reply(b"not found", 404)

        def do_POST(self):
            body = self.rfile.read(int(self.headers["Content-Length"]))
            received.append((self.path, self.headers.get("Authorization"), body))
            if response["post_status"] == 307:
                self.send_response(307)
                self.send_header("Location", "/forwarded")
                self.end_headers()
                return
            self.reply(b'{"job_id":"upload-job"}', response["post_status"])

        def log_message(self, *args):
            pass

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        worker = threading.Thread(target=server.serve_forever, daemon=True)
        worker.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}", received, response
        finally:
            server.shutdown()
            worker.join()


def test_upload_keeps_operation_and_original_bytes(
    project_sync, project_server, tmp_path
):
    origin, received, _ = project_server
    project = tmp_path / "draft.3mf"
    payload = b"exact project bytes"
    project.write_bytes(payload)
    client = project_sync.ProjectClient(origin, "test-token")
    save = project_sync.PendingSave(
        project_sync.ProjectSource(origin, "maker", 7),
        "496875424deb4b83bbffa808cb5c2401",
        "QIDI куб.3mf",
        project,
    )
    assert client.upload(save) == 21
    assert len(received) == 2
    path, authorization, body = received[0]
    assert path == "/api/v1/files/7/project-versions"
    assert authorization == "Bearer test-token"
    assert save.operation_id.encode() in body
    assert payload in body
    assert 'filename="QIDI куб.3mf"'.encode() in body


def test_download_rejects_an_unrelated_file(project_sync, project_server, tmp_path):
    origin, received, _ = project_server
    client = project_sync.ProjectClient(origin, "test-token")
    with pytest.raises(ValueError, match="does not belong"):
        client.download(project_sync.OpenRequest(7, 30), tmp_path / "project.3mf")
    assert [row[0] for row in received] == ["/api/v1/files/7/project-versions"]


def test_preserves_snapshot_on_failed_server_job(
    project_sync, project_server, tmp_path
):
    origin, _, response = project_server
    response["job"] = {"state": "failed", "error": "mesh_invalid"}
    project = tmp_path / "draft.3mf"
    project.write_bytes(b"exact bytes")
    client = project_sync.ProjectClient(origin, "test-token")
    save = project_sync.PendingSave(
        project_sync.ProjectSource(origin, "maker", 7), "op", "draft.3mf", project
    )
    with pytest.raises(RuntimeError, match="PrintStash did not save"):
        client.upload(save)
    assert project.read_bytes() == b"exact bytes"


def test_upload_does_not_replay_a_redirect(project_sync, project_server, tmp_path):
    origin, received, response = project_server
    response["post_status"] = 307
    project = tmp_path / "draft.3mf"
    project.write_bytes(b"exact bytes")
    client = project_sync.ProjectClient(origin, "test-token")
    save = project_sync.PendingSave(
        project_sync.ProjectSource(origin, "maker", 7), "op", "draft.3mf", project
    )
    with pytest.raises(OSError):
        client.upload(save)
    assert [row[0] for row in received] == ["/api/v1/files/7/project-versions"]


@pytest.mark.parametrize(
    ("header", "expected"),
    [
        (
            "attachment; filename=working.3mf; filename*=UTF-8''QIDI%20%D0%BA%D1%83%D0%B1.3mf",
            "QIDI куб.3mf",
        ),
        ('attachment; filename="../outside.3mf"', "project.3mf"),
        ('attachment; filename="CON.3mf"', "project.3mf"),
    ],
)
def test_working_copy_uses_a_safe_server_filename(
    project_sync, project_server, tmp_path, header, expected
):
    origin, _, response = project_server
    response["download_name"] = header
    client = project_sync.ProjectClient(origin, "test-token")
    work = client.download_working_copy(project_sync.OpenRequest(7, 21), tmp_path)
    assert work.name == expected
    assert work.parent.parent == tmp_path
    assert work.read_bytes() == b"working 3MF"
