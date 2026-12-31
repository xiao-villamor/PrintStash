"""Ask a self-hosted Obico ML server whether a photo shows a failing print.

Contract, from ``ml_api/server.py`` and ``ml_api/auth.py`` of
https://github.com/TheSpaghettiDetective/obico-server:

- ``GET /hc/`` answers ``ok`` once the model is loaded, without a token.
- ``GET /p/?img=<address>`` downloads the photo itself and answers
  ``{"detections": [["failure", confidence, [x, y, width, height]], …]}``.
  With ``ML_API_TOKEN`` set it wants ``Authorization: Bearer`` and answers 401
  otherwise. It answers 400 when it cannot download or read the photo.

Its messages repeat the photo's address, so none is kept, shown or logged.
"""

import asyncio
import ipaddress
from dataclasses import dataclass, field
from io import BytesIO
from typing import Annotated, Literal

import httpx
from printstash_core.networking.url_safety import (
    PinnedTarget,
    UnsafeUrlError,
    pinned_transport,
    resolve_http_target,
)
from pydantic import BaseModel, Field, ValidationError

from app.core.config import settings
from app.db.models.failure_alerts import DetectorProblem
from app.modules.printing.camera_media.network import allowed_networks, allows_camera_ip
from app.modules.printing.failure_alerts import photos
from app.modules.printing.failure_alerts.photos import DetectorPhoto
from app.modules.printing.failure_alerts.smoothing import photo_score

HEALTH_TIMEOUT_S = 5.0
DETECTION_TIMEOUT_S = 20.0
MAX_ANSWER_BYTES = 256 * 1024
PHOTO_PATH = "/api/v1/failure-detector/photos"


class DetectorError(Exception):
    def __init__(self, problem: DetectorProblem) -> None:
        super().__init__(problem.value)
        self.problem = problem


class UnreadablePhoto(Exception):
    """The camera's photo is damaged, which says nothing about the detector."""


@dataclass(frozen=True, slots=True)
class Detector:
    url: str
    access_token: str | None = field(repr=False)
    photo_base_url: str


type _Confidence = Annotated[float, Field(ge=0, le=1, allow_inf_nan=False)]
type _Box = tuple[float, float, float, float]


class _Answer(BaseModel):
    detections: list[tuple[Literal["failure"], _Confidence, _Box]]


def _allows(raw: str) -> bool:
    """The camera address policy, plus loopback when the operator lists it."""
    networks = settings.failure_detector_allowed_networks
    address = ipaddress.ip_address(raw)
    if address.is_loopback:
        return any(address in network for network in allowed_networks(networks))
    return allows_camera_ip(raw, networks)


async def _resolve(url: str) -> PinnedTarget:
    try:
        return await resolve_http_target(url, ip_validator=_allows)
    except UnsafeUrlError as exc:
        problem = (
            DetectorProblem.UNREACHABLE
            if exc.reason == "url_dns_resolution_failed"
            else DetectorProblem.ADDRESS_NOT_ALLOWED
        )
        raise DetectorError(problem) from None


async def _get(
    detector: Detector, path: str, *, params: dict[str, str], timeout: float
) -> tuple[int, bytes]:
    headers = {"Accept-Encoding": "identity"}
    if detector.access_token is not None:
        headers["Authorization"] = f"Bearer {detector.access_token}"
    try:
        async with asyncio.timeout(timeout):
            target = await _resolve(f"{detector.url}{path}")
            async with (
                httpx.AsyncClient(
                    transport=pinned_transport(target),
                    follow_redirects=False,
                    trust_env=False,
                    timeout=timeout,
                    headers=headers,
                ) as client,
                client.stream("GET", target.url, params=params) as response,
            ):
                body = bytearray()
                async for chunk in response.aiter_raw():
                    body.extend(chunk)
                    if len(body) > MAX_ANSWER_BYTES:
                        raise DetectorError(DetectorProblem.UNEXPECTED_ANSWER)
                return response.status_code, bytes(body)
    except TimeoutError, httpx.TimeoutException:
        raise DetectorError(DetectorProblem.TIMEOUT) from None
    except httpx.TransportError, OSError:
        raise DetectorError(DetectorProblem.UNREACHABLE) from None


def _score(status: int, body: bytes, *, photo_taken: bool) -> float:
    if status in (401, 403):
        raise DetectorError(DetectorProblem.UNAUTHORIZED)
    if not photo_taken:
        problem = (
            DetectorProblem.PHOTO_UNREACHABLE
            if status == 400
            else DetectorProblem.UNEXPECTED_ANSWER
        )
        raise DetectorError(problem)
    if status != 200:
        raise DetectorError(DetectorProblem.UNEXPECTED_ANSWER)
    try:
        answer = _Answer.model_validate_json(body)
    except ValidationError:
        raise DetectorError(DetectorProblem.UNEXPECTED_ANSWER) from None
    return photo_score(confidence for _, confidence, _ in answer.detections)


async def inspect(detector: Detector, photo: DetectorPhoto) -> float:
    """The chance, from 0 to 1, that ``photo`` shows a failing print."""
    token = photos.publish(photo)
    try:
        status, body = await _get(
            detector,
            "/p/",
            params={"img": f"{detector.photo_base_url}{PHOTO_PATH}/{token}"},
            timeout=DETECTION_TIMEOUT_S,
        )
    finally:
        unused = photos.withdraw(token)
    return _score(status, body, photo_taken=not unused)


def blank_photo() -> DetectorPhoto:
    from PIL import Image

    content = BytesIO()
    Image.new("RGB", (416, 416), (128, 128, 128)).save(content, format="JPEG")
    return DetectorPhoto(content.getvalue(), "image/jpeg")


async def probe(detector: Detector) -> DetectorProblem | None:
    """Try every step a real photo takes; ``None`` when all of them work."""
    try:
        status, body = await _get(detector, "/hc/", params={}, timeout=HEALTH_TIMEOUT_S)
        if status != 200 or body.strip() != b"ok":
            return DetectorProblem.UNEXPECTED_ANSWER
        await inspect(detector, blank_photo())
    except DetectorError as error:
        return error.problem
    return None
