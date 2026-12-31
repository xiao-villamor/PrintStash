# Disaster Recovery Runbook

Use this when a self-hosted PrintStash install needs to be restored after a bad
upgrade, disk problem, or accidental data loss.

## What A Backup Contains

A PrintStash backup archive contains:

- the SQLite database or a portable SQLite-format snapshot of PostgreSQL data
- stored model/G-code files
- thumbnails
- a manifest with backup id, timestamp, and app version

It does **not** contain the encryption key. Passwords and API keys you saved for
printers, storage and other services are in the archive, encrypted, and only that
key opens them. PrintStash creates it as `db/.printstash-secrets-key` in its data
folder, which is `/data` in the container, unless you set `VAULT_SECRETS_KEY` or
`VAULT_SECRETS_KEY_FILE`. Keep a copy of the file or of the value away from the
server, and apart from the archives: whoever holds both can read every saved
credential. For example:

```bash
docker compose cp printstash:/data/db/.printstash-secrets-key ./printstash-secrets-key
```

If you lose the key, your files and library data still come back. See
[Restoring Without The Encryption Key](#restoring-without-the-encryption-key).

Backup archives are built once, then published to each selected destination.
Legacy S3/R2 settings remain readable for upgrades but are no longer configured
in the UI. Reusable remote connections can receive independent replicas on S3,
WebDAV, SFTP or Google Drive. A failed destination does not discard successful
copies or prevent another selected destination from receiving the archive.

Under **Settings → Backups**, administrators can enable one automatic backup per
UTC day, choose its time in their own time zone, and independently select each
remote connection for manual and automatic replicas. Automatic backups are
disabled by default. The local destination is independently selectable for each
mode. At least one
destination must be selected; remote-only backups do not retain a local archive.

Connections can be edited under **Settings → Remote storage**. Blank stored
credentials are retained; entering a replacement changes only that credential.
Changing the endpoint, account, bucket or folder is blocked while a Library
source, owned backup or saved backup result depends on the target. Create a
separate connection for another location. Google Drive account credentials
cannot be replaced while dependencies exist because account identity is not yet
verifiable.

Add those connections under **Settings → Remote storage** and allow **Backup
replicas** (or both uses). Create, upload, retain, and restore archives under
**Settings → Backups**. Backup archives use the reserved
`printstash-backups` folder; do not select that path as a Library source. Remote
restores are accepted only when the saved ownership receipt, provider profile,
object identity, size, and SHA-256 still agree. Google Drive is beta: restore is
hash-verified, but automatic retention is disabled because the provider cannot
offer the immutable delete identity PrintStash requires.

The built-in create/restore flow supports file-backed SQLite and PostgreSQL.
For PostgreSQL, PrintStash exports the database to a portable SQLite-format
snapshot inside the backup archive and restores that snapshot into PostgreSQL;
`pg_dump` is optional for operator-managed snapshots, not required by the built-in
flow. Query `GET /api/v1/backups/capabilities/database` to confirm create and
restore support for the configured database. A database backup includes
PrintStash-managed files and thumbnails in the same archive, but configured
storage and its destination still determine where that archive is retained.
Library-source originals indexed in place are not owned or included, so back up
the source separately.

Automatic backups are opt-in and off by default. When enabled, the daily
schedule claims at most one backup attempt per UTC day and uses the same backup
Job path for SQLite and PostgreSQL.

## Incremental backups

In **Settings → Backups → Incremental backups**, a snapshot gives you a complete
recovery point. Rustic encrypts the data and reuses chunks already in the
repository. Keep the whole repository together. A single missing pack can
damage several dates.

### Protect the first snapshot

1. Use the full image with a local Vault. Choose a [separate disk](deployment.md#data-and-host-folders)
   or a [backup-capable S3 connection](storage-providers.md). Reserve room on
   the server for a temporary copy of all managed files and the database, even
   when only a few files have changed.
2. Select **Create repository** and give PrintStash an empty, dedicated folder.
   Save the generated password off the server before confirming. Also record
   the repository ID, folder, original Vault paths and any S3 endpoint,
   bucket, prefix and credentials. Keep your PrintStash secrets key separately.
   You need the repository password to open the backup and the secrets key
   to recover saved credentials. A lost repository password can lock you out.
3. Choose **Create snapshot**, then **Check this snapshot**. A completed
   upload records publication. Checking a snapshot also downloads and validates
   its contents. **Check all data** checks the repository's packs.
4. To keep another copy, add a second location after the first snapshot
   succeeds. It starts with the latest snapshot and follows future ones.
   A failed copy leaves the primary intact. **Retry copy** uses the original
   source snapshot. Keep separate recovery details for each location.
5. Turn on daily snapshots if desired. Set the time in UTC. Scheduled
   repositories also get a periodic data check. The archive schedule is
   independent. If you enable both, allow time for two reads of the Vault.

### Recover on a replacement server

1. Stop other writers. Install the full image, recreate the original Vault
   paths and mount the repository disk. For S3, recreate the connection with
   the same endpoint, bucket and prefix. Restore the secrets key before
   startup if you have it. Set up an administrator on the replacement server.
2. Select **Open existing**, enter the folder and recovery password, then
   compare the repository ID with your records. Opening starts in read-only
   mode. For a surviving replica, open it directly as its own repository.
3. Select the desired date and **Prepare restore**. PrintStash verifies the
   database, manifest and files before offering restore. Leave space for
   both the downloaded archive and the restored files. You can also download
   a standalone archive. A prepared export expires after 24 hours.
4. Confirm the date and replacement of your current installation. If
   interrupted, leave the backup directory in place and restart PrintStash.
   Sign in as an administrator, go to **Settings → Backups** and confirm
   the pending restore again. If its prepared archive is damaged, preserve
   the backup directory and restore journal. Keep the affected installation
   offline and recover from the intact repository on a clean server. Follow
   the [restore checks](#everyone-signs-in-again).
5. Sign back in and inspect the restored files. Repository writes and schedules
   are paused. For a locked repository, choose **Enter password** to keep
   its identity and replica links. Disconnecting it loses its cleanup history.
   Reconnect any missing repositories and select **Look for
   snapshots** to find dates newer than the restored database. Only allow
   writes after confirming the ID and exclusive ownership.

### Reclaim space

PrintStash never deletes snapshots automatically. First check a recent
snapshot you intend to keep. Review the daily, weekly and monthly counts
and each proposed date. The newest scheduled point in each selected period
is kept. Manual snapshots, unknown publications, active recovery exports and
sources needed for a pending copy are protected. Only the installation that
created the repository can authorize cleanup. Opening it on another server
does not transfer that authority.

An administrator must confirm each removal within 15 minutes. A changed
inventory requires another preview. Removing dates does not immediately free
shared data. After at least 24 hours, preview again and confirm pruning
separately. The preview shows stored data and the upper bound on data
already marked for deletion. Rustic decides which additional packs to mark
during the run. After another 24 hours, review and confirm a second cleanup
to reclaim eligible space.
Never run another writer or a separate pruning tool against this repository.

Making a repository read only stops new writes. Disconnecting leaves its
files intact and removes the saved password from the active configuration.
Before downgrading, stop scheduled writes, let Jobs and pending restores
finish and verify a compatible standalone archive. Keep the entire repository,
passwords, secrets key and original paths.

## Run History And Exact Replica Retry

**Settings → Backups → Run history** shows each run as running, completed, partial or failed.
Completed means every selected destination committed its publication, including
any connection that was invalid when the run began. A publication timestamp is
not a verification timestamp: last verified success advances only after the
exact archive passes digest and compatibility checks. Operational health reports
the latest outcome and last verified time.

Verification reads the archive to its last byte. A backup whose bytes no longer
match the digest recorded when PrintStash took ownership of it fails with
`backup_digest_mismatch`, even if the changed archive is well formed. Restore
another copy, or create a new backup. An archive that cannot be read answers 503
`backup_source_unavailable`: check the disk or mount and verify again. The Vault
audit reports each damaged copy and goes on to the next one.

New backups also record the size and digest of the database inside the archive. A
copy moved to another installation has no receipt there, and this is what detects
a replaced database. Backups from earlier releases lack that record and stay
valid, so keep their original receipt when you can.

For a failed destination, **Retry** reads a live surviving owned copy, verifies
its exact digest, and sends that same archive to the original saved target. It
does not build a fresh backup or substitute a cached restore download. Edited,
removed or unavailable targets cannot redirect a retry. If no verified copy
survives, create a new backup. Google Drive retries remain unavailable until the
authenticated account has a verifiable target identity; existing archives remain
listable and recoverable.

After an interruption, run history exposes the unfinished result. Retrying first
reconciles the exact publication ownership record; a write committed before the
response was lost can be recovered without a second publication. Retry attempts
retain their outcome and the result supplying their verified bytes.

Administrator APIs are `GET /api/v1/backups/runs`,
`GET /api/v1/backups/runs/{run_id}` and
`POST /api/v1/backups/runs/destinations/{result_id}/retry`.
Creating a backup and retrying a destination both answer HTTP 202 with a
`job_id`; follow it at `GET /api/v1/jobs/{job_id}`. A completed create Job's
result is the backup, with `run_id`, `outcome` and `destination_results`; a
completed retry Job's result is the destination as it now stands. A refused or
failed retry ends its Job failed with the reason, and a second retry of the same
destination while one is queued or running answers 409
`backup_retry_in_progress`. An interrupted Job's next attempt settles the run it
left open.

## Backup Deletions Stopped By An Earlier Release

Releases 0.15.0 to 0.17.1 could stop the deletion of a remote backup copy by
checking it against the Vault's own storage. The copy stays in the bucket but is
no longer listed as an owned backup. Upgrading prevents new cases but never
resumes the old ones by itself.

1. Upgrade, then create a backup and verify it.
2. Connect the destination that holds the copy, with the endpoint, region,
   bucket and folder it had when the backup was deleted. A remote
   connection that was removed and created again is a different destination, even
   with the same settings. Rotated credentials are fine.
3. Open **Settings → Maintenance** and select **Run quick check**. Each stopped
   deletion is listed as **Backup deletion was stopped by mistake** with its
   archive name, destination, location, version ID and the date the deletion was
   requested. The check reads only the database for these entries.
4. Select **Delete backup version** on one entry, compare those details in the
   dialog and confirm. PrintStash checks the retired ownership record, the
   provider, the location and the exact version before it contacts the
   destination, then deletes that version. Other versions with the same name
   stay. There is no bulk action.

PrintStash keeps the version while another backup in this installation may use
it, even through a different connection. It cannot see other installations: if
one shares the bucket and uses that version, it loses it too.

| Result | What it means |
| --- | --- |
| Repair completed | The destination accepted the deletion, or that version was already gone. |
| `backup_deletion_pending` | The destination did not confirm. The hourly cleanup retries the same version. Repeating **Delete backup version** does not contact the destination early. |
| `backup_deletion_target_unavailable` | The destination is missing, disabled or different. Nothing was deleted. Restore its settings and repeat step 4. |
| No **Delete backup version** button, or `backup_deletion_evidence_missing` | The version cannot be proven, or another backup may still use it. PrintStash keeps the copy. |

PrintStash never deletes a copy it cannot prove. Before removing one with your
provider's own tools, find it by the location and version ID in the entry and
compare them with the backups you want to keep. The date in the entry is when
the deletion was requested, not when the copy was uploaded. Do not edit the
`storage_delete_intents` table: a blocked row can also be a genuine refusal.

## Create A Backup Before Risky Work

Via API:

```bash
curl -X POST \
  -H "Authorization: Bearer <admin-token>" \
  http://localhost:8000/api/v1/backups
```

Via UI: open **Settings → Backups**, then create a backup before upgrading.

Automatic GC approval has a stricter requirement than an ordinary recovery
backup. Its witness must be no more than 24 hours old, fully verified,
application-compatible, stored on S3, and use a provider identity different
from active Vault storage. A second prefix on the same provider is not
independent. See [Storage Data Safety](./storage-data-safety.md).

## Restore From A Backup

1. Stop slicer hooks and any automation that uploads files.
2. Stop the frontend/API containers.
3. Keep a copy of the current broken volume or data directory if disk space
   allows.
4. Start only the API container with the same storage settings used by the
   backup. A backup records the full location of every file, so another
   installation must keep its files at the same path, or in the same bucket and
   prefix. PrintStash refuses any other backup and changes nothing.
5. If more than one backup location has the same backup id, first list exact
   sources and choose the intended opaque `source_ref` after checking its
   namespace, key, size, digest, and provider identity:

```bash
curl \
  -H "Authorization: Bearer <admin-token>" \
  http://localhost:8000/api/v1/backups/sources
```

   Older validated local, legacy S3, or OpenDAL archives that are not yet owned
   remain untouched until an administrator explicitly adopts the exact candidate
   in **Settings → Backups**. Recreate the matching connection under **Remote
   storage** first if this is a fresh installation. PrintStash re-downloads the
   archive and verifies the exact connection identity and SHA-256 before adoption.
   Never infer a source from backup id alone.

   If the archive is on another machine or provider that is not configured as a
   remote connection, download it yourself and use **Upload backup** in
   **Settings → Backups**. Uploaded archives are size-bounded and fully validated
   before they are registered or offered for restore.

6. Restore the chosen backup. Pass `source_ref` when the id is present in more
   than one location:

```bash
curl -X POST \
  -H "Authorization: Bearer <admin-token>" \
  "http://localhost:8000/api/v1/backups/<backup-id>/restore?source_ref=<opaque-source-ref>"
```

   If PrintStash stops during a restore, start it again and repeat this step
   with the same backup. A restore writes each step to a record in the backup
   folder before it takes it, so that folder needs storage that honours
   `fsync`. If a power cut can lose a confirmed write, as with some network
   shares and disk caches, PrintStash can start as if the restore had never
   begun, with the library partly restored. In that case, restore the backup
   again before you use the library. If it answers `restore_destination_exists`,
   the power cut left a file empty or damaged, and the server log names it. Move
   that file out of the library folder and repeat the restore, until no file is
   named.

   If the disk fills up during a restore, the request fails with
   `backup_restore_failed`, and PrintStash may keep refusing changes with
   `restore_in_progress` while you can still browse. Free some space and repeat
   the restore with the **same** backup; another one is refused with
   `restore_recovery_required` until that restore finishes.

   If it fails with `restore_post_swap_recovery_required`, the restored database
   is already in place and everyone is signed out. Sign in with a password from
   the backup and repeat the restore with the same backup. If it answers
   `restore_destination_changed`, a restored file is missing or was changed
   since. The server log names it: put the file from the backup back in its
   place, then repeat the restore.

7. Restart the full stack, then sign in with a password from the backup.
8. Run the smoke checks from [UPGRADE.md](../UPGRADE.md).
9. Review accounts, roles and API keys before you let other people in.
10. Review the print queue before you expect it to print.

### Everyone Signs In Again

A backup also holds the sessions and keys of the day it was taken. A restore
never makes one work again after it was signed out or revoked:

| Access | After a restore |
| --- | --- |
| Browser and API sessions, including yours | Signed out. Sign in again. |
| Pairing codes, unfinished provider sign-ins and MCP approvals, slicer download links | Cancelled. Start again. |
| API keys and paired browser extensions | Kept if they still worked just before the restore and their owner was active. Otherwise revoked. |
| MCP assistants | Kept if still connected just before the restore. Otherwise they need a new approval. |
| Public share links | Kept if they still worked just before the restore. Otherwise revoked. |

A key, extension, assistant or link added after the backup is not in it, so it
stops working too. It stays revoked if you then restore a newer backup that does
contain it, for example after choosing the wrong one first.

**On a new installation, every API key, paired extension, MCP assistant and
share link stops working.** The new database has no record of which ones you had
revoked. Create them again. If the new installation signs sessions with a
different secret, the restart in step 7 signs you out once more.

Accounts, passwords, roles and access to printers and collections come back
exactly as they were in the backup:

- An account you disabled or deleted since is active again, with its old
  password. Disable it again before you reopen the installation to others.
- A password changed since is the old one again. Change it again if you had
  replaced it because somebody else knew it.
- An administrator you demoted since is an administrator again.

Saved credentials for other services, such as cloud storage, model sites, Home
Assistant and notifications, also return as they were if the server has the
encryption key of the backup. If you had replaced one, enter the new value in
**Settings**.

The audit log records how many credentials the restore ended and kept, under
`restore.access_closed`. A restore that fails and rolls back signs nobody out.

### Restoring Without The Encryption Key

If you kept the key, put it in place before you restore: copy the file with its
original content to `db/.printstash-secrets-key` in the data folder, or set
`VAULT_SECRETS_KEY`, and restart. Every saved credential then comes back.

Without it, or on a server that has a different key, the restore still brings
back your Models, history, accounts, settings and the files the archive holds.
PrintStash makes a new signing secret for itself and removes every credential it
cannot read. When the restore ends, a dialog lists what to enter again. The same
list is in the audit log, under `restore.credentials_lost`, and in
`lost_credentials` in the answer of the restore API.

| What | After the restore |
| --- | --- |
| Printers, Spoolman | The secret is empty. Enter it again. |
| Single sign-on | If it is in the list, off until you enter the client secret again. |
| S3 backup settings from earlier releases | If they are in the list, not used until their credentials are set again, which only the API does. You can add the bucket as a remote storage connection instead. |
| Remote storage connections | The connection stays, without its credentials. Enter them again. The endpoint, bucket and folder cannot change while something uses them. Google Drive accepts the credentials of any account, and PrintStash cannot check which one it was: use the same one. |
| SFTP storage and connections that sign in with a mounted key file | Not listed. Mount the same file. If the key has a passphrase, enter it again. |
| Notification channels | Turned off, without an address. Enter it again and turn the channel on. |
| Cameras with their own address | Removed. Add them again. Built-in chamber cameras stay. |
| Energy meters | The connection and its history stay. Enter the address and the token again. |
| Model site accounts, and assistants connected over MCP | Removed. Connect them again. |
| AI services | The service and its index stay. Enter the key again if it used one. |
| Imports that needed a sign-in | Start the import again. |
| A storage move that had not finished | Cancelled. Start it again. Files it had already copied stay at the destination. |

**If your files are in S3 or other remote storage**, set up the new installation
with that same storage before you restore. PrintStash then keeps the credentials
the new installation is using. If the backup names a different endpoint, bucket,
folder or account, the restore does not send those credentials there: the storage
stays disconnected, nothing in it is changed or deleted, and the list includes
**Storage for your files**. Enter its credentials in **Settings → Storage**, with
the endpoint, region, bucket, folder and addressing it had, and restart to reach the
files again. For storage from earlier releases, keep the provider type **Amazon S3 or
compatible**. PrintStash refuses other values while the Library has files.

**If you keep secrets in environment variables**, a restore does not send them to an
address that only the backup names, whether or not this server has the key of the
backup. This covers `VAULT_OIDC_CLIENT_SECRET`, `VAULT_S3_*` and `VAULT_BACKUP_S3_*`.
When the backup names an address and does not bring a usable secret for it:

- If this server already used that address, it goes on with what it used there: the
  secret saved in PrintStash, or the one in the environment if none was saved. A
  server that restores its own backup asks for nothing.
- If the environment names that address, its secret is used.
- Otherwise the service stays disconnected and is in the list, even if its secret
  was never saved in PrintStash. Expect this once when you move to a new server with
  the address in Settings and the secret in the environment.

To connect a listed service, check the address and enter the secret in PrintStash. Or
set both the address and the secret in the environment, and restart:

| Service | Address | Secret |
| --- | --- | --- |
| Single sign-on | `VAULT_OIDC_ISSUER_URL` | `VAULT_OIDC_CLIENT_SECRET` |
| S3 storage from earlier releases | `VAULT_S3_BUCKET`, `VAULT_S3_ENDPOINT_URL` | `VAULT_S3_ACCESS_KEY`, `VAULT_S3_SECRET_KEY` |
| S3 backups from earlier releases | `VAULT_BACKUP_S3_BUCKET`, `VAULT_BACKUP_S3_ENDPOINT_URL` | `VAULT_BACKUP_S3_ACCESS_KEY`, `VAULT_BACKUP_S3_SECRET_KEY` |

The address alone does not connect a listed service. A disconnected S3 service does
not try the default Amazon credentials of the machine, such as an Amazon role. If
your server signs in to S3 with a role and the backup holds no keys, set the address
in the environment before you restore. If you already restored, set it, restart and
restore the same backup again.

Single sign-on that works without a client secret stays connected if the environment
has no secret for it either. Check its issuer before you add
`VAULT_OIDC_CLIENT_SECRET` to a restored server.

All of this applies only to a restore. If the key goes missing in any other way,
PrintStash does not start and asks for it, because the credentials can still be
recovered by putting the key back.

### The Restored Print Queue Is Held

A backup lists the jobs that were waiting when it was taken. Some may have
printed since, and a printer may hold a different plate or filament now. A
restore therefore never uploads a file or starts a print by itself:

- Every queued job comes back on hold, including batch copies and jobs that were
  already waiting for a feed. **Printers → Queue** shows why. Restarting
  PrintStash, reconnecting a printer or adding new jobs does not lift the hold.
- Check that the job has not printed yet, then choose **Release** on its row.
  Delete the jobs you no longer need. Releasing requires print access to the
  assigned printer, or an administrator when no printer is assigned. Editing a
  held job does not release it.
- A released job goes through the usual checks. If it was already waiting for a
  feed, it keeps waiting for it. A job with selected Spoolman spools also asks
  you to review its stock, because a restore voids the selection.
- A job the backup caught while claimed or uploading appears under **Recent**
  with **Print outcome unknown**. Look at the printer, then use **Resolve print
  outcome**. PrintStash sends nothing else to that printer until you do.
- A print that was running or paused comes back unchanged, and its printer stays
  reserved. PrintStash sends nothing to it until the printer reports on that
  print, reports that it is idle, or you mark the job as failed or cancelled in
  the queue. An idle report ends that job as failed.
- A print the backup caught between its start and the first report from the
  printer keeps the printer reserved even while it is idle. Look at the printer,
  then mark the job as failed or cancelled.
- Finished history comes back unchanged.

New jobs added after the restore are not held.

## If The UI/API Cannot Start

- For Docker, inspect named volumes with `docker volume ls`.
- Copy the SQLite DB and `/data/files`, `/data/thumbs`, and `/data/backups`
  volumes before experimenting.
- Restore onto a fresh Compose stack using the known-good backup archive.
- Prefer restoring a backup over manual database edits.

## If A GC Plan Is Active

- `preview` or `quarantined`: abort the plan before restore. No planned physical
  deletion has happened.
- `finalizing`: stop writers and do not delete provider objects by hand. Preserve
  the database and inspect the durable storage-delete outbox.
- `blocked`: treat the failed proof as a safety stop, not as evidence that an
  object is disposable. Preserve active storage and the exact witness backup.

A restore changes the restore-generation proof and invalidates any old GC plan.
After recovery, create a fresh preview from the restored catalog.

Library-source bytes are excluded from a PrintStash backup because PrintStash
does not own them. Restore those from the NAS/object-store backup first, verify
the source path or profile, and only then resume discovery.

## Recovery Targets

- Home installs: restore the latest known-good backup and re-upload any slicer
  exports made after that backup.
- Small farms: restore the backup, then verify each Moonraker/Klipper printer
  status page before sending new jobs.
