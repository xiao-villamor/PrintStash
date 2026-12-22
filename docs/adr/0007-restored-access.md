# Never restore access that had been taken away

A backup holds the sessions, keys and links of the day it was taken. Someone may have signed out, revoked a key or closed a share since. Nothing in the archive shows it, so a plain restore would let a stolen session or a deleted key work again.

[close_restored_access](../../backend/app/modules/backups/backup/restore_access.py) changes the staged database before it replaces the live one, next to the step that holds the print queue. A restore that stops before the swap discards the staged copy and signs nobody out. A restore that resumes stages the archive again and applies the same rules.

## Sessions end

Every account moves to one new session generation. Adding one to the restored value is not enough: a session issued after the backup may already carry that number. Signing out counts up from zero, so [the new generation](../../backend/app/modules/identity/restored_access.py) comes from a random range far above any count an account can reach. It leaves room to keep counting within a PostgreSQL integer. Refresh tokens do not check the generation and are revoked one by one. An open WebSocket [confirms its session again](0006-live-connection-access.md) every two seconds, so the new generation closes it without a separate notice.

Codes and tickets that live for minutes are deleted: WebSocket tickets, browser pairing codes, provider sign-ins, and MCP consents and codes. Slicer download links carry no account, so they are tied to the [Library epoch](../../backend/app/modules/identity/auth.py), which every restore renews.

## Credentials handed to other systems need a witness

An API key, a paired browser, a share link or an MCP grant sits in somebody else's configuration. We compared three rules:

- Keep them all. A revoked key works again.
- Revoke them all. Every slicer, dashboard and assistant stops, including after restoring this morning's backup.
- Keep those that still worked in the database being replaced. That database is readable until the swap, and the restore fence stops it from changing.

We chose the third. The digest must exist there unrevoked, and its owner must be active or its Model outside the trash. MCP tokens rotate, so a grant is matched by its stable identifier and keeps the tokens its assistant holds now.

A new installation has no record of these credentials, so none survives. It cannot tell a live key from a revoked one, and issuing a key again costs less than reviving a stolen one.

## What a restore still brings back

Accounts, passwords, roles and grants return as they were in the backup. That is what restoring means, and undoing part of it would leave a state that never existed. An account disabled after the backup is therefore active again with its old password. The [runbook](../disaster-recovery.md#everyone-signs-in-again) tells the operator to review it.

The audit row `restore.access_closed` holds counts, never a credential. It is written with the changes it describes.

[Restored access tests](../../backend/tests/integration/modules/backups/backup/test_restore_access.py) cover each credential, an interrupted restore, a rollback and an older archive. The [public API test](../../backend/tests/e2e/test_restored_access.py) follows one restore from start to finish.
