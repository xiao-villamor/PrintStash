"""A persisted slicing request and the queued Job for its exact source."""

from typing import Any

from sqlmodel import Session

from app.db.models import File, JobKind, SliceRequest, User
from app.db.stored_ids import stored_id
from app.schemas.slicing import SlicePlan, StagedSource
from tests.factories._support import nth, save
from tests.factories.ops import build_job
from tests.factories.slicing import slice_plan


def mixed_plate(plan: SlicePlan, source: StagedSource) -> SlicePlan:
    (first,) = plan.configuration.objects
    extra = first.model_copy(update={"source": 1, "x": 20.0})
    config = plan.configuration.model_copy(update={"objects": (first, extra)})
    return plan.model_copy(update={"configuration": config, "extras": (source,)})


def build_slice_request(
    session: Session, owner: User, source: File, **overrides: Any
) -> SliceRequest:
    key = f"{nth('slice_request'):032x}"
    plan = slice_plan(
        source.model_id, source.design_version_id, stored_id(source), source.sha256
    )
    overrides.setdefault("id", key)
    overrides.setdefault("idempotency_key", key)
    overrides.setdefault("plan_json", plan.model_dump_json())
    job = build_job(
        session, owner=owner, kind=JobKind.SLICING_SLICE, subject=overrides["id"]
    )
    return save(
        session,
        SliceRequest(
            owner_user_id=stored_id(owner),
            owner_auth_version=owner.auth_version,
            source_file_id=stored_id(source),
            model_id=source.model_id,
            design_version_id=source.design_version_id,
            job_id=job.id,
            **overrides,
        ),
    )
