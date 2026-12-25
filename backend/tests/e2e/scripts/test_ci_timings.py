"""The local CI report compares gate latency without credentials or network access."""

import json
import subprocess
import sys

from tests.paths import REPO_ROOT


class TestCiTimings:
    def test_offline_comparison(self, tmp_path):
        fixture = tmp_path / "timings.json"
        job = {
            "name": "Backend quick (unit)",
            "conclusion": "success",
            "created_at": "2026-01-01T00:00:00Z",
            "started_at": "2026-01-01T00:00:10Z",
            "completed_at": "2026-01-01T00:01:05Z",
            "steps": [
                {
                    "name": "Test backend once without external resources",
                    "started_at": "2026-01-01T00:00:20Z",
                    "completed_at": "2026-01-01T00:01:00Z",
                    "conclusion": "success",
                }
            ],
        }
        gate = {
            "name": "PR gate",
            "conclusion": "success",
            "created_at": "2026-01-01T00:01:05Z",
            "started_at": "2026-01-01T00:01:10Z",
            "completed_at": "2026-01-01T00:01:15Z",
        }
        run = {
            "event": "pull_request",
            "created_at": job["created_at"],
            "workflow_sha": "abc",
            "attempts": [{"conclusion": "success", "jobs": [job, gate]}],
        }
        fixture.write_text(
            json.dumps([run, {**run, "created_at": "2026-01-01T00:00:05Z"}])
        )
        result = subprocess.run(
            [
                sys.executable,
                REPO_ROOT / "scripts/ci_timings.py",
                "2026-01-01T00:00Z",
                "2026-01-01T00:00:05Z",
                "2026-01-02T00:00Z",
                "--fixture",
                fixture,
                "--jobs",
            ],
            cwd=tmp_path,
            env={"PATH": ""},
            text=True,
            capture_output=True,
            timeout=10,
        )
        assert result.returncode == 0, result.stderr
        before, after = result.stdout.split("gate=75/75(1)")
        assert "PR ci.yml@abc attempt=1" in before
        assert "gate=70/70(1)" in after
        assert "runner_min=1/1(1)" in after
        assert "last=Backend quick (unit) x1" in after
        assert "wait=10/10(1) run=55/55(1) prep=10/10(1) tests=40/40(1)" in after
