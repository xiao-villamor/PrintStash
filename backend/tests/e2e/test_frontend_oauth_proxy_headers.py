"""The shipped nginx passes the API's own security headers on MCP OAuth pages.

The consent form redirects to the OAuth client's origin, such as a loopback
`http://localhost:<port>/callback`. A second Content-Security-Policy with the
app's `form-action 'self'` makes the browser block that redirect, so the
sign-in never reaches the client. SPA routes keep the app-wide headers.
"""

import httpx
import pytest
from starlette.applications import Starlette
from starlette.responses import HTMLResponse, JSONResponse, RedirectResponse
from starlette.routing import Route

from tests.fakes.server import start_server
from tests.nginx import shipped_frontend
from tests.paths import REPO_ROOT

pytestmark = pytest.mark.slow

CLIENT_CALLBACK = "http://localhost:3118/callback?code=test-code&state=test-state"
CONSENT_POLICY = (
    "default-src 'none'; style-src 'self'; form-action 'self' http://localhost:3118; "
    "frame-ancestors 'none'; base-uri 'none'"
)
OAUTH_PATHS = [
    "/mcp/consent/test-nonce",
    "/authorize",
    "/register",
    "/token",
    "/revoke",
    "/.well-known/oauth-authorization-server",
    "/.well-known/oauth-protected-resource/mcp",
]


# Answers shaped like app/api/mcp_oauth.py: the consent page sets its own CSP and
# Referrer-Policy, and approval redirects to the client's callback.
async def consent(request):
    if request.method == "POST":
        return RedirectResponse(
            CLIENT_CALLBACK,
            303,
            headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"},
        )
    return HTMLResponse(
        "<!doctype html><title>Connect to PrintStash</title>",
        headers={
            "Cache-Control": "no-store",
            "Content-Security-Policy": CONSENT_POLICY,
            "Referrer-Policy": "same-origin",
        },
    )


async def oauth_endpoint(request):
    return JSONResponse({"issuer": "http://printstash.test"})


@pytest.fixture(scope="module")
def frontend(tmp_path_factory):
    upstream = start_server(
        Starlette(
            routes=[
                Route("/mcp/consent/{nonce}", consent, methods=["GET", "POST"]),
                *(
                    Route(path, oauth_endpoint, methods=["GET", "POST"])
                    for path in OAUTH_PATHS[1:]
                ),
            ]
        )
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


def app_header(name: str) -> str:
    """Read one header value from the shipped app-wide header set."""
    for line in (REPO_ROOT / "frontend/security-headers.conf").read_text().splitlines():
        prefix = f'add_header {name} "'
        if line.startswith(prefix):
            return line[len(prefix) :].split('"', 1)[0]
    raise AssertionError(f"{name} is not in security-headers.conf")


class TestOAuthProxyHeaders:
    def test_consent_page_carries_only_the_api_policy(self, frontend):
        response = frontend.get("/mcp/consent/test-nonce")

        assert response.status_code == 200
        assert response.headers.get_list("content-security-policy") == [CONSENT_POLICY]

    def test_consent_page_keeps_the_api_referrer_policy(self, frontend):
        response = frontend.get("/mcp/consent/test-nonce")

        assert response.headers.get_list("referrer-policy") == ["same-origin"]

    def test_approval_redirects_to_the_client_callback_unchanged(self, frontend):
        response = frontend.post(
            "/mcp/consent/test-nonce", params={"decision": "allow"}
        )

        assert response.status_code == 303
        assert response.headers["location"] == CLIENT_CALLBACK
        assert response.headers.get_list("referrer-policy") == ["no-referrer"]
        assert response.headers.get_list("content-security-policy") == []

    @pytest.mark.parametrize("path", OAUTH_PATHS, ids=str)
    def test_oauth_responses_omit_the_app_policy(self, frontend, path):
        response = frontend.get(path)

        assert app_header("Content-Security-Policy") not in response.headers.get_list(
            "content-security-policy"
        )

    @pytest.mark.parametrize("path", OAUTH_PATHS, ids=str)
    def test_oauth_responses_forbid_content_sniffing(self, frontend, path):
        response = frontend.get(path)

        assert response.headers.get_list("x-content-type-options") == ["nosniff"]

    @pytest.mark.parametrize(
        "header",
        [
            "Content-Security-Policy",
            "X-Content-Type-Options",
            "Referrer-Policy",
            "Permissions-Policy",
        ],
        ids=str,
    )
    def test_spa_routes_keep_the_app_security_headers(self, frontend, header):
        response = frontend.get("/library")

        assert response.headers.get_list(header) == [app_header(header)]
