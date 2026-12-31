"""An empty model folder, and a stand-in for GitHub that serves a tiny model."""

from collections.abc import Iterator
from pathlib import Path

import httpx
import pytest

from app.core.config import _overlay
from app.modules.printing.failure_alerts.model import installation, release
from app.modules.printing.failure_alerts.model.process import model_process
from tests.fakes.failure_model import FailureModelHost, failure_model_host


@pytest.fixture(name="failure_model")
def failure_model(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[FailureModelHost]:
    monkeypatch.setitem(_overlay, "failure_model_dir", tmp_path / "failure-model")
    host = failure_model_host()
    monkeypatch.setattr(release, "RELEASE", host.release)
    client = httpx.Client

    def connect(**options: object) -> httpx.Client:
        return client(transport=httpx.MockTransport(host.reply), **options)

    monkeypatch.setattr(installation.httpx, "Client", connect)
    yield host
    model_process.close()
