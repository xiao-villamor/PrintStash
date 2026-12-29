"""The Obico ML server contract, over real sockets in both directions.

PrintStash asks the detector and the detector downloads the photo from
PrintStash, so both sides must reach each other with the right token, address
and format. When this goes red alerts stop, or the settings screen blames the
wrong side.
"""

from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path

import pytest
from fastapi import FastAPI
from starlette.responses import JSONResponse, RedirectResponse, Response

from app.api.v1 import failure_alerts
from app.core.config import _overlay
from app.db.models.failure_alerts import DetectorProblem
from app.modules.printing.failure_alerts import detector as detector_module
from app.modules.printing.failure_alerts.detector import (
    Detector,
    DetectorError,
    inspect,
    probe,
)
from app.modules.printing.failure_alerts.photos import DetectorPhoto
from tests.fakes.failure_detector import (
    FailureDetectorServer,
    failure_detector_server,
)
from tests.fakes.server import start_server

pytestmark = pytest.mark.asyncio

PHOTO = DetectorPhoto(b"a frame", "image/jpeg")
NOBODY = "http://127.0.0.1:9"


@pytest.fixture
def folder(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setitem(_overlay, "staging_dir", tmp_path)
    monkeypatch.setitem(
        _overlay, "failure_detector_allowed_networks", "127.0.0.0/8,192.168.0.0/16"
    )
    return tmp_path / "_failure_photos"


@pytest.fixture
def printstash(folder: Path) -> Iterator[str]:
    """The real photo route, where the detector can reach it."""
    app = FastAPI()
    app.include_router(failure_alerts.router, prefix="/api/v1")
    server = start_server(app)
    try:
        yield server.base_url
    finally:
        server.stop()


@pytest.fixture
def obico() -> Iterator[FailureDetectorServer]:
    with failure_detector_server(access_token="detector-token") as server:
        yield server


@pytest.fixture
def detector(obico: FailureDetectorServer, printstash: str) -> Detector:
    return Detector(obico.url, "detector-token", printstash)


async def problem_of(detector: Detector) -> DetectorProblem:
    with pytest.raises(DetectorError) as raised:
        await inspect(detector, PHOTO)
    return raised.value.problem


class TestInspect:
    async def test_scores_what_the_detector_saw(
        self, detector: Detector, obico: FailureDetectorServer
    ) -> None:
        obico.confidences = [0.5, 0.5]

        assert await inspect(detector, PHOTO) == pytest.approx(0.75)

    async def test_an_empty_answer_scores_zero(self, detector: Detector) -> None:
        assert await inspect(detector, PHOTO) == 0

    async def test_the_detector_downloads_the_photo(
        self, detector: Detector, obico: FailureDetectorServer
    ) -> None:
        await inspect(detector, PHOTO)

        assert obico.photos == [PHOTO.data]

    async def test_no_photo_stays_behind(
        self, detector: Detector, folder: Path
    ) -> None:
        await inspect(detector, PHOTO)

        assert list(folder.iterdir()) == []

    async def test_a_detector_without_a_token_gets_no_authorization(
        self, detector: Detector, obico: FailureDetectorServer
    ) -> None:
        obico.access_token = None

        await inspect(replace(detector, access_token=None), PHOTO)

        assert obico.authorizations == [None]

    async def test_reports_a_wrong_token(self, detector: Detector) -> None:
        wrong = replace(detector, access_token="old-token")

        assert await problem_of(wrong) is DetectorProblem.UNAUTHORIZED

    async def test_reports_that_the_detector_cannot_reach_printstash(
        self, detector: Detector
    ) -> None:
        apart = replace(detector, photo_base_url=NOBODY)

        assert await problem_of(apart) is DetectorProblem.PHOTO_UNREACHABLE

    async def test_an_unreached_photo_is_withdrawn(
        self, detector: Detector, folder: Path
    ) -> None:
        await problem_of(replace(detector, photo_base_url=NOBODY))

        assert list(folder.iterdir()) == []

    async def test_reports_a_detector_that_is_not_running(
        self, detector: Detector
    ) -> None:
        stopped = replace(detector, url=NOBODY)

        assert await problem_of(stopped) is DetectorProblem.UNREACHABLE

    async def test_reports_a_name_that_does_not_resolve(
        self, detector: Detector
    ) -> None:
        unknown = replace(detector, url="http://detector.invalid:3333")

        assert await problem_of(unknown) is DetectorProblem.UNREACHABLE

    async def test_reports_a_detector_that_takes_too_long(
        self,
        detector: Detector,
        obico: FailureDetectorServer,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setattr(detector_module, "DETECTION_TIMEOUT_S", 0.2)
        obico.delay_s = 1

        assert await problem_of(detector) is DetectorProblem.TIMEOUT

    @pytest.mark.parametrize(
        "url",
        [
            pytest.param("http://169.254.169.254", id="cloud-metadata"),
            pytest.param("http://0.0.0.0", id="any-address"),
            pytest.param("http://203.0.113.1", id="internet"),
            pytest.param("http://10.0.0.1", id="unlisted-private"),
        ],
    )
    async def test_refuses_an_address_outside_the_allowed_networks(
        self, detector: Detector, url: str
    ) -> None:
        elsewhere = replace(detector, url=url)

        assert await problem_of(elsewhere) is DetectorProblem.ADDRESS_NOT_ALLOWED

    async def test_refuses_this_server_unless_it_is_listed(
        self, detector: Detector, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setitem(
            _overlay, "failure_detector_allowed_networks", "192.168.0.0/16"
        )

        assert await problem_of(detector) is DetectorProblem.ADDRESS_NOT_ALLOWED

    async def test_does_not_follow_a_redirect(
        self, detector: Detector, obico: FailureDetectorServer
    ) -> None:
        obico.answer = RedirectResponse(f"{obico.url}/hc/")

        assert await problem_of(detector) is DetectorProblem.UNEXPECTED_ANSWER

    @pytest.mark.parametrize(
        "answer",
        [
            pytest.param(Response("<html>"), id="not-json"),
            pytest.param(JSONResponse({}), id="no-detections"),
            pytest.param(
                JSONResponse({"detections": [["failure", 7, [0, 0, 1, 1]]]}),
                id="confidence-above-one",
            ),
            pytest.param(
                JSONResponse({"detections": [["cat", 0.5, [0, 0, 1, 1]]]}),
                id="another-model",
            ),
            pytest.param(JSONResponse({"detections": []}, 503), id="busy"),
            pytest.param(Response(b" " * 300_000), id="too-large"),
        ],
    )
    async def test_reports_an_answer_it_does_not_understand(
        self, detector: Detector, obico: FailureDetectorServer, answer: Response
    ) -> None:
        obico.answer = answer

        assert await problem_of(detector) is DetectorProblem.UNEXPECTED_ANSWER


class TestProbe:
    async def test_finds_no_problem_when_a_photo_makes_the_round_trip(
        self, detector: Detector, obico: FailureDetectorServer
    ) -> None:
        assert await probe(detector) is None
        assert obico.photos[0].startswith(b"\xff\xd8")

    async def test_reports_a_model_that_did_not_load(
        self, detector: Detector, obico: FailureDetectorServer
    ) -> None:
        obico.model_loaded = False

        assert await probe(detector) is DetectorProblem.UNEXPECTED_ANSWER

    async def test_reports_a_wrong_token(self, detector: Detector) -> None:
        wrong = replace(detector, access_token="old-token")

        assert await probe(wrong) is DetectorProblem.UNAUTHORIZED

    async def test_reports_that_the_detector_cannot_reach_printstash(
        self, detector: Detector
    ) -> None:
        apart = replace(detector, photo_base_url=NOBODY)

        assert await probe(apart) is DetectorProblem.PHOTO_UNREACHABLE
