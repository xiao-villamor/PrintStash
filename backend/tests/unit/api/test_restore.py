"""A restore that cannot start says why, and an unexpected refusal keeps its own kind."""

import pytest
from fastapi import HTTPException

import app.runtime.maintenance as backup_maintenance
from app.api.restore import restore_request
from app.core.errors import ErrorKind, OperationError


class TestRestoreRequest:
    def test_a_backup_in_progress_is_a_conflict(self) -> None:
        with pytest.raises(HTTPException) as refused, restore_request("backup"):
            raise OperationError("backup_operation_in_progress", kind=ErrorKind.BUSY)

        assert (refused.value.status_code, refused.value.detail) == (
            409,
            "backup_operation_in_progress",
        )

    def test_any_other_refusal_keeps_its_kind(self) -> None:
        with pytest.raises(OperationError) as refused, restore_request("backup"):
            raise OperationError("no_space", kind=ErrorKind.CAPACITY)

        assert (refused.value.code, refused.value.kind) == (
            "no_space",
            ErrorKind.CAPACITY,
        )

    def test_lets_the_next_restore_in_after_a_refusal(self) -> None:
        with pytest.raises(OperationError), restore_request("backup"):
            raise OperationError("no_space", kind=ErrorKind.CAPACITY)

        assert backup_maintenance.backup_operation_lock.acquire(blocking=False)
        backup_maintenance.backup_operation_lock.release()
