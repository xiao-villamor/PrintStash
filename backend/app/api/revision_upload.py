"""Who may add a G-code revision to a Model, and what they may say about it."""

from __future__ import annotations

from dataclasses import dataclass

from fastapi import Depends, HTTPException, Request

from app.api.command_actor import (
    CommandActor,
    require_command_writer,
    upload_ticket_actor,
)
from app.core.config import settings
from app.core.security import get_token_payload, is_library_credential
from app.modules.identity import mcp_upload


@dataclass(frozen=True)
class RevisionUploadActor:
    actor: CommandActor
    records_outcome: bool
    model_id: int | None = None

    def require(self, model_id: int, *, outcome: bool) -> None:
        if self.model_id is not None and self.model_id != model_id:
            raise HTTPException(status_code=403, detail="mcp_upload_target_denied")
        if outcome and not self.records_outcome:
            raise HTTPException(status_code=403, detail="revision_outcome_denied")


def authorize_revision_upload(
    request: Request,
    payload: dict | None = Depends(get_token_payload),
) -> RevisionUploadActor:
    credential = request.headers.get(mcp_upload.UPLOAD_TICKET_HEADER)
    if credential is None:
        return RevisionUploadActor(
            require_command_writer(payload),
            records_outcome=not is_library_credential(payload),
        )
    resource = settings.mcp_public_url
    grant = (
        mcp_upload.verify_revision_ticket(credential, resource) if resource else None
    )
    if grant is None:
        raise HTTPException(status_code=401, detail="invalid_mcp_upload_ticket")
    return RevisionUploadActor(
        upload_ticket_actor(grant), records_outcome=False, model_id=grant.model_id
    )
