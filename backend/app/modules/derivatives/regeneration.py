"""Library-wide regeneration requests for enabled derivative producers."""

from app.core.errors import ErrorKind, OperationError
from app.core.time import utcnow
from app.db.models import DerivativeGroupRegeneration, DerivativeKind, User
from app.db.session import get_session_factory
from app.modules.work.contracts import SkipReason
from app.modules.work.submission import nudge
from app.schemas.jobs import RegenerateMode

from . import policy
from .kinds import definitions_for_kind


def regenerate_derivatives(
    kind: DerivativeKind, *, mode: RegenerateMode, actor: User
) -> None:
    """``missing`` just nudges; ``all`` marks every output of ``kind`` stale."""
    with get_session_factory().scoped_session() as session:
        policy.lock(session)
        controls = policy.resolve(session)
        enabled = [d for d in definitions_for_kind(kind) if controls[d].enabled]
        if not enabled:
            raise OperationError(
                SkipReason.DERIVATIVE_GROUP_DISABLED, kind=ErrorKind.CONFLICT
            )
        if mode is RegenerateMode.ALL:
            for definition in enabled:
                row = session.get(DerivativeGroupRegeneration, (definition, kind))
                if row is None:
                    row = DerivativeGroupRegeneration(definition=definition, kind=kind)
                row.requested_at = utcnow()
                row.requested_by = actor.id
                session.add(row)
        session.commit()
    for definition in enabled:
        nudge(definition)
