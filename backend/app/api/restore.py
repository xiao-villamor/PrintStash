"""Shared admission and HTTP outcomes for archive and snapshot restores."""

from collections.abc import Generator
from contextlib import contextmanager

from fastapi import HTTPException, status

import app.modules.backups.backup.contracts as backup_contracts
import app.runtime.maintenance as backup_maintenance
from app.core.errors import OperationError
from app.core.logging import get_logger
from app.modules.backups.backup_catalogue import BackupIdentityConflictError
from app.modules.backups.rustic.cli import RusticError

logger = get_logger(__name__)


@contextmanager
def restore_request(
    backup_id: str, *, missing: str = "backup_not_found"
) -> Generator[None]:
    if not backup_maintenance.backup_operation_lock.acquire(blocking=False):
        raise HTTPException(409, detail="backup_operation_in_progress")
    try:
        yield
    except backup_contracts.DatabaseBackupNotSupportedError as exc:
        raise HTTPException(
            status_code=status.HTTP_501_NOT_IMPLEMENTED,
            detail=str(exc),
        ) from exc
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=missing) from exc
    except backup_maintenance.RestoreConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except backup_contracts.BackupOwnershipError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="backup_storage_ownership_unverified",
        ) from exc
    except BackupIdentityConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except OperationError as exc:
        if exc.code == "backup_operation_in_progress":
            raise HTTPException(409, detail=exc.code) from exc
        raise
    except RusticError:
        raise
    except Exception as exc:
        logger.exception("restore %s failed", backup_id)
        raise HTTPException(status_code=500, detail="backup_restore_failed") from exc
    finally:
        backup_maintenance.backup_operation_lock.release()
