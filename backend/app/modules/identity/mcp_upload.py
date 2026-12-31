"""Short-lived upload credentials scoped to one collection or one Model."""

from __future__ import annotations

import time

import jwt
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from app.core.config import settings

UPLOAD_TICKET_HEADER = "X-PrintStash-MCP-Upload"
UPLOAD_TICKET_SECONDS = 120


class UploadCredential(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    sub: str
    auth_version: int
    exp: int
    aud: str


class UploadTicket(UploadCredential):
    collection_id: int = Field(gt=0)


class RevisionUploadTicket(UploadCredential):
    model_id: int = Field(gt=0)


def _upload_audience(resource: str) -> str:
    return f"{resource}/upload"


def _revision_audience(resource: str) -> str:
    return f"{resource}/revision-upload"


def _expiry(expires_at: int) -> int:
    return min(expires_at, int(time.time()) + UPLOAD_TICKET_SECONDS)


def _sign(claims: UploadCredential) -> str:
    return jwt.encode(
        claims.model_dump(), settings.jwt_secret, algorithm=settings.jwt_algorithm
    )


def _verify[Ticket: UploadCredential](
    credential: str, audience: str, ticket: type[Ticket]
) -> Ticket | None:
    try:
        claims = jwt.decode(
            credential,
            settings.jwt_secret,
            algorithms=[settings.jwt_algorithm],
            audience=audience,
        )
        return ticket.model_validate(claims)
    except jwt.InvalidTokenError, ValidationError:
        return None


def issue_upload_ticket(
    user_id: int,
    auth_version: int,
    collection_id: int,
    expires_at: int,
    resource: str,
) -> str:
    return _sign(
        UploadTicket(
            sub=str(user_id),
            auth_version=auth_version,
            collection_id=collection_id,
            exp=_expiry(expires_at),
            aud=_upload_audience(resource),
        )
    )


def verify_upload_ticket(credential: str, resource: str) -> UploadTicket | None:
    return _verify(credential, _upload_audience(resource), UploadTicket)


def issue_revision_ticket(
    user_id: int,
    auth_version: int,
    model_id: int,
    expires_at: int,
    resource: str,
) -> str:
    return _sign(
        RevisionUploadTicket(
            sub=str(user_id),
            auth_version=auth_version,
            model_id=model_id,
            exp=_expiry(expires_at),
            aud=_revision_audience(resource),
        )
    )


def verify_revision_ticket(
    credential: str, resource: str
) -> RevisionUploadTicket | None:
    return _verify(credential, _revision_audience(resource), RevisionUploadTicket)
