"""The recovery proof a Vault migration requires from the owner of backups."""

from datetime import datetime
from typing import Protocol


class MigrationBackupVerifier(Protocol):
    """Prove one archive can recover the active Vault, or raise ``ValueError``.

    The proof is a ``MigrationBackupSummary`` payload. ``created_after`` demands
    an archive newer than the activation, and ``expected_digest`` the very
    archive an earlier proof named. Verification must not write.
    """

    def __call__(
        self,
        backup_id: str,
        source_ref: str | None,
        *,
        created_after: datetime | None = None,
        expected_digest: str | None = None,
    ) -> dict[str, object]: ...
