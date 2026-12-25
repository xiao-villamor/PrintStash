"""One restore, or one start after it, in a process that can really die.

The vault belongs to the parent. ``restore`` runs until the numbered durable step
and leaves through ``os._exit``: no handler, ``finally`` block or buffered write
runs. ``start`` does what the application does before it serves, and retries the
restore if that start holds maintenance.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

from app.core.config import settings
from app.modules.backups.backup import restore
from app.runtime import maintenance
from tests.integration._backup_harness import BackupEnv
from tests.integration._restore_interruption import (
    ANALYTICS,
    DurableSteps,
    RestorableVault,
)
from tests.paths import BACKEND_DIR

DIED = 71


def die_restoring(vault: RestorableVault, step: int) -> int:
    """Restore in a child that dies before this step. Returns its exit status."""
    vault.disconnect()
    return _run(vault.env, "restore", vault.backup_id, str(step)).returncode


def start(vault: RestorableVault) -> bool:
    """Start in a child. Says whether that start had to finish the restore."""
    vault.disconnect()
    return _start_in_child(vault.env, vault.backup_id)


def first_start(env: BackupEnv) -> None:
    """Start in a child on a vault that has no restore to finish."""
    assert not _start_in_child(env, "")


def _start_in_child(env: BackupEnv, backup_id: str) -> bool:
    done = _run(env, "start", backup_id)
    assert done.returncode == 0, done.stderr
    answer = json.loads(done.stdout.splitlines()[-1])
    assert answer["open"]
    return answer["held"]


def _run(env: BackupEnv, *arguments: str) -> subprocess.CompletedProcess[str]:
    root = env.root
    environment = {
        **os.environ,
        "VAULT_DATA_ROOT": str(root),
        "VAULT_DB_URL": f"sqlite:///{env.db_file}",
        "VAULT_DATA_DIR": str(env.data_dir),
        "VAULT_THUMB_DIR": str(root / "thumbs"),
        "VAULT_BACKUP_DIR": str(env.backup_dir),
        "VAULT_STAGING_DIR": str(root / "staging"),
        "VAULT_ARTIFACT_CACHE_ROOT": str(root.with_name(f"{root.name}-cache")),
        "VAULT_STORAGE_IDENTITY": settings.storage_identity,
        "VAULT_SECRETS_KEY": "printstash-test-secrets-key",
        "VAULT_ANALYTICS_URL": f"duckdb:///{ANALYTICS}",
    }
    return subprocess.run(
        [
            sys.executable,
            "-m",
            "tests.fakes.restore_process",
            str(root),
            *arguments,
        ],
        cwd=BACKEND_DIR,
        env=environment,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )


def _restore(root: Path, backup_id: str, step: int) -> None:
    from app.modules.storage.storage_backend.local import LocalStorageBackend
    from app.modules.storage.storage_backend.runtime import bind_backend

    bind_backend(LocalStorageBackend())
    steps = DurableSteps(root, die_before=step, die=lambda: os._exit(DIED))
    with steps.watch():
        restore.restore_backup(backup_id)


def _start(backup_id: str) -> None:
    from app.bootstrap.lifecycle import prepare_process

    held = prepare_process(owner=True).restore_maintenance
    if held:
        restore.restore_backup(backup_id)
    print(json.dumps({"held": held, "open": not maintenance.restore_in_progress()}))


if __name__ == "__main__":
    restore._RESTORE_GRACE_PERIOD_S = 0
    _root, _action, _backup_id, *_step = sys.argv[1:]
    if _action == "restore":
        _restore(Path(_root), _backup_id, int(_step[0]))
    else:
        _start(_backup_id)
