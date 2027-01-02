from __future__ import annotations

import hashlib
import time
from collections.abc import Generator
from contextlib import contextmanager
from threading import BoundedSemaphore
from typing import BinaryIO

import jwt
from pydantic import ValidationError
from sqlmodel import Session

from app.core.config import settings
from app.core.errors import ErrorKind, OperationError
from app.db.models import User
from app.db.stored_ids import stored_id
from app.modules.storage import artifact_content
from app.schemas.slicing import (
    BROWSER_ENGINE_ID,
    MAX_PLATE_BYTES,
    BrowserOutput,
    BrowserSubmission,
    Digest,
    SliceInput,
    SlicePlan,
    SliceStatus,
    SliceValidation,
    SliceValue,
    SubmitSlice,
)

from . import access, configuration, engines, provider, service, staging, workspace

_AUDIENCE = "printstash:slicing:validation"
_SLOTS = BoundedSemaphore(2)


@contextmanager
def local_check() -> Generator[None]:
    if not _SLOTS.acquire(blocking=False):
        raise OperationError("slicing_busy", kind=ErrorKind.BUSY, retry_after_seconds=2)
    try:
        yield
    finally:
        _SLOTS.release()


def _digest(plan: SlicePlan) -> str:
    return hashlib.sha256(plan.selection().model_dump_json().encode()).hexdigest()


class _Receipt(SliceValue):
    aud: str
    operator_id: int
    auth_version: int
    exp: int
    digest: Digest

    def sign(self) -> str:
        return jwt.encode(
            self.model_dump(), settings.jwt_secret, algorithm=settings.jwt_algorithm
        )

    @classmethod
    def read(cls, token: str, user: User) -> _Receipt:
        try:
            claims = jwt.decode(
                token,
                settings.jwt_secret,
                algorithms=[settings.jwt_algorithm],
                audience=_AUDIENCE,
            )
            receipt = cls.model_validate(claims)
        except (jwt.InvalidTokenError, ValidationError) as exc:
            raise OperationError("slicing_stale", kind=ErrorKind.CONFLICT) from exc
        if receipt.operator_id != user.id or receipt.auth_version != user.auth_version:
            raise OperationError("slicing_stale", kind=ErrorKind.CONFLICT)
        return receipt


def validate(session: Session, user: User, item: SliceInput) -> SliceValidation:
    with local_check():
        source = access.source(
            session,
            user,
            model_id=item.model_id,
            design_version_id=item.design_version_id,
            source_file_id=item.source_file_id,
            source_sha256=item.source_sha256,
            project_format=item.project.format if item.project else None,
        )
        if (
            source.size_bytes + sum(extra.size_bytes for extra in item.extras)
            > MAX_PLATE_BYTES
        ):
            raise OperationError("slicing_invalid_source", kind=ErrorKind.TOO_LARGE)
        extras = staging.resolve_many(session, user, item.extras)
        session.expunge(source)
        operator_id, version = stored_id(user), user.auth_version
        session.rollback()
        catalog = engines.catalog(item.configuration.engine_id)
        current = access.account(session, operator_id, version)
        plan = configuration.plan(session, current, item, catalog)
        session.rollback()
        try:
            with workspace.prepare(
                artifact_content.resolve(source),
                output_bytes=MAX_PLATE_BYTES if item.project else 0,
            ) as prepared:
                provider.validate_plate(
                    plan, prepared.source, extras, prepared.directory
                )
        except artifact_content.ArtifactContentError as exc:
            raise OperationError(
                "slicing_invalid_source", kind=ErrorKind.CONFLICT
            ) from exc
    receipt = _Receipt(
        aud=_AUDIENCE,
        operator_id=operator_id,
        auth_version=version,
        exp=int(time.time()) + 300,
        digest=_digest(plan),
    )
    return SliceValidation(plan=plan, validation_token=receipt.sign())


def submit(
    session: Session,
    user: User,
    request: SubmitSlice,
    *,
    stream: BinaryIO | None = None,
    receipt_data: BrowserOutput | None = None,
) -> SliceStatus:
    browser = request.input.configuration.engine_id == BROWSER_ENGINE_ID
    if browser != (stream is not None) or browser != (receipt_data is not None):
        raise OperationError("slicing_browser_output", kind=ErrorKind.UNPROCESSABLE)
    if (
        previous := service.replay(session, user, request, client_output=receipt_data)
    ) is not None:
        return previous
    receipt = _Receipt.read(request.validation_token, user)
    session.rollback()
    with local_check():
        catalog = engines.catalog(request.input.configuration.engine_id)
    current = access.account(session, receipt.operator_id, receipt.auth_version)
    plan = configuration.plan(session, current, request.input, catalog)
    if _digest(plan) != receipt.digest:
        raise OperationError("slicing_stale", kind=ErrorKind.CONFLICT)
    if receipt_data is None or stream is None:
        return service.create(session, current, plan, request.idempotency_key)
    session.expunge(current)
    session.rollback()
    stamped = plan.model_copy(update={"client_output": receipt_data})
    with staging.browser_input(stream, receipt_data.sha256) as item:
        return service.create(
            session, current, stamped, request.idempotency_key, client_output=item
        )


def accept_browser(
    session: Session, user: User, delivery: str, stream: BinaryIO
) -> SliceStatus:
    try:
        received = BrowserSubmission.model_validate_json(delivery)
    except ValidationError as exc:
        raise OperationError(
            "slicing_browser_output", kind=ErrorKind.UNPROCESSABLE
        ) from exc
    return submit(
        session,
        user,
        received.submission,
        stream=stream,
        receipt_data=received.receipt(),
    )
