"""Fit the installation's disabled engines to the operator's current allowlist."""

from __future__ import annotations

import hashlib
import json

from pydantic import StrictBool
from sqlmodel import Session, col, select

from app.core.conditional_edits import parse_if_match
from app.core.config import settings
from app.core.errors import ErrorKind, OperationError
from app.db.models import LibraryRevision, User
from app.db.scopes import live
from app.modules.slicing import browser_runtime, policy, registry
from app.schemas.editing import EditingBase, EditPrecondition
from app.schemas.slicing import SliceValue, UnavailableSliceEngine


class EngineSetting(UnavailableSliceEngine):
    enabled: bool


class EngineSettings(EditingBase):
    engines: tuple[EngineSetting, ...]

    def etag(self) -> str:
        return f'"slicing-settings-e{self.edit_epoch}-v{self.edit_version}"'


class EngineSwitch(SliceValue):
    enabled: StrictBool


def _snapshot(session: Session, current: policy.Policy) -> EngineSettings:
    history = session.exec(
        select(LibraryRevision.epoch).where(LibraryRevision.id == 1)
    ).one()
    installed = registry.provisioned()
    identities = [
        item.registration
        or UnavailableSliceEngine(id=item.id, label="OrcaSlicer", execution="server")
        for item in installed
    ]
    if settings.slicing_browser_runtime:
        identities.append(browser_runtime.REGISTRATION)
    stamp = json.dumps(
        [
            history,
            [(str(item.runner), str(item.config)) for item in installed],
            settings.slicing_browser_runtime,
            [item.model_dump() for item in identities],
        ]
    ).encode()
    return EngineSettings(
        edit_epoch=hashlib.sha256(stamp).hexdigest()[:32],
        edit_version=current.version,
        engines=tuple(
            EngineSetting(
                **identity.model_dump(), enabled=identity.id not in current.disabled
            )
            for identity in identities
        ),
    )


def read(session: Session) -> EngineSettings:
    return _snapshot(session, policy.read())


def update(
    session: Session,
    actor: User,
    engine_id: str,
    switch: EngineSwitch,
    precondition: EditPrecondition,
) -> EngineSettings:
    expected = parse_if_match("slicing-settings", precondition)
    if expected is None:
        raise OperationError(
            "edit_precondition_required", kind=ErrorKind.PRECONDITION_REQUIRED
        )

    def apply(current: policy.Policy) -> tuple[policy.Policy, EngineSettings]:
        settings = _snapshot(session, current)
        if (
            expected.edit_epoch != settings.edit_epoch
            or expected.edit_version != settings.edit_version
        ):
            raise OperationError("edit_conflict", kind=ErrorKind.PRECONDITION_FAILED)
        if not any(row.id == engine_id for row in settings.engines):
            raise OperationError("slicing_unavailable", kind=ErrorKind.NOT_FOUND)
        allowed = session.exec(
            select(col(User.id)).where(
                col(User.id) == actor.id,
                live(User),
                col(User.is_active).is_(True),
                col(User.is_superuser).is_(True),
                col(User.auth_version) == actor.auth_version,
            )
        ).one_or_none()
        if allowed is None:
            raise OperationError("config_permission_denied", kind=ErrorKind.FORBIDDEN)
        changed = current.change(engine_id, switch.enabled)
        receipt = EngineSettings(
            edit_epoch=settings.edit_epoch,
            edit_version=changed.version,
            engines=tuple(
                row.model_copy(update={"enabled": switch.enabled})
                if row.id == engine_id
                else row
                for row in settings.engines
            ),
        )
        return changed, receipt

    return policy.update(apply)
