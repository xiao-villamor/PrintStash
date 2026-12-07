"""Short-lived upload credentials scoped to a single PrintStash collection."""

from __future__ import annotations

import time

import jwt
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from app.core.config import settings

UPLOAD_TICKET_HEADER = "X-PrintStash-MCP-Upload"
UPLOAD_TICKET_SECONDS = 120


class UploadTicket(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    sub: str
    auth_version: int
    collection_id: int = Field(gt=0)
    exp: int
    aud: str


def issue_upload_ticket(
    user_id: int,
    auth_version: int,
    collection_id: int,
    expires_at: int,
    resource: str,
) -> str:
    claims = UploadTicket(
        sub=str(user_id),
        auth_version=auth_version,
        collection_id=collection_id,
        exp=min(expires_at, int(time.time()) + UPLOAD_TICKET_SECONDS),
        aud=f"{resource}/upload",
    )
    return jwt.encode(
        claims.model_dump(), settings.jwt_secret, algorithm=settings.jwt_algorithm
    )


def verify_upload_ticket(credential: str, resource: str) -> UploadTicket | None:
    try:
        claims = jwt.decode(
            credential,
            settings.jwt_secret,
            algorithms=[settings.jwt_algorithm],
            audience=f"{resource}/upload",
        )
        return UploadTicket.model_validate(claims)
    except jwt.InvalidTokenError, ValidationError:
        return None
