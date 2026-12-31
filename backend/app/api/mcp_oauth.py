"""Browser consent and public token revocation for the MCP authorization server."""

from __future__ import annotations

from mcp.server.auth.middleware.client_auth import (
    AuthenticationError,
    ClientAuthenticator,
)
from starlette.requests import Request
from starlette.responses import JSONResponse, RedirectResponse, Response

from app.api.mcp_oauth_pages import (
    consent_page,
    expired_page,
    invalid_origin_page,
    sign_in_page,
)
from app.core.session_cookie import SESSION_COOKIE_NAME
from app.modules.identity.mcp_oauth import PrintStashOAuth


class McpOAuthBrowser:
    def __init__(self, provider: PrintStashOAuth) -> None:
        self.provider = provider

    def consent(self, request: Request) -> Response:
        nonce = request.path_params["nonce"]
        result = self.provider.review(nonce, request.cookies.get(SESSION_COOKIE_NAME))
        if result is None:
            return expired_page(self.provider.issuer)
        grant, user = result
        if user is None:
            location = f"{self.provider.issuer}/login?mcp_request={nonce}"
            if request.method == "POST":
                return sign_in_page(self.provider.issuer, location)
            return RedirectResponse(location, 303)
        if request.method == "GET":
            return consent_page(self.provider.issuer, nonce, grant, user)
        if request.headers.get("origin") != self.provider.issuer:
            return invalid_origin_page(self.provider.issuer)
        decision = request.query_params.get("decision")
        target = self.provider.decide(
            nonce,
            grant,
            user,
            decision in {"allow", "read_only"},
            read_only=decision == "read_only",
        )
        if target is None:
            return expired_page(self.provider.issuer)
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
