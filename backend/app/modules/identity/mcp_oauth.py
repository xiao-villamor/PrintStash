"""First-party authorization for PrintStash's remote MCP resource."""

from __future__ import annotations

import hashlib
import html
import ipaddress
import json
import re
import secrets
import time
from urllib.parse import urlsplit

import httpx
from mcp.server.auth.middleware.client_auth import (
    AuthenticationError,
    ClientAuthenticator,
)
from mcp.server.auth.provider import (
    AccessToken,
    AuthorizationCode,
    AuthorizationParams,
    AuthorizeError,
    RefreshToken,
    RegistrationError,
    TokenError,
    construct_redirect_uri,
)
from mcp.shared.auth import OAuthClientInformationFull, OAuthToken
from pydantic import BaseModel, ValidationError
from sqlalchemy import delete
from sqlmodel import Session
from starlette.concurrency import run_in_threadpool
from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse, RedirectResponse, Response

from app.api.session_cookie import SESSION_COOKIE_NAME
from app.core.url_safety import UnsafeUrlError, pinned_transport, resolve_public_target
from app.db.models import McpOAuthKind as Kind
from app.db.models import McpOAuthRecord, User
from app.db.session import get_session_factory
from app.modules.identity.auth import verify_access_token

READ_SCOPE = "printstash:read"
UPLOAD_SCOPE = "printstash:upload"
EDIT_SCOPE = "printstash:edit"
ADMIN_SCOPE = "printstash:admin"
SCOPES = (READ_SCOPE, UPLOAD_SCOPE, EDIT_SCOPE, ADMIN_SCOPE)
CONSENT_PATH = "/mcp/consent"
CONSENT_ID = re.compile(r"[A-Za-z0-9_-]{43}")
ACCESS_TTL = 900
REFRESH_TTL = 30 * 24 * 60 * 60


class Consent(BaseModel):
    client_id: str
    client_name: str
    params: AuthorizationParams


class UserCode(AuthorizationCode):
    auth_version: int


class UserRefresh(RefreshToken):
    auth_version: int
    grant_id: str
    refresh_until: int


def _key(kind: Kind, token: str) -> str:
    return hashlib.sha256(f"{kind}:{token}".encode()).hexdigest()


def _store(
    session: Session,
    kind: Kind,
    token: str,
    payload: BaseModel,
    expires_at: int | None = None,
    grant_id: str | None = None,
) -> None:
    session.add(
        McpOAuthRecord(
            key=_key(kind, token),
            kind=kind,
            payload=payload.model_dump_json(exclude={"token", "code"}),
            expires_at=expires_at,
            grant_id=grant_id,
        )
    )


def _read(kind: Kind, token: str) -> str | None:
    with get_session_factory().scoped_session() as session:
        record = session.get(McpOAuthRecord, _key(kind, token))
        if record is None or (
            record.expires_at is not None and record.expires_at <= time.time()
        ):
            return None
        return record.payload


def _take(session: Session, kind: Kind, token: str) -> bool:
    removed = session.execute(
        delete(McpOAuthRecord)
        .where(
            McpOAuthRecord.key == _key(kind, token),
            McpOAuthRecord.expires_at > int(time.time()),
        )
        .returning(McpOAuthRecord.key)
    ).scalar_one_or_none()
    return removed is not None


def _active_user(session: Session, sub: str | None, version: int) -> User | None:
    if sub is None or not sub.isascii() or not sub.isdecimal():
        return None
    user = session.get(User, int(sub))
    if (
        user is not None
        and user.auth_version == version
        and user.is_active
        and user.deleted_at is None
    ):
        return user
    return None


def _redirect_is_valid(uri: str) -> bool:
    url = urlsplit(uri)
    if not url.hostname or url.username is not None or url.fragment:
        return False
    if url.scheme == "https":
        return True
    if url.scheme != "http":
        return False
    if url.hostname == "localhost":
        return True
    try:
        return ipaddress.ip_address(url.hostname).is_loopback
    except ValueError:
        return False


class PrintStashOAuth:
    def __init__(self, resource: str) -> None:
        self.resource = resource
        self.issuer = resource.removesuffix("/mcp")

    async def get_client(self, client_id: str) -> OAuthClientInformationFull | None:
        payload = await run_in_threadpool(_read, Kind.CLIENT, client_id)
        if payload:
            return OAuthClientInformationFull.model_validate_json(payload)
        # CIMD clients supply a public HTTPS document as their client identifier.
        try:
            url = urlsplit(client_id)
        except ValueError:
            return None
        if (
            url.scheme != "https"
            or not url.hostname
            or url.username is not None
            or url.fragment
            or url.path in {"", "/"}
        ):
            return None
        try:
            target = await run_in_threadpool(resolve_public_target, client_id)
            async with httpx.AsyncClient(
                transport=pinned_transport(target), timeout=5, follow_redirects=False
            ) as http:
                async with http.stream("GET", target.url) as reply:
                    reply.raise_for_status()
                    payload_bytes = bytearray()
                    async for chunk in reply.aiter_bytes():
                        payload_bytes.extend(chunk)
                        if len(payload_bytes) > 16_384:
                            return None
            client = OAuthClientInformationFull.model_validate_json(payload_bytes)
        except httpx.HTTPError, UnsafeUrlError, ValidationError:
            return None
        if (
            client.client_id != client_id
            or not client.client_name
            or client.client_secret is not None
            or client.token_endpoint_auth_method != "none"
            or not client.redirect_uris
            or any(not _redirect_is_valid(str(uri)) for uri in client.redirect_uris)
        ):
            return None
        return client

    async def register_client(self, client: OAuthClientInformationFull) -> None:
        if (
            not client.client_id
            or not client.redirect_uris
            or any(not _redirect_is_valid(str(uri)) for uri in client.redirect_uris)
        ):
            raise RegistrationError(
                "invalid_redirect_uri", "Use an HTTPS or loopback redirect URI."
            )
        await run_in_threadpool(self._register, client)

    @staticmethod
    def _register(client: OAuthClientInformationFull) -> None:
        assert client.client_id is not None
        with get_session_factory().scoped_session() as session:
            _store(session, Kind.CLIENT, client.client_id, client)
            session.commit()

    async def authorize(
        self, client: OAuthClientInformationFull, params: AuthorizationParams
    ) -> str:
        if params.resource != self.resource:
            raise AuthorizeError("invalid_target", "Choose this PrintStash MCP URL.")
        requested = params.scopes or [READ_SCOPE]
        if READ_SCOPE not in requested or not set(requested) <= set(SCOPES):
            raise AuthorizeError("invalid_scope", "Request the PrintStash read scope.")
        assert client.client_id is not None
        pending = Consent(
            client_id=client.client_id,
            client_name=(client.client_name or "MCP client")[:120],
            params=params.model_copy(update={"scopes": requested}),
        )
        nonce = secrets.token_urlsafe(32)
        await run_in_threadpool(self._save_consent, nonce, pending)
        return f"{self.issuer}{CONSENT_PATH}/{nonce}"

    @staticmethod
    def _save_consent(nonce: str, pending: Consent) -> None:
        with get_session_factory().scoped_session() as session:
            session.execute(
                delete(McpOAuthRecord).where(
                    McpOAuthRecord.expires_at <= int(time.time())
                )
            )
            _store(session, Kind.CONSENT, nonce, pending, int(time.time()) + 600)
            session.commit()

    async def load_authorization_code(
        self, client: OAuthClientInformationFull, authorization_code: str
    ) -> UserCode | None:
        payload = await run_in_threadpool(_read, Kind.CODE, authorization_code)
        if payload is None:
            return None
        code = UserCode.model_validate(
            {**json.loads(payload), "code": authorization_code}
        )
        return code if code.client_id == client.client_id else None

    async def exchange_authorization_code(
        self, client: OAuthClientInformationFull, authorization_code: UserCode
    ) -> OAuthToken:
        return await run_in_threadpool(self._exchange_code, authorization_code)

    def _exchange_code(self, code: UserCode) -> OAuthToken:
        with get_session_factory().scoped_session() as session:
            if not _take(session, Kind.CODE, code.code):
                raise TokenError(
                    "invalid_grant", "Authorization has expired or was used."
                )
            user = _active_user(session, code.subject, code.auth_version)
            if user is None:
                raise TokenError(
                    "invalid_grant", "PrintStash session is no longer valid."
                )
            return self._issue(
                session,
                user,
                code.client_id,
                code.scopes,
                secrets.token_urlsafe(32),
                int(time.time()) + REFRESH_TTL,
            )

    async def load_refresh_token(
        self, client: OAuthClientInformationFull, refresh_token: str
    ) -> UserRefresh | None:
        payload = await run_in_threadpool(_read, Kind.REFRESH, refresh_token)
        if payload is None:
            return None
        record = UserRefresh.model_validate(
            {**json.loads(payload), "token": refresh_token}
        )
        return record if record.client_id == client.client_id else None

    async def exchange_refresh_token(
        self,
        client: OAuthClientInformationFull,
        refresh_token: UserRefresh,
        scopes: list[str],
    ) -> OAuthToken:
        return await run_in_threadpool(self._refresh, refresh_token, scopes)

    def _refresh(self, refresh: UserRefresh, scopes: list[str]) -> OAuthToken:
        with get_session_factory().scoped_session() as session:
            if not _take(session, Kind.REFRESH, refresh.token):
                raise TokenError(
                    "invalid_grant", "The refresh token has expired or was used."
                )
            user = _active_user(session, refresh.subject, refresh.auth_version)
            if user is None:
                raise TokenError(
                    "invalid_grant", "PrintStash session is no longer valid."
                )
            session.execute(
                delete(McpOAuthRecord).where(
                    McpOAuthRecord.grant_id == refresh.grant_id
                )
            )
            return self._issue(
                session,
                user,
                refresh.client_id,
                scopes or refresh.scopes,
                refresh.grant_id,
                refresh.refresh_until,
            )

    def _issue(
        self,
        session: Session,
        user: User,
        client_id: str,
        scopes: list[str],
        grant: str,
        refresh_until: int,
    ) -> OAuthToken:
        if not user.is_superuser:
            scopes = [scope for scope in scopes if scope != ADMIN_SCOPE]
        access = secrets.token_urlsafe(32)
        refresh = secrets.token_urlsafe(32)
        access_expires = int(time.time()) + ACCESS_TTL
        common = dict(
            client_id=client_id,
            subject=str(user.id),
            scopes=scopes,
            resource=self.resource,
        )
        _store(
            session,
            Kind.ACCESS,
            access,
            AccessToken(
                token=access,
                expires_at=access_expires,
                claims={"iss": self.issuer, "auth_version": user.auth_version},
                **common,
            ),
            access_expires,
            grant,
        )
        _store(
            session,
            Kind.REFRESH,
            refresh,
            UserRefresh(
                token=refresh,
                expires_at=refresh_until,
                auth_version=user.auth_version,
                grant_id=grant,
                refresh_until=refresh_until,
                **common,
            ),
            refresh_until,
            grant,
        )
        session.commit()
        return OAuthToken(
            access_token=access,
            token_type="Bearer",
            expires_in=ACCESS_TTL,
            scope=" ".join(scopes),
            refresh_token=refresh,
        )

    async def load_access_token(self, token: str) -> AccessToken | None:
        return await run_in_threadpool(self._access, token)

    def _access(self, token: str) -> AccessToken | None:
        payload = _read(Kind.ACCESS, token)
        if payload is None:
            return None
        access = AccessToken.model_validate({**json.loads(payload), "token": token})
        with get_session_factory().scoped_session() as session:
            claims = access.claims or {}
            user = _active_user(session, access.subject, claims["auth_version"])
            if user is None:
                return None
            if not user.is_superuser:
                access.scopes = [
                    scope for scope in access.scopes if scope != ADMIN_SCOPE
                ]
        return access

    async def revoke(self, request: Request) -> Response:
        """Support RFC 7009 for public clients, which have no client secret."""
        try:
            client = await ClientAuthenticator(self).authenticate_request(request)
        except AuthenticationError:
            return JSONResponse({"error": "unauthorized_client"}, status_code=401)
        value = (await request.form()).get("token")
        if not isinstance(value, str) or not value:
            return JSONResponse({"error": "invalid_request"}, status_code=400)
        candidate = await self.load_refresh_token(
            client, value
        ) or await self.load_access_token(value)
        if candidate is not None and candidate.client_id == client.client_id:
            await self.revoke_token(candidate)
        return Response(headers={"Cache-Control": "no-store", "Pragma": "no-cache"})

    async def revoke_token(self, token: AccessToken | UserRefresh) -> None:
        await run_in_threadpool(self._revoke, token)

    @staticmethod
    def _revoke(token: AccessToken | UserRefresh) -> None:
        kind = Kind.REFRESH if isinstance(token, UserRefresh) else Kind.ACCESS
        with get_session_factory().scoped_session() as session:
            record = session.get(McpOAuthRecord, _key(kind, token.token))
            if record and record.grant_id:
                session.execute(
                    delete(McpOAuthRecord).where(
                        McpOAuthRecord.grant_id == record.grant_id
                    )
                )
                session.commit()

    def consent(self, request: Request) -> Response:
        nonce = request.path_params["nonce"]
        pending = _read(Kind.CONSENT, nonce) if CONSENT_ID.fullmatch(nonce) else None
        if pending is None:
            return HTMLResponse(
                "This authorization request has expired.", status_code=400
            )
        grant = Consent.model_validate_json(pending)
        token = request.cookies.get(SESSION_COOKIE_NAME)
        claims = verify_access_token(token) if token else None
        with get_session_factory().scoped_session() as session:
            user = (
                _active_user(session, claims.get("sub"), claims.get("auth_version", -1))
                if claims
                else None
            )
            if user is None:
                if request.method == "POST":
                    return HTMLResponse(
                        "Sign in again before approving access.", status_code=401
                    )
                return RedirectResponse(f"{self.issuer}/login?mcp_request={nonce}", 303)
            if request.method == "GET":
                return _consent_page(nonce, grant, user)
            if request.headers.get("origin") != self.issuer:
                return HTMLResponse("Invalid authorization origin.", status_code=403)
            if not _take(session, Kind.CONSENT, nonce):
                return HTMLResponse(
                    "This authorization request has expired.", status_code=400
                )
            params = grant.params
            if request.query_params.get("decision") != "allow":
                session.commit()
                location = construct_redirect_uri(
                    str(params.redirect_uri),
                    error="access_denied",
                    state=params.state,
                    iss=self.issuer,
                )
                return RedirectResponse(location, 303)
            code = secrets.token_urlsafe(32)
            scopes = [
                scope
                for scope in params.scopes or []
                if scope != ADMIN_SCOPE or user.is_superuser
            ]
            expires = int(time.time()) + 120
            _store(
                session,
                Kind.CODE,
                code,
                UserCode(
                    code=code,
                    scopes=scopes,
                    client_id=grant.client_id,
                    expires_at=expires,
                    code_challenge=params.code_challenge,
                    redirect_uri=params.redirect_uri,
                    redirect_uri_provided_explicitly=params.redirect_uri_provided_explicitly,
                    resource=self.resource,
                    subject=str(user.id),
                    auth_version=user.auth_version,
                ),
                expires,
            )
            session.commit()
            location = construct_redirect_uri(
                str(params.redirect_uri), code=code, state=params.state, iss=self.issuer
            )
            return RedirectResponse(
                location,
                303,
                headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"},
            )


def _consent_page(nonce: str, grant: Consent, user: User) -> HTMLResponse:
    descriptions = {
        READ_SCOPE: "Search the library and download files you can read.",
        UPLOAD_SCOPE: "Upload models to collections you can edit.",
        EDIT_SCOPE: "Edit, tag and move models in collections you can edit.",
        ADMIN_SCOPE: "Manage settings and remote library connections as an administrator.",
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
