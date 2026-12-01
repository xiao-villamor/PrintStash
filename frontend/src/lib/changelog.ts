// ─────────────────────────────────────────────────────────────────────────
// SINGLE SOURCE OF TRUTH for the app changelog + repo identity.
//
// Keep this updated on every release / notable user-facing change, then bump
// the version in: backend/pyproject.toml, backend/app/core/config.py
// (app_version), and frontend/package.json. The Settings → About tab renders
// CHANGELOG[0] as the current version's details.
//
// Newest release goes FIRST. CHANGELOG[0].version MUST equal the version in
// frontend/package.json, which MUST equal backend/pyproject.toml's version —
// changelog.test.ts enforces both, so a forgotten bump fails CI instead of
// silently leaving the About tab on an old release.
// ─────────────────────────────────────────────────────────────────────────

export const GITHUB_REPO = "xiao-villamor/PrintStash";
export const GITHUB_REPO_LABEL = `github.com/${GITHUB_REPO}`;

export interface ChangelogEntry {
  version: string;
  date: string; // human-readable, e.g. "Jun 2026"
  changes: string[];
}

export const CHANGELOG: ChangelogEntry[] = [
  {
    version: "0.16.0",
    date: "Dec 2026",
    changes: [
      "Verify a backup before upgrading. This release migrates the application database and updates DBOS to 3.7.0. Stop all API and worker processes and restart them together on the same image. See UPGRADE.md.",
      "Model Documentation has a larger reader, PDF page and width fit, supported video playback, and Markdown editing with a live preview.",
      "Model descriptions stay readable as the 3D preview resizes. A failed preview offers a retry inside the preview pane.",
      "Select a plate from a sliced multi-plate revision before sending or queuing. Fleet Queue shows printer work and holds.",
      "Moonraker administrators can edit existing printer configuration files. Klipper controls include homing, movement, and supported print overrides.",
      "Save production estimates per piece with filament and machine costs. Print history distinguishes recorded, estimated, and partial costs.",
    ],
  },
  {
    version: "0.15.1",
    date: "Oct 2026",
    changes: [
      "Back up before upgrading, stop all API and worker processes, and restart them on the same image. Updated recipes refresh existing metadata and previews in the background; Similar Models recomputes fingerprints on its next analysis. Keep the pre-upgrade backup for rollback. See UPGRADE.md",
      "Multi-plate 3MF projects show each plate's number, name, object count and saved preview; choosing a plate limits the 3D view to its parts",
      "GLB, embedded-buffer glTF, PLY, Rhino 3DM and FBX models support imports, thumbnails, measurements, 3D viewing and similar-model analysis with normalized units and axes",
      "7z, RAR and TAR archives join ZIP uploads and URL imports, with the same bounded review and selection workflow",
      "Model Overview shows copyable file and geometric hashes; filament and printer profiles group matching slicer configurations while preserving distinct variants and source-specific settings",
      "Library filters, folder browsing, selection, renaming and saved views offer clearer controls, stable navigation and better keyboard and mobile behavior",
      "Multipart Models support library selection, Trash and restoration without deleting their underlying Models; cover cleanup works on Guarded storage, including Unraid and FUSE",
      "Multipart creation shares the archive explorer's collection browsing, search and retained selection, while build actions and history stay connected to their source set",
      "Previews, metadata and 3D views work again on older NAS kernels without pidfd; processing and remote-storage failures explain the cause and recovery steps",
      "Similar Models offers clearer review tabs, comparisons, match evidence and actions, with preserved filters and layouts that fit narrow screens",
      "Similar-model analysis rejects clearly different surface clouds early, reuses prior outcomes and verifies pairs in parallel within CPU and memory budgets",
      "Uploads provide persistent completion links; backup, printer, notification and member settings improve recovery guidance, permissions, accessibility and small-screen layouts",
      "Task Center batches updates, imports and search avoid repeated database work, and native mesh workers reduce startup, memory-monitoring and cancellation overhead",
      "The Imports settings link to the published Chrome extension, and documentation links open the PrintStash documentation site",
    ],
  },
  {
    version: "0.15.0",
    date: "Oct 2026",
    changes: [
      "Back up before upgrading: every model file is re-derived, which can keep a 4 GB NAS busy for hours; rollback requires restoring the pre-upgrade backup. Upgrade all API and workers together for DBOS 3.3.0; source installs require Python 3.14 or newer. See UPGRADE.md",
      "Library browsing now loads pages as you scroll, keeps folder history and reading positions, filters whole subtrees, and applies nearby changes without rebuilding the collection tree",
      "Library sources can be renamed and remapped; remote sources show their real location, report discovery progress, and explain empty scans",
      "Imports publish Models before background previews, use bounded per-entry staging, and show clearer reviewed-ZIP and preview preparation progress",
      "One container image includes optional GPU support, shared memory budgets, CPU recovery, and server GPU diagnostics in Settings",
      "Large slicer 3MF files can use a configurable XML budget; 3D views open directly, orbit underneath Models, and explain conversion or memory refusals",
      "Multi-material G-code reports the plate's actual materials and total filament use, improves Bambu Studio 2.x metadata, and matches distinct printer trays",
      "Mesh measurements, thumbnails, viewer conversion, and similarity work run with bounded native workers and durable cancellation, retry, and publication authority",
      "Library, search, thumbnails, and uploads use fewer repeated reads and writes, with bounded caches and explicit recovery from competing edits",
      "Storage insights separate local and remote locations, while Trash supports selecting several Models to restore or permanently delete",
      "ZIP previews can start while Models are still being imported; search indexing waits for the import to finish",
      "Worker settings let administrators choose model processing concurrency, with Automatic following available CPUs and memory",
      "3MF processing uses lib3mf on supported amd64 packages with XML fallback, STEP previews use coarser tessellation, and CPU thumbnails render faster",
      "Unraid starts with the optional GPU field blank, GPU device groups survive startup, and Docker images include the library needed for exact STEP measurements",
      "Cosmos Cloud and TrueNAS catalogue sources join the existing store packages; store submissions follow image publication",
    ],
  },
  {
    version: "0.14.0",
    date: "Sep 2026",
    changes: [
      "Compose installs now use one persistent /data volume, with hard-linked imports when staging shares the Vault mount; existing five-volume installs need the documented data move before upgrading",
      "Background work now runs as durable, restart-recoverable Jobs with progress, cancellation, retry, worker controls, and live updates; several older task and backup API endpoints have changed",
      "Model Families have been removed while Models, files, Revisions, print history, and Multipart Models remain independent; Family-only metadata does not survive the upgrade",
      "AI Search adds text indexing and optional local image and geometry search, with guided setup, bounded inference, and faster indexing and retrieval",
      "Similar Models adds opt-in geometry analysis, resumable scans, comparison review, and verified part or plate matches for Multipart Models",
      "ZIP imports can be prepared in the background for file-by-file review, with clearer progress and preview status",
      "Storage adds verified Vault migration, scheduled audits, capacity headroom, usage history, provider presets, and an optional bounded remote Artifact cache",
      "First-run setup now guides the administrator through account creation, storage checks, and a first Model, while managed deployments can provision the first administrator through environment settings",
      "Multipart selection and builds now support large libraries, part quantities, chosen Revisions, and tracked usable output",
      "BGCODE previews use a bounded official converter, and authorized S3 Artifact downloads can use short-lived redirects through the canonical download endpoint",
      "File staging now falls back safely on Unraid SHFS and other filesystems without hard links; 3MF imports and previews bound repeated project parts to avoid exhausting memory",
      "Storage, Maintenance, Background work, AI Search, library navigation, and mobile layouts now present clearer controls and progress",
      "The browser extension now handles multi-file capture and permission requests more reliably, with clearer pairing and transfer errors",
    ],
  },
  {
    version: "0.13.0",
    date: "Sep 2026",
    changes: [
      "Multipart Models now group reusable Models into named pieces and alternatives with independent tags, covers, favorites, and PDF, Markdown, or image guides without moving or deleting the underlying files",
      "Remote Library sources can index S3-compatible, WebDAV, SFTP, and Google Drive storage through bounded resumable scans while preserving source ownership and preventing Vault cleanup from deleting user-owned bytes",
      "Storage now reports Verified, Guarded, or Unguarded capability tiers and requires durable ownership evidence, explicit approval, quarantine, and final revalidation before destructive garbage collection",
      "Backups can replicate to reusable S3, WebDAV, SFTP, and Google Drive destinations, restore only after provider-identity and SHA-256 verification, and run once daily to independently selected manual or automatic destinations",
      "URL capture and Pending Imports now support durable review, per-file selection and retry, complete or partial outcomes, provenance snapshots, explicit overrides, and portable archive sidecars",
      "The browser extension now supports guided pairing, revocable devices, Printables file selection, MakerWorld package selection, and clear partial or failed transfer states without sending marketplace cookies to PrintStash",
      "Bambu LAN beta now preserves printer-reported reproducibility evidence and makes a bounded best-effort capture of exact cached G-code or project 3MF files",
      "Model tags are directly editable from library cards and details, while multipart sets and matching members share the main searchable Models library with clearer mobile workflows",
      "Thumbnail and viewer paths now share a deterministic versioned recipe, bound dense-STL and embedded-3MF work, preserve 3MF transforms, and recover PDF guides more reliably on mobile browsers",
      "BGCODE uploads now work across browser upload and revision flows, exact-limit uploads reach precise validation, and completed ingestion refreshes the library without stale tasks or previews",
      "Remote storage, capture, authentication, sharing, printer administration, and cleanup paths now fail closed around credentials, ownership, provider identity, and deletion authority",
      "API startup, shared domain packages, frontend tooling, and release gates now validate local-first SQLite, PostgreSQL, storage-provider contracts, browser workflows, and amd64 or arm64 full and lite images",
    ],
  },
  {
    version: "0.12.1",
    date: "Aug 2026",
    changes: [
      "API images now isolate legacy or operator-supplied uv commands from the root-owned build cache, preventing unprivileged startup from crash-looping on a cache permission error",
    ],
  },
  {
    version: "0.12.0",
    date: "Aug 2026",
    changes: [
      "Material-aware fleet dispatch now tracks source-labelled printer tools and feeds, synchronizes Bambu AMS and Moonraker active-Spoolman state, checks G-code material and nozzle compatibility, and adds multi-copy batches, groups, priority lanes, audited overrides, release gates, and a fleet board",
      "Preview settings now control interactive 3D and G-code sharpness, downloaded screenshot resolution, and generated Model image resolution, with background regeneration for existing previews",
      "Import jobs now expose durable complete or partial outcomes, verified output and thumbnail details, restart recovery, monotonic progress, structured metrics and logs, and no-store polling",
      "Oversized or otherwise unrasterizable STL files now receive memory-bounded 640×480 WebP thumbnails across normal upload, Bulk upload, and Vault Maintenance repair flows",
      "Bambu LAN beta now records externally started prints from printer-reported evidence and makes a best-effort capture of exact cached G-code or project files without inventing missing slicer metadata",
      "Full and lite API images now advertise their browser, STEP, and thumbnail capabilities; lite remains substantially smaller while retaining STL, OBJ, and 3MF thumbnail generation",
      "A non-destructive MinIO-to-SeaweedFS migration helper copies and verifies objects, while external MinIO endpoints remain supported",
      "New password hashes use Argon2, and successful login transparently upgrades legacy bcrypt hashes while preserving controlled handling for long, Unicode, malformed, or damaged inputs",
      "Mesh and database dependencies now use NumPy 2, Trimesh 5, Cascadio 0.1.1, and Psycopg 3, including STEP support in full amd64 and arm64 images",
      "STEP tessellation now runs in an isolated, memory-budgeted child process with a timeout so overly complex files cannot take down the API process",
      "Vault Maintenance now reports finding totals from the findings it returns and ignores missing-file checks for trashed Models, Artifacts, Documents, Collection images, and external links",
      "Printer-card image visibility now reloads and synchronizes from its saved browser preference, while browsers without a saved language start in English",
      "Confirmation dialogs now translate every control consistently, have an accessible dialog name, remove empty header spacing, and stack long actions on narrow screens",
      "Storage cleanup now requires positive ownership before deletion, protects user-owned external files, refuses occupied destinations, and cleans failed uploads only at their exact paths",
      "Task Center now owns import-job transitions, rejects stale polling responses, resumes active work after reloads or connectivity changes, and emits one terminal event per job",
      "Import completion is not published until Model, Artifact, Metadata, storage, and expected thumbnail outputs are visible from a fresh session",
      "OIDC login now accepts issuer URLs that differ only by a trailing slash, fixing affected Authentik configurations without weakening issuer validation",
      "Dependency ownership, vulnerability auditing, weekly lock updates, and multi-architecture full/lite image checks are now explicit CI gates",
    ],
  },
  {
    version: "0.11.4",
    date: "Aug 2026",
    changes: [
      "Large libraries now browse and sort globally with cursor pagination, SQL-backed metrics, lean desktop outliner data, and substantially fewer aggregate queries",
      "Portable library archives now enforce round-trip size and entry limits, verify every Artifact while streaming, and keep blocking archive work off the event loop",
      "Hard deletion preserves user-owned external/NAS bytes and consistently cleans vault-owned Artifacts, thumbnails, dependencies, Documents, and embedded images",
      "Password resets, account deactivation/reactivation, privilege changes, and logout now invalidate every access and refresh session durably",
      "Refresh-token rotation is atomic under concurrent requests, expired refresh tokens are pruned in bounded batches, and login rate-limit state has bounded memory",
      "First-run setup now commits configuration and the initial administrator atomically, while concurrent administrator changes cannot remove the final active superuser",
      "PrintStash now enforces and reports its supported single-process API topology instead of silently accepting unsafe multi-worker deployments",
      "OIDC callbacks pause database provisioning during restore, and cookie-authenticated mutations now retain the correct actor in the audit log",
      "Manual print history rejects trashed Artifacts and invalid states instead of silently recording them as completed",
      "Fleet dispatch now uses bounded fixed-query batches, applies printer permissions before pagination, and enforces a single live default printer in the database",
      "Database safety now includes structural orphan-schema validation, explicit backup capabilities, and a real PostgreSQL CI contract suite",
      "Vault garbage collection cleans orphaned STL caches and Collection images without deleting derivatives still shared by live Artifacts",
      "Numeric environment limits fail clearly at startup, OpenAPI documents the actual Bearer JWT contract, and critical backend seams now pass an incremental Pyright gate",
      "The bundled local S3 service and real-storage CI now use pinned SeaweedFS 4.41, while existing MinIO volumes remain accessible through a legacy migration profile",
      "Background tasks are awaited during shutdown, the container uv toolchain is pinned by version and digest, and remote thumbnails support ETag revalidation",
    ],
  },
  {
    version: "0.11.3",
    date: "Aug 2026",
    changes: [
      "Elegoo Centauri Carbon beta can now upload Vault G-code directly over its local chunked HTTP path without starting the print",
      "The send dialog warns without blocking when the selected Spoolman spool has insufficient material or its remaining amount cannot be verified",
      "Spoolman write-back now defaults to off for new configurations, and spool locations distinguish otherwise-identical spools in multi-slot changers",
      "Deeply nested ZIP imports count real files rather than folder records against the archive limit",
      "Centauri Carbon setup now explains that Mainboard ID is needed for reliable printer commands while idle, paused, or errored",
      "SQLite backup and restore now use consistent validated snapshots, coordinate concurrent writers, and roll storage changes back if restore fails",
      "Concurrent Artifact imports reserve unique Revision numbers, with migration repair and database guards for Revision and recommended-marker invariants",
      "Incomplete unversioned databases are no longer stamped as current, preventing required migrations from being silently skipped",
      "OctoPrint uploads stream large G-code files instead of loading each complete file into memory",
      "Updated the Python cryptography dependency to its patched release",
    ],
  },
  {
    version: "0.11.2",
    date: "Aug 2026",
    changes: ["The theme toggle now switches on the first click instead of needing two"],
  },
  {
    version: "0.11.1",
    date: "Jul 2026",
    changes: [
      "Vault Maintenance: superusers can run persisted Quick or Full audits, inspect severity-grouped findings, cancel between objects, repair eligible thumbnail/Metadata/Revision findings, and verify backup archive structure",
      "Pending Imports and Quick Capture: URL captures persist across restarts with owner-scoped review, retry, Collection/tag assignment, archive/file selection, and a minimal browser helper",
      "Structured Model filters for Artifact type, material, slicer, printer model, Revision status, print outcome, storage location, and upload date, with canonical URLs, facet counts, and Saved Views",
      "Per-printer access control: grant view, print, control, or admin roles independently for each printer, enforced across live status, files, fleet, queue, routing, and maintenance",
      "Backup creation now fails instead of silently shrinking the archive if a database-owned blob is unreadable, missing, changes size, or vanishes while streaming",
      "Clearing all Structured Model filters now removes every active filter and date range from the URL in one step",
      "Completed Spanish translations across the Model detail print-settings panel, card-metric and metadata-field pickers, and remaining Settings surfaces",
    ],
  },
  {
    version: "0.11.0",
    date: "Jul 2026",
    changes: [
      "Fleet queue and routing: queue Vault G-code across your printers with manual, default-printer, or least-busy routing, then reorder, reroute, cancel, and retry eligible failed dispatches",
      "Maintenance-aware scheduling: put a printer in soft-drain mode, book one-off maintenance windows, and keep a simple maintenance log without interrupting active prints",
      "New Fleet, Queue, and Maintenance views in printer management, and Model send dialogs can now add G-code to the fleet queue",
      "Import and scan jobs now survive an app restart; interrupted work that can't be replayed is marked failed and retryable instead of vanishing or hanging",
      "Optional OIDC / SSO login for Authentik, Authelia, and similar providers — discovery, PKCE, validated ID tokens, just-in-time users, admin-group mapping, and local-login fallback, configured under Settings → SSO",
      "PrintStash is now installable as a PWA with an offline shell that reopens cached pages when the server is briefly unreachable",
      "Localization foundation: a persisted language switch with English and Spanish catalogs across login, desktop, mobile, profile, and Settings navigation",
      "Fixed provider protocol handling for Moonraker authenticated WebSocket connections, Bambu LAN MQTT command confirmation and status reads, and PrusaLink v1 file/job/start; cancelling a printer job now also cancels its PrintStash job row",
    ],
  },
  {
    version: "0.10.0",
    date: "Jul 2026",
    changes: [
      "Settings now checks the official GitHub release feed and warns administrators when a newer stable PrintStash version is available",
      "Bulk-select Models to move collections, update tags, move to trash, and label several G-code revisions atomically",
      "Save common library filters as per-user views and star favorite Models from cards or Model detail",
      "Compare any two Artifacts in one Model, including file, mesh, slicer, material, revision, and measured print outcomes",
      "Export a hash-verified portable library archive containing original Artifacts, metadata, taxonomy, print history, favorites, and saved views",
      "Import portable archives as an administrator with safe path validation and content deduplication",
      "Import a selected folder below a configured external-library root without exposing arbitrary server paths",
    ],
  },
  {
    version: "0.9.0",
    date: "Jul 2026",
    changes: [
      "PrusaLink beta: connect local Prusa FDM printers using Digest credentials or a legacy API key, with status, files, send/start, and print controls",
      "Elegoo Neptune 4, Pro, Plus, and Max now have a guided setup preset backed by the stable Moonraker integration",
      "Elegoo Centauri Carbon and Carbon 2 beta support adds local status and print controls through each model's native LAN protocol",
      "Printer setup now presents Moonraker, Elegoo Neptune 4, PrusaLink, and Bambu LAN fields without exposing stored secrets",
      "Bambu LAN beta: upload plain-text Vault G-code over local FTPS, then optionally start it through local MQTT with an explicit Send & Print choice",
      "Bambu sends verify the printer is idle before creating a transfer job; upload-only remains the safe default",
      "Printer actions and diagnostics now come from each provider's advertised capabilities, so unsupported controls stay clearly disabled",
      "Printer management refreshed: optional model artwork, cleaner provider badges, a clearer idle/offline Status tab, compact temperature telemetry, and a new Settings tab for editing connection and display details",
      "Dashboard-wide polish standardizes page widths, headers, navigation, settings sections, empty states, errors, confirmations, and browser tab titles",
      "Motion now uses one fast, reduced-motion-aware system across model grids, batch selection, tabs, modals, drawers, menus, and toasts",
      "Rapidly submitting Add printer no longer creates duplicate database rows or unexpectedly advances the printer URL ID",
      "Connection failures use bounded backoff, while Bambu polling failures now correctly mark the printer offline and recover on the next successful status",
      "Live job progress writes are coalesced and repeated database failures are circuit-broken to avoid write storms",
    ],
  },
  {
    version: "0.8.5",
    date: "Jul 2026",
    changes: [
      "Login and refresh are now rate-limited to slow down credential-stuffing attempts",
      "Backup and restore actions are now recorded in the audit log",
      "Fixed audit-log entries leaking printer/storage/notification secrets in their change diffs",
      "Fixed S3/R2-compatible storage (including MinIO) failing to auto-create its bucket on first boot",
      'Fixed a rejected send-to-printer leaving the print job stuck "uploading" forever',
      "Fixed the send-to-printer picker keeping a deleted revision selected, and failed sends now show which printer failed and why",
      "Faster model versioning, permission checks, and profile usage counts; less database load from live print status syncing",
      "CI now scans dependencies for known vulnerabilities and verifies database upgrades on every change",
    ],
  },
  {
    version: "0.8.4",
    date: "Jul 2026",
    changes: [
      "The JWT signing secret can no longer boot with the shipped default value; existing sessions are invalidated once on the upgrade that generates a real one",
      "SQLite foreign key constraints are now enforced, after repairing any orphaned rows left by earlier versions",
      "Outbound fetches are now pinned to the address the SSRF guard validated, closing a DNS-rebind gap",
      "Fixed printer history re-import duplicating past jobs when a printer changed filename casing between polls",
      "Backup restore no longer races in-flight garbage collection, library scans, or live print syncing",
      "Faster collection permission checks, atomic print-job ingestion, non-blocking printer status updates, and a cached dashboard storage figure",
    ],
  },
  {
    version: "0.8.3",
    date: "Jun 2026",
    changes: [
      "Fixed the hourly cleanup job deleting uploaded document files (local storage only; S3/R2 was unaffected)",
      "Fixed backups omitting document files, so restoring a backup no longer silently loses them",
      'Fixed S3/R2 existence checks hiding credential or permission errors as "file does not exist"',
    ],
  },
  {
    version: "0.8.2",
    date: "Jul 2026",
    changes: [
      "Drag a model card onto a folder in the grid view to move it there",
      "Added a trademark policy (TRADEMARKS.md) protecting the PrintStash name and branding; the project stays licensed under AGPLv3",
      "Fixed remember-me login not persisting the session correctly, and shortened the token lifetime for accounts that don't opt in",
      "Fixed a duplicate collections invalidation that could cause extra refetches",
      "Repaired docker-compose.light.yml",
    ],
  },
  {
    version: "0.8.1",
    date: "Jun 2026",
    changes: [
      "Printer controls: set the hotend and bed target temperature right from a Moonraker printer's Status tab, with one-tap PLA/PETG/ABS preheat presets and a Cooldown button",
      "Home the printer (all axes) and an Emergency stop button — both confirm before acting, and all of these controls are hidden for printers that don't support G-code commands",
      "Mobile: pages now use the dynamic viewport height so they scroll fully under the browser chrome instead of cutting off at the bottom",
      "Mobile: the model detail page scrolls when its settings/files panel is taller than the screen, and content no longer hides behind the bottom navigation bar on the vault, model, and document pages",
      "Thumbnails render with brighter, higher-contrast mesh lighting on the dark theme",
    ],
  },
  {
    version: "0.8.0",
    date: "Jun 2026",
    changes: [
      "Spoolman integration: connect a self-hosted Spoolman instance under Settings → Spoolman to track filament inventory and per-print consumption — off by default, with an optional API key and a Test connection button",
      "Pick which spool a print uses when sending a job to a printer or logging a print manually; the spool is shown on the print record",
      "Filament presets sync from Spoolman: a 'Sync from Spoolman' button on the Profiles page imports your Spoolman filaments as read-only presets (cost, material, density, diameter) so you maintain filament data in one place — local-only presets stay editable",
      "Prints that used a synced spool get exact cost and more accurate weight, using the spool's real price and density/diameter instead of estimates",
      "When a Moonraker-measured print completes, PrintStash decrements the selected Spoolman spool by the real grams used — no double-entry of your inventory",
      "Double-count safety: if Moonraker's own Spoolman integration is already tracking the active spool, PrintStash warns you and keeps its write-back off so a print is never counted twice",
      "Spoolman connection status is reported in the health endpoint and degrades gracefully — a Spoolman outage never blocks or fails a print",
      "Spoolman: Test connection now checks the address you typed (verify before saving), and Save/Test give clear success and error feedback",
      "Collection documents & READMEs: attach docs to any collection — write Markdown in a built-in editor (live preview, paste or drop images) or upload PDFs and files",
      "PDFs open inline in a themed viewer with page navigation and zoom, instead of the browser's default PDF chrome; new Markdown docs open ready to edit and aren't saved until you choose to",
      "The logo and a document's Back button now return you to the Documents tab when that's where you were",
    ],
  },
  {
    version: "0.7.3",
    date: "Jun 2026",
    changes: [
      "PrusaSlicer binary G-code (.bgcode) is now a supported file type: upload, import, and shared-volume scans read its slicer metadata and embedded thumbnail just like a text .gcode",
      "Binary G-code can't be printed by Moonraker/Klipper or Bambu and has no in-browser toolpath, so send-to-printer and the G-code preview are disabled for .bgcode files (metadata and thumbnail still show)",
    ],
  },
  {
    version: "0.7.2",
    date: "Jun 2026",
    changes: [
      "Database migrations now run automatically when the app starts — there's no separate migration step, and editing or removing the Compose command can no longer skip them",
      "Fresh installs and existing databases both come up cleanly on SQLite and PostgreSQL; a database that was once started without migrations is detected and adopted safely, without changing any data",
      "Deleting a model now returns you to the folder you were browsing instead of jumping back to All Models",
      "The PrintStash logo now takes you back to the collection you were in, rather than always to All Models",
    ],
  },
  {
    version: "0.7.1",
    date: "Jun 2026",
    changes: [
      "Upload many files at once, or a whole folder — the folder structure is kept as nested collections instead of being flattened",
      "Big libraries no longer run the app out of memory during a scan: files too large for your machine's RAM are skipped safely (still indexed, and 3MF keeps its embedded preview), memory is freed between files, and large models are processed in smaller pieces",
      "New settings to tune memory use on small or busy servers (max concurrent renders, memory budget, render chunk size) — see the configuration docs",
      "The “All Models” view now counts your whole library, not just models sitting at the top level",
    ],
  },
  {
    version: "0.7.0",
    date: "Jun 2026",
    changes: [
      "Notifications: get alerted when a print completes, fails, or is cancelled, or when a printer goes offline — delivered to webhooks, Discord, Telegram, or ntfy",
      "Set up channels under Settings → Notifications with per-event and per-printer toggles, a Test button, and a recent-deliveries log; failed sends retry automatically",
      "Smoother, better-framed model thumbnails — organic models render as smooth surfaces in a 3/4 hero view instead of a faceted, top-down blob",
      "Fixed the 3D viewer laying models on their side with the floor grid cutting through them — models now stand upright and sit on the grid",
      "“Open in slicer” now works on self-hosted instances, opening OrcaSlicer/Bambu Studio with the right file and format",
      "Zip imports keep the archive’s folder structure as nested collections instead of flattening everything into one",
      "Fixed wildly wrong filament length on OrcaSlicer G-code — a benchy could report millions of millimetres because a start-G-code comment was misread as a metres value; lengths (and the costs derived from them) are now correct",
      "Bed temperature now shows for OrcaSlicer and Bambu Studio G-code",
      "Infill percentage now shows for PrusaSlicer G-code",
      "Very dense meshes (multi-million-triangle lattice/gyroid models) skip thumbnail rendering to avoid out-of-memory crashes during library scans; the files are still indexed and 3MF keeps its embedded preview",
    ],
  },
  {
    version: "0.6.7",
    date: "Jun 2026",
    changes: [
      "Import whole collections and individual files by URL from Printables, MakerWorld, and Thingiverse",
      "Connect a MakerWorld account under Settings → Imports so model and collection downloads work — sign in with email + password (with the emailed verification code), or paste a session token for Google-linked accounts",
      "MakerWorld imports past the Cloudflare check using a headless browser",
      "Fixed collection imports reporting success when every model actually failed to download — they now fail with a clear reason (e.g. MakerWorld login required)",
    ],
  },
  {
    version: "0.6.6",
    date: "Jun 2026",
    changes: [
      "New Prometheus metrics endpoint at /metrics for Grafana/Prometheus dashboards — request latency, ingestion jobs, and live printer status; optionally protected with a bearer token (VAULT_METRICS_TOKEN)",
      "The health check now reports background-job and shared-volume scan status alongside database, storage, backup, and printer readiness",
      "Shared-volume scans interrupted by a restart no longer get stuck — they're reset on startup and picked up again on the next scheduled scan",
      "Unraid support: install PrintStash from Community Applications templates for the API and web UI, with a step-by-step setup guide",
    ],
  },
  {
    version: "0.6.5",
    date: "Jun 2026",
    changes: [
      "Fixed the app being unresponsive right after first-run setup — Upload, New collection, and the admin/settings menu now work immediately instead of needing a page reload",
      "Faster first load: pages are code-split so the initial visit only downloads the screen you're on",
      "Smaller production build — developer tooling no longer ships to end users",
    ],
  },
  {
    version: "0.6.4",
    date: "Jun 2026",
    changes: [
      "Settings -> Storage now lists available backups with one-click download to your computer",
      "Backups can be restored from the UI with a destructive confirmation step",
      "Admins can download backup archives through the API at /api/v1/backups/{id}/download",
    ],
  },
  {
    version: "0.6.3",
    date: "Jun 2026",
    changes: [
      "Bambu printers now report paused and finished prints correctly, and their print history follows the full job lifecycle",
      "Reprinting the same file records a new history entry instead of overwriting the previous print's outcome",
      "Library and trash lists page reliably — no more repeated or skipped models after a bulk import",
      "Model search is now case-insensitive on PostgreSQL, matching SQLite",
      "More accurate G-code details: fractional time estimates, Cura filament length, and genuine zero values (0% infill, an unheated bed) are no longer dropped",
      "Import hardening: look-alike domains are no longer mistaken for MakerWorld, and downloaded filenames are preserved in full",
    ],
  },
  {
    version: "0.6.2",
    date: "Jun 2026",
    changes: [
      "New Statistics dashboard: cost, filament, prints and print-time trends with top collections/filaments and a configurable currency",
      "Shared volumes (formerly “NAS folders”): mirror a folder on the server or a NAS",
      "Scheduled scans now use presets (hourly, daily, weekly…) or a custom cron expression, alongside manual “Scan now”",
      "Real-time watching keeps local folders in sync within seconds; network folders (NAS) automatically fall back to scheduled scans",
      "Fixed a 500 error when opening the Shared volumes settings tab",
    ],
  },
  {
    version: "0.6.1",
    date: "Jun 2026",
    changes: [
      "Import from URL now accepts Printables, MakerWorld, and Thingiverse model pages — paste the page you're on, no need to find the direct download link",
      "Fixed the About tab showing the previous release instead of the current one",
      "Fixed 3D model previews taking 20-30s to load — STL files now serve near-instantly",
    ],
  },
  {
    version: "0.6.0",
    date: "Jun 2026",
    changes: [
      "External libraries: mirror a NAS or local folder in place — files are indexed where they live, never copied",
      "Two-way sync: scans pick up added, removed, and edited files; web uploads and revisions write back into the folder",
      "Folder structure maps to collections (mirror mode), or route everything into one collection (single mode)",
      "Your files are never overwritten or deleted — trash and cleanup skip externally-linked files, and uploads never clobber existing ones",
      "Unmount-safe: a scan aborts instead of mass-deleting when the folder is missing or unexpectedly empty",
      "Fixed scheduled scans silently stopping after a library's first scan",
    ],
  },
  {
    version: "0.5.0",
    date: "Jun 2026",
    changes: [
      "Import models from a URL or a .zip archive, with selective per-file extraction",
      "STEP / STP CAD files: ingest, 3D preview, and thumbnails",
      "Public share links — expiring, read-only, view-only by default (optional download)",
      "Measured filament + print duration captured from the printer, with real per-print cost",
      "Auto-mark a revision known-good after its first successful print (toggle in Design settings)",
      "Delete G-code revisions from a model's Revisions tab",
      "Log print history against an ad-hoc printer name — no registered printer required",
      "Moonraker printer inventory now stays in sync, removes files deleted elsewhere, and supports deleting printer files",
      "Printer detail UI refreshed with Moonraker / Klipper config, diagnostics, and profile/settings-aligned styling",
    ],
  },
  {
    version: "0.4.0",
    date: "Jun 2026",
    changes: [
      "Frontend rebuilt on Vite + React Router (migrated off Next.js)",
      "TanStack Query caching: shared collections/tags cache, refetch on window focus, auto-refresh after edits",
      "Fixes the model detail page error and broken 3D preview / downloads under multi-user access",
      "Served by nginx with a same-origin API + WebSocket proxy",
    ],
  },
  {
    version: "0.3.0",
    date: "Jun 2026",
    changes: [
      "Multi-user access: collection-level roles (view / edit / admin) per user",
      "Admin user management and access controls",
      "Authenticated assets: thumbnails, 3D previews, and downloads now require sign-in",
      "Lossless WebP thumbnails",
      "Settings refinements and collections sidebar fixes",
    ],
  },
  {
    version: "0.2.0",
    date: "Jun 2026",
    changes: [
      "Profiles: inline auto-save editing, aligned columns",
      "Outliner: fixed subfolder expansion in the collections sidebar",
      "Settings: new About tab with version history",
      "Theme-aware browser favicon (light/dark)",
      "Catalog: tags are now removable",
      "UI/UX polish across model detail, grid, and filters",
    ],
  },
  {
    version: "0.1.0",
    date: "Initial release",
    changes: [
      "Self-hosted vault for STL/3MF/G-code assets",
      "Collections, tags, and drag-and-drop organization",
      "Moonraker/Klipper printer control (Bambu LAN beta)",
      "Filament & printer presets with cost tracking",
    ],
  },
];

/** Current release version, shared with the application shell. */
export { APP_VERSION } from "./app-version";
