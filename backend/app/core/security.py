from __future__ import annotations

from collections.abc import Callable
from contextvars import ContextVar
from dataclasses import dataclass
from enum import StrEnum
from typing import Optional, TypeVar

from fastapi import Depends, HTTPException, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlmodel import Session

from app.api.session_cookie import extract_access_token
from app.db.models import ApiKey, ApiKeyAccess, User
from app.db.session import get_session, get_session_factory
from app.modules.identity.auth import (
    SCOPED_API_KEY_PREFIX,
    api_key_is_active,
    find_scoped_api_key,
    get_user_by_id,
    note_scoped_api_key_use,
    verify_access_token,
)


class BearerToken(HTTPBearer):
    """Document HTTP bearer auth while preserving the dependency's token API."""

    async def __call__(self, request: Request) -> str | None:
        credentials: HTTPAuthorizationCredentials | None = await super().__call__(
            request
        )
        return credentials.credentials if credentials else None


oauth2_scheme = BearerToken(auto_error=False, scheme_name="BearerAuth")


class ApiKeyOperation(StrEnum):
    READ = "read"
    UPLOAD = "upload"
    EDIT = "edit"


class McpPrinterOperation(StrEnum):
    READ = "read"
    QUEUE = "queue"
    CONTROL = "control"


@dataclass(frozen=True)
class DelegatedMCPIdentity:
    user_id: int
    auth_version: int
    expires_at: int
    operations: frozenset[ApiKeyOperation]
    administration: bool = False
    printer_operations: frozenset[McpPrinterOperation] = frozenset()


delegated_mcp_identity: ContextVar[DelegatedMCPIdentity | None] = ContextVar(
    "delegated_mcp_identity", default=None
)


_ALLOWED_KEY_OPERATIONS = {
    ApiKeyAccess.ACCOUNT: frozenset(),
    ApiKeyAccess.LIBRARY_READ: frozenset({ApiKeyOperation.READ}),
    ApiKeyAccess.LIBRARY_UPLOAD: frozenset(
        {ApiKeyOperation.READ, ApiKeyOperation.UPLOAD}
    ),
    ApiKeyAccess.LIBRARY_EDIT: frozenset({ApiKeyOperation.READ, ApiKeyOperation.EDIT}),
    ApiKeyAccess.LIBRARY_WRITE: frozenset(ApiKeyOperation),
}

Endpoint = TypeVar("Endpoint", bound=Callable)


def allow_scoped_api_key(operation: ApiKeyOperation) -> Callable[[Endpoint], Endpoint]:
    """Opt an authenticated REST endpoint into exactly one scoped-key operation."""

    def decorate(endpoint: Endpoint) -> Endpoint:
        endpoint._api_key_operation = operation
        return endpoint

    return decorate


def allow_mcp_administration(endpoint: Endpoint) -> Endpoint:
    """Let an explicitly approved administrator connection use this route."""
    endpoint._mcp_administration = True
    return endpoint


def allow_mcp_printer_operation(
    operation: McpPrinterOperation,
) -> Callable[[Endpoint], Endpoint]:
    """Opt a printer route into a matching delegated OAuth grant."""

    def decorate(endpoint: Endpoint) -> Endpoint:
        endpoint._mcp_printer_operation = operation
        return endpoint

    return decorate


def require_key_operation(record: ApiKey | None, operation: ApiKeyOperation) -> ApiKey:
    if record is None or not api_key_is_active(record):
        raise HTTPException(status_code=401, detail="invalid_api_key")
    if operation not in _ALLOWED_KEY_OPERATIONS[record.access]:
        raise HTTPException(status_code=403, detail="api_key_permission_denied")
    return record


def _scoped_key_payload(request: Request, credential: str) -> dict:
    endpoint = request.scope.get("endpoint")
    operation = getattr(endpoint, "_api_key_operation", None)
    if operation is None:
        raise HTTPException(status_code=403, detail="api_key_permission_denied")
    with get_session_factory().scoped_session() as session:
        record = require_key_operation(
            find_scoped_api_key(session, credential), operation
        )
        user = get_user_by_id(session, record.user_id)
        if user is None or not user.is_active or user.deleted_at is not None:
            raise HTTPException(status_code=401, detail="invalid_api_key")
        payload = {
            "sub": str(record.user_id),
            "auth_version": user.auth_version,
            "scope": "read" if operation == ApiKeyOperation.READ else "write",
            "scoped_api_key_id": record.id,
            "scoped_api_key_operation": operation,
        }
        note_scoped_api_key_use(session, record)
        return payload


def is_library_credential(payload: dict | None) -> bool:
    return payload is not None and (
        "scoped_api_key_id" in payload or payload.get("delegated_mcp") is True
    )


def get_token_payload(
    request: Request,
    token: str | None = Depends(oauth2_scheme),
) -> Optional[dict]:
    """FastAPI dependency: decoded JWT payload, or None.

    FastAPI caches dependency results per request, so stacking
    `get_current_user` + `require_auth` decodes the token exactly once.
    """
    delegated = delegated_mcp_identity.get()
    if delegated is not None:
        endpoint = request.scope.get("endpoint")
        operation = getattr(endpoint, "_api_key_operation", None)
        printer_operation = getattr(endpoint, "_mcp_printer_operation", None)
        admin = delegated.administration and getattr(
            endpoint, "_mcp_administration", False
        )
        if (
            not admin
            and operation not in delegated.operations
            and printer_operation not in delegated.printer_operations
        ):
            raise HTTPException(status_code=403, detail="mcp_permission_denied")
        return {
            "sub": str(delegated.user_id),
            "auth_version": delegated.auth_version,
            "exp": delegated.expires_at,
            "delegated_mcp": True,
            "scope": "admin"
            if admin
            else "read"
            if operation == ApiKeyOperation.READ
            or printer_operation == McpPrinterOperation.READ
            else "write",
        }
    if token is not None and token.startswith(SCOPED_API_KEY_PREFIX):
        return _scoped_key_payload(request, token)
    token = extract_access_token(request, token)
    if not token:
        return None
    return verify_access_token(token)


def get_current_user(
    payload: Optional[dict] = Depends(get_token_payload),
    session: Session = Depends(get_session),
) -> Optional[User]:
    """FastAPI dependency: extract user from JWT Bearer token.

    Returns None when no valid token is present (read endpoints are open).
    Callers that require a user should check the result or use `require_user`.
    """
    if not payload:
        return None
    user_id_str = payload.get("sub")
    if not user_id_str:
        return None
    try:
        user_id = int(user_id_str)
    except ValueError, TypeError:
        return None
    user = get_user_by_id(session, user_id)
    if user and user.is_active and payload.get("auth_version") == user.auth_version:
        return user
    return None


async def require_auth(
    current_user: Optional[User] = Depends(get_current_user),
    payload: Optional[dict] = Depends(get_token_payload),
) -> None:
    """FastAPI dependency: require a valid JWT user with write access."""
    if current_user is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="not_authenticated",
        )
    scope = payload.get("scope") if payload else None
    if scope in {"write", "admin"}:
        return
    raise HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="insufficient_scope",
    )


async def require_user(
    current_user: Optional[User] = Depends(get_current_user),
) -> User:
    """FastAPI dependency: require a valid JWT user.

    Use this on user-profile or password-change endpoints where only a logged-in
    human should be accepted.
    """
    if current_user is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="not_authenticated",
        )
    return current_user


async def require_superuser(
    current_user: User = Depends(require_user),
) -> User:
    if not current_user.is_superuser:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="admin_required",
        )
    return current_user
