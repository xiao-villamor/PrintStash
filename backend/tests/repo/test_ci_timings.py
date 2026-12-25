"""CI measurements keep sample boundaries, failures and repeated work visible."""

import importlib.util
import json
import subprocess
import sys

import pytest

from tests.paths import REPO_ROOT

SCRIPT = REPO_ROOT / "scripts/ci_timings.py"
DATES = ("2026-01-01T00:00Z", "2026-01-02T00:00Z", "2026-01-03T00:00Z")


@pytest.fixture
def timings():
    spec = importlib.util.spec_from_file_location("ci_timings", SCRIPT)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class TestCiTimings:
    def test_separates_cohorts(self, timings):
        run = {
            "event": "pull_request",
            "workflow_sha": "old",
            "created_at": DATES[0],
            "attempts": [{"conclusion": "success", "jobs": []}],
        }
        runs = [
            run,
            {**run, "workflow_sha": "new"},
            {**run, "created_at": DATES[1]},
            {**run, "created_at": DATES[2]},
            {**run, "event": "push", "head_branch": "main"},
            {**run, "event": "push", "head_branch": "other"},
            {**run, "event": "workflow_dispatch"},
        ]
        text, found = timings.report(runs, tuple(map(timings.instant, DATES)), False)
        assert found
        assert text.count("n=1 pass=1/1") == 4
        assert text.count("PR ci.yml@old") == 2
        assert text.count("PR ci.yml@new") == 1
        assert text.count("main ci.yml@old") == 1

    def test_counts_only_executed_jobs(self, timings):
        original = {
            "name": "unit",
            "started_at": "2026-01-01T00:00Z",
            "completed_at": "2026-01-01T00:01Z",
            "conclusion": "success",
        }
        failed = {**original, "name": "PR gate", "conclusion": "failure"}
        passed = {
            **original,
            "name": "PR gate",
            "started_at": "2026-01-01T00:05Z",
            "completed_at": "2026-01-01T00:06Z",
        }
        run = {
            "event": "pull_request",
            "workflow_sha": "abc",
            "created_at": DATES[0],
            "attempts": [
                {"conclusion": "failure", "jobs": [original, failed]},
                {
                    "conclusion": "success",
                    "jobs": [{**original, "id": 123, "run_attempt": 2}, passed],
                },
            ],
        }
        text, _ = timings.report([run], tuple(map(timings.instant, DATES)), True)
        first, retry = text.split("attempt=2")
        assert "pass=0/1" in first
        assert "pass=1/1" in retry
        assert "gate=360/360(1)" in retry
        assert "runner_min=1/1(1)" in retry
        assert "unit" not in retry

    def test_excludes_cancellations(self, timings):
        rows = [
            (outcome, DATES[0], [])
            for outcome in ("cancelled", None, "failure", "success")
        ]
        assert (
            next(timings.summarize(rows, [], False))
            == "n=4 pass=1/2 (50.0%) failed=1 cancelled=1 pending=1"
        )
        assert "pass=n/a (0 eligible)" in next(timings.summarize(rows[:2], [], False))

    @pytest.mark.parametrize("completion", [None, "2025-12-31T23:59Z"])
    def test_incomplete_times(self, timings, completion):
        gate = {"name": "PR gate", "started_at": DATES[0], "completed_at": completion}
        lines = list(timings.summarize([("success", DATES[0], [gate])], [], True))
        assert "gate=n/a green=n/a runner_min=n/a main_overlap=n/a" in lines[1]
        assert "wait=n/a run=n/a" in lines[-1]

    def test_main_overlap(self, timings):
        times = [timings.instant(f"2026-01-01T00:0{i}Z") for i in range(9)]
        busy = [
            (times[a], times[b]) for a, b in [(0, 2), (1, 3), (1, 2), (4, 7), (6, 8)]
        ]
        assert timings.overlap((times[1], times[6]), busy) == 240

    def test_percentiles(self, timings):
        assert timings.stats([100, 1, None, 2, 4, 3, 5, 6, 8, 9, 7]) == "5.5/9(10)"

    @pytest.mark.parametrize("key", ["jobs", "workflow_runs"])
    def test_paginates(self, timings, monkeypatch, key):
        def page(path, page, per_page):
            return {
                "total_count": 101,
                key: [
                    {"id": i}
                    for i in range((page - 1) * per_page, min(101, page * per_page))
                ],
            }

        monkeypatch.setattr(timings, "api", page)
        assert [row["id"] for row in timings.pages("path", key)] == list(range(101))

    @pytest.mark.parametrize("batch", [[], [{"id": 1}]])
    def test_refuses_partial_pages(self, timings, monkeypatch, batch):
        monkeypatch.setattr(
            timings, "api", lambda *args, **kwargs: {"total_count": 2, "jobs": batch}
        )
        with pytest.raises(ValueError, match="page"):
            timings.pages("path", "jobs")

    def test_api_failure(self, tmp_path):
        gh = tmp_path / "gh"
        gh.write_text("#!/bin/sh\necho private-error >&2\nexit 1\n")
        gh.chmod(0o700)
        result = subprocess.run(
            [sys.executable, SCRIPT, *DATES],
            env={"PATH": str(tmp_path)},
            capture_output=True,
            text=True,
            timeout=10,
        )
        assert result.returncode == 1
        assert "Cannot read complete CI data" in result.stderr
        assert "private-error" not in result.stderr
        assert not result.stdout

    def test_empty_window(self, tmp_path):
        fixture = tmp_path / "empty.json"
        fixture.write_text(json.dumps([]))
        result = subprocess.run(
            [sys.executable, SCRIPT, *DATES, "--fixture", fixture],
            capture_output=True,
            text=True,
            timeout=10,
        )
        assert result.returncode == 3
        assert result.stdout.count("No data") == 2
        assert "failed=0" not in result.stdout

    @pytest.mark.parametrize("start", [DATES[1], "2026-01-01"])
    def test_invalid_range(self, start):
        result = subprocess.run(
            [sys.executable, SCRIPT, start, *DATES[1:]], capture_output=True, timeout=10
        )
        assert result.returncode == 2

    def test_reads_attempt_results(self, timings, monkeypatch):
        run = {
            "id": 123,
            "event": "pull_request",
            "head_sha": "abc",
            "run_attempt": 2,
            "conclusion": "success",
            "created_at": DATES[0],
        }
        responses = {
            "actions/workflows/ci.yml/runs": {"workflow_runs": [run], "total_count": 1},
            "actions/runs/123/attempts/1": {"conclusion": "failure"},
            "actions/runs/123/attempts/1/jobs": {
                "jobs": [{"id": 42}],
                "total_count": 1,
            },
            "actions/runs/123/attempts/2/jobs": {
                "jobs": [{"id": 43}],
                "total_count": 1,
            },
        }
        monkeypatch.setattr(timings, "api", lambda path, **params: responses[path])
        monkeypatch.setattr(timings, "workflow_blob", lambda sha: "xyz")
        [result] = timings.collect(timings.instant(DATES[0]), timings.instant(DATES[1]))
        assert result["attempts"] == [
            {"conclusion": "failure", "jobs": [{"id": 42}]},
            {"conclusion": "success", "jobs": [{"id": 43}]},
        ]
