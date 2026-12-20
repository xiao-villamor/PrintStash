"""Collection access predicates for batched library reads."""

from __future__ import annotations

from sqlmodel import Session

from app.db.models import CollectionRole, Model, User
from app.modules.identity import rbac
from app.modules.identity.rbac import accessible_live_model_ids_stmt

__all__ = ["accessible_live_model_ids_stmt"]

_apply_model_access = rbac.apply_model_access


def _effective_model_role(
    session: Session,
    user: User,
    model: Model,
) -> CollectionRole | None:
    return rbac.effective_collection_role(session, user, model.collection_id)
