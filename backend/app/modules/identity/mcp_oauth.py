"""First-party authorization for PrintStash's remote MCP resource."""

from __future__ import annotations

import hashlib
import ipaddress
import json
import re
import secrets
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

import httpx
from mcp.server.auth.provider import (
    AccessToken,
    AuthorizationCode,
    AuthorizationParams,
    AuthorizeError,
    OAuthAuthorizationServerProvider,
    RefreshToken,
    RegistrationError,
    TokenError,
    construct_redirect_uri,
)
from mcp.shared.auth import OAuthClientInformationFull, OAuthToken
from pydantic import AnyUrl, BaseModel, ValidationError
from sqlalchemy import NotNullable, Text, delete, insert, type_coerce
from sqlalchemy import select as sa_select
from sqlmodel import Session, col, select
from starlette.concurrency import run_in_threadpool

from app.core.logging import get_logger
from app.core.secrets import decrypt_secret
from app.core.url_safety import UnsafeUrlError, pinned_transport, resolve_public_target
from app.db.models import McpOAuthKind as Kind
from app.db.models import McpOAuthRecord, User
from app.db.session import get_session_factory
from app.modules.identity.auth import verify_access_token

logger = get_logger(__name__)

READ_SCOPE = "printstash:read"
UPLOAD_SCOPE = "printstash:upload"
EDIT_SCOPE = "printstash:edit"
ADMIN_SCOPE = "printstash:admin"
PRINTER_READ_SCOPE = "printstash:printers:read"
CAMERA_SCOPE = "printstash:printers:camera"
MONITOR_SCOPES = frozenset({READ_SCOPE, PRINTER_READ_SCOPE})
PRINTER_QUEUE_SCOPE = "printstash:printers:queue"
PRINTER_CONTROL_SCOPE = "printstash:printers:control"
DASHBOARDS_SCOPE = "printstash:dashboards"
SCOPES = (
    READ_SCOPE,
    UPLOAD_SCOPE,
    EDIT_SCOPE,
    ADMIN_SCOPE,
    PRINTER_READ_SCOPE,
    CAMERA_SCOPE,
    PRINTER_QUEUE_SCOPE,
    PRINTER_CONTROL_SCOPE,
    DASHBOARDS_SCOPE,
)
CONSENT_PATH = "/mcp/consent"
CONSENT_ID = re.compile(r"[A-Za-z0-9_-]{43}")
CONSENT_TTL = 600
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
            col(McpOAuthRecord.key) == _key(kind, token),
            col(McpOAuthRecord.expires_at) > int(time.time()),
        )
        .returning(col(McpOAuthRecord.key))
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


@dataclass(frozen=True)
class GrantToken:
    """One stored token of a grant, with its payload decrypted."""

    key: str
    kind: Kind
    payload: dict[str, Any]
    expires_at: int | None


LiveGrants = Mapping[str, Sequence[GrantToken]]


@dataclass(frozen=True)
class Survivors:
    kept: int
    revoked: int


def _grant_generation(kind: Kind, payload: dict[str, Any]) -> int:
    holder = payload["claims"] if kind is Kind.ACCESS else payload
    return holder["auth_version"]


def live_grants(session: Session) -> LiveGrants:
    """The tokens of every grant that can still be used, by grant."""
    grants: dict[str, list[GrantToken]] = {}
    for key, kind, grant_id, expires_at, stored in session.execute(
        sa_select(
            col(McpOAuthRecord.key),
            col(McpOAuthRecord.kind),
            NotNullable(col(McpOAuthRecord.grant_id)),
            col(McpOAuthRecord.expires_at),
            type_coerce(col(McpOAuthRecord.payload), Text),
        ).where(
            col(McpOAuthRecord.kind).in_((Kind.ACCESS, Kind.REFRESH)),
            col(McpOAuthRecord.expires_at) > int(time.time()),
            col(McpOAuthRecord.grant_id).is_not(None),
        )
    ):
        payload = _readable(stored)
        if payload is None:
            continue
        generation = _grant_generation(kind, payload)
        if _active_user(session, payload["subject"], generation) is not None:
            grants.setdefault(grant_id, []).append(
                GrantToken(key, kind, payload, expires_at)
            )
    return grants


def _readable(stored: str) -> dict[str, Any] | None:
    """The payload, or nothing when the key that encrypted it is gone.

    Nobody can use such a token, and a lost key is a reason to restore.
    """
    try:
        payload = decrypt_secret(stored)
    except ValueError:
        logger.warning("an MCP token cannot be decrypted and will not be kept")
        return None
    assert payload is not None
    return json.loads(payload)


def drop_pending_authorizations(session: Session) -> int:
    """Forget consents and codes that no client has exchanged yet."""
    return session.exec(
        delete(McpOAuthRecord).where(
            col(McpOAuthRecord.kind).in_((Kind.CONSENT, Kind.CODE))
        )
    ).rowcount


def carry_over_grants(
    session: Session, replaced: LiveGrants, generation: int
) -> Survivors:
    """Swap restored tokens for the current ones of each grant still in use.

    Tokens rotate, so a restored one has usually been spent and the client holds
    a newer one. The grant identity is what both databases share. The current
    tokens move to ``generation``, the one its accounts now have.
    """
    known = {
        grant_id
        for grant_id in session.exec(select(McpOAuthRecord.grant_id).distinct())
        if grant_id is not None
    }
    session.exec(
        delete(McpOAuthRecord).where(
            col(McpOAuthRecord.kind).in_((Kind.ACCESS, Kind.REFRESH))
        )
    )
    kept = known & replaced.keys()
    rows = [
        {
            "key": token.key,
            "kind": token.kind,
            "payload": json.dumps(_moved_to(token, generation)),
            "expires_at": token.expires_at,
            "grant_id": grant_id,
        }
        for grant_id in sorted(kept)
        for token in replaced[grant_id]
    ]
    if rows:
        session.execute(insert(McpOAuthRecord), rows)
    return Survivors(kept=len(kept), revoked=len(known) - len(kept))


def _moved_to(token: GrantToken, generation: int) -> dict[str, Any]:
    if token.kind is Kind.ACCESS:
        claims = {**token.payload["claims"], "auth_version": generation}
        return {**token.payload, "claims": claims}
    return {**token.payload, "auth_version": generation}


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


class MetadataClient(OAuthClientInformationFull):
    def validate_redirect_uri(self, redirect_uri: AnyUrl | None) -> AnyUrl:
        # Native clients publish a portless loopback URI because their callback
        # listener selects an available port at sign-in time.
        if (
            redirect_uri is not None
            and self.application_type in (None, "native")
            and redirect_uri.scheme == "http"
            and _redirect_is_valid(str(redirect_uri))
        ):
            target = urlsplit(str(redirect_uri))
            if target.port is not None:
                portless = target._replace(netloc=target.netloc.rsplit(":", 1)[0])
                if any(
                    urlsplit(str(registered)) == portless
                    for registered in self.redirect_uris or []
                ):
                    return redirect_uri
        return super().validate_redirect_uri(redirect_uri)


class PrintStashOAuth(
    OAuthAuthorizationServerProvider[UserCode, UserRefresh, AccessToken]
):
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
            client = MetadataClient.model_validate_json(payload_bytes)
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
        # Published client documents may leave scope negotiation to the server.
        return (
            client.model_copy(update={"scope": " ".join(SCOPES)})
            if client.scope is None
            else client
        )

    async def register_client(self, client_info: OAuthClientInformationFull) -> None:
        if (
            not client_info.client_id
            or not client_info.redirect_uris
            or any(
                not _redirect_is_valid(str(uri)) for uri in client_info.redirect_uris
            )
        ):
            raise RegistrationError(
                "invalid_redirect_uri", "Use an HTTPS or loopback redirect URI."
            )
        await run_in_threadpool(self._register, client_info)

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
                    col(McpOAuthRecord.expires_at) <= int(time.time())
                )
            )
            _store(
                session, Kind.CONSENT, nonce, pending, int(time.time()) + CONSENT_TTL
            )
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
            consumed = _take(session, Kind.CODE, code.code)
            if consumed:
                user = _active_user(session, code.subject, code.auth_version)
                if user is not None:
                    return self._issue(
                        session,
                        user,
                        code.client_id,
                        code.scopes,
                        secrets.token_urlsafe(32),
                        int(time.time()) + REFRESH_TTL,
                    )
        # The SDK error is frozen. A generator context manager tries to assign
        # its traceback during cleanup, which would mask the OAuth response.
        raise TokenError(
            "invalid_grant",
            "PrintStash session is no longer valid."
            if consumed
            else "Authorization has expired or was used.",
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
            consumed = _take(session, Kind.REFRESH, refresh.token)
            if consumed:
                user = _active_user(session, refresh.subject, refresh.auth_version)
                if user is not None:
                    session.execute(
                        delete(McpOAuthRecord).where(
                            col(McpOAuthRecord.grant_id) == refresh.grant_id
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
        raise TokenError(
            "invalid_grant",
            "PrintStash session is no longer valid."
            if consumed
            else "The refresh token has expired or was used.",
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
        subject = str(user.id)
        _store(
            session,
            Kind.ACCESS,
            access,
            AccessToken(
                token=access,
                expires_at=access_expires,
                claims={"iss": self.issuer, "auth_version": user.auth_version},
                client_id=client_id,
                subject=subject,
                scopes=scopes,
                resource=self.resource,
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
                client_id=client_id,
                subject=subject,
                scopes=scopes,
                resource=self.resource,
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
                        col(McpOAuthRecord.grant_id) == record.grant_id
                    )
                )
                session.commit()

    def review(
        self, nonce: str, browser_session: str | None
    ) -> tuple[Consent, User | None] | None:
        pending = _read(Kind.CONSENT, nonce) if CONSENT_ID.fullmatch(nonce) else None
        if pending is None:
            return None
        claims = verify_access_token(browser_session) if browser_session else None
        with get_session_factory().scoped_session() as session:
            user = (
                _active_user(session, claims.get("sub"), claims.get("auth_version", -1))
                if claims
                else None
            )
            return Consent.model_validate_json(pending), user

    def decide(
        self,
        nonce: str,
        grant: Consent,
        user: User,
        approved: bool,
        *,
        read_only: bool = False,
    ) -> str | None:
        params = grant.params
        with get_session_factory().scoped_session() as session:
            if not _take(session, Kind.CONSENT, nonce):
                return None
            if not approved:
                session.commit()
                return construct_redirect_uri(
                    str(params.redirect_uri),
                    error="access_denied",
                    state=params.state,
                    iss=self.issuer,
                )
            current_user = _active_user(session, str(user.id), user.auth_version)
            if current_user is None:
                return None
            scopes = [
                scope
                for scope in params.scopes or []
                if (scope != ADMIN_SCOPE or current_user.is_superuser)
                and (not read_only or scope in MONITOR_SCOPES)
            ]
            code = secrets.token_urlsafe(32)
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
        return construct_redirect_uri(
            str(params.redirect_uri), code=code, state=params.state, iss=self.issuer
        )
