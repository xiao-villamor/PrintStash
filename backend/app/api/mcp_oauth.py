"""Browser consent and public token revocation for the MCP authorization server."""

from __future__ import annotations

import html
from urllib.parse import urlsplit

from mcp.server.auth.middleware.client_auth import (
    AuthenticationError,
    ClientAuthenticator,
)
from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse, RedirectResponse, Response

from app.api.session_cookie import SESSION_COOKIE_NAME
from app.db.models import User
from app.modules.identity.mcp_oauth import (
    ADMIN_SCOPE,
    CONSENT_PATH,
    EDIT_SCOPE,
    PRINTER_CONTROL_SCOPE,
    PRINTER_QUEUE_SCOPE,
    PRINTER_READ_SCOPE,
    READ_SCOPE,
    UPLOAD_SCOPE,
    Consent,
    PrintStashOAuth,
)


class McpOAuthBrowser:
    def __init__(self, provider: PrintStashOAuth) -> None:
        self.provider = provider

    def consent(self, request: Request) -> Response:
        nonce = request.path_params["nonce"]
        result = self.provider.review(nonce, request.cookies.get(SESSION_COOKIE_NAME))
        if result is None:
            return HTMLResponse(
                "This authorization request has expired.", status_code=400
            )
        grant, user = result
        if user is None:
            if request.method == "POST":
                return HTMLResponse(
                    "Sign in again before approving access.", status_code=401
                )
            location = f"{self.provider.issuer}/login?mcp_request={nonce}"
            return RedirectResponse(location, 303)
        if request.method == "GET":
            return _consent_page(nonce, grant, user)
        if request.headers.get("origin") != self.provider.issuer:
            return HTMLResponse("Invalid authorization origin.", status_code=403)
        target = self.provider.decide(
            nonce, grant, user, request.query_params.get("decision") == "allow"
        )
        if target is None:
            return HTMLResponse(
                "This authorization request has expired.", status_code=400
            )
        return RedirectResponse(
            target,
            303,
            headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"},
        )

    async def revoke(self, request: Request) -> Response:
        """Support RFC 7009 for public clients, which have no client secret."""
        try:
            client = await ClientAuthenticator(self.provider).authenticate_request(
                request
            )
        except AuthenticationError:
            return JSONResponse({"error": "unauthorized_client"}, status_code=401)
        value = (await request.form()).get("token")
        if not isinstance(value, str) or not value:
            return JSONResponse({"error": "invalid_request"}, status_code=400)
        candidate = await self.provider.load_refresh_token(
            client, value
        ) or await self.provider.load_access_token(value)
        if candidate is not None and candidate.client_id == client.client_id:
            await self.provider.revoke_token(candidate)
        return Response(headers={"Cache-Control": "no-store", "Pragma": "no-cache"})


def _consent_page(nonce: str, grant: Consent, user: User) -> HTMLResponse:
    descriptions = {
        READ_SCOPE: "Search the library and download files you can read.",
        UPLOAD_SCOPE: "Upload models to collections you can edit.",
        EDIT_SCOPE: "Edit, tag and move models in collections you can edit.",
        ADMIN_SCOPE: "Manage settings and remote library connections and read vault-wide print statistics as an administrator.",
        PRINTER_READ_SCOPE: "Read printer status, print jobs, print statistics and insights, and print cost comparisons for printers you can access.",
        PRINTER_QUEUE_SCOPE: "Queue, reorder, reassign, retry and remove print jobs on printers you can print to.",
        PRINTER_CONTROL_SCOPE: "Pause, resume or cancel active prints on printers you can control.",
    }
    permissions = "".join(
        f"<li>{html.escape(descriptions[scope])}</li>"
        for scope in grant.params.scopes or []
        if scope in descriptions and (scope != ADMIN_SCOPE or user.is_superuser)
    )
    client = html.escape(grant.client_name)
    account = html.escape(user.username)
    redirects_to = urlsplit(str(grant.params.redirect_uri))
    redirect_host = html.escape(redirects_to.netloc)
    redirect_origin = f"{redirects_to.scheme}://{redirects_to.netloc}"
    path = f"{CONSENT_PATH}/{nonce}"
    return HTMLResponse(
        f"""<!doctype html><html lang="en"><meta charset="utf-8">
        <meta name="viewport" content="width=device-width, initial-scale=1">
        <title>Connect to PrintStash</title>
        <link rel="stylesheet" href="/oauth-consent.css">
        <main><h1>Connect {client} to PrintStash</h1>
        <p>Signed in as {account}. This connection returns to {redirect_host}.</p>
        <ul>{permissions}</ul>
        <div class="actions">
          <form method="post" action="{path}?decision=allow"><button value="allow">Allow access</button></form>
          <form method="post" action="{path}?decision=deny"><button value="deny">Deny access</button></form>
        </div>
        </main></html>""",
        headers={
            "Cache-Control": "no-store",
            "Content-Security-Policy": (
                f"default-src 'none'; style-src 'self'; form-action 'self' {redirect_origin}; "
                "frame-ancestors 'none'; base-uri 'none'"
            ),
            "Referrer-Policy": "same-origin",
        },
    )
