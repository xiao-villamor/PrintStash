"""Shared library operations; persistence and authorization belong to adapters."""

from .design_history import MAX_PARENTS, DesignHistoryError, validate_parents
from .revisions import (
    RevisionDeletion,
    RevisionError,
    RevisionSnapshot,
    RevisionState,
    RevisionUnitOfWork,
    delete_revision,
)

__all__ = [
    "MAX_PARENTS",
    "DesignHistoryError",
    "RevisionDeletion",
    "RevisionError",
    "RevisionSnapshot",
    "RevisionState",
    "RevisionUnitOfWork",
    "delete_revision",
    "validate_parents",
]
