"""Serve a persisted on-demand derivative or report its durable preparation."""

from collections.abc import Callable
from dataclasses import replace

from fastapi import Request, Response
from fastapi.responses import JSONResponse
from sqlmodel import Session

from app.api.artifact_responses import delivery_request, render_delivery
from app.db.models import (
    ArtifactDerivative,
    DerivativeKind,
    DerivativeState,
    File,
    JobKind,
)
from app.modules.derivatives import on_demand, records
from app.modules.storage.artifact_delivery import (
    DeliveryPurpose,
    plan_stored_representation,
)
from app.modules.storage.storage_backend.runtime import get_backend
from app.schemas.jobs import DerivativeStatus


def stored_output(
    session: Session, file: File, kind: DerivativeKind
) -> ArtifactDerivative | None:
    """The ready record of ``kind`` whose object is in storage, if any.

    A ready record whose object is gone is invalidated, so the next demand
    prepares it again.
    """
    row = records.rows_for(session, file).get(kind)
    if row is None or row.state is not DerivativeState.READY:
        return None
    if row.storage_key is None:
        raise RuntimeError(f"ready_{kind.value}_without_storage_key")
    if get_backend().exists(row.storage_key):
        return row
    records.invalidate(session, file, [kind])
    session.commit()
    return None


def prepared_output(
    session: Session, file: File, *, kind: DerivativeKind, demand: JobKind
) -> ArtifactDerivative | JSONResponse:
    """The ready record, or 202 while it is prepared, or 422 with its reason.

    A request records demand for ``demand``'s group durably and nudges the
    work; polling a failed output never restarts it.
    """
    row = stored_output(session, file, kind)
    if row is not None:
        return row
    on_demand.request(session, file, demand)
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


def stored_response(
    row: ArtifactDerivative,
    request: Request,
    purpose: DeliveryPurpose,
    *,
    filename: str,
    media_type: str,
    immutable: bool = False,
) -> Response:
    """Deliver the object of a ready record.

    ``immutable`` when the URL names this exact content for this caller.
    """
    assert row.storage_key is not None
    delivery = replace(
        delivery_request(request, filename, media_type, purpose), immutable=immutable
    )
    return render_delivery(
        plan_stored_representation(get_backend(), row.storage_key, delivery)
    )


def on_demand_response(
    session: Session,
    file: File,
    request: Request,
    purpose: DeliveryPurpose,
    *,
    kind: DerivativeKind,
    demand: JobKind,
    filename: Callable[[ArtifactDerivative], str],
    media_type: str,
) -> Response:
    """The ready output, or 202 while it is prepared, or 422 with its reason.

    ``filename`` names the ready output from its record.
    """
    outcome = prepared_output(session, file, kind=kind, demand=demand)
    if isinstance(outcome, Response):
        return outcome
    return stored_response(
        outcome, request, purpose, filename=filename(outcome), media_type=media_type
    )
