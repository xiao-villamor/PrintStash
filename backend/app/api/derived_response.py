"""Serve a persisted on-demand derivative or report its durable preparation."""

from collections.abc import Callable
from pathlib import Path

from fastapi import Request, Response
from fastapi.responses import JSONResponse
from sqlmodel import Session

from app.api.artifact_responses import delivery_request, render_delivery
from app.db.models import DerivativeKind, DerivativeState, File
from app.modules.derivatives import records
from app.modules.storage.artifact_delivery import (
    DeliveryPurpose,
    plan_stored_representation,
)
from app.modules.storage.storage_backend.runtime import get_backend
from app.schemas.jobs import DerivativeStatus


def on_demand_response(
    session: Session,
    file: File,
    request: Request,
    purpose: DeliveryPurpose,
    *,
    kind: DerivativeKind,
    demand: Callable[[Session, File], None],
    suffix: str,
    media_type: str,
) -> Response:
    """The ready output, or 202 while it is prepared, or 422 with its reason.

    ``demand`` records the request durably and nudges the work; polling a
    failed output never restarts it.
    """
    row = records.rows_for(session, file).get(kind)
    backend = get_backend()
    if row is not None and row.state is DerivativeState.READY:
        if row.storage_key is None:
            raise RuntimeError(f"ready_{kind.value}_without_storage_key")
        if backend.exists(row.storage_key):
            delivery = delivery_request(
                request,
                f"{Path(file.original_filename).stem}{suffix}",
                media_type,
                purpose,
            )
            return render_delivery(
                plan_stored_representation(backend, row.storage_key, delivery)
            )
        records.invalidate(session, file, [kind])
        session.commit()
    demand(session, file)
    status = next(read for read in records.read(session, file) if read.kind is kind)
    content = status.model_dump(mode="json")
    headers = {"Cache-Control": "private, no-store"}
    if status.state in {
        DerivativeStatus.FAILED,
        DerivativeStatus.CANCELLED,
        DerivativeStatus.SKIPPED,
    }:
        content["detail"] = (
            status.failure_reason
            if status.failure_reason is not None
            else status.state.value
        )
        return JSONResponse(status_code=422, content=content, headers=headers)
    return JSONResponse(
        status_code=202, content=content, headers={**headers, "Retry-After": "1"}
    )
