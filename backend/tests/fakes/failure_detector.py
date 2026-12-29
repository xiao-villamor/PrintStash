"""Obico's ML server over a real socket, with the model's answer chosen by the test.

It follows ``ml_api/server.py`` and ``ml_api/auth.py``: ``/hc/`` never asks for a
token, ``/p/`` does when one is set, downloads the photo from the address it was
given and answers 400 with that address in the message when it cannot.
"""

import asyncio
from collections.abc import Generator
from contextlib import contextmanager
from dataclasses import dataclass, field

import httpx
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, PlainTextResponse, Response
from starlette.routing import Route

from tests.fakes.server import start_server

BOX = [100.0, 100.0, 50.0, 50.0]


@dataclass
class FailureDetectorServer:
    """``answer`` replaces the reply to a photo, after downloading it."""

    url: str = ""
    access_token: str | None = None
    confidences: list[float] = field(default_factory=list)
    model_loaded: bool = True
    answer: Response | None = None
    delay_s: float = 0
    photos: list[bytes] = field(default_factory=list)
    photo_addresses: list[str] = field(default_factory=list)
    authorizations: list[str | None] = field(default_factory=list)
    at_once: int = 0
    most_at_once: int = 0

    async def health(self, _request: Request) -> Response:
        return PlainTextResponse("ok" if self.model_loaded else "error")

    async def detect(self, request: Request) -> Response:
        self.at_once += 1
        self.most_at_once = max(self.most_at_once, self.at_once)
        try:
            return await self._detect(request)
        finally:
            self.at_once -= 1

    async def _detect(self, request: Request) -> Response:
        authorization = request.headers.get("authorization")
        self.authorizations.append(authorization)
        if (
            self.access_token is not None
            and authorization != f"Bearer {self.access_token}"
        ):
            return Response(status_code=401)
        address = request.query_params["img"]
        self.photo_addresses.append(address)
        await asyncio.sleep(self.delay_s)
        try:
            async with httpx.AsyncClient(trust_env=False, timeout=5) as client:
                photo = await client.get(address)
                photo.raise_for_status()
        except httpx.HTTPError as error:
            message = f"Failed to get image {address} - {error}"
            return JSONResponse({"detections": [], "message": message}, 400)
        self.photos.append(photo.content)
        if self.answer is not None:
            return self.answer
        return JSONResponse(
            {"detections": [["failure", value, BOX] for value in self.confidences]}
        )


@contextmanager
def failure_detector_server(
    access_token: str | None = None,
) -> Generator[FailureDetectorServer]:
    detector = FailureDetectorServer(access_token=access_token)
    app = Starlette(
        routes=[Route("/hc/", detector.health), Route("/p/", detector.detect)]
    )
    server = start_server(app)
    detector.url = server.base_url
    try:
        yield detector
    finally:
        server.stop()
