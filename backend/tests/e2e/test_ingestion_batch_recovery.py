"""Accepted batches keep their first committed Artifact across real interruption.

Fresh application processes use real SQLite, storage, DBOS and public archive
routes. The process observer exposes a committed boundary; cancellation and
SIGKILL originate outside the worker. Expanded staging is observed throughout
an input larger than the staging budget, including the first publication.
"""

from __future__ import annotations

import hashlib
import json
import os
import selectors
import signal
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import TextIO

import pytest

from tests.e2e._processes import configure_recovery_queues, vault_environment
from tests.factories.content import gcode, oversized_gcode, zip_bytes
from tests.paths import BACKEND_DIR

_ROLE = "tests.fakes.ingestion_batch_process"
_WINDOW_BYTES = 1024 * 1024


def _kill(process: subprocess.Popen) -> None:
    if process.poll() is None:
        os.killpg(process.pid, signal.SIGKILL)
    process.wait(timeout=10)


def _ready(process: subprocess.Popen, log) -> dict:
    assert process.stdout is not None
    deadline = time.monotonic() + 85
    with selectors.DefaultSelector() as selector:
        selector.register(process.stdout, selectors.EVENT_READ)
        while time.monotonic() < deadline:
            if not selector.select(timeout=0.2):
                continue
            line = process.stdout.readline()
            if line.startswith("{"):
                return json.loads(line)
            if not line and process.poll() is not None:
                break
    log.flush()
    log.seek(0)
    raise AssertionError(
        f"batch process never exposed its commit:\n{log.read()[-6000:]}"
    )


def _outcome(process: subprocess.Popen, log, command: str | None = None) -> dict:
    output, _ = process.communicate(input=command, timeout=100)
    log.flush()
    log.seek(0)
    assert process.returncode == 0, output + log.read()[-6000:]
    outcomes = [
        json.loads(line) for line in output.splitlines() if line.startswith("{")
    ]
    assert outcomes, output
    return outcomes[-1]


@dataclass
class BatchProcess:
    environment: dict[str, str]
    archive: Path
    payloads: tuple[bytes, ...]
    processes: list[subprocess.Popen]
    log: TextIO

    def write_archive(self) -> None:
        self.archive.write_bytes(
            zip_bytes(
                {f"part-{i}.gcode": body for i, body in enumerate(self.payloads)},
                compress=False,
            )
        )

    def allow_two_members(self) -> None:
        self.environment.update(
            VAULT_INGESTION_BATCH_MAX_FILES="2",
            VAULT_INGESTION_BATCH_MAX_MB="2",
        )

    def assert_prepared(self, held: dict, slots: int) -> None:
        assert held["scratch_claims"] == slots
        assert len(held["scratch_rows"]) == slots
        if slots == 2:
            assert held["prepared"] == hashlib.sha256(self.payloads[1]).hexdigest()
        else:
            assert held["prepared"] is None

    def start(self, role: str, argument: str) -> subprocess.Popen:
        environment = dict(self.environment)
        if role.startswith("start"):
            # This child is deliberately killed in one case, so a coverage
            # shard cannot be expected to flush. Recovery exits normally.
            environment.pop("COVERAGE_PROCESS_CONFIG", None)
        process = subprocess.Popen(
            [sys.executable, "-m", _ROLE, role, argument],
            cwd=BACKEND_DIR,
            env=environment,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=self.log,
            text=True,
            start_new_session=True,
        )
        self.processes.append(process)
        return process


@pytest.fixture
def batch_process(tmp_path: Path):
    environment = vault_environment(tmp_path, f"sqlite:///{tmp_path / 'vault.sqlite'}")
    environment.update(
        VAULT_PROCESS_ROLE="all",
        VAULT_API_RUNS_JOBS="true",
        VAULT_INGESTION_BATCH_MAX_FILES="1",
        VAULT_INGESTION_BATCH_MAX_MB="1",
    )
    payloads = tuple(
        oversized_gcode(600_000) + gcode(marker=f"real-batch-member-{index}")
        for index in range(4)
    )
    archive = tmp_path / "batch.zip"
    processes = []
    with tempfile.TemporaryFile(mode="w+") as log:
        batch = BatchProcess(environment, archive, payloads, processes, log)
        batch.write_archive()
        try:
            yield batch
        finally:
            for process in processes:
                _kill(process)
                if process.stdout is not None:
                    process.stdout.close()
                if process.stdin is not None:
                    process.stdin.close()


class TestBatchInterruption:
    @pytest.mark.critical
    @pytest.mark.parametrize("slots", [1, 2])
    def test_cancels_before_consuming_the_next_entry(
        self, batch_process, slots
    ) -> None:
        if slots == 2:
            batch_process.allow_two_members()
        process = batch_process.start("start", str(batch_process.archive))
        held = _ready(process, batch_process.log)
        batch_process.assert_prepared(held, slots)
        assert (
            held["first"]["sha256"]
            == hashlib.sha256(batch_process.payloads[0]).hexdigest()
        )

        outcome = _outcome(process, batch_process.log, "cancel\n")

        assert outcome["job"]["state"] == "cancelled", outcome
        assert outcome["originals"] == [held["first"]], outcome
        assert len(outcome["entries"]) == len(batch_process.payloads), outcome
        assert [entry["state"] for entry in outcome["entries"]] == [
            "imported",
            "pending",
            "pending",
            "pending",
        ], outcome
        assert all(entry["file_id"] is None for entry in outcome["entries"][1:]), (
            outcome
        )
        assert len(outcome["expanded_paths"]) == slots, outcome
        assert outcome["scratch"]["scratch_rows"] == []
        assert outcome["scratch"]["scratch_children"] == []
        assert outcome["scratch"]["scratch_claims"] == 0
        assert outcome["entries"][0]["file_id"] == held["first"]["file_id"]
        assert outcome["entries"][0]["state"] == "imported"

    @pytest.mark.critical
    @pytest.mark.parametrize(
        ("slots", "role"), [(1, "start"), (2, "start"), (2, "start-partial")]
    )
    def test_recovers_a_batch_after_process_death(
        self, batch_process, slots, role
    ) -> None:
        configure_recovery_queues(batch_process.environment)
        if slots == 2:
            batch_process.allow_two_members()
        if role == "start-partial":
            # Make the next member take multiple reads, within the two-slot budget.
            first, _, *rest = batch_process.payloads
            batch_process.payloads = first, oversized_gcode(1_350_000), *rest
            batch_process.write_archive()
        interrupted = batch_process.start(role, str(batch_process.archive))
        held = _ready(interrupted, batch_process.log)
        if role == "start-partial":
            assert held["scratch_claims"] == slots
            assert held["prepared"] is None
            assert 0 < held["partial_bytes"] < len(batch_process.payloads[1])
        else:
            batch_process.assert_prepared(held, slots)
        assert (
            held["first"]["sha256"]
            == hashlib.sha256(batch_process.payloads[0]).hexdigest()
        )

        _kill(interrupted)
        assert interrupted.returncode == -signal.SIGKILL
        restarted = batch_process.start("recover", held["job_id"])
        outcome = _outcome(restarted, batch_process.log)

        assert outcome["job"]["state"] == "completed", outcome
        assert outcome["total_files"] == len(batch_process.payloads), outcome
        assert len(outcome["entries"]) == len(batch_process.payloads), outcome
        assert outcome["originals"][0] == held["first"], outcome
        assert {item["sha256"] for item in outcome["originals"]} == {
            hashlib.sha256(payload).hexdigest() for payload in batch_process.payloads
        }, outcome
        assert len({entry["file_id"] for entry in outcome["entries"]}) == len(
            batch_process.payloads
        ), outcome
        assert outcome["attempts"] > 1 or outcome["resubmits"] > 0, outcome
        assert all(outcome["reaped"]["released"])
        assert outcome["reaped"]["scratch_rows"] == []
        assert outcome["reaped"]["scratch_children"] == []
        assert outcome["reaped"]["scratch_claims"] == 0

    @pytest.mark.critical
    @pytest.mark.parametrize("slots", [1, 2])
    def test_bounds_peak_staging_throughout_the_batch(
        self, batch_process, slots
    ) -> None:
        if slots == 2:
            batch_process.allow_two_members()
        assert sum(map(len, batch_process.payloads)) > 2 * _WINDOW_BYTES
        process = batch_process.start("start", str(batch_process.archive))
        held = _ready(process, batch_process.log)
        batch_process.assert_prepared(held, slots)

        outcome = _outcome(process, batch_process.log, "continue\n")

        assert outcome["job"]["state"] == "completed", outcome
        assert outcome["sample_count"] > len(batch_process.payloads), outcome
        assert len(outcome["expanded_paths"]) == len(batch_process.payloads), outcome
        assert set(range(1, len(batch_process.payloads) + 1)) <= set(
            outcome["commit_counts"]
        ), outcome
        # A directory scan may see one inode before and after quarantine
        # rename, or at hardlink aliases. Charge its largest observed extent
        # once, while retaining logical totals and all paths as diagnostics.
        for total, files, extent in (
            ("peak_staging_bytes", "peak_staging_files", "size"),
            (
                "peak_allocated_staging_bytes",
                "peak_allocated_staging_files",
                "allocated_bytes",
            ),
        ):
            by_inode = {}
            for item in outcome[files]:
                identity = (item["device"], item["inode"])
                by_inode[identity] = max(by_inode.get(identity, 0), item[extent])
            assert outcome[total] == sum(by_inode.values()), outcome
        assert outcome["peak_logical_staging_bytes"] == sum(
            item["size"] for item in outcome["peak_logical_staging_files"]
        ), outcome
        assert outcome["peak_logical_staging_bytes"] >= outcome["peak_staging_bytes"], (
            outcome
        )
        assert outcome["peak_staging_bytes"] >= held["staging_baseline"] + max(
            map(len, batch_process.payloads)
        ), outcome
        assert outcome["peak_staging_bytes"] <= (
            held["staging_baseline"] + slots * _WINDOW_BYTES
        ), outcome
        assert {item["sha256"] for item in outcome["originals"]} == {
            hashlib.sha256(payload).hexdigest() for payload in batch_process.payloads
        }, outcome

    @pytest.mark.critical
    def test_recovers_a_sealed_member_after_process_death(self, batch_process) -> None:
        configure_recovery_queues(batch_process.environment)
        digests = [
            hashlib.sha256(payload).hexdigest() for payload in batch_process.payloads
        ]
        interrupted = batch_process.start("start-sealed", str(batch_process.archive))
        held = _ready(interrupted, batch_process.log)
        # Member 1 is committed; member 2 is expanded and sealed in the
        # selection's window, held just before its own commit.
        assert held["imported"] == 1, held
        assert held["first"]["sha256"] == digests[0], held
        (window,) = held["scratch_rows"]
        assert window["phase"] == "sealed", held
        assert window["output_sha256"] == digests[1], held

        _kill(interrupted)
        assert interrupted.returncode == -signal.SIGKILL
        restarted = batch_process.start("recover", held["job_id"])
        outcome = _outcome(restarted, batch_process.log)

        assert outcome["job"]["state"] == "completed", outcome
        assert outcome["originals"][0] == held["first"], outcome
        assert outcome["total_files"] == len(batch_process.payloads), outcome
        assert [item["sha256"] for item in outcome["originals"]] == digests, outcome
        assert len({entry["file_id"] for entry in outcome["entries"]}) == len(
            batch_process.payloads
        ), outcome
        # Recovery runs in the same execution epoch, so its own window never
        # adopts the killed one: only that sealed window, still charged, is
        # left, and the due scratch-cleanup replay retires it completely.
        (left,) = outcome["scratch"]["scratch_rows"]
        assert (left["id"], left["phase"]) == (window["id"], "sealed"), outcome
        assert outcome["scratch"]["scratch_claims"] == 1, outcome
        assert outcome["reaped"]["released"] == [True], outcome
        assert outcome["reaped"]["scratch_rows"] == [], outcome
        assert outcome["reaped"]["scratch_children"] == [], outcome
        assert outcome["reaped"]["scratch_claims"] == 0, outcome
