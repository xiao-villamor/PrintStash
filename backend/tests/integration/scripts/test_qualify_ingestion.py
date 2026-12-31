"""Qualification tooling runs real HTTP/DBOS privately and keeps failed evidence."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

from app.core.time import utcnow
from app.db.models import JobKind, JobState
from tests.factories import build_job
from tests.paths import BACKEND_DIR

if TYPE_CHECKING:
    from app.modules.storage.capacity import CapacityManager


class TestMain:
    @pytest.mark.parametrize(
        "arguments",
        [
            pytest.param(["--min-artifacts", "0"], id="zero-artifacts"),
            pytest.param(["--control-every-artifacts", "0"], id="zero-control-cadence"),
            pytest.param(
                ["--control-every-artifacts", "10001"], id="excessive-control-cadence"
            ),
            pytest.param(["--samples", "0"], id="zero-samples"),
            pytest.param(["--duration-seconds", "nan"], id="nonfinite-duration"),
            pytest.param(["--deadline-seconds", "0"], id="zero-deadline"),
            pytest.param(["--drain-seconds", "0"], id="zero-drain"),
            pytest.param(["--mode", "archive"], id="missing-archive"),
            pytest.param(["--concurrency", "3"], id="unknown-concurrency"),
            pytest.param(["--native-slots", "4"], id="slots-outside-load"),
            pytest.param(
                ["--mode", "load", "--native-slots", "0"], id="zero-native-slots"
            ),
            pytest.param(
                ["--mode", "load", "--native-slots", "9"], id="excessive-native-slots"
            ),
        ],
    )
    def test_rejects_invalid_requests(self, tmp_path, arguments):
        output = tmp_path / "never-created"

        completed = subprocess.run(
            [
                sys.executable,
                "-m",
                "scripts.qualify_ingestion",
                "--output-dir",
                str(output),
                *arguments,
            ],
            cwd=BACKEND_DIR,
            env={**os.environ, "PYTHONPATH": str(BACKEND_DIR)},
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )

        assert completed.returncode == 2, completed.stderr
        assert "error:" in completed.stderr
        assert completed.stdout == ""
        assert not output.exists()

    def test_runs_a_private_smoke(self, tmp_path):
        user_vault = tmp_path / "user-vault"
        user_vault.mkdir()
        sentinel = user_vault / "library.sqlite"
        sentinel.write_bytes(b"user-database-must-never-open")
        environment_file = user_vault / ".env"
        environment_file.write_text("VAULT_DATA_ROOT=must-not-be-used\n")
        original = sentinel.read_bytes()
        output = tmp_path / "qualification"

        completed = subprocess.run(
            [
                sys.executable,
                "-m",
                "scripts.qualify_ingestion",
                "--output-dir",
                str(output),
                "--duration-seconds",
                "0",
                "--min-artifacts",
                "2",
                "--control-every-artifacts",
                "1",
                # This cold real-app smoke includes imports, schema setup and
                # DBOS launch. The observed cold start alone consumed ~40s;
                # allow startup plus two full imports and an explicit drain.
                "--deadline-seconds",
                "180",
                "--job-deadline-seconds",
                "60",
                "--drain-seconds",
                "30",
            ],
            cwd=user_vault,
            env={
                **os.environ,
                "PYTHONPATH": str(BACKEND_DIR),
                "VAULT_DB_URL": "sqlite:///" + str(sentinel),
                "VAULT_DATA_ROOT": str(user_vault),
                "OPENBLAS_NUM_THREADS": "1",
                "OMP_NUM_THREADS": "1",
            },
            capture_output=True,
            text=True,
            timeout=240,
            check=False,
        )

        assert completed.returncode == 0, (
            completed.stderr
            + (output / "child.stderr.log").read_text()
            + (output / "report.json").read_text()
        )
        report = json.loads((output / "report.json").read_text())
        samples = [
            json.loads(line)
            for line in (output / "observations.jsonl").read_text().splitlines()
        ]
        assert report["requested"]["deadline_seconds"] == 180
        assert report["requested"]["job_deadline_seconds"] == 60
        assert report["requested"]["drain_seconds"] == 30
        assert report["timing"]["startup_seconds"] >= 0
        assert report["timing"]["workload_seconds_available_after_startup"] > 0
        assert (
            report["timing"]["startup_seconds"]
            + report["timing"]["workload_seconds_available_after_startup"]
            + report["timing"]["drain_reserve_seconds"]
        ) == pytest.approx(180)
        assert report["elapsed_total_seconds"] < 180
        assert report["smoke_only"] is True
        assert report["summary"]["soak_thresholds_met"] is False
        assert report["summary"]["distinct_usable_artifacts"] == 2
        assert samples[0]["original_verified"] is True
        assert samples[0]["metadata_state"] == "ready"
        assert samples[0]["thumbnail_state"] == "ready"
        assert samples[0]["artifact_reused"] is False
        assert report["cleanup"]["quiescent"] is True
        assert report["workspace_retained"] is False
        assert not (output / "workspace").exists()
        assert sentinel.read_bytes() == original
        assert environment_file.read_text() == "VAULT_DATA_ROOT=must-not-be-used\n"
        assert set(user_vault.iterdir()) == {sentinel, environment_file}
        assert (output / "resources.jsonl").read_text().strip()
        assert report["warmup"]["purpose"] == "warmup"
        assert report["warm_resources"]["rss_current_tree_bytes"] > 0
        assert report["final_resources"]["temporary_file_count"] == 0
        assert report["final_resources"]["capacity_resources"] == []
        assert report["natural_drain_complete"] is True
        assert report["errors"] == []
        assert report["summary"]["purposes"] == {"warmup": 1, "fresh": 2, "reupload": 1}
        controls = [
            json.loads(line)
            for line in (output / "reupload-controls.jsonl").read_text().splitlines()
        ]
        assert len(controls) == 1
        assert controls[0]["valid"] is True
        evidence = controls[0]["evidence"]
        assert evidence["original"] == evidence["repeated"]
        assert evidence["original"]["sha256"] == evidence["expected_sha256"]
        assert report["final_resources"]["staging_file_count"] == 0
        assert report["final_resources"]["database_counts"]["staging_leases"] == 0

    def test_retains_deadline_evidence(self, tmp_path):
        output = tmp_path / "qualification"

        completed = subprocess.run(
            [
                sys.executable,
                "-m",
                "scripts.qualify_ingestion",
                "--output-dir",
                str(output),
                "--duration-seconds",
                "0",
                "--min-artifacts",
                "1000",
                "--deadline-seconds",
                "0.01",
                "--drain-seconds",
                "1",
            ],
            cwd=BACKEND_DIR,
            env={
                **os.environ,
                "PYTHONPATH": str(BACKEND_DIR),
                "OPENBLAS_NUM_THREADS": "1",
                "OMP_NUM_THREADS": "1",
            },
            capture_output=True,
            text=True,
            timeout=45,
            check=False,
        )

        assert completed.returncode == 1, completed.stderr
        report = json.loads((output / "report.json").read_text())
        assert report["decision"] == "failed"
        assert report["summary"]["distinct_usable_artifacts"] == 0
        assert report["summary"]["soak_thresholds_met"] is False
        assert report["parent_failure"] == "TimeoutExpired"
        assert "qualification_parent_deadline" in report["errors"]
        assert not (output / "report.pending").exists()

    def test_verifies_a_reviewed_archive(self, tmp_path):
        import zipfile

        from scripts.mesh_benchmark_corpus import build_contract_corpus

        corpus = tmp_path / "corpus"
        build_contract_corpus(corpus)
        archive = tmp_path / "models.zip"
        with zipfile.ZipFile(archive, "w") as zipped:
            zipped.write(corpus / "cube-binary.stl", "folder/part.stl")
            zipped.write(corpus / "cube-mm.3mf", "other/part.3mf")
        original = archive.read_bytes()
        output = tmp_path / "archive-qualification"

        completed = subprocess.run(
            [
                sys.executable,
                "-m",
                "scripts.qualify_ingestion",
                "--mode",
                "archive",
                "--archive",
                str(archive),
                "--output-dir",
                str(output),
                "--deadline-seconds",
                "180",
                "--job-deadline-seconds",
                "60",
                "--drain-seconds",
                "30",
            ],
            cwd=BACKEND_DIR,
            env={
                **os.environ,
                "PYTHONPATH": str(BACKEND_DIR),
                "OPENBLAS_NUM_THREADS": "1",
                "OMP_NUM_THREADS": "1",
            },
            capture_output=True,
            text=True,
            timeout=240,
            check=False,
        )

        assert completed.returncode == 0, (
            completed.stderr
            + (output / "child.stderr.log").read_text()
            + (output / "report.json").read_text()
        )
        report = json.loads((output / "report.json").read_text())
        results = report["archive"]["entries"]
        assert report["archive"]["logical_entries"] == 2
        assert report["archive"]["distinct_source_hashes"] == 2
        assert {entry["name"] for entry in results} == {
            "folder/part.stl",
            "other/part.3mf",
        }
        assert {entry["original_verified"] for entry in results} == {True}
        assert {entry["outcome"] for entry in results} == {"completed"}
        assert report["archive"]["source_unchanged"] is True
        assert report["archive"]["verification_complete"] is True
        assert all(entry["thumbnail_decoded"] for entry in results)
        assert report["archive"]["job"]["processed"] == 2
        assert len((output / "archive-entries.jsonl").read_text().splitlines()) == 2
        assert report["workspace_retained"] is False
        assert archive.read_bytes() == original

    def test_records_every_load_cell(self, tmp_path):
        output = tmp_path / "load-qualification"

        completed = subprocess.run(
            [
                sys.executable,
                "-m",
                "scripts.qualify_ingestion",
                "--mode",
                "load",
                "--native-slots",
                "1",
                "--samples",
                "1",
                "--output-dir",
                str(output),
                "--deadline-seconds",
                "180",
                "--job-deadline-seconds",
                "60",
                "--drain-seconds",
                "30",
            ],
            cwd=BACKEND_DIR,
            env={
                **os.environ,
                "PYTHONPATH": str(BACKEND_DIR),
                "OPENBLAS_NUM_THREADS": "1",
                "OMP_NUM_THREADS": "1",
            },
            capture_output=True,
            text=True,
            timeout=240,
            check=False,
        )

        assert completed.returncode == 0, (
            completed.stderr
            + (output / "child.stderr.log").read_text()
            + (output / "report.json").read_text()
        )
        report = json.loads((output / "report.json").read_text())
        assert [cell["concurrency"] for cell in report["load_cells"]] == [1, 2, 4, 8]
        assert {
            sample["original_verified"]
            for cell in report["load_cells"]
            for sample in cell["samples"]
        } == {True}
        assert (
            len(
                {
                    sample["file_id"]
                    for cell in report["load_cells"]
                    for sample in cell["samples"]
                }
            )
            == 4
        )
        assert len((output / "observations.jsonl").read_text().splitlines()) == 5
        assert report["workspace_retained"] is False
        assert report["resource_review_required"] is True
        assert report["throughput_gate"]["four_to_one_ratio"] > 0
        assert report["throughput_gate"]["qualification"] == "not_qualified_N/A"
        assert report["throughput_gate"]["gate_passed"] is None
        assert report["physical_budget"]["native_slots"] == 1
        # Optional previews would extend the drain past the measured pipeline.
        assert report["optional_derivatives"] == {"previews_enabled": False}
        assert report["load_admission_profile"] == {
            "requested_concurrency": [1, 2, 4, 8],
            "staging_max_active_per_user": 8,
            "staging_max_pending": 32,
            "staging_max_bytes": 4 * 1024**3,
            "staging_min_free_bytes": 1024**3,
            "scope": "private throughput admission; only per-user lease count follows selected cells; global, byte, free-space and native budgets unchanged",
        }
        assert all(cell["heartbeat"]["samples"] > 0 for cell in report["load_cells"])
        assert all(
            cell["usable_artifacts_per_second"] > 0 for cell in report["load_cells"]
        )
        assert (
            "excludes socket latency" in report["load_cells"][0]["heartbeat"]["scope"]
        )

    @pytest.mark.parametrize(
        "selection,samples,lease_limit,assessed,qualification",
        [
            pytest.param(
                [8],
                8,
                8,
                False,
                "not_assessed_missing_baseline_cells",
                id="retry-eight-only",
            ),
            pytest.param(
                [4, 1], 1, 4, True, "not_qualified_N/A", id="reordered-baselines"
            ),
        ],
    )
    def test_records_selected_load_cells(
        self, tmp_path, selection, samples, lease_limit, assessed, qualification
    ):
        output = tmp_path / "selected-load"

        completed = subprocess.run(
            [
                sys.executable,
                "-m",
                "scripts.qualify_ingestion",
                "--mode",
                "load",
                "--native-slots",
                "1",
                "--samples",
                str(samples),
                "--load-concurrency",
                *map(str, selection),
                "--output-dir",
                str(output),
                "--deadline-seconds",
                "240",
                "--job-deadline-seconds",
                "120",
                "--drain-seconds",
                "30",
            ],
            cwd=BACKEND_DIR,
            env={
                **os.environ,
                "PYTHONPATH": str(BACKEND_DIR),
                "OPENBLAS_NUM_THREADS": "1",
                "OMP_NUM_THREADS": "1",
            },
            capture_output=True,
            text=True,
            timeout=300,
            check=False,
        )

        assert completed.returncode == 0, (
            completed.stderr
            + (output / "child.stderr.log").read_text()
            + (output / "report.json").read_text()
        )
        report = json.loads((output / "report.json").read_text())
        assert [cell["concurrency"] for cell in report["load_cells"]] == selection
        assert report["summary"]["distinct_usable_artifacts"] == samples * len(
            selection
        )
        assert {
            sample["outcome"]
            for cell in report["load_cells"]
            for sample in cell["samples"]
        } == {"completed"}
        assert report["throughput_gate"]["assessed"] is assessed
        assert (report["throughput_gate"]["four_to_one_ratio"] is not None) is assessed
        assert report["throughput_gate"]["qualification"] == qualification
        assert report["throughput_gate"]["gate_passed"] is None
        assert (
            report["load_admission_profile"]["staging_max_active_per_user"]
            == lease_limit
        )
        assert report["load_admission_profile"]["staging_max_pending"] == 32
        assert report["load_admission_profile"]["staging_max_bytes"] == 4 * 1024**3
        assert report["load_admission_profile"]["staging_min_free_bytes"] == 1024**3
        assert report["physical_budget"]["native_slots"] == 1
        assert report["natural_drain_complete"] is True
        assert report["workspace_retained"] is False


@pytest.fixture
def archive_client():
    """Controlled public responses exercise the verifier without DB seams."""
    import hashlib
    from io import BytesIO

    from fastapi import FastAPI, Response
    from fastapi.testclient import TestClient
    from PIL import Image

    original = b"the selected source bytes"
    image = BytesIO()
    Image.new("RGB", (10, 10)).save(image, format="WEBP")
    state = {
        "original": original,
        "thumbnail": image.getvalue(),
        "thumbnail_status": 200,
        "derivatives": [
            {"kind": kind, "state": "ready", "recipe_version": 1}
            for kind in ("metadata", "thumbnail")
        ],
    }
    app = FastAPI()

    @app.get("/api/v1/files/{file_id}/derivatives")
    def derivatives(file_id: int):
        return state["derivatives"]

    @app.get("/api/v1/files/{file_id}/download")
    def download(file_id: int):
        return Response(state["original"])

    @app.get("/api/v1/files/{file_id}/thumbnail")
    def thumbnail(file_id: int):
        return Response(state["thumbnail"], status_code=state["thumbnail_status"])

    entry = {
        "name": "source.stl",
        "size": len(original),
        "sha256": hashlib.sha256(original).hexdigest(),
    }
    with TestClient(app) as client:
        yield client, state, entry


class TestVerifyArchiveArtifact:
    def test_completes_a_verified_source(self, archive_client):
        import time

        from scripts.qualify_ingestion import verify_archive_artifact

        client, _, entry = archive_client
        result = verify_archive_artifact(client, entry, 1, time.monotonic() + 1)

        assert result["outcome"] == "completed"
        assert result["original_verified"] is True
        assert result["thumbnail_decoded"] is True
        assert result["thumbnail_dimensions"] == [10, 10]

    def test_rejects_a_mismatched_original(self, archive_client):
        import time

        from scripts.qualify_ingestion import verify_archive_artifact

        client, state, entry = archive_client
        state["original"] = b"different bytes"
        result = verify_archive_artifact(client, entry, 1, time.monotonic() + 1)

        assert result["outcome"] == "failed"
        assert result["original_verified"] is False
        assert isinstance(result["error"], str)
        assert "original_hash_mismatch" in result["error"]

    def test_rejects_an_undecodable_thumbnail(self, archive_client):
        import time

        from scripts.qualify_ingestion import verify_archive_artifact

        client, state, entry = archive_client
        state["thumbnail"] = b"not an image"
        result = verify_archive_artifact(client, entry, 1, time.monotonic() + 1)

        assert result["outcome"] == "failed"
        assert result["thumbnail_decoded"] is False

    @pytest.mark.parametrize(
        "status", [201, 404], ids=["unexpected-success", "missing"]
    )
    def test_rejects_an_unavailable_thumbnail(self, archive_client, status):
        import time

        from scripts.qualify_ingestion import verify_archive_artifact

        client, state, entry = archive_client
        state["thumbnail_status"] = status
        result = verify_archive_artifact(client, entry, 1, time.monotonic() + 1)

        assert result["outcome"] == "failed"
        assert result["thumbnail_http_status"] == status

    def test_rejects_a_missing_expected_derivative(self, archive_client):
        from scripts import qualify_ingestion

        client, state, entry = archive_client
        state["derivatives"] = state["derivatives"][:1]
        instants = iter([0.0, 2.0])
        result = qualify_ingestion.verify_archive_artifact(
            client, entry, 1, 1.0, clock=lambda: next(instants), pause=lambda _: None
        )

        assert result["outcome"] == "timeout"
        assert result["error"] == "expected_derivatives_deadline"

    @pytest.mark.parametrize(
        "state_name,outcome",
        [
            pytest.param("failed", "failed", id="operational-failure"),
            pytest.param("skipped", "refused", id="typed-refusal"),
        ],
    )
    def test_preserves_terminal_unavailability(
        self, archive_client, state_name, outcome
    ):
        import time

        from scripts.qualify_ingestion import verify_archive_artifact

        client, state, entry = archive_client
        state["derivatives"][1].update(state=state_name, failure_reason="worker_failed")
        result = verify_archive_artifact(client, entry, 1, time.monotonic() + 1)

        assert result["outcome"] == outcome
        assert result["original_verified"] is True

    def test_rejects_a_missing_artifact(self, archive_client):
        import time

        from scripts.qualify_ingestion import verify_archive_artifact

        client, _, entry = archive_client
        result = verify_archive_artifact(client, entry, None, time.monotonic() + 1)

        assert result["outcome"] == "failed"
        assert result["error"] == "source_artifact_missing"


@pytest.fixture
def resource_vault(tmp_path):
    """Real empty application schema beside its private temporary workspaces."""
    from sqlalchemy import create_engine
    from sqlmodel import SQLModel

    workspace = tmp_path / "workspace"
    root = workspace / "vault"
    root.mkdir(parents=True)
    db = root / "printstash.sqlite"
    engine = create_engine(f"sqlite:///{db}")
    SQLModel.metadata.create_all(engine)
    engine.dispose()
    yield root, db


@pytest.fixture
def capacity_vault(
    resource_vault: tuple[Path, Path],
) -> Iterator[tuple[Path, Path, CapacityManager]]:
    from sqlalchemy import create_engine

    from app.db.session import (
        SQLiteSessionFactory,
        get_session_factory,
        override_session_factory,
    )
    from app.modules.storage.capacity import CapacityManager

    root, db = resource_vault
    engine = create_engine(f"sqlite:///{db}")
    previous = get_session_factory()
    factory = SQLiteSessionFactory(engine)
    override_session_factory(factory)
    try:
        yield root, db, CapacityManager(factory, headroom_bytes=0)
    finally:
        override_session_factory(previous)
        engine.dispose()


class TestDrainResources:
    def test_drains_released_capacity_without_a_work_heartbeat(self, capacity_vault):
        from app.modules.storage.capacity import CapacityResource
        from scripts.qualify_ingestion import drain_resources, resource_snapshot

        root, db, manager = capacity_vault
        manager.reserve(
            "finished-thumbnail",
            [CapacityResource.for_budget("test", 60, 100, role="test limit")],
            transient=True,
        ).release()
        assert (
            resource_snapshot(root, db)["database_counts"]["capacity_reservations"] == 1
        )

        drain_resources(root, db)
        drained = drain_resources(root, db)

        assert drained["database_counts"]["capacity_reservations"] == 0
        assert drained["capacity_resources"] == []

    def test_preserves_held_capacity_during_drain(self, capacity_vault):
        from app.modules.storage.capacity import CapacityResource
        from scripts.qualify_ingestion import drain_resources

        root, db, manager = capacity_vault
        active = manager.reserve(
            "active-thumbnail",
            [CapacityResource.for_budget("test", 40, 100, role="test limit")],
            transient=True,
        )
        durable = manager.reserve(
            "durable-upload",
            [CapacityResource.for_budget("test", 30, 100, role="test limit")],
            durable=True,
        )
        try:
            drain_resources(root, db)
            drained = drain_resources(root, db)

            assert drained["database_counts"]["capacity_reservations"] == 2
            assert manager.reserved_bytes()["budget:test"] >= 70
            assert manager.transient_claims() == {
                "active-thumbnail": {"budget:test": 40}
            }
            assert manager.operation_reservations() == ["durable-upload"]
        finally:
            active.release()
            durable.release()


@pytest.fixture
def stored_job(resource_vault: tuple[Path, Path]):
    """Observe the vault after one more background Job exists in it."""
    from sqlalchemy import create_engine
    from sqlmodel import Session

    from scripts.qualify_ingestion import resource_snapshot

    root, db = resource_vault
    engine = create_engine(f"sqlite:///{db}")

    def observe(**values):
        with Session(engine) as session:
            build_job(session, **values)
            session.commit()
        return resource_snapshot(root, db)

    yield observe
    engine.dispose()


class TestUndrainedWork:
    def test_accepts_a_scheduled_job_that_never_started(self, stored_job):
        from scripts.qualify_ingestion import undrained_work

        observed = stored_job(
            kind=JobKind.WORK_HOUSEKEEPING, state=JobState.QUEUED, attempts=1
        )

        assert observed["active_jobs"] == [
            {"kind": "work.housekeeping", "state": "queued", "started": False}
        ]
        assert undrained_work(observed) == []

    @pytest.mark.parametrize(
        "values",
        [
            {"state": JobState.RUNNING},
            {"state": JobState.INTERRUPTED},
            {"state": JobState.QUEUED, "started_at": utcnow()},
        ],
        ids=["running", "interrupted", "requeued"],
    )
    def test_reports_a_job_that_started(self, stored_job, values):
        from scripts.qualify_ingestion import undrained_work

        assert undrained_work(stored_job(**values)) == ["started_jobs"]

    @pytest.mark.parametrize(
        "resource",
        ["capacity_reservations", "staging_leases", "mesh_fingerprint_continuations"],
    )
    def test_reports_a_retained_resource(self, resource_vault, resource):
        from scripts.qualify_ingestion import resource_snapshot, undrained_work

        observed = resource_snapshot(*resource_vault)
        observed["database_counts"][resource] = 1

        assert undrained_work(observed) == [resource]


class TestResourceSnapshot:
    def test_observes_prepared_native_payloads_separately_from_history(
        self, resource_vault
    ):
        import os
        import threading

        from app.runtime.engine.dbos_engine import system_database_url
        from scripts.qualify_ingestion import resource_snapshot

        root, db = resource_vault
        prepared = root / "runtime" / "prepared" / "sources" / "owned-grant"
        native = prepared / "printstash-mesh-owned"
        native.mkdir(parents=True)
        (prepared / "source.3mf").write_bytes(b"prepared-source")
        (native / "partial.part").write_bytes(b"native-partial")
        outer = root.parent / "printstash-mesh-outer"
        outer.mkdir()
        (outer / "partial.part").write_bytes(b"outer-partial")
        persistent = root / "files"
        persistent.mkdir()
        (persistent / "model.stl").write_bytes(b"retained-artifact")
        inputs = root.parent / "inputs"
        inputs.mkdir()
        (inputs / "corpus.stl").write_bytes(b"qualification-input")
        dbos_url, _ = system_database_url(f"sqlite:///{db}")
        from pathlib import Path

        history = Path(dbos_url.removeprefix("sqlite:///"))
        history.write_bytes(b"retained-dbos-history")
        journal = Path(str(history) + "-wal")
        journal.write_bytes(b"retained-dbos-journal")
        pause = threading.Event()
        worker = threading.Thread(target=pause.wait, name="resource-test-thread")
        worker.start()
        try:
            actual = resource_snapshot(root, db)
        finally:
            pause.set()
            worker.join(timeout=1)

        assert actual["prepared_workspace_file_count"] == 2
        assert actual["prepared_workspace_bytes"] == len(
            b"prepared-source" + b"native-partial"
        )
        assert actual["native_temporary_file_count"] == 2
        assert actual["native_temporary_bytes"] == len(
            b"native-partial" + b"outer-partial"
        )
        assert actual["temporary_file_count"] == 3
        assert actual["temporary_bytes"] == len(
            b"prepared-source" + b"native-partial" + b"outer-partial"
        )
        assert actual["database_file_bytes"][db.name] == db.stat().st_size
        assert actual["database_file_bytes"][history.name] == history.stat().st_size
        assert actual["database_file_bytes"][journal.name] == journal.stat().st_size
        assert actual["database_counts"]["jobs"] == 0
        assert actual["database_counts"]["artifact_derivatives"] == 0
        assert actual["python_threads_current_count"] >= 2
        assert actual["threads_current_tree_count"] >= 2
        assert os.getpid() in actual["process_ids"]

    def test_closes_each_sqlite_observation(self, resource_vault, monkeypatch):
        import sqlite3

        from scripts import qualify_ingestion

        root, db = resource_vault
        original_connect = sqlite3.connect
        opened = []

        def connect(*args, **kwargs):
            connection = original_connect(*args, **kwargs)
            if args and args[0] == f"file:{db}?mode=ro":
                opened.append(connection)
            return connection

        monkeypatch.setattr(qualify_ingestion.sqlite3, "connect", connect)
        for _ in range(3):
            qualify_ingestion.resource_snapshot(root, db)
        assert len(opened) == 3
        for connection in opened:
            with pytest.raises(sqlite3.ProgrammingError, match="closed database"):
                connection.execute("SELECT 1")


class TestCancellationSourceEvidence:
    def test_reads_exact_cancelled_job_with_reclaimed_source(
        self, make_ingest_request, make_user
    ):
        from app.db.models import IngestRequestKind, JobState
        from scripts.qualify_ingestion import cancellation_source_evidence

        request = make_ingest_request(
            make_user(), kind=IngestRequestKind.UPLOAD, state=JobState.CANCELLED
        )

        evidence = cancellation_source_evidence(request.job_id, "a" * 64)

        assert evidence.state == JobState.CANCELLED
        assert evidence.artifact_count == 0
        assert evidence.staging_lease_count == 0
        assert evidence.scratch_window_count == 0
        assert evidence.proves_reclaimed(request.job_id) is True

    def test_rejects_an_absent_job(self):
        from scripts.qualify_ingestion import cancellation_source_evidence

        evidence = cancellation_source_evidence("missing-job", "a" * 64)

        assert evidence.state is None
        assert evidence.proves_reclaimed("missing-job") is False

    @pytest.mark.parametrize("identity", ["ingestion-key", "source-sha"])
    def test_reports_retained_source_custody(
        self,
        db_session,
        tmp_path,
        make_ingest_request,
        make_user,
        make_model,
        make_file,
        make_ingestion_scratch_window,
        identity,
    ):
        import hashlib

        from app.db.models import IngestRequestKind, Job, JobState
        from app.modules.ingestion.staging_leases import create_job_lease
        from scripts.qualify_ingestion import cancellation_source_evidence

        owner = make_user()
        request = make_ingest_request(
            owner, kind=IngestRequestKind.UPLOAD, state=JobState.CANCELLED
        )
        job = db_session.get(Job, request.job_id)
        assert job is not None
        payload = b"cancelled control source"
        source_sha = hashlib.sha256(payload).hexdigest()
        assert (
            cancellation_source_evidence(job.id, source_sha).proves_reclaimed(job.id)
            is True
        )
        make_file(
            make_model(),
            ingestion_key=job.id if identity == "ingestion-key" else "other-key",
            sha256=source_sha if identity == "source-sha" else "b" * 64,
        )
        staged = tmp_path / "cancel-control.stl"
        staged.write_bytes(payload)
        create_job_lease(
            db_session,
            job_id=job.id,
            owner_user_id=owner.id,
            path=staged,
            size_bytes=len(payload),
            sha256=source_sha,
        )
        db_session.commit()
        make_ingestion_scratch_window(job=job, execution_epoch=job.execution_epoch)

        evidence = cancellation_source_evidence(job.id, source_sha)

        assert evidence.state == JobState.CANCELLED
        assert evidence.artifact_count == 1
        assert evidence.staging_lease_count == 1
        assert evidence.scratch_window_count == 1
        assert evidence.proves_reclaimed(job.id) is False


class TestArtifactIdentity:
    def test_reads_committed_ingestion_identity(self, make_model, make_file):
        from scripts.qualify_ingestion import artifact_identity

        model = make_model()
        artifact = make_file(model, ingestion_key="control-job", sha256="a" * 64)
        identity = artifact_identity(artifact.id)
        assert identity.file_id == artifact.id
        assert identity.model_id == model.id
        assert identity.ingestion_key == "control-job"
        assert identity.sha256 == "a" * 64

    def test_refuses_missing_artifact(self):
        from scripts.qualify_ingestion import artifact_identity

        with pytest.raises(ValueError, match="qualification_artifact_identity_missing"):
            artifact_identity(999999)

    def test_refuses_artifact_without_ingestion_identity(self, make_model, make_file):
        from scripts.qualify_ingestion import artifact_identity

        artifact = make_file(make_model())
        with pytest.raises(
            ValueError, match="qualification_artifact_ingestion_key_missing"
        ):
            artifact_identity(artifact.id)


class TestMandatoryControlFailure:
    def test_stops_before_another_fresh_ingestion(self, tmp_path):
        output = tmp_path / "failed-control"
        output.mkdir(mode=0o700)
        arguments = [
            "--output-dir",
            str(output),
            "--worker",
            "--duration-seconds",
            "0",
            "--min-artifacts",
            "10",
            "--control-every-artifacts",
            "1",
            "--deadline-seconds",
            "180",
            "--job-deadline-seconds",
            "60",
            "--drain-seconds",
            "30",
        ]
        # The real SQL/HTTP/native control runs; inject only its final verdict.
        # This operational observer fault cannot occur in a healthy fixture.
        program = (
            "from scripts import qualify_ingestion as q; "
            "control = q.reupload_control; "
            "q.reupload_control = lambda *args: {**control(*args), 'valid': False}; "
            f"raise SystemExit(q.main({arguments!r}))"
        )
        completed = subprocess.run(
            [sys.executable, "-c", program],
            cwd=tmp_path,
            env={
                **os.environ,
                "PYTHONPATH": str(BACKEND_DIR),
                "OPENBLAS_NUM_THREADS": "1",
                "OMP_NUM_THREADS": "1",
            },
            capture_output=True,
            text=True,
            timeout=200,
            check=False,
        )
        assert completed.returncode == 1, completed.stderr
        report = json.loads((output / "report.json").read_text())
        assert report["decision"] == "failed"
        assert report["errors"] == [
            "reupload_integrity_failed:1",
            "requested_soak_thresholds_not_met",
        ]
        assert report["summary"]["distinct_usable_artifacts"] == 2
        assert report["summary"]["purposes"] == {"warmup": 1, "fresh": 2, "reupload": 1}
        assert report["natural_drain_complete"] is True
        assert report["cleanup"]["quiescent"] is True
