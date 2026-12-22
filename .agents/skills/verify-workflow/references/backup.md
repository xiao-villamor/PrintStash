# Recover from a loss

The user takes a backup, deletes a Model forever, adds another one and restores.
[The workflow](../../../../frontend/tests/e2e-real/workflows/backup.spec.ts) requires the
lost Model back with the same bytes, and the later one gone, because a restore replaces the
whole installation.

A restore ends every session. That the user must sign in again is
[correct](../../../../docs/disaster-recovery.md#everyone-signs-in-again).

This loses one Model and keeps the server. Losing the whole server, its encryption key
included, is another question. The
[journey between installations](../../../../frontend/tests/e2e-real/installations/restore.spec.ts)
starts there.

## Locate

APP-MAP: [Settings and vault operations](../../../../APP-MAP.md#settings-and-vault-operations),
rows "Backup" and "Trash".

| Layer | Code |
| --- | --- |
| Browser | [`useBackupCommand`](../../../../frontend/src/lib/queries/settings-backup-commands.ts) |
| Route | [`create_backup`, `restore_backup`](../../../../backend/app/api/v1/backup.py) |
| Backup Job | [`_archive`](../../../../backend/app/modules/backups/jobs.py) |
| Restore | [`restore_backup`](../../../../backend/app/modules/backups/backup/restore.py), with the files in [restore_blobs.py](../../../../backend/app/modules/backups/backup/restore_blobs.py) |
| The loss | [`hard_delete_model`](../../../../backend/app/modules/library/trash.py) |

## Healthy

| Where | Value |
| --- | --- |
| Screenshot `04` | Trash without the Model |
| Screenshot `05` | The sign-in form |
| Screenshot `06` | The card of `kept-…` and none of `later-…` |
| `facts` → `archive` | Its `sha256` equals `archive_sha256` in `backup` |
| `facts` → `models after the loss` | `later-…` and not `kept-…` |
| `facts` → `models after the restore` | `kept-…` and not `later-…` |
| `facts` → `restored file` | `expected` and `found` are equal |

`problems` has some requests with status 401, all `recovered`: the page asked for them
between the end of its session and the sign-in.

## Not healthy

| Sign | Look at |
| --- | --- |
| The backup step fails | The `backups.create` Job in `library` → `jobs`, then `_archive` |
| The restore step fails | The `/restore` request in `problems`. A 409 names its reason in `notices`, such as `restore_destination_changed` from [restore_blobs.py](../../../../backend/app/modules/backups/backup/restore_blobs.py). A 500 has its cause in the backend log, whose path `diagnose` prints. |
| The Model is back but its file is missing or different | [restore_blobs.py](../../../../backend/app/modules/backups/backup/restore_blobs.py) |
| `later-…` is still there | [snapshot.py](../../../../backend/app/modules/backups/backup/snapshot.py): the database was not replaced |
| Nobody can sign in afterwards | [restored_access.py](../../../../backend/app/modules/identity/restored_access.py) |

A move to a second installation is another promise, with
[its own tests](../../../../frontend/tests/e2e-real/installations/restore.spec.ts).

## Prove

```bash
cd backend && ./scripts/test.sh fast tests/e2e/test_backup.py::TestBackupRestore::test_backup_wipe_restore_round_trips_through_the_real_api -q -n 0
```
