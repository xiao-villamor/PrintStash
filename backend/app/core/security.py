from __future__ import annotations

from collections.abc import Callable
from contextvars import ContextVar
from dataclasses import dataclass
from enum import StrEnum
from typing import Literal, Optional, TypeVar

from fastapi import Depends, HTTPException, Request, status
from fastapi.security import HTTPBearer
from fastapi.security.base import SecurityBase
from sqlmodel import Session
from starlette.requests import HTTPConnection

from app.core.session_cookie import extract_access_token
from app.db.models import ApiKey, ApiKeyAccess, User
from app.db.session import get_session, get_session_factory
from app.modules.identity.auth import (
    SCOPED_API_KEY_PREFIX,
    api_key_is_active,
    find_scoped_api_key,
    get_user_by_id,
    note_api_key_use,
    verify_access_token,
)


class BearerToken(SecurityBase):
    """Resolve an optional HTTP bearer header to its raw credential.

    It holds an HTTPBearer instead of extending it: that class promises its
    callers an HTTPAuthorizationCredentials, and this dependency returns a string.
    """

    def __init__(self, *, scheme_name: str) -> None:
        self._bearer = HTTPBearer(auto_error=False, scheme_name=scheme_name)
        self.model = self._bearer.model
        self.scheme_name = self._bearer.scheme_name

    async def __call__(self, request: HTTPConnection) -> str | None:
        credentials = await self._bearer(request)
        return credentials.credentials if credentials else None


oauth2_scheme = BearerToken(scheme_name="BearerAuth")


class ApiKeyOperation(StrEnum):
    READ = "read"
    UPLOAD = "upload"
    EDIT = "edit"


class McpPrinterOperation(StrEnum):
    READ = "read"
    QUEUE = "queue"
    CONTROL = "control"
    CAMERA = "camera"


@dataclass(frozen=True)
class DelegatedMCPIdentity:
    user_id: int
    auth_version: int
    expires_at: int
    operations: frozenset[ApiKeyOperation]
    administration: bool = False
    printer_operations: frozenset[McpPrinterOperation] = frozenset()
    dashboards: bool = False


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
    ApiKeyAccess.SLICER_PRINT: frozenset(
        {ApiKeyOperation.READ, ApiKeyOperation.UPLOAD}
    ),
}

Endpoint = TypeVar("Endpoint", bound=Callable)


@dataclass(frozen=True)
class EndpointDeclaration[Value]:
    """One typed authorization fact, stored as an attribute of the endpoint.

    It stays on the function because functools.wraps copies attributes, so the
    callable that FastAPI routes keeps what the endpoint under it declared.
    """

    attribute: str

    def declare(self, endpoint: Callable, value: Value) -> None:
        setattr(endpoint, self.attribute, value)

    def declared_by(self, endpoint: object) -> Value | None:
        return getattr(endpoint, self.attribute, None)


_API_KEY_OPERATION = EndpointDeclaration[ApiKeyOperation]("_api_key_operation")
_MCP_PRINTER_OPERATION = EndpointDeclaration[McpPrinterOperation](
    "_mcp_printer_operation"
)
_MCP_LIBRARY_OPERATION = EndpointDeclaration[ApiKeyOperation]("_mcp_library_operation")
_MCP_DASHBOARDS = EndpointDeclaration[Literal[True]]("_mcp_dashboards")
_MCP_ADMINISTRATION = EndpointDeclaration[Literal[True]]("_mcp_administration")


def allow_scoped_api_key(operation: ApiKeyOperation) -> Callable[[Endpoint], Endpoint]:
    """Opt an authenticated REST endpoint into exactly one scoped-key operation."""

    def decorate(endpoint: Endpoint) -> Endpoint:
        _API_KEY_OPERATION.declare(endpoint, operation)
        return endpoint

    return decorate


def allow_mcp_library_read(endpoint: Endpoint) -> Endpoint:
    """Expose a Library read to delegated assistants without changing API key grants."""
    _MCP_LIBRARY_OPERATION.declare(endpoint, ApiKeyOperation.READ)
    return endpoint


def allow_mcp_upload(endpoint: Endpoint) -> Endpoint:
    _MCP_LIBRARY_OPERATION.declare(endpoint, ApiKeyOperation.UPLOAD)
    return endpoint


def allow_mcp_administration(endpoint: Endpoint) -> Endpoint:
    """Let an explicitly approved administrator connection use this route."""
    _MCP_ADMINISTRATION.declare(endpoint, True)
    return endpoint


def allow_mcp_dashboards(endpoint: Endpoint) -> Endpoint:
    """Let an assistant approved for dashboards use this route."""
    _MCP_DASHBOARDS.declare(endpoint, True)
    return endpoint


def allow_mcp_printer_operation(
    operation: McpPrinterOperation,
) -> Callable[[Endpoint], Endpoint]:
    """Opt a printer route into a matching delegated OAuth grant."""

    def decorate(endpoint: Endpoint) -> Endpoint:
        _MCP_PRINTER_OPERATION.declare(endpoint, operation)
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
    operation = _API_KEY_OPERATION.declared_by(endpoint)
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
        note_api_key_use(session, record)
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
        operation = _MCP_LIBRARY_OPERATION.declared_by(
            endpoint
        ) or _API_KEY_OPERATION.declared_by(endpoint)
        printer_operation = _MCP_PRINTER_OPERATION.declared_by(endpoint)
        admin = delegated.administration and _MCP_ADMINISTRATION.declared_by(endpoint)
        dashboards = delegated.dashboards and _MCP_DASHBOARDS.declared_by(endpoint)
        if (
            not admin
            and not dashboards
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
            or printer_operation
            in {McpPrinterOperation.READ, McpPrinterOperation.CAMERA}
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
