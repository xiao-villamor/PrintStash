# Library Sources And NAS Setup

PrintStash 0.13 can index files without copying them into managed Vault storage.
A library source can be:

- a folder mounted into the API container
- an S3 or S3-compatible bucket prefix
- a WebDAV collection, including Nextcloud
- an SFTP directory with a pinned SSH host key
- a Google Drive folder (beta)

The source remains authoritative. PrintStash stores catalog rows, metadata and
thumbnails, but never deletes source bytes. Every source is read-only by
default: adding and scanning one writes nothing into it, so a mounted folder can
be bound `:ro`. A mounted source can optionally switch on create-only
write-back; S3, WebDAV, SFTP and Google Drive sources are always read-only.

This is separate from the **Storage provider** setting. A Storage provider holds
bytes PrintStash owns. A Library source indexes bytes you own elsewhere. The
same remote connection can be enabled for Library sources, backup replicas, or
both. Library bytes remain externally owned and read-only even when the profile
also stores PrintStash-owned backup archives under its reserved backup folder.

## Choose A Connection Method

| Method | Best fit | Discovery | Writes from PrintStash | Safety boundary |
| --- | --- | --- | --- | --- |
| Mounted folder | PrintStash runs on the NAS or a stable SMB/NFS mount is already available to Docker | Scheduled scan; local filesystems may also use events | Off by default; optional create-only write-back | Descriptor-pinned reads; a root identity marker only with write-back |
| S3 | Object storage and NAS services with an S3-compatible API | OpenDAL continuation-token pages | Disabled | Stable object metadata around each read |
| WebDAV | Nextcloud or another standards-compliant WebDAV server | Bounded one-directory pages with a durable traversal cursor | Disabled | Read-only adapter and before/after object checks |
| SFTP | NAS or server with SSH File Transfer Protocol | Bounded one-directory pages with a durable traversal cursor | Disabled | Required pinned host key and read-only adapter |
| Google Drive | A dedicated folder in a Google account | OpenDAL paged discovery | Disabled | Read-only adapter and before/after object checks; beta |

Use a mounted folder when PrintStash and the files share a host or when the NAS
mount is already monitored by the operator. Use a direct remote profile when a
host mount is undesirable or unavailable.

## Read-Only Sources And Write-Back

A new mounted source is read-only. PrintStash only reads the folder: it creates
no marker, cache or temporary file there, so the bind can be `:ro`. New G-code
revisions and files added to a Model indexed from a read-only source, mounted or
remote, are saved in the vault, and the revision dialog says so ("The vault,
because "NAS" is read-only"). The upload dialog's **Store in** list offers only
mounted sources whose write-back is on.

Switch **Write-back** on for a mounted source in **Settings > Library sources**
when new files should be created inside its folder. PrintStash asks you to
confirm the exact path, then writes the root identity marker
`.printstash-external-root.json` into it, so the mount must be writable at that
moment and stay writable for later uploads. With write-back on:

- new revisions and files of its Models are created inside the folder; existing
  files are never overwritten
- every scan, upload and watcher start checks the marker, so a different share
  mounted at the same path is refused instead of indexed

Switching write-back off makes the source read-only again. It leaves the marker
in place and writes nothing. Changing a source's folder switches write-back off.

Upgrading from an earlier release keeps behaviour: a mounted source that was
already enrolled keeps write-back on, and one that was never enrolled becomes a
read-only source that scans without enrollment.

## Missing Files And Removal Approval

All source kinds share one safety model for files that stop appearing:

- A scan removes a catalog row only after a complete listing of the source, or
  of the folder an event pointed at. A missing or unreadable root, a failed
  listing, or a root replaced during the scan stops the scan without removals.
- A file that disappears from one path and appears at another with the same size
  and SHA-256 in the same scan is treated as moved: its Model, history and
  derivatives follow it instead of being removed and added again. Remote sources
  apply the same rule to objects first seen in the current discovery pass.
- If every indexed file is missing, or more are missing than
  `min(25, max(5, indexed files ÷ 100))`, the scan removes nothing and records
  the proposal as `mass_removal_blocked`. Settings shows how many indexed files
  are missing, with up to 20 of their paths.
- **Review removals** approves that exact number. PrintStash then runs a full
  scan that applies at most that many removals and stops again if more files are
  missing by then. Models left without files move to the trash; nothing in the
  source is touched. If the mount is wrong instead, fix it and scan again.
- A folder scan triggered by a filesystem event that exceeds the limit changes
  nothing and requests a full scan, which applies the same rules.

## Create A Remote Connection

1. Open **Settings > Remote storage** and create an S3, WebDAV, SFTP or Google
   Drive connection whose use includes **Library sources**. Choose **Library
   sources** for a read-only SFTP account; **Backups + libraries** also tests
   backup access. Credentials are
   encrypted in the database and never returned by the API after creation.
2. Test the connection. For a connection used by both Library sources and backup
   replicas, the test checks that the Library root can be listed and that the
   backup destination is reachable. A failed test does not change source files.
   A connection can still be saved and selected as a source. If Library listing
   succeeds but backup access fails, Library scans can still use it; change its
   use to **Library sources** unless it also needs backup access. A Library
   listing failure must be corrected before scans can use the connection.
3. Open **Settings > Library sources**, enable the feature, add a source, select
   the connection and enter an optional source path.
4. Run **Scan now**, then open and download a representative linked Artifact.

If an S3-compatible provider rejects a connection test, the warning beside the
connection distinguishes explicitly expired credentials, rejected authentication,
insufficient permissions and an invalid request signature. Renew credentials at
the provider when needed, use **Edit** to replace them, then choose **Test** again.
An authentication rejection alone does not establish that a token has expired.
Checking access does not add periodic polling or sign you out of PrintStash.

For Amazon S3, enter the real AWS region and leave the endpoint empty. For a
self-hosted S3 endpoint, enter its URL; path-style addressing is selected by
default. If the server requires virtual-host addressing, configure the profile
through the API with `addressing_style: "virtual"`. PrintStash never creates a
bucket or changes its versioning or lifecycle policy.

For Nextcloud, use the account's WebDAV endpoint and a dedicated app password.
For SFTP, pin either the exact OpenSSH known-host entry or a mounted known-hosts
file. A changed host key fails closed.

For Google Drive, create an OAuth client and provide its client ID, client
secret, and an offline refresh token for the account. Use a dedicated root
folder. PrintStash stores both secrets encrypted and never returns them through
the API. Google Drive support is beta because its OpenDAL service does not
provide the immutable delete identity required for automatic retention.

## How Users Read And Download Source Files

After a scan, linked files appear beside managed Vault files in the normal
library. Preview, download, public-share, and Open-in-slicer requests go through
PrintStash's Artifact content boundary:

- A mounted source is opened from the path visible inside the API container.
- S3, WebDAV and Google Drive sources are read through the OpenDAL adapter in
  the full API image.
- SFTP uses the same connection and Library-source abstraction, but keeps its
  hardened AsyncSSH transport so pinned host keys and exclusive creation remain
  enforceable.

PrintStash checks that the source object remains stable while it is being read,
then streams the response to the browser or slicer. It does not copy the source
file into managed Vault storage. Users may also access the original through the
NAS share or remote service when the operator has granted them access there.

Reads compare every available size, modification time, ETag and version before
and after downloading. A supplied version or conditional read is used when the
transport supports it. Changed or incomplete reads are discarded before any
Model, Artifact or thumbnail is indexed. Unknown modification times stay unknown.

These checks are snapshots, not a remote filesystem transaction. A service with
no immutable version or conditional read can change and change back between
observations. An SFTP server may expose only second-resolution modification
times. Such changes can escape immediate metadata detection; the hash policy
below provides the eventual check. Back up externally owned originals separately.

Apache OpenDAL is an implementation detail for supported remote transports. It
runs inside the full API image, not as another container, and it does not expose
a separate user-facing endpoint. The lite API image cannot activate remote
profiles.

## Archive Files In A Source

A scan skips ZIP, 7z, RAR and tar files by default. To show them, open
Settings → Library sources → Edit source and set **Archive files** to **List
archives for download**. PrintStash then scans the source again and lists each
archive under the collection of the folder that holds it. An archive in the
source root appears only to administrators.

Archives are recognised by name (`.zip`, `.7z`, `.rar`, `.tar`, `.tar.gz`,
`.tgz`, `.tar.bz2`, `.tar.xz`). When listing, PrintStash records the name, size
and modification time only. It does not open, hash or copy an archive.

A download streams the archive from the source. It is refused when the file
has gone or its size or modification time no longer matches the last scan; scan
the source again to refresh the listing. Setting the option back to **Leave
archives out** removes the listing immediately.

### Indexing The Models Inside Archives

Set **Archive files** to **Index models inside archives** to index the models
in each archive as well, on mounted and remote sources alike. The archive is
also listed for download. Each model becomes a linked Artifact where it lies:
the archive and the folders inside it become collections, so
`Kits/robot.zip/parts/arm.stl` is filed under `Kits › robot.zip › parts`.

- PrintStash reads the archive in place. Model files are hashed as they stream
  past and never written anywhere. Only an archive inside it is copied, into a
  temporary scratch folder, because ZIP, 7z and RAR need a seekable file.
  Nothing is extracted into the source, which can stay a `:ro` mount.
- Archives inside archives are opened up to `VAULT_MAX_ARCHIVE_LAYERS` layers
  (3 by default, the archive in the source being the first). Each layer is
  checked against the same limits as an archive import (entries, size,
  path length and depth, compression ratio), per archive and across all the
  layers of one archive together.
- A part that cannot be read is skipped with its reason, and its siblings are
  still indexed: a password-protected archive or entry, a damaged archive, one
  nested too deep, one over a limit, an unsupported format, or a RAR when the
  server has no RAR extractor. The last scan's summary in Settings counts the
  skipped parts by reason and lists up to 20 of them.
- An archive is read again only when its size or modification time (and, on a
  remote source, its ETag) changed. Its models keep their Artifact ids; a
  changed archive adds, updates and removes only the models that changed.
- A deleted archive, or one that became unreadable as a whole (for example
  now encrypted), loses its models like deleted files. It counts as **one**
  missing file for the mass-removal guard, however many models it held. A
  temporary read error keeps its models until a later scan reads it.
- A moved or renamed archive is recognised by its contents, and its models
  keep their Artifacts, history and collection placement. A moved plain file
  is followed the same way.
- Opening or downloading such a model extracts only that model, along its
  chain of archives, to a temporary file that is verified against the indexed
  size and SHA-256 and then deleted. It is refused when the archive changed or
  vanished since the last scan.
- New revisions of a Model indexed from an archive are saved to the vault,
  even with write-back on.
- On a remote source each changed archive is downloaded once per scan to be
  read; an archive larger than a scan slice (2 GiB) is skipped as too large.

Switching back to **List archives for download** or **Leave archives out**
removes the indexed models on the next scan.

## Network And Scan Budgets

Remote discovery is intentionally conservative:

- one remote scan runs per API process
- a page contains at most 1,000 source entries
- one scan slice reads at most 2 GiB and checks its 15-minute wall-clock budget
  between objects
- remote content is paced to 8 MiB/s
- WebDAV and SFTP metadata work is paced to 4 operations/s
- a provider error applies a 24-hour backoff; reaching the normal time budget
  pauses without that penalty
- cursors and observed keys are durable, so a restart resumes the epoch
- absence is applied only after a complete epoch
- an empty source or a removal set larger than the safety threshold is reported
  as `mass_removal_blocked`, changes no catalog rows and waits for the removal
  approval described above
- a changed size, modification time, ETag or version triggers revalidation on
  the next scan, including equal-size replacements
- sources without a usable modification time, ETag or non-null version are
  downloaded and hashed on every scan
- sources whose supplied markers remain unchanged are still downloaded and
  hashed at least once every seven days

These limits cap PrintStash traffic. They do not cap traffic generated by a NAS
mount implementation, filesystem cache, antivirus scanner or another client.

## Trash, Restore, And Rediscovery

Trashing a linked Artifact creates a discovery tombstone. If its source object
still exists, later scans skip it instead of immediately importing it again.
Restoring an ordinary Artifact clears its tombstone. A restored experimental
Revision keeps its name reserved to prevent a duplicate import. If another
Revision already owns the path, restore leaves the earlier one in Trash.

To allow a fresh catalog entry, an administrator can call
`POST /api/v1/libraries/{library_id}/rediscover` with the relative `source_key`.
A live slice or pending publication keeps its name. If the Model has been
permanently removed, rediscovery can release the name. The next scan still
requires manual review for [experimental G-code](slicers.md#slice-in-printstash)
that matches a trial from this library.

Permanent catalog deletion still never deletes the source object. Back up the
source independently because PrintStash full backups contain managed Vault
objects, not linked source bytes.

## Mounted Source Template

Mount the NAS share on the Docker host, then bind the stable host path into only
the `printstash` service (`api` in `docker-compose.advanced.yml`):

```yaml
services:
  printstash:
    volumes:
      - /mnt/printstash-library:/mnt/library:ro
```

Enter `/mnt/library` in PrintStash. A read-only bind is enough: the source is
added and scanned without writing into it. Use `:rw` only for a source whose
write-back you will switch on. Before adding it, verify the mapping from inside
the running API:

```bash
docker compose exec printstash sh -c 'test -r /mnt/library && find /mnt/library -maxdepth 1 -type f | head'
```

If a source with write-back on reports **Write-back needs enrollment** or **Root
proof unavailable**, make the mount writable and use **Review and enroll**, or
switch write-back off to keep indexing it read-only.

Do not map a library source over `/data/files`, `/data/thumbs`, `/data/backups`,
the database, staging, or another source. PrintStash rejects known overlaps.

## Platform Recipes

These recipes describe the platform interface, not appliance certification.

### Unraid

Create or choose a dedicated user share, then add a container volume mapping:

```text
Host path:      /mnt/user/3d-library
Container path: /mnt/library
Access:         Read Only (Read/Write only for write-back)
```

Use `/mnt/library` in PrintStash. Confirm
the mapping again after stopping and starting the array. User shares are
FUSE-backed, so rely on scheduled scans and the runtime-probed storage tier
rather than assuming local filesystem behavior.

### Synology DSM

In Container Manager, add the DSM shared folder as a volume and map it to
`/mnt/library` with read-only permission; allow writes only for write-back.
If PrintStash runs on another host, enable SMB or NFS in DSM, mount the share on
that host, then use the mounted source template above. Verify the selected DSM
account can read all subfolders.

### TrueNAS SCALE

Create a dedicated dataset. In the PrintStash custom app, add a **Host Path**
storage item, select that dataset, set the container mount path to
`/mnt/library`, enable the ACL entries required by the container user and select
**Read Only** unless write-back is needed. Snapshot and back up the dataset
outside PrintStash.

### OpenMediaVault

Create a Shared Folder in the OMV UI and resolve its absolute filesystem path.
It normally resembles `/srv/dev-disk-by-uuid-.../3d-library`. Add that path as a
bind mount in the Compose definition and use `/mnt/library` inside PrintStash.
Do not move the Shared Folder to another device without reviewing the bind; a
source with write-back on must be enrolled again afterwards.

### QNAP QTS And QuTS Hero

In Container Station, add a host volume for a dedicated shared folder, normally
under `/share/<SHARE_NAME>`, map it to `/mnt/library`, and select read-only
access unless write-back is needed.
The actual host path and Container Station availability vary by model; verify
both in the QNAP UI instead of copying a path from another NAS.

### CasaOS And ZimaOS

Edit/import the PrintStash Docker Compose definition with an explicit bind,
for example `/DATA/3D:/mnt/library:ro` (`:rw` only for write-back). For a remote
SMB/NFS share, mount it on the host first and bind the resulting path. After CasaOS
recreates or updates the app, inspect the effective Compose and re-run the
in-container visibility check. Do not assume that a named Docker volume carrying
CIFS options will be preserved by every CasaOS release.

### Proxmox VE

The preferred layout is a small VM running Docker. Attach or mount NFS/CIFS in
that VM, then bind the resulting path into PrintStash. Proxmox-managed NFS/CIFS
storage normally appears under `/mnt/pve/<STORAGE_ID>` on the PVE host, but do
not expose that host path to an unprivileged LXC until UID/GID mapping, mount
propagation and backup scope are understood. In either layout, make the mount a
startup dependency so PrintStash cannot start against an empty placeholder.

## Validation Checklist

Run this on disposable fixtures before pointing a new source at irreplaceable
files:

1. Add files in nested directories, including Unicode names, and complete a scan.
2. Download each supported type and compare SHA-256 with the source.
3. Replace one file with different content but the same name and size; force its
   verification age in a test environment or wait for the seven-day sweep.
4. Interrupt the network during a multi-page scan. Confirm no unseen catalog
   rows are moved to trash and that the cursor resumes later.
5. Present an empty or wrong mount. Confirm the scan stops without catalog
   removals and reports the missing files for approval.
6. Move a file to another subfolder and scan. Confirm its Model keeps its
   history instead of being trashed and re-added.
7. Trash a linked Artifact while leaving source bytes in place. Confirm the
   next scan does not re-import it; restore and confirm discovery resumes.
8. Confirm the source bytes and their external backup are unchanged after Trash
   and GC operations.

Record the appliance model, OS/firmware, filesystem, protocol, auth mode and
result in the validation log before describing that combination as appliance-
validated.
