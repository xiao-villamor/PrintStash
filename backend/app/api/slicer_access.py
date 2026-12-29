"""Identify a slicer by the API key it sends as an OctoPrint key."""

from __future__ import annotations

from collections.abc import Generator
from contextlib import contextmanager
from dataclasses import dataclass, field

from fastapi import HTTPException, Request
from sqlmodel import Session

from app.api.admission import RequestLimit
from app.core.security import ApiKeyOperation, require_key_operation
from app.db.models import ApiKey, ApiKeyAccess, PrinterRole, User
from app.db.session import get_session_factory
from app.db.stored_ids import stored_id
from app.modules.identity import auth, printer_rbac

_wrong_key_limit = RequestLimit("slicer.key", 10)


@dataclass(frozen=True)
class SlicerCredential:
    """Checked again by every command; the key itself never leaves this object."""

    secret: str = field(repr=False)


@dataclass(frozen=True)
class SlicerIdentity:
    user: User
    key: ApiKey

    @property
    def user_id(self) -> int:
        return stored_id(self.user)

    @property
    def key_id(self) -> int:
        return stored_id(self.key)

    @property
    def may_ask_to_print(self) -> bool:
        return self.key.access is ApiKeyAccess.ACCOUNT


def presented_credential(request: Request) -> SlicerCredential:
    octoprint_key = request.headers.get("X-Api-Key", "").strip()
    scheme, _, bearer = request.headers.get("Authorization", "").partition(" ")
    secret = octoprint_key or (bearer.strip() if scheme.lower() == "bearer" else "")
    if not secret:
        raise HTTPException(status_code=401, detail="invalid_api_key")
    return SlicerCredential(secret)


def _identify(session: Session, credential: SlicerCredential) -> SlicerIdentity:
    key = auth.find_api_key(session, credential.secret)
    if key is None or not auth.api_key_is_active(key):
        raise HTTPException(status_code=401, detail="invalid_api_key")
    user = auth.get_user_by_id(session, key.user_id)
    if user is None or not user.is_active or user.deleted_at is not None:
        raise HTTPException(status_code=401, detail="invalid_api_key")
    if key.access is not ApiKeyAccess.ACCOUNT:
        require_key_operation(key, ApiKeyOperation.UPLOAD)
    return SlicerIdentity(user, key)


@contextmanager
def slicer_session(
    credential: SlicerCredential,
) -> Generator[tuple[Session, SlicerIdentity]]:
    with get_session_factory().scoped_session() as session:
        yield session, _identify(session, credential)


def _require_visible(session: Session, user: User, printer_id: int) -> None:
    if printer_id not in printer_rbac.accessible_printer_ids(
        session, user, PrinterRole.VIEW
    ):
        raise HTTPException(status_code=404, detail="printer_not_found")


def require_slicer(request: Request) -> SlicerCredential:
    """Refuse a wrong key or printer before any of the upload is read."""
    credential = presented_credential(request)
    printer_id = request.path_params.get("printer_id")
    try:
        with slicer_session(credential) as (session, identity):
            if printer_id is not None:
                _require_visible(session, identity.user, printer_id)
            auth.note_api_key_use(session, identity.key)
    except HTTPException as exc:
        if exc.status_code == 401:
            _wrong_key_limit(request)
        raise
    return credential
