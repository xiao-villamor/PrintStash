"""Shutdown callbacks can still report failures after pytest closes capture."""

import os
import subprocess
import sys
from pathlib import Path

from tests.paths import BACKEND_DIR


class TestShutdownLogging:
    def test_prints_redacted_shutdown_diagnostics(self) -> None:
        probe = """
import atexit
import logging
import sys

import pytest

atexit.register(logging.warning, "shutdown probe https://example.invalid/path?query=private")
raise SystemExit(pytest.main(["--collect-only", "-q", "-p", "no:cacheprovider", sys.argv[1]]))
"""
        environment = {
            key: value
            for key, value in os.environ.items()
            if not key.startswith("PYTEST_") and key.upper() != "VAULT_LOG_LEVEL"
        }
        result = subprocess.run(
            [sys.executable, "-c", probe, str(Path(__file__).resolve())],
            cwd=BACKEND_DIR,
            env={**environment, "VAULT_LOG_LEVEL": "WARNING"},
            capture_output=True,
            text=True,
            timeout=60,
        )

        assert result.returncode == 0, result.stderr
        assert "Logging error" not in result.stderr
        assert "query=private" not in result.stdout + result.stderr
        assert (
            result.stdout.count(
                "shutdown probe https://example.invalid/path?[redacted]"
            )
            == 1
        )
