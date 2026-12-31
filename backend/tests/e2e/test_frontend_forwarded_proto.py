"""The shipped nginx tells the API which scheme the browser used.

Behind a reverse proxy that ends HTTPS, nginx itself is reached over plain HTTP.
The API marks cookies Secure and checks the request's origin from this header,
and uvicorn ignores any value other than a single known scheme. A location that
sends nginx's own scheme, or a proxy chain's list passed on as it came, makes
the API treat an HTTPS visit as HTTP.
"""

import httpx
import pytest
from starlette.applications import Starlette
from starlette.responses import JSONResponse
from starlette.routing import Route

from tests.fakes.server import start_server
from tests.nginx import shipped_frontend

pytestmark = pytest.mark.slow

# One path for each location that proxies to the API.
PROXIED_PATHS = [
    "/api/v1/search/image",
    "/api/v1/ingest/archive/inspect",
    "/api/v1/files/7/stl",
    "/slicer/api/version",
    "/slicer/printers/7/api/version",
    "/mcp",
    "/api/v1/tags",
    "/api/v1/printers",
]


async def forwarded_proto(request):
    return JSONResponse(request.headers.getlist("x-forwarded-proto"))


@pytest.fixture(scope="module")
def frontend(tmp_path_factory):
    upstream = start_server(
        Starlette(routes=[Route("/{path:path}", forwarded_proto, methods=["GET"])])
    )
    try:
        port = upstream.base_url.rsplit(":", 1)[1]
        with (
            shipped_frontend(
                f"http://127.0.0.1:{port}", tmp_path_factory.mktemp("nginx")
            ) as origin,
            httpx.Client(base_url=origin, timeout=10, trust_env=False) as client,
        ):
            yield client
    finally:
        upstream.stop()


class TestForwardedProto:
    @pytest.mark.parametrize("path", PROXIED_PATHS, ids=str)
    def test_every_api_location_keeps_the_outer_https_scheme(self, frontend, path):
        response = frontend.get(path, headers={"X-Forwarded-Proto": "https"})

        assert response.json() == ["https"]

    @pytest.mark.parametrize(
        ("received", "sent"),
        [
            ("http", "http"),
            ("HTTPS", "https"),
            ("https,http", "https"),
            ("https , http", "https"),
            ("http, https", "http"),
            # Traefik names the WebSocket scheme on an upgrade request.
            ("wss", "https"),
            ("ws", "http"),
        ],
        ids=str,
    )
    def test_the_browser_scheme_reaches_the_api_as_http_or_https(
        self, frontend, received, sent
    ):
        response = frontend.get(
            "/api/v1/printers", headers={"X-Forwarded-Proto": received}
        )

        assert response.json() == [sent]

    @pytest.mark.parametrize(
        "received", ["", "ftp", "httpsx", "javascript:https", "ftp, https"], ids=repr
    )
    def test_an_unknown_scheme_falls_back_to_the_direct_connection(
        self, frontend, received
    ):
        response = frontend.get(
            "/api/v1/printers", headers={"X-Forwarded-Proto": received}
        )

        assert response.json() == ["http"]

    def test_direct_access_reports_the_direct_connection(self, frontend):
        response = frontend.get("/api/v1/printers")

        assert response.json() == ["http"]
