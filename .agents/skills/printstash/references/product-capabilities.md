# Delivered PrintStash capabilities

Use this inventory to answer “can PrintStash do this?” and to scope the next increment. Baseline: [v0.17.1](https://github.com/xiao-villamor/PrintStash/releases/tag/v0.17.1). The linked source follows the checkout. When behavior changes, update the affected row and check the release tag before describing availability to operators. See the [app routes](../../../../frontend/src/routes) for navigation and the [provider matrix](../../../../docs/provider-support.md) for hardware-specific actions and validation status.

## Maker and library workflows

| Operator task | Delivered behavior and boundaries | Evidence |
| --- | --- | --- |
| Bring files into a vault | Upload models and archives, inspect and select entries, select members of a resolved collection, ingest URLs, and attach OrcaSlicer output. Large uploads support resumable parts, finalization and cancellation. Selecting members from an import manifest is a one-time operation. | [Ingest](../../../../backend/app/api/v1/ingest.py) · [Upload sessions](../../../../backend/app/api/v1/artifact_uploads.py) · [Orca hook](../../../../docs/orcaslicer.md) |
| Capture a publication | Pair a browser, choose files and gallery images, recover interrupted transfers, review a Pending Import, assign a destination, retry or dismiss. The extension recognizes MakerWorld, Printables, Thingiverse, MyMiniFactory, Cults, Thangs, Creality Cloud and MakerOnline. Sign-in and transfer capabilities vary by provider. | [Browser identities](../../../../browser-extension/source-providers.ts) · [Connections](../../../../backend/app/api/v1/provider_connections.py) · [Inbox](../../../../backend/app/api/v1/inbox.py) |
| Use an existing library | Mount a folder or attach S3, WebDAV, SFTP or Google Drive. Schedule discovery, scan a path, index archive members, inspect missing files, approve removals and rediscover sources. Local sources can opt into create-only write-back. | [Source guide](../../../../docs/library-sources.md) · [External libraries](../../../../backend/app/api/v1/external_libraries.py) · [Source archives](../../../../backend/app/api/v1/source_archives.py) |
| Organize and retrieve work | Browse by collection tree or outliner, filter with facets, star Models, restore saved views, edit tags and collections in bulk, customize covers and collection readmes. Create, edit, upload, trash and restore documents with images. Track provenance, compare Artifacts and outcomes, label or recommend G-code Revisions, export and import portable libraries. | [Models](../../../../backend/app/api/v1/models.py) · [Taxonomy](../../../../backend/app/api/v1/taxonomy.py) · [Outliner](../../../../backend/app/api/v1/outliner.py) · [Saved views](../../../../backend/app/api/v1/saved_views.py) · [Documents](../../../../backend/app/api/v1/documents.py) |
| Search by intent, image or dimensions | Query the lexical or hybrid index, filter by measured outer extents, search using a Model or image, inspect evidence and semantic readiness, manage search preferences and captions. Retrieval can combine text, thumbnails, multiview and point-cloud evidence as configured. | [Search API](../../../../backend/app/api/v1/search.py) · [Search implementation](../../../../backend/app/modules/search) · [Captions](../../../../backend/app/api/v1/captions.py) |
| Find geometric relationships | Run local similarity analysis by library, source, collection or Models. Review identical, transformed, remeshed, repaired, similar, component and plate evidence with side-by-side previews. Confirm, reject, defer or reopen a pair. Review decisions preserve the underlying files. Cached evidence and cold analysis have different costs. | [Similar Models](../../../../docs/similar-models.md) · [Runs and review API](../../../../backend/app/api/v1/similarity.py) |
| Inspect, convert and share | Inspect mesh previews, plate images and toolpaths, download source files, open projects in a slicer, generate viewer STL or canonical 3MF, retry derivatives, and convert supported OrcaSlicer and Bambu Studio projects in either direction. Share an individual Model through a revocable link with configurable download access. | [Files](../../../../backend/app/api/v1/files.py) · [Project conversion](../../../../backend/app/modules/media/project_conversion.py) · [Sharing](../../../../backend/app/api/v1/share.py) · [Format boundaries](../../../../docs/3mf-capabilities.md) |

## Production, fleet and Statistics

| Operator task | Delivered behavior and boundaries | Evidence |
| --- | --- | --- |
| Define an assembly and manufacture it | A Multipart Model defines parts, quantities, alternative Models and guides. A build snapshots the composition, selects revisions, queues pieces, tracks active and unreviewed output, accepts an operator's usable count, and queues replacements for shortages. Duplicate or archive a build. One linked job produces one piece type. | [Composition API](../../../../backend/app/api/v1/multipart_models.py) · [Build API](../../../../backend/app/api/v1/multipart_builds.py) · [Operator workflow](../../../../docs/multipart-builds.md) |
| Prepare and dispatch prints | Check nozzle and material compatibility, compare known-good revision costs, queue a selected plate, create multi-copy batches, route by printer or group, prioritize, reorder, retry, resolve an active job and use operator release gates. Schedule and record maintenance. Ranking requires known compatibility and cost inputs. | [Fleet API](../../../../backend/app/api/v1/fleet.py) · [Revision ranking](../../../../backend/app/modules/printing/print_options.py) |
| Operate printers | Fleet and individual dashboards show live state. Providers include Moonraker/Klipper, Bambu LAN, OctoPrint, PrusaLink and supported Elegoo families. Inventory, file transfer/start, pause/resume/cancel, temperatures, motion, tuning and emergency stop depend on the adapter and printer role. Klipper inspections include console, macros, heater history, bed mesh and supported configuration-file edits. | [Printers](../../../../backend/app/api/v1/printers.py) · [Inspection](../../../../backend/app/api/v1/printer_inspection.py) · [Configuration files](../../../../backend/app/api/v1/printer_config_files.py) · [Provider matrix](../../../../docs/provider-support.md) |
| Manage material, profiles and cost | Use printer and filament presets, inspect captured slicer profiles and loaded material, select spools and optionally sync inventory and measured usage with Spoolman. Save per-piece estimates and pricing templates covering material, machine time, amortization, maintenance, power, margin and tax. An estimate can be saved on an STL. A saved estimate and a slicer-generated prediction are distinct inputs. | [Printer profiles](../../../../backend/app/api/v1/printer_profiles.py) · [Filament](../../../../backend/app/api/v1/filaments.py) · [Slicer profiles](../../../../backend/app/api/v1/slicer_profiles.py) · [Spoolman](../../../../backend/app/api/v1/spoolman.py) · [Pricing templates](../../../../backend/app/api/v1/pricing_templates.py) · [Cost model](../../../../backend/app/schemas/production_costing.py) |
| Review print outcomes | Log manual jobs, recover supported printer history, associate outcomes with Models and Revisions, classify failures and inspect measured versus estimated coverage. Statistics includes outcome, cost, filament, time, printer and material breakdowns. Personal dashboards and time series cover utilization, waste, accuracy, reprints and thermal behavior. | [Model history](../../../../backend/app/api/v1/models.py) · [Dashboards](../../../../backend/app/api/v1/statistics_dashboards.py) · [Metric definitions](../../../../docs/statistics.md) |
| Act on findings | Read access-scoped statistical findings and their series, snooze or rate findings, confirm a duration correction, schedule maintenance and subscribe to insight notifications. Configure telemetry sampling and retention. Notification channels include webhooks, Discord, Telegram and ntfy, with delivery history. | [Analytics and actions](../../../../backend/app/api/v1/analytics.py) · [Notifications](../../../../backend/app/api/v1/notifications.py) |

## Assistant control through MCP

The native registrations below are grouped by user intent. Tool availability also depends on OAuth grants, collection or printer permissions, installed capabilities and data coverage. Source: [workspace tools](../../../../backend/app/bootstrap/mcp.py), [printer tools](../../../../backend/app/bootstrap/mcp_printers.py), [end-to-end protocol tests](../../../../backend/tests/e2e/test_remote_mcp.py).

| Intent | Registered tools |
| --- | --- |
| Discover and inspect | `search_models`, `search_collections`, `get_model`, `find_models`, `find_similar_models`, `refresh_similar_models`, `get_similarity_status` |
| Transfer and edit | `get_download_link`, `upload_model`, `prepare_model_upload`, `upload_revision`, `prepare_revision_upload`, `get_upload_status`, `update_model`, `preview_batch_change`, `apply_batch_change` |
| Compose | `link_variants`, `create_project` |
| Inspect production | `list_printers`, `get_printer_status`, `get_print_statistics`, `get_artifact_cost`, `get_print_options`, `list_print_queue` |
| Operate queues and active jobs | `enqueue_print`, `update_queued_print`, `remove_queued_print`, `retry_print`, `control_print` |
| Configure the vault | `check_printstash_update`, `get_vault_settings`, `update_vault_settings`, `list_storage_connections`, `create_storage_connection`, `probe_storage_connection`, `update_storage_connection` |
| Attach and scan libraries | `list_external_libraries`, `list_library_locations`, `connect_external_library`, `update_external_library`, `scan_external_library` |

An assistant can compose these tools to find a design, compare known-good revisions for a specified printer, inspect cost and queue a print. Queue admission can start a job automatically. `create_project` writes a multipart definition. Recording accepted pieces belongs to the physical build API. `get_print_statistics` returns the admin period summary, including outcomes, failures by printer, cost over time, rankings and measurement coverage. Individual Insight findings and correction actions live in the analytics API. The server also publishes [workflow prompts](../../../../backend/app/bootstrap/mcp_prompts.py) for organization, fit search, design reuse, assemblies, external libraries and updates. [Connection and grants](../../../../docs/mcp.md)

## Workspace administration and deployment

| Operator task | Delivered behavior and boundaries | Evidence |
| --- | --- | --- |
| Install and control access | Local-first SQLite and filesystem deployment, optional PostgreSQL and remote storage, full/lite images, first-run setup, storage checks, sample collection, password or configured OIDC sign-in, API keys, roles, collection and printer permissions, session revocation and audit records. | [Deployment](../../../../docs/deployment.md) · [Setup](../../../../backend/app/api/v1/setup.py) · [Auth](../../../../backend/app/api/v1/auth.py) · [Admin](../../../../backend/app/api/v1/admin.py) · [Vault config](../../../../backend/app/api/v1/config.py) |
| Manage storage and recovery | Configure and probe storage connections, inspect capacity, logical usage, failure domains and cleanup opportunities, migrate managed storage through preflight and cutover, manage artifact cache, create and replicate backups, adopt, verify and restore archives. Quick/full audits support schedules, findings and scoped repairs. Database and destination capabilities govern recovery. | [Storage](../../../../backend/app/api/v1/storage.py) · [Connections](../../../../backend/app/api/v1/storage_connections.py) · [Migration](../../../../backend/app/api/v1/vault_migration.py) · [Artifact cache](../../../../backend/app/api/v1/artifact_cache.py) · [Backup](../../../../backend/app/api/v1/backup.py) · [Audits](../../../../backend/app/api/v1/maintenance.py) |
| Operate compute and background work | Inspect health and release availability, adjust mesh worker budgets and work lanes, inspect queued activity and preview generation, retry or cancel eligible jobs and subscribe to events. Configure inference endpoints, manage model downloads and validation, estimate, activate, cancel or retry index generations. | [Health](../../../../backend/app/api/v1/health.py) · [System](../../../../backend/app/api/v1/system.py) · [Mesh workers](../../../../backend/app/api/v1/mesh_workers.py) · [Work lanes](../../../../backend/app/api/v1/work.py) · [Jobs and events](../../../../backend/app/api/v1/jobs.py) · [Inference](../../../../backend/app/api/v1/inference.py) · [Models](../../../../backend/app/api/v1/inference_models.py) |

## Verify a proposed product gap

For roadmap research or competitor comparisons, start with the inventory above.
Describe the operator's task
and the exact step the proposal would add. Check the latest published tag and
upstream main separately when their commits differ. Issue counts, open PRs and
omissions from an overview are leads. Trace each shortlisted task from its
user-facing entry point to the owning operation and a test of the outcome.

- For assistant control, follow the registered [workspace
  tools](../../../../backend/app/bootstrap/mcp.py) and [printer
  tools](../../../../backend/app/bootstrap/mcp_printers.py) to their routes. Check
  tool composition, grants and provider limits against the [MCP protocol
  tests](../../../../backend/tests/e2e/test_remote_mcp.py).
- For manufacturing, distinguish defining a [multipart
  model](../../../../docs/multipart-builds.md) from running a [physical
  build](../../../../backend/app/api/v1/multipart_builds.py). For Statistics,
  inspect the tool's returned fields and the [analytics
  routes](../../../../backend/app/api/v1/analytics.py) for the requested decision.
- For a performance proposal, identify the operator's workload, cold or cached
  state, time to first useful result and time to completion. Record a bounded
  observation as partial when the run stops early.

Report what the operator can already accomplish, through which interface, and
the smallest remaining step. Cite the checked revision and evidence. Mark an
unverified capability as unknown. Keep measurements and exploratory rankings
in the private work record.
