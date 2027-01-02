# Known Limitations

PrintStash is an early self-hosted release of a 3D printing workspace, from
model library to printer. It is useful today, but it is deliberately not trying to be a full
manufacturing platform.

This page follows development on `main`. See the [0.19.0 changelog](../CHANGELOG.md#0190)
for the current release and [GitHub Releases](https://github.com/xiao-villamor/PrintStash/releases)
for published builds.

## Printer Providers

- Moonraker/Klipper is the primary supported provider.
- Printer Status shows up to five minutes of heater readings. Moonraker
  history depends on its controller cache, which uses nominal sample timing.
  The Bambu graph starts fresh on reload. Bambu heater and fan fields vary
  by firmware, and Klipper's part-cooling fan is optional.
- Moonraker support includes live status, upload/send, optional start, remote
  file inventory sync, remote file start, pause/resume/cancel, and job history.
- A print that starts and ends at the printer while PrintStash is away holds the
  bed only if the printer keeps a history PrintStash can read. On PrusaLink, or if
  that read fails, the queue may start the next print on top of the part. See
  [waiting for the bed](provider-support.md#waiting-for-the-bed).
- A [bed label](provider-support.md#bed-label) holds the address PrintStash was
  open at when you printed it. Print it again if that address changes. Unless
  it asks for an account, whoever has the label or a photo of it can confirm that bed.
- Until a Creality CFS reconnects after a restart, the queue cannot see it and
  may start a file with several filaments.
- PrintStash does not start prints on a stock Creality printer with a CFS
  connected. The changed Creality, Flashforge and Elegoo starts and the longer
  wait for Klipper commands have not been tried on a printer.
- Moonraker manual extrusion is available for the active primary extruder
  once Klipper reports it can extrude. Hardware limits can reduce available
  travel or extrusion below PrintStash's per-command limits. Klipper's
  part-cooling control requires a configured `fan`, or a setup that names
  the printer's own fan. Operate the printer from a single application during
  manual motion.
- The Creality K2, QIDI and Rinkhals setups have not been tried on a printer.
- The reasons Elegoo and UltiMaker printers give for a stop, and finding Prusa
  printers on the network, have not been tried on a printer.
- After a power cut a Bambu print can still be recorded as two jobs, for example
  when an X1, P2 or H2 loses the print's IDs or the cut comes in the first two
  layers. A start that the printer drops without a code stays open.
- On Klipper, a print resumed after a power cut is two jobs when the firmware prints
  a generated file from zero, as QIDI does, or when its spool was verified. None of
  this has been tried on a printer.
- If PrintStash reconnects late to a resumed Klipper print whose filament counter
  started again, part of its filament is missing from the cost.
- A Bambu print that reports no remaining time is charged for the hours it stood
  still. So is one that never goes on after an outage, or that ends while PrintStash
  has no connection to the printer.
- A Bambu print cancelled on the screen while PrintStash is away can be recorded as
  failed. Failures of a Flashforge or a Raise3D are recorded with an unknown end, and
  prints read from PrusaLink have no duration.
- On an Anycubic with Rinkhals, homing, moving and the energy used at rest are not
  available.
- Sending or starting a print on an Elegoo Centauri needs room for one more
  connection. If PrintStash reports a connection error, close the Elegoo app or the
  slicer.
- A Raise3D takes no new print until you close the finished one on its screen.
- A Duet print ended by an emergency stop has no recorded result.
- PrusaLink does not say which tool or MMU slot is printing.
- If PrintStash loses a PrusaLink printer for five minutes or more and its print
  ends meanwhile, the outcome is unknown. Totals still count it as failed.
- Starting the next print on a Bambu that shows a failed one follows published
  reports and has not been tried on a printer.
- The two Elegoo Centauri Carbon setups cannot be exchanged. Add the printer again.
- The slots of a QIDI Box, Creality CFS on stock firmware, Elegoo Canvas, Happy
  Hare or ACE unit, Snapmaker U1, Flashforge station and Moonraker lanes are
  display only and have not been tried on a printer. PrintStash does not choose or
  check filament from them. The CFS Mini and the external rack are not shown.
- Telemetry history records only the active nozzle of a printer with several.
- Skipping an object needs `[exclude_object]` and a file with labelled objects.
  Bambu Lab is not supported yet.
- Sending to Creality, Flashforge, Duet, UltiMaker and Raise3D has only been
  tried with emulators. See [what has been tried](provider-support.md#what-has-been-tried).
- Moonraker's file manager defines visibility for its `config` root, including
  entries exposed through device-side links. PrintStash filters to permitted
  relative paths and existing text files, then applies Moonraker's access
  permissions. Moonraker offers no atomic compare-and-swap or existing-file-only
  upload, so a concurrent edit or removal from another client can race a save
  after the revision check. Review the readback when an upload is unconfirmed.
- Bambu LAN supports local status, upload of plain-text
  Vault G-code and sliced projects, explicit plate starts, and pause/resume/cancel controls.
- Bambu light, speed, start options, AMS 2 Pro feeds and
  [memory card files](provider-support.md#light-speed-start-options-and-memory-card)
  are implemented, not tested on a printer. A model that takes only unencrypted
  file transfers cannot receive files. PrintStash does not fall back to
  sending projects in clear text.
- A filament cannot be assigned to an AMS HT tray. Assigning normal AMS trays
  beside one has not been tried on a printer.
- A file sent to a Bambu printer and renamed on its card prints as an unknown
  external print. So does a titled project on an X or H printer when PrintStash was
  not connected as it began. P1 and A1 printers may not name the plate.
- Bambu internal memory, manual motion and measured filament consumption are not
  supported.
- A [3MF export](multipart-builds.md#export-a-set-as-one-3mf) fills one bed and holds geometry only.
  Copies that do not fit are listed and left out.
- Multipart Models reference existing Models as named pieces and alternatives.
  Quantities and [manufacturing builds](multipart-builds.md) track selected
  Revisions and confirmed physical output. Compatibility rules
  between pieces, mixed-piece plates and automatic physical reprints remain
  outside this workflow. Models and their files remain in the main Models view;
  deleting a Multipart Model removes only the grouping.
  Members that are trashed or inaccessible remain visible as unavailable in the
  grouping until they are restored or replaced.
- For local FDM printers over PrusaLink, Digest and legacy API-key authentication,
  Raspberry Pi and Buddy/Core One storage discovery, status, streamed plain-text
  G-code and validated `.bgcode` upload/start, file inventory/deletion, and
  pause/resume/cancel are implemented. BGCODE v1 toolpaths can be previewed within the
  [conversion limits](bgcode-preview.md). Prusa Connect cloud, SLA printers, raw G-code controls, and measured filament
  consumption are not.
- Elegoo Neptune 4, 4 Pro, 4 Plus, and 4 Max use Moonraker. Centauri Carbon and
  Carbon 2 have local status/control support, chunked HTTP
  upload, and print history read while the printer is not printing, but no
  file inventory or deletion. Neptune 2/3, OrangeStorm, and SLA models are not
  covered.
- PrintStash cannot start prints on Bambu Lab printers with several nozzles or
  on a model it does not recognize.
- Behind Docker's default network PrintStash hears no printer announcements and
  cannot use `.local` names. Bambu Lab printers then need
  [host networking](deployment.md#printer-discovery-and-host-networking) or
  manual entry. Bambu Lab and Elegoo discovery is unconfirmed on hardware.
- [Read-only LAN integrations](provider-support.md#read-only-lan-integrations)
  support monitoring and Statistics. They cannot dispatch jobs or control
  printers. Their coverage comes from emulators and public protocol data.
- Printer history sync recovers missed jobs on Moonraker, OctoPrint,
  Elegoo Centauri, UltiMaker and Creality LAN. For Bambu LAN, PrusaLink,
  Flashforge, Duet 3 SBC and Raise3D, a run that starts and ends while
  PrintStash is away is not recorded. The published Raise3D job calls give no
  start time or outcome. OctoPrint keeps only the
  latest run of each file and reports a cancel as a failure. Creality LAN also
  reports a cancel as a failure and answers only while idle. Its history has not
  been tried on a printer. Runs a printer
  only counts carry no file, time or outcome; the difference is logged, not
  recorded. Statistics has no separate energy chart yet; measured energy
  appears in a run's production cost.
- Provider behavior still needs more real-world hardware validation across
  printers, firmware versions, networks, and auth setups. In particular, the
  0.11.0 protocol corrections — the Moonraker `server.connection.identify`
  handshake, Bambu LAN MQTT report-confirmed commands and status reads, and
  the PrusaLink v1 file/job/start alignment — are verified against mocked
  transports and emulators only; no real-hardware Validation Log rows exist
  yet (see `docs/provider-support.md`). The 0.11.3 Elegoo CC1 upload path has a
  community report of a successful upload-only smoke through an isolated
  PrintStash instance, including status/model detection, Vault retrieval,
  capability gating, and independent confirmation of the remote file. Active
  print controls and reconnect-while-paused remain untested because that
  printer had a separate filament-runout hardware fault; the CC2 upload path
  is exercised against a native-protocol emulator and still needs a physical
  printer result.

## Deployment

- Up to 0.16.0, a restart with background work pending may log an intermittent
  DBOS error. From 0.17.0, startup waits for its lanes instead. See the
  [startup log and health checks](../UPGRADE.md#intermittent-dbos-error-on-restart).
- Connection-pool exhaustion reported in [#495](https://github.com/xiao-villamor/PrintStash/issues/495)
  has not been reproduced. The import scheduling and SQLite pool changes included
  in 0.15.1 mitigate likely contention, but do not establish a confirmed fix. Confirmation
  requires the affected user's workload after upgrading; PostgreSQL keeps its
  separate pool defaults.

- Docker Compose is the recommended install path.
- The container image bundles SQLite 3.54.1. A source install uses its Python's
  SQLite; versions before 3.51.3 carry the upstream
  [WAL-reset corruption race](https://sqlite.org/wal.html#walresetbug).
- SQLite and local disk are the default path and the best-tested path for home
  installs.
- Local data and thumbnail roots are bound to the installation with a role-specific
  marker. If a configured mount is missing, has the wrong marker, or cannot prove
  create-only publication, PrintStash keeps the installation available for
  administration and readable data but blocks storage mutations. The unverified
  storage acknowledgement does not bypass this identity check. A legacy markerless
  root can be enrolled by a superuser only after verifying the exact role and path;
  a mismatched marker must be fixed at the mount/configuration layer.
- Postgres, S3/R2-compatible storage, SeaweedFS, and cloud backup targets are optional and
  should be treated as larger-install paths.
- Storage support maturity is separate from the measured safety tier. Local storage
  and the generic/native S3 path are stable. Cloudflare R2, Backblaze B2, Wasabi,
  self-hosted S3 presets, Nextcloud, generic WebDAV, and SFTP are beta until their
  real-service compatibility matrices and independent deployments are broader.
- ZIP archives upload in a single request, so a lost connection means sending the
  archive again. Model and G-code uploads [continue where they were](artifact-uploads.md#interrupted-connections).
- WebDAV uploads can run in parallel. PrintStash coordinates the final `MOVE`
  for the same destination URL across processes that share the vault's lock
  directory. SQLite uses the database directory. PostgreSQL uses the staging
  directory. Keep that directory writable and use a filesystem that supports
  file locks. Up to 256 lock files are reused, so unrelated destinations can
  occasionally wait for one another. Other installations, alternate URLs for
  the same resource and external clients rely on the server enforcing
  `Overwrite: F` atomically.
- Library-source discovery supports mounted folders plus OpenDAL-backed S3,
  WebDAV and Google Drive. SFTP shares the same connection/source layer but uses
  AsyncSSH to preserve pinned-host-key and exclusive-create guarantees.
  Automated contracts run against SeaweedFS, Nextcloud and OpenSSH, but
  that is protocol evidence rather than certification of every Unraid,
  Synology, TrueNAS, OpenMediaVault, QNAP, CasaOS or Proxmox release. Every
  source is read-only by default and new files of its Models go to the vault;
  only a mounted source can switch on create-only write-back, which writes a root
  marker into its folder.
- A scan that finds every indexed file missing, or more than
  `min(25, max(5, indexed ÷ 100))`, removes nothing until an administrator
  approves that exact number. Moves are recognised only when the same bytes
  (size and SHA-256) appear at a new path in the same scan; a file edited and
  moved at once is removed and indexed again.
- Remote backup profiles can replicate every locally committed archive to S3,
  WebDAV, SFTP or Google Drive. Restore revalidates the durable provider identity
  and archive hash. Google Drive is beta and cannot prove an immutable delete,
  so automatic remote retention is disabled and its replicas never satisfy the
  independent S3 witness required for automatic Vault garbage collection.
- [Incremental backups](disaster-recovery.md#incremental-backups) require the
  full image, a local source Vault and a private staging copy of the library.
  A snapshot can share data with many others. Its added bytes do not predict
  how much space removing it would reclaim. Snapshot repositories do not
  satisfy the independent backup rule for automatic Vault garbage collection.
  Keep a qualifying conventional S3 archive for that purpose.
- The built-in scheduler supports one opt-in backup per UTC day. It records the
  day's attempt before creating the archive so a failing destination cannot
  trigger an unbounded retry loop; operators should monitor backup availability
  and retry manually after correcting a failure.
- Remote discovery is deliberately bounded and eventually consistent. A full
  epoch can span several scheduled slices, and provider failures apply a
  24-hour backoff. Absence is not applied until an epoch completes, and empty or
  unexpectedly large removal sets require operator investigation.
- Built-in database backup and restore support file-backed SQLite and
  PostgreSQL. PostgreSQL snapshots are exported to a portable SQLite-format
  archive and restored into PostgreSQL; `pg_dump` is optional for operator-managed
  snapshots, not a requirement for the built-in flow. The capability API reports
  support for both database backends. Files indexed in place from external
  Library sources remain outside PrintStash backups and need separate protection.
- SQLite and the default all-in-one deployment use one process per vault.
  Shared deployments require PostgreSQL and a common filesystem with reliable
  file locks, even with S3. See [Stateless backend](deployment.md#stateless-backend).
  Vault accounts share a workspace. Independent customer isolation requires
  separate vaults.
- Realtime notices (a thumbnail landing, a Job finishing) are best effort. A
  dropped notice is recovered by the page's periodic refresh or on reconnect,
  not immediately.
- Engine state (`printstash-dbos.sqlite`, or the PostgreSQL `dbos` schema) is not
  backed up; work in flight at a restore is rebuilt from the restored database,
  and queued work at an upgrade is marked failed for retry.
- PrintStash is designed for trusted self-hosted networks. Do not expose it
  directly to the public internet without TLS, reverse proxy hardening, strong
  secrets, and network-level care.
- If you run a reverse proxy in front of the `api` service, set
  `FORWARDED_ALLOW_IPS` to the proxy's address so uvicorn trusts its
  `X-Forwarded-For` header. Left unset, the API only trusts `127.0.0.1`, so
  login rate limiting and audit-log IPs will show the proxy's address instead
  of the real client's. Only set it to `*` if the API port is unreachable
  except through that proxy — otherwise a direct connection can forge its own
  client IP and bypass rate limiting.
- There is no default admin account. If setup cannot complete, fix setup rather
  than looking for bundled credentials.
- Images are published for `linux/amd64` and `linux/arm64` (Raspberry Pi 4/5,
  ARM NAS, Apple-silicon VMs). Cascadio 0.1.1 provides OpenCASCADE wheels for
  both targets, so the full image can preview and thumbnail STEP/STP files on
  either architecture. Native Raspberry Pi and representative 1 GB hardware
  validation are still outstanding, so the published architecture list is not
  a physical-device performance claim.
- Mesh geometry, thumbnails, similarity fingerprints, pairwise similarity
  verification, similarity embedding views and the 3D viewer's STL conversion
  run in a disposable child process rather than the API. The parent kills the child's process group when its resident memory passes the
  same cgroup-aware budget the triangle caps use
  (`VAULT_MESH_MEMORY_BUDGET_FRACTION`) or after
  `VAULT_MESH_WORKER_TIMEOUT_SECONDS` (default 300 s). A file that exceeds the
  budget is stored without geometry or a generated preview, is not retried, and
  does not affect other requests; other failures are retried a bounded number of
  times.
- On Linux the geometry and thumbnail child is forked from a template process
  that has already imported the application and its geometry libraries, rather
  than started as a fresh interpreter for each file. The fork has the same
  session, memory ceiling, deadline and descriptors a fresh child has. Children
  forked from one template share its address-space layout until the server
  restarts; set `VAULT_MESH_WORKER_TEMPLATE_ENABLED=false` to start a fresh
  interpreter per file instead, at about half a second of CPU each. A child
  whose memory ceiling is below one and a half times the template's size
  (about 600 MB) is started fresh regardless.
- STEP tessellation runs in a disposable child process. Its resident-memory
  ceiling uses the existing cgroup-aware mesh memory budget and it has a 90 s
  timeout; an over-budget or overly complex file is stored without geometry or
  a generated preview, reported as a resource limit, instead of risking the
  API process. The generic 200 MiB
  mesh input cap still applies first and is format-blind. Operators can adjust
  the deadline with `VAULT_MESH_STEP_TIMEOUT_SECONDS`; memory continues to use
  `VAULT_MESH_MEMORY_BUDGET_FRACTION` rather than a STEP-only byte guess.
- Oversized STL previews run in a bounded streaming worker with a 45 s deadline;
  operators can adjust it with `VAULT_MESH_STREAM_TIMEOUT_SECONDS` (up to 45 s).
- The lite image intentionally omits browser-assisted imports and STEP/STP
  tessellation. It still includes NumPy, Pillow, and Trimesh, so STL/OBJ/3MF
  thumbnail generation does not depend on Chromium, OpenGL, or Cascadio.
- DXF source files are stored, downloaded, and included in backups, but do not
  have a generated thumbnail or in-browser drawing preview. CNC toolpaths and
  machine control are not supported.

## Data And Metadata

- Since 0.16.0, sliced Bambu Studio and OrcaSlicer 3MF exports can be browsed one G-code plate
  at a time in Model detail. Discovery is limited to 64 canonical
  `Metadata/plate_<N>.gcode` members and the configured 3MF preview limits.
  It does not require source meshes or a saved plate layout. Unsliced projects
  have no toolpath to preview. Explicit `.gcode.3mf` files are Revisions, and
  the Send dialog separately selects the plate to send, queue or batch.
  A single sliced plate is selected automatically; multiple plates require a choice.
  Bambu LAN sends the archive and selected plate. Other providers receive the extracted toolpath. Supported Bambu configurations offer [explicit AMS feed assignments](provider-support.md#assign-feeds-to-a-sliced-plate). Existing sliced Revisions show unknown per-plate filament requirements until metadata regeneration finishes.
  Multi-plate revision-wide estimates and material requirements are left unknown
  because the plates can use different settings; single-plate metadata is parsed.
- Unsliced Bambu Studio, OrcaSlicer and Creality Print projects show one plate at a
  time in 3D only when the build confirms which objects are on each plate.
  Otherwise Model detail shows the slicer's saved previews as not verified.

- Libraries of up to 25,000 collections and 100,000 Models are supported.
  The Deep CI scale suite times the library reads at that size on a generated
  SQLite library; it is started by hand, not on every change, and does not
  measure imports, source scans, thumbnails or browser rendering. Larger
  libraries are not tested. The collection sidebar loads one level at a time,
  in pages. `GET /api/v1/collections` is deprecated and still returns the
  whole tree; API clients should use `GET /api/v1/collections/children`.
- A file inside an archive or a Pending Import that matches one in Trash fails on its
  own. Upload it directly to choose whether to restore it.
- Deleting a collection does not name the Multipart Models that lose parts. Moving a Model
  or a source file to Trash does.
- The **Documents** filter shows up to 100 documents. Narrow the text to find the rest.
- **Select all matching items** selects up to 250,000 items at once. A larger
  view asks you to narrow the search or the filters.
- Metadata extraction is best for common G-code emitted by OrcaSlicer,
  PrusaSlicer, Bambu Studio, Cura, and Klipper/Orca-style profiles.
- Slicer metadata comments vary by slicer and profile; missing fields are
  expected and should be reported with safe sample files.
- Bambu LAN and PrusaLink can contribute [slicer estimates](statistics.md#reading-counts-costs-and-missing-values)
  for completed jobs when the data is available at completion. PrintStash
  does not recalculate these totals when metadata arrives later.
- Externally-started Bambu jobs preserve the identity supplied by printer MQTT.
  Exact G-code/project recovery is best-effort while the FTPS cache entry is
  available; cloud-only, evicted, or ambiguous jobs remain metadata-only.
- Metadata export is intentionally metadata-only. It does not include raw
  STL/3MF/G-code blobs, secrets, API keys, or printer credentials.
- Full backup/restore is available separately for moving or recovering an
  install. The new install must use the same storage location as the old one.
- Full backups include the database and PrintStash-managed primary/thumbnail
  objects. Files referenced through a Library source remain at their external
  paths and must be backed up separately by the operator.
- Temporary upload staging is not included in full backups. A completed ZIP
  inspection waiting for selection does not block restore, and restore leaves
  its staged bytes untouched. Selection remains usable when both its snapshot
  record and its unexpired staged ZIP survive on the same installation;
  recovering onto a fresh volume requires uploading that ZIP again. Unfinished
  imports and other pending staging owners still block restore.
- Backup manifests bind managed objects to the storage provider and namespace they
  came from. Restore does not silently retarget those objects to a different remote
  namespace. Valid pre-ledger local backups require explicit superuser adoption
  before they appear in the normal backup list.
- GLB and glTF files are read as glTF 2.0 defines them, in metres with +Y up,
  and are converted to millimetres with +Z up like every other source. A file
  exported with millimetre values in metre units therefore measures 1,000 times
  too large. A `.gltf` must embed its buffers as `data:` URIs: PrintStash never
  reads a `.bin` or other file stored beside it. Draco- or meshopt-compressed
  meshes, textures and materials are not read. PLY has no unit, so its values
  are taken as millimetres, and a PLY holding only a point cloud has no preview.
- Rhino 3DM files are converted from their model unit to millimetres. Meshes,
  block placements and the render meshes Rhino saves with NURBS surfaces are
  read; a file saved without render meshes has no preview. FBX files are
  converted using the unit and axes in their global settings; animation,
  skinning and materials are ignored.
- Archive uploads and URL imports accept ZIP, 7z, RAR and TAR (plain, gzip,
  bzip2 or xz). A non-ZIP archive is rewritten as an uncompressed ZIP of its
  models and preview images for review, and again when the selection is
  imported, so staging briefly needs room for those files uncompressed.
  Encrypted archives, links inside archives and multi-volume archives are not
  read. Archives inside the upload open as folders of the same review, up to
  `VAULT_MAX_ARCHIVE_LAYERS` layers (3 by default, the upload being the first);
  an inner archive that is encrypted, damaged, deeper, over a limit or in
  another format is listed as not opened, with its reason, and its files
  cannot be selected. The archive limits count every opened layer together,
  and an opened inner archive briefly needs room in staging twice while the
  review is assembled.
  A TAR archive must not unpack to more than the archive size limit
  (`VAULT_MAX_ARCHIVE_UNCOMPRESSED_MB`) in total, counting files that are not
  models; sparse members, member types other than files, folders, links and
  devices, and names that are not UTF-8 are refused. Compressed RAR members need `bsdtar`, which the container image
  includes; uncompressed members are read without it. Browser captures and
  Pending Imports accept ZIP only.
- A Library source that indexes the models inside its archives reads each
  archive again whenever its size or modification time changes, and opening
  one of its models extracts that model from the archive each time. On a remote
  source both download the whole archive first, and an archive over 2 GiB is
  skipped. Multi-volume archives and links inside archives are not read. A model
  trashed from such an archive stays out until the archive itself changes.
- The G-code toolpath viewer is a browser-side visualization aid. It is not a
  slicer-grade simulator and does not validate firmware-specific macros,
  acceleration, pressure advance, or printer safety. Previews retain all printable
  layers within a combined budget of four million extrusion and travel segments.
  Circular arcs use chords with a maximum 0.02 mm approximation error and 5°
  angular step. Files exceeding the budget remain downloadable in their original
  form. Rendering speed and memory use depend on the browser and GPU.

## Notifications

- Notifications are opt-in, off by default, and superuser-managed. Saving the first
  Telegram bot turns them on if no channel exists.
- Channels cover printer, print, print request, storage and Statistics events,
  delivered to generic webhooks, Discord, Telegram, ntfy, Bark, WeCom, Feishu
  or DingTalk. Bark, Feishu and DingTalk receive no photos. Bark and the WeCom,
  Feishu and DingTalk robots have not been checked against the real services.
- The Telegram bot answers buttons and commands only while PrintStash runs. A
  message whose buttons are older than seven days no longer acts. It has been
  tested with a real bot and emulated printers, not yet with a real printer.
- In a private chat, only the last list or printer opened updates itself, once a
  minute for an hour. In a group, messages stay as they were sent. The list names
  20 printers, and the others open by name. With more than six, it shows the
  cameras of the first four.
- The bot's lists and charts need a current Telegram app. Its statistics count
  days in UTC, and an installation without the Docker image needs a Chinese or
  Japanese system font (WenQuanYi Micro Hei or Noto Sans CJK) to draw those scripts.
- The Telegram bot cannot send files to a printer, start a print from the library
  or silence itself for a while. Mute the chat in Telegram instead.
- **Print again** in Telegram repeats the same file, plate, printer and filament
  slots. A print that needs another choice has to be queued in PrintStash.
- Channel secrets (webhook URLs, bot tokens, signing secrets) are encrypted at
  rest in the database, like the other configured secrets, and read APIs mask
  them. Keep your install on a trusted network.
- Delivery is at-least-once: a retried or recovered send can arrive more than
  once, so receivers should de-duplicate on the `Idempotency-Key` header.
- **Printer needs you** is sent when a print pauses without anybody pressing
  Pause, when a bed waits to be released while another print is queued for that
  printer, and when PrintStash puts a queued print on hold. Only Bambu Lab printers
  say why they paused. On other printers, pausing on the printer's own screen also
  sends it, and so can a Pause pressed in PrintStash when several API processes run.
- Message formatting is fixed (no per-channel templates), and there is no
  separate "printer back online" event.
- A [finish photo](cameras.md#photo-when-a-print-ends) needs PrintStash to see
  the print end. Cancelled prints get none, except when cancelled
  once a Bambu Lab printer had begun to finish it. On Bambu models that do not
  report the final filament unloading, such as the A1, the photo before the bed
  moves has not been tried on a printer. Webhooks receive photo details, not the
  image.
- [Failure alerts](failure-alerts.md) recognize loose filament only. They can
  miss a failure or be wrong, and need a lit, steady camera.
- An auto-disabled channel is not re-enabled automatically and does not raise a
  separate alert — check Settings → Notifications if alerts go quiet.

## UI And Workflow

- The UI is functional and responsive, but repeated daily workflows still need
  polish.
- v0.10.0 added broader bulk editing, saved views, and richer Artifact
  comparison; earlier releases had limited bulk editing and no saved views.
- [Web slicing](slicers.md#slice-in-printstash) needs an optional engine.
  The Linux AMD64 OrcaSlicer adapter accepts plain STL geometry, supported 3MF
  project features and tessellated STEP solids. It supports up to four colors
  of the same material on approved X1 Carbon profiles. Review import warnings
  for settings or modifiers kept only in the source file. STEP needs the
  optional converter. The [browser engine](slicers.md#slice-in-the-browser)
  has two single-material presets and requires the tab to stay open while
  slicing. Review the toolpath before separately authorizing a print.

## Vault Audit And Recovery

- Audits are diagnostic and read-only. Repairs are deliberately limited to
  regenerating thumbnails, reparsing Metadata from readable Artifacts, and
  restoring the recommended Revision invariant. Missing primary blobs, hash
  mismatches, unavailable external roots, and unowned objects require manual
  recovery and are never deleted automatically.
- Full audit hashes owned primary blobs and can be expensive on remote/S3
  storage. Scheduled audits throttle Artifact and backup reads and check their
  deadline between chunks; already-started provider calls complete within their
  transport timeout. See [scheduled audits](scheduled-audits.md) for calendar,
  notification, and opt-in automatic repair behavior.
- Backup verification validates archive safety, manifest/database membership,
  declared member sizes, and manifest compatibility. It does not restore an
  individual blob or prove that every application-level database invariant is
  healthy.
- A logical trash purge can complete while physical cleanup remains blocked. On a
  provider that cannot prove an atomic quarantine or immutable object identity,
  PrintStash retains the remote bytes and reports the cleanup as blocked instead of
  risking deletion of replacement data. Scheduled purge never supplies the one-time
  acknowledgement used by an administrator.
- Scheduled retention creates a preview but cannot approve it. Automatic
  physical GC requires Verified active storage, a recent fully verified backup
  on an independent S3 provider, and the quarantine interval. PostgreSQL
  supports the same database backup workflow, but installations without that
  backup topology retain expired bytes until an operator uses a supported
  explicit workflow.

## Pending Imports And Facets

- Authenticated source sites may still require a fresh browser session through
  the existing final import flow. Pending Imports and the browser helper never
  persist or copy source-site cookies.
- Printables server capture is intentionally limited to fields and file choices
  available from its supported server endpoints. The browser extension can
  capture richer visible-page information, but no capture path guarantees every
  field a source site displays.
- MakerWorld packages require browser transfer. Thingiverse requires extension
  capture or manual file upload: the server does not acquire Thingiverse files,
  while the extension can transfer selected individual files from an active
  page. Cults credentials provide metadata only and do not enable
  automatic file acquisition.
- Capture from makerworld.com.cn follows the international site's pages and has
  not been checked against the live Chinese site.
- Browser staging is temporary. A review item whose staged browser upload is no
  longer available fails with `staging_expired` and must be captured again.
- URL captures are limited to supported providers, direct files, and safe
  archives. The browser helper is not a general-purpose scraper.
- Capture provenance is additive metadata, not a source-site archive: raw HTML,
  source-site cookies, OAuth codes, signed download URLs, and resolved download
  credentials are not retained. Active provider credentials are encrypted at
  rest and never returned by capture APIs.
- Facet counts describe Models in the currently filtered, accessible scope.
  They are not self-excluding counts; selecting a value can therefore narrow
  values in other groups.

## Fleet Scheduling

- Fleet scheduling is limited to Vault-backed plain-text G-code. Users with a
  printer's `print` role can manually queue work to that printer; automatic
  default/least-busy routing remains administrator-managed because it can select
  another printer. Scheduling uses the selected G-code as supplied.
- Automatic dispatch requires a provider that advertises both upload and start
  capabilities. Status/control-only integrations remain visible but are not
  eligible routing targets.
- Maintenance windows are one-off. [Care intervals](printer-maintenance.md) count
  print hours and are the same on every printer; a care that is due does not plan a
  window, stop jobs or send a notification. Recurring maintenance, deadlines,
  dependency graphs, production orders, and automatic print-failure recovery
  are not implemented.
- Parts queued from a Multipart build start as soon as possible. The
  [cheapest start](scheduled-start.md) of a batch is worked out for its first
  copy. While a job waits for its hour, the printer can take a later job.
- [Ready to print](ready-to-print.md) compares remaining filament only for spools
  tracked in Spoolman.
- [Slicer uploads](slicers.md): Bambu Studio replaces spaces in names, so a source
  file with spaces is not recognized. PrusaSlicer needs **Label objects** and cuts
  names at 60 characters. Cura shows its own text for a refused upload.
- **Stop new jobs** blocks new dispatches but deliberately never pauses or cancels an
  active print.
- The default dispatcher uses the local database and asyncio. No Redis or
  external queue is required; horizontal multi-node scheduling is not a 0.11
  target.
- Active jobs are always returned by the fleet queue API. Finished history is
  limited to 20 rows by default and can be paged in bounded batches up to 100.
- If the process stops after provider I/O begins but before its outcome is
  persisted, PrintStash reports `dispatch_outcome_unknown` and disables
  automatic retry. Check the physical printer before enqueueing that work again.
- Scheduler health, last-tick time, blocked jobs, and dispatch outcomes are
  exposed through authenticated health details and Prometheus metrics.

## Auth And Platform

- Changing `VAULT_JWT_SECRET` breaks saved links to a Model inside a
  [shared collection](sharing.md). The collection link keeps working. Full
  backups keep print requests deleted since.
- Printer roles are ordered: `view`, `print`, `control`, and `admin`. Grants are
  per user and printer; group-wide grants, custom capability sets, time-limited
  grants, and OIDC group-to-printer mapping are not implemented. API keys use
  their owning user's current grants.

- OIDC is optional and configured under Settings → Single sign-on or with environment
  variables. Saved client secrets are encrypted at rest. Local login remains
  available; PrintStash does not synchronize IdP passwords or provide an IdP.
- JIT provisioning maps only configured group names to superuser access. It does
  not import arbitrary provider roles or organizations.
- Offline PWA support caches the application shell and previously fetched static
  assets. API data, printer state, uploads, and library mutations always require
  a live connection to the self-hosted server and are never cached by the service
  worker.
- English and Spanish establish the localization seam. Remaining feature-heavy
  screens will be extracted incrementally; untranslated strings fall back to
  English.

## Not Current Project Goals

- CNC, laser, vinyl, PCB, or non-3D-printing adapters.
- Formal plugin system.
- Advanced production scheduling beyond manual/default/least-busy routing and
  one-off maintenance windows.
- Advanced organization administration, approval workflows, and external
  business-system integrations.
- Cost analytics and advanced production traceability.
## Material-aware routing

- Material comparison trims whitespace and ignores case, but deliberately does
  not guess aliases such as `PLA+` and `PLA`.
- Bambu print stages, faults, AMS readings and RTSP cameras follow what others
  have documented and have not been tried on hardware. The message log lives in
  memory and starts empty after a restart.
- Bambu AMS state depends on the fields exposed by the installed firmware.
  Moonraker's active Spoolman spool is tracked configuration, not physical
  detection. Other providers require manual feed state.
- On Bambu Lab printers, Spoolman write-back deducts
  [the slicer's weight](provider-support.md#bambu-lab-printers), not a measurement. When the AMS
  changes to a backup tray, you have to say which spool was in it. This was
  tested on an emulator only.
- On other printers, automatic write-back needs a live, identified Moonraker run.
  Reconnects, incomplete controller information or a lost response may require
  [manual reconciliation](provider-support.md#review-a-consumption-record).
- Color differences are advisory. PrintStash does not purchase material
  or account for consumption across multiple spools in one print,
  except on Bambu Lab printers.
- A multi-material G-code needs a distinct loaded feed per material it uses.
  On a printer whose feeds share one tool (a Bambu AMS) any feed will do, so
  two PLA requirements need two PLA feeds in the compatibility preview.
  PrintStash revalidates explicit Bambu assignments against the live tray
  report before the start. On a printer reporting several tools, a G-code
  naming a tool the printer does not report remains `unknown`.

## Storage preset evidence

Named [storage presets](./storage-providers.md) configure existing transports;
they do not imply appliance certification. Mount SMB/NFS on the host before
using NAS folder presets. A real transport test against Nextcloud, OpenSSH or
SeaweedFS is not a hosted-account or hardware validation. Check the configured
endpoint and permissions for every intended role. Google Drive remains beta for
read-only Library sources and backup replicas; managed Vault use is unavailable.
Signed browser downloads depend on endpoint and CORS proof independently of the
active deletion safety tier.

## Similar Models

- Analysis defaults off. Similarity is review evidence, not byte deduplication,
  printable compatibility or automatic grouping. Multipart composition is
  independent of evidence review.
- Complete STL/OBJ/3MF geometry is available in lite; STEP and local ONNX require
  the full profile. Sources beyond the geometry budget remain explicitly partial
  or unavailable. The default ceiling is 2,000,000 faces; the repository Benchy
  and Spatula are analyzed completely when admitted by the host memory budget.
  Existing explicit lower settings remain in effect. Invalid solid topology can
  still make volume descriptors unavailable for an otherwise complete mesh.
- Candidate work is bounded. Dense primitive buckets may be truncated; the run
  reports skipped work instead of implying exhaustive library coverage.
- Confidence is a ranking score. Sampled distances and voxel overlap do not certify
  manufacturing tolerances, non-manifold repairs or intersecting solid shells.
- Local learned search needs operator-supplied, manifest-pinned models. Image-only
  models cannot accept text. Remote inference and automatic model downloading
  are outside this feature. Pi/NAS-scale performance targets remain unverified.

The [user guide](similar-models.md) explains controls, evidence and review choices.

## Resin slice files

CTB v2–5 and GOO V3.0 source files expose their embedded preview and available
header metadata. This reads saved print estimates; it does not decode layer
geometry, validate a print job, simulate a resin toolpath, or send it to a resin
printer. Optional fields absent from the file remain unavailable. Malformed or
unsupported headers/previews show a derivative failure while the original file
remains downloadable. CTB files without an embedded preview have no thumbnail.

Other resin formats, spreadsheets and Word documents can be stored in collection
Documents and downloaded unchanged. Their contents do not have an in-app preview.

## Video Documents

The attachment viewer can play MP4, M4V, WebM, MOV, and OGV files when the
browser supports the file's codecs. The viewer downloads the protected file
before playback, so large videos may take longer to open. Use Download when
the browser cannot play a file.

## Multi-angle Model previews

Generated card views are discrete recognition aids, not complete geometry inspection. Recipe 1 follows the shared mesh limits (`VAULT_MESH_MAX_LOAD_MB`, default 200; `VAULT_MESH_MAX_RENDER_TRIANGLES`, default 2,000,000) and produces five or six 480 × 360 images; native memory admission also applies. Unsupported or refused optional views leave the original Artifact and primary cover usable. Primary work gets scheduling priority, with a finite grace period to keep continuous ingestion from starving secondary views. See [behavior and limits](model-previews.md).
