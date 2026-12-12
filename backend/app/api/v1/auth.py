"""Authentication endpoints: password login and current-user lookup.

Stage 1 ships a thin local username/password flow that mints a JWT.
Stage 4 will graft OAuth2 / multi-tenant onto the same surface.
"""

from __future__ import annotations

import asyncio
import secrets
from datetime import datetime, timedelta, timezone
from urllib.parse import urlparse

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from fastapi.responses import RedirectResponse
from sqlmodel import Session

from app.api.session_cookie import clear_session_cookie, set_session_cookie
from app.core.config import settings
from app.core.ratelimit import rate_limit
from app.core.security import require_user
from app.db.models import User
from app.db.session import get_session, get_session_factory
from app.modules.identity import oidc
from app.modules.identity.admission import shared_window
from app.modules.identity.auth import (
    authenticate_account_api_key,
    authenticate_user,
    create_access_token,
    create_api_key,
    create_refresh_token,
    invalidate_user_sessions,
    list_active_api_keys,
    revoke_api_key,
    rotate_refresh_token,
)
from app.runtime.maintenance import (
    begin_mutating_operation,
    end_mutating_operation,
)
from app.schemas.auth import (
    ApiKeyCreateRequest,
    ApiKeyCreateResponse,
    ApiKeyRead,
    AuthProvidersRead,
    LoginRequest,
    LogoutRequest,
    RefreshRequest,
    TokenResponse,
    UserRead,
)

# Drops this origin's HTTP cache (immutable thumbnails) at sign-in and sign-out.
CLEAR_BROWSER_CACHE = '"cache"'

router = APIRouter(prefix="/auth", tags=["auth"])
session_router = APIRouter(prefix="/auth", tags=["auth"])

# Separate limiters: a login flood must not lock out clients that only need
# to refresh an existing session.
_login_rate_limit = rate_limit(10, 60.0, shared=shared_window("login"))
_refresh_rate_limit = rate_limit(10, 60.0, shared=shared_window("refresh"))

_OIDC_COOKIE_PATH = "/api/v1/auth/oidc"
_OIDC_STATE_COOKIE = "printstash_oidc_state"
_OIDC_NONCE_COOKIE = "printstash_oidc_nonce"
_OIDC_VERIFIER_COOKIE = "printstash_oidc_verifier"


def _provision_oidc_user(claims: dict) -> User:
    """Provision an OIDC identity without blocking the async callback loop."""
    with get_session_factory().scoped_session() as session:
        return oidc.provision_user(session, claims)


def _oidc_cookie(
    response: Response, name: str, value: str, *, secure: bool = False
) -> None:
    response.set_cookie(
        name,
        value,
        httponly=True,
        secure=secure,
        samesite="lax",
        path=_OIDC_COOKIE_PATH,
        max_age=600,
    )


def _clear_oidc_cookies(response: Response) -> None:
    for name in (_OIDC_STATE_COOKIE, _OIDC_NONCE_COOKIE, _OIDC_VERIFIER_COOKIE):
        response.delete_cookie(
            name,
            httponly=True,
            secure=bool(settings.session_cookie_secure),
            samesite="lax",
            path=_OIDC_COOKIE_PATH,
        )


@router.get("/providers", response_model=AuthProvidersRead)
def auth_providers() -> AuthProvidersRead:
    provider = oidc.provider_status()
    return AuthProvidersRead(
        oidc_enabled=bool(provider["enabled"]),
        oidc_display_name=str(provider["display_name"]),
    )


@router.get("/oidc/login", dependencies=[Depends(_login_rate_limit)])
async def oidc_login(request: Request) -> RedirectResponse:
    redirect_uri = oidc.callback_uri(str(request.url_for("oidc_callback")))
    try:
        login = await oidc.begin_login(redirect_uri)
    except oidc.OIDCError as exc:
        raise HTTPException(status_code=503, detail=exc.code) from exc
    response = RedirectResponse(login.authorization_url, status_code=302)
    secure = bool(
        settings.session_cookie_secure or urlparse(redirect_uri).scheme == "https"
    )
    _oidc_cookie(response, _OIDC_STATE_COOKIE, login.state, secure=secure)
    _oidc_cookie(response, _OIDC_NONCE_COOKIE, login.nonce, secure=secure)
    _oidc_cookie(response, _OIDC_VERIFIER_COOKIE, login.code_verifier, secure=secure)
    return response


@router.get("/oidc/callback", name="oidc_callback")
async def oidc_callback(
    request: Request,
    code: str | None = None,
    state: str | None = None,
    error: str | None = None,
) -> RedirectResponse:
    response = RedirectResponse("/login?oidc=success", status_code=302)
    expected_state = request.cookies.get(_OIDC_STATE_COOKIE, "")
    nonce = request.cookies.get(_OIDC_NONCE_COOKIE, "")
    verifier = request.cookies.get(_OIDC_VERIFIER_COOKIE, "")
    if error:
        response = RedirectResponse(
            "/login?oidc_error=provider_rejected", status_code=302
        )
    elif (
        not code
        or not state
        or not expected_state
        or not secrets.compare_digest(state, expected_state)
    ):
        response = RedirectResponse("/login?oidc_error=invalid_state", status_code=302)
    elif not nonce or not verifier:
        response = RedirectResponse("/login?oidc_error=expired", status_code=302)
    else:
        redirect_uri = oidc.callback_uri(str(request.url_for("oidc_callback")))
        try:
            claims = await oidc.exchange_code(code, redirect_uri, verifier, nonce)
            if not begin_mutating_operation():
                raise oidc.OIDCError("restore_in_progress")
            try:
                user = await asyncio.to_thread(_provision_oidc_user, claims)
                scope = "admin" if user.is_superuser else "write"
                access_token = create_access_token(
                    user.id,
                    user.username,
                    scope=scope,
                    expires_delta=timedelta(days=settings.remember_me_days),
                    auth_version=user.auth_version,
                )
                set_session_cookie(
                    response,
                    access_token,
                    max_age=int(
                        timedelta(days=settings.remember_me_days).total_seconds()
                    ),
                    secure=bool(
                        settings.session_cookie_secure
                        or urlparse(redirect_uri).scheme == "https"
                    ),
                )
            finally:
                end_mutating_operation()
        except oidc.OIDCError as exc:
            response = RedirectResponse(
                f"/login?oidc_error={exc.code}", status_code=302
            )
    _clear_oidc_cookies(response)
    return response


@session_router.post(
    "/login", response_model=TokenResponse, dependencies=[Depends(_login_rate_limit)]
)
def login(
    body: LoginRequest,
    request: Request,
    response: Response,
    session: Session = Depends(get_session),
) -> TokenResponse:
    """Authenticate and receive a JWT access token.

    Programmatic clients can exchange username + API key for the same Bearer
    JWT used by the UI, so protected endpoints keep one Authorization header.
    """
    if bool(body.password) == bool(body.api_key):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="provide_password_or_api_key",
        )
    recovery_login = bool(getattr(request.state, "restore_recovery_login", False))
    key_expiry = None
    if body.password is not None:
        user = authenticate_user(
            session,
            body.username,
            body.password,
            persist_password_upgrade=not recovery_login,
        )
    else:
        assert body.api_key is not None
        authenticated = authenticate_account_api_key(
            session, body.username, body.api_key, persist_usage=not recovery_login
        )
        user = None
        if authenticated is not None:
            user, key = authenticated
            key_expiry = key.expires_at
    if user is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="invalid_credentials",
        )
    scope = "admin" if user.is_superuser else "write"
    expires_delta = (
        timedelta(days=settings.remember_me_days) if body.remember_me else None
    )
    if key_expiry is not None:
        remaining = key_expiry.replace(tzinfo=timezone.utc) - datetime.now(timezone.utc)
        normal_expiry = expires_delta or timedelta(
            minutes=settings.access_token_expire_minutes
        )
        expires_delta = min(remaining, normal_expiry)
    access_token = create_access_token(
        user.id,
        user.username,
        scope=scope,
        expires_delta=expires_delta,
        auth_version=user.auth_version,
    )
    refresh_token = (
        None
        if recovery_login or key_expiry is not None
        else create_refresh_token(session, user_id=user.id)
    )
    max_age = (
        int(timedelta(days=settings.remember_me_days).total_seconds())
        if body.remember_me
        else None
    )
    set_session_cookie(response, access_token, max_age=max_age)
    # Versioned thumbnails are cached as immutable; a new sign-in on a shared
    # browser must not see the previous account's cached pictures.
    response.headers["Clear-Site-Data"] = CLEAR_BROWSER_CACHE
    return TokenResponse(
        access_token=access_token,
        refresh_token=refresh_token,
        scope=scope,
    )


@session_router.post(
    "/refresh",
    response_model=TokenResponse,
    dependencies=[Depends(_refresh_rate_limit)],
)
def refresh(
    body: RefreshRequest,
    response: Response,
    session: Session = Depends(get_session),
) -> TokenResponse:
    """Exchange a valid refresh token for a new access+refresh token pair."""
    user_id = rotate_refresh_token(session, body.refresh_token, commit=False)
    if user_id is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="invalid_refresh_token",
        )
    user = session.get(User, user_id)
    if user is None or not user.is_active or user.deleted_at is not None:
        # Keep the presented token consumed even if its account can no longer
        # authenticate; reactivation must not resurrect an old credential.
        session.commit()
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="invalid_refresh_token",
        )
    scope = "admin" if user.is_superuser else "write"
    access_token = create_access_token(
        user.id, user.username, scope=scope, auth_version=user.auth_version
    )
    refresh_token = create_refresh_token(session, user_id=user.id, commit=False)
    session.commit()
    set_session_cookie(response, access_token)
    return TokenResponse(
        access_token=access_token,
        refresh_token=refresh_token,
        scope=scope,
    )


@session_router.post("/logout")
def logout(
    response: Response,
    body: LogoutRequest | None = None,
    current_user: User = Depends(require_user),
    session: Session = Depends(get_session),
) -> dict:
    """Sign out of all sessions for this account."""
    invalidate_user_sessions(session, current_user)
    session.commit()
    clear_session_cookie(response)
    response.headers["Clear-Site-Data"] = CLEAR_BROWSER_CACHE
    return {"ok": True}


@session_router.get("/me", response_model=UserRead)
def get_me(current_user=Depends(require_user)) -> UserRead:
    """Return the currently logged-in user's profile."""
    return UserRead.model_validate(current_user)


@router.get("/api-keys", response_model=list[ApiKeyRead])
def get_api_keys(
    current_user: User = Depends(require_user),
    session: Session = Depends(get_session),
) -> list[ApiKeyRead]:
    return [
        ApiKeyRead.model_validate(key)
        for key in list_active_api_keys(session, current_user.id)
    ]


@router.post("/api-keys", response_model=ApiKeyCreateResponse)
def post_api_key(
    body: ApiKeyCreateRequest,
    current_user: User = Depends(require_user),
    session: Session = Depends(get_session),
) -> ApiKeyCreateResponse:
    assert current_user.id is not None
    record, raw_key = create_api_key(
        session,
        current_user.id,
        body.name,
        access=body.access,
        expires_at=body.expires_at,
    )
    return ApiKeyCreateResponse(
        id=record.id,
        name=record.name,
        prefix=record.prefix,
        created_at=record.created_at,
        last_used_at=record.last_used_at,
        access=record.access,
        expires_at=record.expires_at,
        api_key=raw_key,
    )


@router.delete("/api-keys/{key_id}", status_code=204)
def delete_api_key(
    key_id: int,
    current_user: User = Depends(require_user),
    session: Session = Depends(get_session),
) -> None:
    if not revoke_api_key(session, current_user.id, key_id):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="api_key_not_found",
        )
