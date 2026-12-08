"""Saved project bytes and exact source identity survive Orca restarts."""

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


def test_handoff_accepts_only_the_configured_server(project_sync):
    encoded = "eyJvcmlnaW4iOiJodHRwczovL3ZhdWx0LmV4YW1wbGUiLCJzb3VyY2VfaWQiOjcsImZpbGVfaWQiOjl9"
    link = project_sync.parse_open_request(encoded, "https://vault.example/")
    assert (link.source_id, link.file_id) == (7, 9)
    with pytest.raises(ValueError):
        project_sync.parse_open_request(encoded, "https://other.example")


def test_queued_saves_preserve_bytes_after_rename_and_restart(project_sync, tmp_path):
    store = tmp_path / "plugin-data"
    first = tmp_path / "first.3mf"
    second = tmp_path / "renamed.3mf"
    first.write_bytes(b"original")
    source = project_sync.ProjectSource("https://vault.example", "maker", 7)
    queue = project_sync.ProjectQueue(store)
    queue.bind(first, source)
    first.write_bytes(b"layout A")
    before_rename = queue.enqueue(first, first)
    second.write_bytes(b"layout B")
    after_rename = queue.enqueue(first, second)
    second.write_bytes(b"layout C")
    queue.enqueue(second, second)

    reopened = project_sync.ProjectQueue(store)
    waiting = reopened.pending("https://vault.example", "maker")
    assert [item.operation_id for item in waiting[:2]] == [
        before_rename.operation_id,
        after_rename.operation_id,
    ]
    assert [item.path.read_bytes() for item in waiting] == [
        b"layout A",
        b"layout B",
        b"layout C",
    ]
    assert reopened.lookup(second) == source
    reopened.confirm(waiting[0])
    assert reopened.pending("https://vault.example", "maker")[0] == after_rename


def test_replaced_file_does_not_recover_stale_binding(project_sync, tmp_path):
    filename = tmp_path / "same-name.3mf"
    filename.write_bytes(b"bound")
    queue = project_sync.ProjectQueue(tmp_path / "plugin-data")
    queue.bind(
        filename, project_sync.ProjectSource("https://vault.example", "maker", 7)
    )
    filename.write_bytes(b"unrelated")
    assert queue.lookup(filename) is None


def test_acknowledged_print_snapshot_survives_orca_removing_the_temporary_file(
    project_sync, tmp_path
):
    store = tmp_path / "queue"
    exporter = tmp_path / "export.3mf"
    exporter.write_bytes(b"selected plate bytes")
    details = {"source_id": 7, "plate_index": 2, "remote_filename": "file.gcode.3mf"}
    source = project_sync.ProjectSource("https://vault.example", "maker", 7)
    project_sync.ProjectQueue(store).enqueue_print(source, exporter, details)
    exporter.unlink()

    queue = project_sync.ProjectQueue(store)
    assert queue.pending_prints("https://vault.example", "someone-else") == []
    (pending,) = queue.pending_prints("https://vault.example", "maker")
    assert pending.path.read_bytes() == b"selected plate bytes"
    assert pending.details == details
    queue.confirm_print(pending)
    assert queue.pending_prints("https://vault.example", "maker") == []


def test_queue_is_scoped_to_server_and_account(project_sync, tmp_path):
    filename = tmp_path / "project.3mf"
    filename.write_bytes(b"bound")
    queue = project_sync.ProjectQueue(tmp_path / "plugin-data")
    queue.bind(
        filename, project_sync.ProjectSource("https://vault.example", "maker", 7)
    )
    filename.write_bytes(b"changed")
    queue.enqueue(filename, filename)
    assert queue.pending("https://other.example", "maker") == []
    assert queue.pending("https://vault.example", "other") == []


def test_saving_identical_bytes_keeps_one_pending_version(project_sync, tmp_path):
    filename = tmp_path / "project.3mf"
    filename.write_bytes(b"original")
    queue = project_sync.ProjectQueue(tmp_path / "plugin-data")
    queue.bind(
        filename, project_sync.ProjectSource("https://vault.example", "maker", 7)
    )
    filename.write_bytes(b"working")
    first = queue.enqueue(filename, filename)
    assert queue.enqueue(filename, filename) is None
    assert queue.pending("https://vault.example", "maker") == [first]
