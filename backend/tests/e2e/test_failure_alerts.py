"""E2E: a print that goes wrong in front of the camera reaches the person.

Every hop is real except the model's answer: the camera, the detector and
PrintStash talk over loopback sockets, the detector downloads each photo from
the shipped one-time address, and the alert leaves through a real channel. When
this goes red people believe their prints are watched and nobody tells them.
"""

from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from datetime import timedelta

import httpx
import pytest
from sqlmodel import Session, select
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import Response
from starlette.routing import Route

from app.core.config import _overlay
from app.db.models import (
    JobKind,
    Printer,
    PrinterStatus,
    PrintFailureWatch,
    PrintJob,
    PrintJobState,
)
from app.modules.printing.camera_media import network
from app.modules.work.submission import nudge_after_commit
from tests.e2e._jobs import settle
from tests.e2e.conftest import Fakes
from tests.factories import (
    build_file,
    build_model,
    build_print_job,
    build_printer,
    jpeg_bytes,
)
from tests.fakes.failure_detector import (
    FailureDetectorServer,
    failure_detector_server,
)
from tests.fakes.failure_model import BLACK, RED, FailureModelHost, jpeg_of
from tests.fakes.server import start_server
from tests.fixtures.failure_model import failure_model as _failure_model  # noqa: F401

QUIET_START = 22
FAILING_PHOTOS = 8


@dataclass
class Camera:
    url: str = ""
    online: bool = True
    photo: bytes = field(default_factory=jpeg_bytes)

    async def snapshot(self, _request: Request) -> Response:
        if not self.online:
            return Response(status_code=503)
        return Response(self.photo, media_type="image/jpeg")


@pytest.fixture
def camera(monkeypatch: pytest.MonkeyPatch) -> Iterator[Camera]:
    monkeypatch.setitem(_overlay, "camera_allowed_networks", "127.0.0.0/8")
    monkeypatch.setattr(network, "allows_camera_ip", lambda _raw, _networks: True)
    camera = Camera()
    server = start_server(Starlette(routes=[Route("/snapshot.jpg", camera.snapshot)]))
    camera.url = f"{server.base_url}/snapshot.jpg"
    try:
        yield camera
    finally:
        server.stop()


@pytest.fixture
def obico(monkeypatch: pytest.MonkeyPatch) -> Iterator[FailureDetectorServer]:
    monkeypatch.setitem(_overlay, "failure_detector_allowed_networks", "127.0.0.0/8")
    with failure_detector_server(access_token="detector-token") as server:
        yield server


@pytest.fixture
def printstash_address(api: httpx.AsyncClient) -> Iterator[str]:
    """The app under test, also where the detector can reach it."""
    from app.main import app

    server = start_server(app)
    try:
        yield server.base_url
    finally:
        server.stop()


@pytest.fixture
def printer(e2e_db: Session) -> Printer:
    return build_printer(e2e_db, name="Voron", status=PrinterStatus.PRINTING)


@pytest.fixture
def job(e2e_db: Session, printer: Printer) -> PrintJob:
    return build_print_job(
        e2e_db,
        build_file(e2e_db, build_model(e2e_db, name="Vase")),
        printer=printer,
        state=PrintJobState.PRINTING,
    )


@pytest.fixture
def photograph(e2e_db: Session) -> Callable[[int], None]:
    """Take this many photos, fifteen seconds apart."""

    def run(times: int) -> None:
        for _ in range(times):
            gone = timedelta(seconds=15)
            for watch in e2e_db.exec(select(PrintFailureWatch)):
                watch.due_at -= gone
                if watch.observed_at is not None:
                    watch.observed_at -= gone
            nudge_after_commit(e2e_db, JobKind.PRINTING_FAILURE_WATCH)
            e2e_db.commit()
            settle()
            e2e_db.expire_all()

    return run


@pytest.mark.asyncio
class TestFailureAlerts:
    async def test_a_failing_print_reaches_the_person_with_its_photo(
        self,
        api: httpx.AsyncClient,
        superuser_headers: dict[str, str],
        fakes: Fakes,
        camera: Camera,
        obico: FailureDetectorServer,
        printstash_address: str,
        printer: Printer,
        job: PrintJob,
        photograph: Callable[[int], None],
    ) -> None:
        async def call(method: str, path: str, payload: dict | None = None):
            answer = await api.request(
                method, f"/api/v1{path}", headers=superuser_headers, json=payload
            )
            assert answer.is_success, answer.text
            return answer

        detector = {
            "url": obico.url,
            "photo_base_url": printstash_address,
            "access_token": "detector-token",
        }
        alerts = f"/printers/{printer.id}/failure-alerts"
        assert (await call("POST", "/failure-detector/test", detector)).json() == {
            "problem": None
        }
        await call("PUT", "/failure-detector", detector)
        await call(
            "POST",
            f"/printers/{printer.id}/cameras",
            {"name": "Side", "kind": "http_snapshot", "url": camera.url},
        )
        await call("PUT", alerts, {"enabled": True, "sensitivity": "normal"})
        await call("PUT", "/notifications", {"enabled": True})
        await call(
            "POST",
            "/notifications/channels",
            {
                "name": "Workshop",
                "target": "webhook",
                "config": {"url": fakes.webhook_url},
                "events": ["print_failure_suspected"],
            },
        )

        photograph(QUIET_START)
        watched = (await call("GET", alerts)).json()
        obico.confidences = [0.7, 0.5]
        photograph(FAILING_PHOTOS)

        raised = (await call("GET", alerts)).json()
        assert (watched["status"], watched["alert"]) == ("watching", None)
        assert raised["alert"]["job_id"] == job.id
        photo = await call(
            "GET",
            f"/printers/{printer.id}/jobs/{job.id}/photos/{raised['alert']['photo_id']}",
        )
        assert photo.content == jpeg_bytes() == obico.photos[-1]
        sent = fakes.recorder.for_target("webhook")
        assert [(message.json or {})["event"] for message in sent] == [
            "print_failure_suspected"
        ]
        attention = (await call("GET", "/fleet/overview")).json()["attention"]
        assert attention[0]["kind"] == "failure_suspected"

        dismissed = await call("POST", f"{alerts}/{raised['alert']['id']}/dismiss")
        photograph(FAILING_PHOTOS)

        assert dismissed.json()["alert"] is None
        assert (await call("GET", alerts)).json()["alert"] is None
        assert len(fakes.recorder.for_target("webhook")) == 1

        camera.online = False
        photograph(1)

        assert (await call("GET", alerts)).json()["status"] == "camera_unavailable"


@pytest.mark.asyncio
class TestInstalledModel:
    async def test_the_downloaded_model_watches_the_print_by_itself(
        self,
        api: httpx.AsyncClient,
        superuser_headers: dict[str, str],
        fakes: Fakes,
        camera: Camera,
        failure_model: FailureModelHost,
        e2e_db: Session,
        printer: Printer,
        job: PrintJob,
        photograph: Callable[[int], None],
    ) -> None:
        async def call(method: str, path: str, payload: dict | None = None):
            answer = await api.request(
                method, f"/api/v1{path}", headers=superuser_headers, json=payload
            )
            assert answer.is_success, answer.text
            return answer.json() if answer.content else None

        alerts = f"/printers/{printer.id}/failure-alerts"
        await call("PUT", "/notifications", {"enabled": True})
        await call(
            "POST",
            "/notifications/channels",
            {
                "name": "Workshop",
                "target": "webhook",
                "config": {"url": fakes.webhook_url},
                "events": ["print_failure_suspected"],
            },
        )
        await call(
            "POST",
            f"/printers/{printer.id}/cameras",
            {"name": "Side", "kind": "http_snapshot", "url": camera.url},
        )

        begun = await call("POST", "/failure-detector/model")
        settle()
        installed = await call("GET", "/failure-detector")
        camera.photo = jpeg_of(BLACK)
        photograph(QUIET_START)
        watched = await call("GET", alerts)
        camera.photo = jpeg_of(RED)
        photograph(FAILING_PHOTOS)
        raised = await call("GET", alerts)

        assert begun["model"]["installation"]["state"] == "installing"
        assert installed["detector"]["kind"] == "model"
        assert (watched["enabled"], watched["status"]) == (True, "watching")
        assert watched["alert"] is None
        assert raised["alert"]["job_id"] == job.id
        assert len(fakes.recorder.for_target("webhook")) == 1
        e2e_db.refresh(job)
        assert job.state is PrintJobState.PRINTING

        await call("DELETE", "/failure-detector")
        photograph(1)

        assert (await call("GET", alerts))["status"] == "not_configured"
        assert not failure_model.release.path.exists()
