# PrintStash application map

Find a screen by URL in §2 or an action in §3. Follow its router name to §6 for a concrete request and handler. For permission failures start at §8. Paths are relative to the repository root unless a table names a narrower base.

## 1. Project overview

PrintStash is a self-hosted 3D printing workspace. A **Model** groups versioned **Artifacts** (stored files). A **Revision** identifies a version users can inspect or print. A Multipart Model references reusable Models. A Build tracks manufacturing progress. See [CONTEXT.md](CONTEXT.md) for precise terms.

- **Browser** — React 19, TypeScript 7, Vite 8, TanStack Router, Query and Virtual, Tailwind CSS 4. Start at `frontend/src/main.tsx` and `frontend/src/router.tsx`. The pnpm workspace separates UI primitives from React-independent domain helpers.
- **Server** — Python FastAPI in `backend/app/main.py`, SQLModel, Alembic and database-backed Jobs. SQLite and local storage are the default. PostgreSQL and S3 are optional. See `docker-compose.yml` and `docker-compose.advanced.yml`.
- **Other clients** — browser capture extension, slicer uploads, token-based shares and optional remote MCP. They reach the same vault through different authorization paths.

## 2. Pages and routes

Both file columns start at `frontend/src/`. `routes/__root.tsx` mounts `RouteRoot` and `RouteError`. The pathless `routes/_app.tsx` wraps its children in `RootLayout` from `root-layout.tsx`. The share route is a sibling. Braces below mark URL parameters.

| URL | User task | Route file | Page and export |
|---|---|---|---|
| `/` | Browse the library | `routes/_app.index.tsx` | `pages/home.tsx` · `HomePage` |
| `/builds` | List active and archived builds | `routes/_app.builds.tsx` | `pages/multipart-builds.tsx` · `MultipartBuildsPage` |
| `/builds/{id}` | Select revisions and confirm pieces | `routes/_app.builds_.$id.tsx` | `pages/multipart-builds.tsx` · `MultipartBuildsPage` |
| `/documents/{id}` | Read an attached document | `routes/_app.documents.$id.tsx` | `pages/document-detail.tsx` · `DocumentDetailPage` |
| `/getting-started` | Connect a folder or upload first files | `routes/_app.getting-started.tsx` | `pages/getting-started.tsx` · `GettingStartedPage` |
| `/home` | Personalize the workshop dashboard | `routes/_app.home.tsx` | `pages/workshop-home.tsx` · `WorkshopHome` |
| `/inbox` | Review pending imports | `routes/_app.inbox.tsx` | `pages/inbox.tsx` · `InboxPage` |
| `/inbox/{id}` | Resolve a capture and select content | `routes/_app.inbox_.$id.tsx` | `pages/inbox-detail.tsx` · `InboxDetailPage` |
| `/library/similar` | Review candidate matches | `routes/_app.library.similar.tsx` | `pages/similar-models.tsx` · `SimilarModelsPage` |
| `/library/similar/{id}` | Compare a candidate pair | `routes/_app.library.similar_.$id.tsx` | `pages/similar-model-comparison.tsx` · `SimilarModelComparisonPage` |
| `/login` | Sign in locally or with SSO | `routes/_app.login.tsx` | `pages/login.tsx` · `LoginPage` |
| `/materials` | Find Spoolman inventory | `routes/_app.materials.tsx` | `pages/materials.tsx` · `MaterialsPage` |
| `/models/{id}` | Inspect, edit, share or print a Model | `routes/_app.models.$id.tsx` | `pages/model-detail.tsx` · `ModelDetailPage` |
| `/multipart-models/{id}` | Manage pieces and alternatives | `routes/_app.multipart-models.$id.tsx` | `pages/multipart-model-detail.tsx` · `MultipartModelDetailPage` |
| `/printers` | Monitor fleet and queue | `routes/_app.printers.tsx` | `pages/printers.tsx` · `PrintersRoute` |
| `/printers/{id}` | Inspect and operate one printer | `routes/_app.printers_.$id.tsx` | `pages/printer-detail.tsx` · `PrinterDetailRoute` |
| `/profiles` | Manage filament profiles | `routes/_app.profiles.tsx` | `pages/profiles.tsx` · `ProfilesPage` |
| `/search` | Search by text, filters or image | `routes/_app.search.tsx` | `pages/search.tsx` · `SearchPage` |
| `/settings` | Manage account and installation | `routes/_app.settings.tsx` | `pages/settings.tsx` · `SettingsPage` |
| `/setup` | Initialize storage and the first owner | `routes/_app.setup.tsx` | `pages/setup.tsx` · `SetupPage` |
| `/setup-appearance` | Choose previews and optional sample content | `routes/_app.setup-appearance.tsx` | `pages/setup-appearance.tsx` · `SetupAppearancePage` |
| `/setup-telemetry` | Choose printer telemetry sampling | `routes/_app.setup-telemetry.tsx` | `pages/setup-telemetry.tsx` · `SetupTelemetryPage` |
| `/share/{token}` | View a shared Model | `routes/share.$token.tsx` | `pages/share.tsx` · `SharePage` |
| `/statistics` | Explore metrics, dashboards and costs | `routes/_app.statistics.tsx` | `pages/statistics.tsx` · `StatisticsPage` |
| `/*` | Recover from an unknown URL | `routes/_app.$.tsx` | `pages/not-found.tsx` · `NotFound` |

On the API server, FastAPI in `backend/app/main.py` provides Swagger UI at `/docs` and ReDoc at `/redoc`. The SPA proxy in `frontend/nginx.conf` does not forward these paths by default.

Outside the SPA, `/offline.html` is the fallback in `frontend/public/offline.html` and `frontend/public/sw.js`. Optional `/mcp/consent/{nonce}` renders through `McpOAuthBrowser` in `backend/app/api/mcp_oauth.py`. Its pages live in `backend/app/api/mcp_oauth_pages.py`. `frontend/scripts/oauth-consent-assets.ts` builds their stylesheet and translations, checked in [its tests](frontend/tests/repo/oauth-consent-assets.test.ts). Extension popup and help pages use browser-assigned origins and the entry points in §9.

## 3. Feature map

Each row starts with the visible action. For Library, Prepare print and the viewers, see [First tests by workflow](#first-tests-by-workflow). Change presentation or client behavior in the second column, then follow the router to change server policy or persistence. **Column bases** are `frontend/src/` for UI, `backend/app/api/v1/` for routers, `backend/app/modules/` for logic and `backend/app/db/models/` for SQLModel files. The last column lists files defining the principal records, including configuration where applicable. A dash means no dedicated table for that action.

### First run and daily work

| Access and action | UI and related client | Router | Logic | Records |
|---|---|---|---|---|
| Setup → create owner, check vault storage | `features/setup/entry.ts` `components/setup-storage-choice.tsx` | `setup.py` | `administration/setup_bootstrap.py` `administration/setup_storage.py` | `identity.py` `administration.py` |
| Setup → preview style and sample library | `components/preview-appearance.tsx` `lib/queries/settings-config.ts` | `config.py` | `ingestion/samples.py` `administration/config_edits.py` | `administration.py` `library.py` |
| Setup → sampling interval and retention in Settings | `components/telemetry-sampling.tsx` `components/telemetry-retention-settings.tsx` | `analytics.py` | `analytics/telemetry_sampling.py` `analytics/retention.py` | `administration.py` `analytics.py` |
| Getting started → import files or connect a source | `features/setup/guide.ts` `components/setup-folder.tsx` | `ingest.py` `external_libraries.py` | `ingestion/ingestion.py` `sources/external_library/` | `ingestion.py` `sources.py` |
| Home → add, arrange and save widgets | `features/workshop-home/home-dashboard.tsx` `features/workshop-home/use-home-editor.ts` | `home.py` | `workshop_home/layout.py` | `home.py` |
| Settings → Design → choose startup destination (local storage) | `features/workshop-home/entry.ts` `features/workshop-home/startup-setting.tsx` | — | — | — |
| Task list → inspect, cancel, retry or discard staging | `components/task-list.tsx` `lib/task-center.ts` | `jobs.py` | `work/service.py` `ingestion/staging_leases.py` | `work.py` `ingestion.py` |

### Bring files into the library

| Access and action | UI and related client | Router | Logic | Records |
|---|---|---|---|---|
| Upload → add Models, folders or archives | `components/upload-modal.tsx` `lib/model-upload-workflow.ts` `lib/bulk-upload.ts` | `ingest.py` | `ingestion/ingestion.py` `ingestion/batch_session.py` | `ingestion.py` `library.py` |
| Upload → transfer large files in parts, wait for a lost connection | `lib/artifact-upload.ts` `lib/upload-retry.ts` `lib/api/artifact-uploads.ts` | `artifact_uploads.py` | `ingestion/artifact_uploads/manager.py` | `artifact_uploads.py` |
| Inbox → import a URL or browser capture | `pages/inbox.tsx` `pages/inbox-row.tsx` `lib/queries/inbox.ts` | `inbox.py` `ingest.py` | `ingestion/import_resolvers.py` `ingestion/inbox/intake.py` `ingestion/inbox/capture_sessions.py` `ingestion/inbox/resolution.py` `ingestion/inbox/import_execution.py` `ingestion/inbox/grouping.py` | `ingestion.py` |
| Inbox detail → review archive contents, recover staged inputs | `components/archive-review.tsx` `components/staged-input-recovery.tsx` | `inbox.py` | `ingestion/inbox/review.py` `ingestion/archive_plan.py` `ingestion/nested_archives.py` | `ingestion.py` |
| Library → browse retained archives and download originals | `components/folder-archives.tsx` `features/library/source-archives.ts` | `source_archives.py` | `sources/source_archives.py` | `sources.py` |
| Settings → Browser extension, install it and pair browsers | `components/settings/extension-settings.tsx` `components/settings/connected-browsers-card.tsx` `lib/queries/settings-browsers.ts` | `provider_connections.py` `config.py` | `ingestion/provider_connections.py` `ingestion/capture_provider_connections.py` | `identity.py` `administration.py` |
| Settings → Libraries, scan or watch read-only originals | `components/external-libraries-panel.tsx` `components/edit-library-source-modal.tsx` | `external_libraries.py` | `sources/external_library/` `sources/external_library/mounted_files.py` `sources/library_watcher.py` `sources/remote_discovery.py` | `sources.py` |

### Browse, organize and find

| Access and action | UI and related client | Router | Logic | Records |
|---|---|---|---|---|
| Library → grid, cards, inspector and pagination | `components/model-grid.tsx` `components/library-browser/` `components/use-library-inspector.ts` `components/library-items.tsx` `components/library-model-inspector.tsx` `features/library/browse.ts` `features/library/card-revisions.ts` | `models.py` | `library/model_views/browse.py` `library/model_views/card_revisions.py` `library/model_views/detail.py` | `library.py` |
| Library → navigate collection tree and outliner | `components/collections-pane.tsx` `features/library/collection-navigation.ts` | `outliner.py` `taxonomy.py` | `library/outliner.py` `library/collection_tree.py` | `library.py` |
| Collection → cover, description and README | `components/collection-card-editor.tsx` `components/collection-readme.tsx` `components/collection-edit-review.tsx` | `taxonomy.py` `documents.py` | `library/collection_covers.py` `library/document_access.py` `library/edit_preconditions.py` | `library.py` |
| Library → edit tags, stars and metadata | `components/entity-tags-editor.tsx` `features/library/mutations.ts` `features/library/taxonomy.ts` | `taxonomy.py` `models.py` | `library/taxonomy.py` `library/commands.py` | `library.py` |
| Selection → move, bulk edit, delete and undo, or recover failed edits | `components/batch-toolbar.tsx` `features/library/batch-edits.ts` `features/library/moves.ts` | `model_batches.py` `models.py` `taxonomy.py` | `library/commands.py` `library/edit_preconditions.py` `library/trash.py` `library/source_tombstones.py` | `library.py` |
| Library → filter by facets or find in collection | `components/filter-sidebar.tsx` `components/library-find-bar.tsx` `features/library/filters.ts` | `models.py` `outliner.py` | `library/model_views/facets.py` `library/model_views/filters.py` | `library.py` |
| Library and Search → save and reuse views | `components/saved-view-selector.tsx` `lib/navigation-shell-provider.tsx` `features/library/saved-views.ts` | `saved_views.py` | `library/saved_views.py` | `library.py` |
| Search → text, structured filters and evidence | `components/search-filter-controls.tsx` `components/search-evidence.tsx` `lib/queries/search.ts` | `search.py` | `search/retrieval.py` `search/lexical_query.py` `search/structured.py` | `search.py` `search_preferences.py` |
| Search → image and semantic matches | `components/search-image-input.tsx` `components/search-preferences.tsx` | `search.py` | `search/visual_query.py` `search/semantic.py` | `search.py` `inference.py` |
| Captions → review subject descriptions | `components/subject-caption.tsx` `lib/queries/captions.ts` | `captions.py` | `search/captions.py` | `captions.py` |
| Similar Models → run detection and review pairs | `components/similarity-queue.tsx` `components/similarity-comparison.tsx` `lib/queries/similarity.ts` | `similarity.py` | `similarity/runs.py` `similarity/review.py` | `similarity.py` |
| Settings → AI Search, endpoints, model downloads and indexing | `components/ai-search-settings.tsx` `components/inference-endpoint-form.tsx` `components/search-generation-controls.tsx` | `inference.py` `inference_models.py` | `inference/model_acquisition.py` `search/generations.py` | `inference.py` |

### Model detail, documents and production

| Access and action | UI and related client | Router | Logic | Records |
|---|---|---|---|---|
| Files → Design history and Compare | `components/model-detail/design-versions/` `features/library/design-versions.ts` `lib/geometry-diff-engine.ts` | `design_versions.py` | `library/model_views/design_history.py` `library/design_versions.py` | `design_versions.py` `library.py` |
| Overview → inspect geometry, rotate mesh or change cover | `components/stl-viewer.tsx` `components/model-detail/cover-editor.tsx` `lib/use-viewer-mesh.ts` | `files.py` `models.py` | `media/viewer_mesh.py` `library/model_covers.py` | `library.py` `media.py` |
| Overview → browse gallery, attribution and sources | `components/model-gallery-drag.tsx` `components/model-detail/source-tab.tsx` `features/library/provenance.ts` | `models.py` | `library/provenance.py` `library/source_covers.py` | `provenance.py` |
| Files → download, open in slicer or convert a project | `components/model-detail/files-tab.tsx` `components/slicer-open-button.tsx` `components/conversion-review-dialog.tsx` | `files.py` | `storage/artifact_delivery.py` `media/project_conversion.py` | `library.py` `media.py` |
| Files → preview G-code, layers and plates | `components/gcode-viewer.tsx` `lib/gcode-worker.ts` `components/model-detail/plate-picker.tsx` | `files.py` | `media/toolpath.py` `derivatives/plates.py` `media/three_mf_plates.py` `media/bgcode.py` | `library.py` `media.py` |
| Files → retry failed thumbnails or previews | `components/derivative-status.tsx` `lib/queries/derivative-evidence.ts` | `files.py` | `derivatives/repair.py` `derivatives/producers/` | `media.py` `work.py` |
| Documentation → upload and open attachments | `components/document-browser.tsx` `pages/document-detail.tsx` `lib/queries/documents.ts` | `documents.py` | `library/document_creation.py` `library/document_uploads.py` `library/document_access.py` | `library.py` |
| Revisions → add, label and compare versions | `components/model-detail/add-revision-modal.tsx` `components/model-detail/revision-compare.tsx` | `models.py` | `ingestion/ingestion.py` `library/revisions.py` `library/revision_labels.py` | `library.py` |
| Print settings → inspect extracted slicer profiles | `components/model-detail/project-profile.tsx` `components/slicer-profile-details.tsx` | `files.py` `slicer_profiles.py` | `derivatives/project_profiles.py` `printing/slicer_profiles.py` | `library.py` |
| Costing → estimate per piece, Profiles → Pricing templates | `components/model-detail/production-costing.tsx` `components/pricing/pricing-panel.tsx` `lib/api/production-costing.ts` | `files.py` `pricing_templates.py` | `printing/production_costing.py` | `library.py` `printing.py` |
| History → review prints, failures and reproducibility | `components/model-detail/print-history-section.tsx` `components/print-job-reproducibility.tsx` | `models.py` `printers.py` | `library/model_views/print_history.py` `printing/printer_jobs.py` `printing/print_results.py` | `printing.py` |
| Share → create or revoke links, preview publicly | `components/model-detail/share-dialog.tsx` `pages/share.tsx` `lib/queries/share.ts` | `share.py` | `identity/share.py` | `identity.py` `library.py` |
| Library → compose a Multipart Model and select alternatives | `components/new-multipart-model-modal.tsx` `components/multipart-model-browser.tsx` `features/library/multipart.ts` | `multipart_models.py` | `library/multipart_models.py` `library/part_options.py` | `library.py` |
| Builds → choose revisions, queue pieces, confirm, duplicate or archive | `pages/multipart-builds.tsx` `features/library/builds.ts` | `multipart_builds.py` | `printing/multipart_builds.py` | `printing.py` `library.py` |

### Printers, fleet and materials

| Access and action | UI and related client | Router | Logic | Records |
|---|---|---|---|---|
| Printers → add, edit and monitor machines | `components/printers-list.tsx` `components/printer-settings/` `features/printers/settings-edit.ts` `features/printers/queries.ts` | `printers.py` `fleet.py` | `printing/printer_edits.py` `printing/fleet_overview.py` `printing/fleet_summary.py` | `printing.py` |
| Model → send a revision, select feeds and optionally start | `components/model-detail/send-to-buttons.tsx` `components/project-feed-picker.tsx` | `printers.py` | `printing/dispatch.py` `printing/printer_provider.py` `printing/feed_assignments.py` | `printing.py` `library.py` |
| Queue → compose batches, prioritize, route, retry or resolve jobs, release the bed | `components/queue-composer.tsx` `components/fleet-panels.tsx` `components/fleet-queue-rows.tsx` `components/fleet-routing-canvas.tsx` | `fleet.py` | `printing/fleet.py` `printing/queue_page.py` `printing/dispatch.py` `printing/dispatch_leases.py` | `printing.py` |
| Queue → preview reservations and resolve shortages | `components/fleet-reservation-plan.tsx` `components/fleet-reservation-review.tsx` `features/printers/spool-reservations.ts` | `spool_reservations.py` `fleet.py` | `printing/spool_reservations/allocation.py` `printing/reservation_review.py` | `spool_reservations.py` |
| Fleet → maintenance windows and service history | `components/fleet-panels.tsx` `components/printer-service-workspace.tsx` | `fleet.py` | `printing/fleet.py` | `printing.py` |
| Fleet → analytics and queue advice | `components/fleet-analytics.tsx` `components/queue-advice.tsx` | `fleet.py` `analytics.py` | `analytics/fleet_series.py` `analytics/queue_advice.py` | `analytics.py` `printing.py` |
| Status → control motion, temperatures and running print | `components/printer-page/` `components/printer-machine.tsx` `features/printers/controls.ts` | `printers.py` | `printing/printer_hub.py` `printing/run_matching.py` `printing/run_reconciliation.py` `printing/printer_provider.py` | `printing.py` |
| Status and telemetry → inspect heaters, mesh and readings | `components/printer-telemetry-history.tsx` `features/printers/inspection.ts` `features/printers/telemetry.ts` | `printer_inspection.py` `analytics.py` | `printing/printer_inspection.py` `analytics/telemetry_series.py` | `analytics.py` |
| Files → sync inventory and start remote files | `components/printer-file-history.tsx` `components/printer-library-upload.tsx` `components/printer-page/use-printer-file-start.ts` `components/printer-page/use-printer-file-inventory.ts` `features/printers/queries.ts` | `printers.py` | `printing/printer_files.py` `printing/dispatch.py` | `printing.py` |
| Jobs → reconcile history and attempt receipts | `components/printer-print-history.tsx` `features/printers/attempts/receipt-editor.tsx` | `printers.py` `attempt_receipts.py` | `printing/history_sync.py` `printing/expenses/attempt_receipts.py` | `production_attempts.py` `attempt_receipts.py` `printing.py` |
| Cameras → view feeds, configure and grant access | `features/printers/cameras/viewer.tsx` `features/printers/cameras/settings.tsx` `features/printers/cameras/grants.tsx` | `printer_cameras.py` | `printing/cameras.py` | `cameras.py` |
| Config → read and save existing Moonraker files | `features/printers/config-editor.tsx` `features/printers/config-workspace.tsx` | `printer_config_files.py` | `printing/printer_config_files.py` | `printing.py` |
| Diagnostics → check provider capabilities | `components/printer-diagnostics.tsx` `lib/printer-providers.ts` | `printers.py` | `printing/printer_provider.py` | `printing.py` |
| Materials tab → observe or assign loaded tools and slots | `components/printer-materials.tsx` `features/printers/materials.ts` | `printers.py` | `printing/materials.py` `printing/observations.py` | `printing.py` |
| Materials page → search spools, Settings → Spoolman connection | `pages/materials.tsx` `components/spoolman-connect-card.tsx` | `spoolman.py` | `printing/spoolman.py` `printing/spool_levels.py` | `administration.py` |
| Printer → review consumption ownership and receipts | `components/printer-spoolman-ownership.tsx` `components/spoolman-consumption-review.tsx` | `spoolman_consumption.py` | `printing/spool_consumption.py` `printing/spool_receipts.py` | `spool_consumption.py` |
| Profiles → edit filament data, printer forms → machine presets | `components/filament-profiles-card.tsx` `components/printer-profile-fields.tsx` | `filaments.py` `printer_profiles.py` | `printing/profile_edits.py` | `printing.py` |
| Settings → Energy connections, printer → bind meter | `features/printers/energy/connections-panel.tsx` `features/printers/energy/binding-editor.tsx` | `energy.py` | `printing/energy/connections.py` `printing/energy/collector.py` | `energy.py` |
| Printer energy → tariffs, history and alerts | `features/printers/energy/printer-energy-panel.tsx` `features/printers/energy/meter-history.tsx` | `energy_tariffs.py` `energy_alerts.py` | `printing/energy/tariffs.py` `printing/energy/alerts.py` | `energy_tariffs.py` `energy_alerts.py` `energy_rollups.py` |

### Statistics and costs

| Access and action | UI and related client | Router | Logic | Records |
|---|---|---|---|---|
| Overview, rankings and printer history → compare outcomes | `pages/statistics.tsx` `components/statistics/catalog-rankings.tsx` `lib/queries/statistics.ts` | `models.py` `analytics.py` | `library/model_views/statistics.py` `library/model_views/print_panels.py` `analytics/reads.py` | `analytics.py` `printing.py` |
| Series and dashboards → chart metrics and arrange panels | `components/statistics-series.tsx` `components/statistics/statistics-dashboards.tsx` | `analytics.py` `statistics_dashboards.py` | `analytics/metric_series.py` `analytics/dashboards.py` | `analytics.py` |
| Insights → examine evidence, resolve findings and subscribe | `components/print-insights.tsx` `components/insight-controls.tsx` `lib/queries/insights.ts` | `analytics.py` | `analytics/insights.py` `analytics/insight_actions.py` `analytics/insight_subscriptions.py` | `analytics.py` |
| Costs → reports and export | `features/printers/cost-reports/index.tsx` `lib/api/cost-reports.ts` | `cost_reports.py` | `printing/expenses/reporting/read.py` `printing/expenses/reporting/export.py` | `attempt_receipts.py` `cost_lots.py` `shipments.py` |
| Costs → group attempts in lots | `features/printers/cost-lots/index.tsx` `lib/api/cost-lots.ts` | `cost_lots.py` | `printing/expenses/lots.py` | `cost_lots.py` |
| Costs → record shipments and adjustments | `features/printers/shipments/index.tsx` `features/printers/shipments/adjustments.tsx` | `shipments.py` | `printing/expenses/shipments.py` | `shipments.py` |
| Costs → maintain expense catalog and periods | `features/printers/expense-catalog/index.tsx` `lib/api/expense-catalog.ts` | `expense_catalog.py` | `printing/expenses/catalog.py` | `expense_catalog.py` |

### Settings and vault operations

| Access and action | UI and related client | Router | Logic | Records |
|---|---|---|---|---|
| Overview and About → check health, version, updates and compute | `components/settings/overview-settings.tsx` `components/settings/about-settings.tsx` `lib/changelog.ts` `lib/queries/settings-system.ts` | `health.py` `system.py` | `administration/release_check.py` | — |
| Users → accounts, password resets and what each person can open | `components/settings/users-settings.tsx` `components/settings/user-page.tsx` `lib/queries/settings-access.ts` `lib/queries/settings-account.ts` | `admin.py` `taxonomy.py` `printers.py` | `identity/user_access.py` `identity/rbac.py` `identity/printer_rbac.py` | `identity.py` |
| Login, API keys, assistants and SSO → manage identity | `lib/auth-provider.tsx` `components/oidc-settings-card.tsx` `components/settings/api-settings.tsx` `lib/api/auth.ts` | `auth.py` `config.py` | `identity/auth.py` `identity/oidc.py` | `identity.py` `administration.py` |
| Storage → inspect capacity, inventory and cache | `components/storage-inventory-panel.tsx` `components/artifact-cache-card.tsx` | `storage.py` `artifact_cache.py` | `storage/capacity.py` `storage/storage_inventory.py` `administration/artifact_cache_config.py` | `capacity.py` `administration.py` |
| Remote storage → configure and probe connections | `components/remote-storage-connections.tsx` `components/storage-provider-fields.tsx` | `storage_connections.py` | `storage/storage_connections.py` `storage/storage_providers.py` | `storage.py` |
| Storage → preflight and move the vault | `components/vault-migration-panel.tsx` `lib/queries/settings-vault-migration.ts` | `vault_migration.py` | `storage/vault_migration.py` `backups/backup/migration_proof.py` `storage/migration_transfer.py` | `vault_migration.py` |
| Backups → schedule, replicate, verify or restore archives | `components/settings/backup-settings.tsx` `components/backup-run-history.tsx` `lib/queries/settings-backup-commands.ts` | `backup.py` | `backups/backup_runs.py` `backups/backup_replication.py` `backups/jobs.py` | `backups.py` |
| Settings → Overview → export or import library archives | `components/settings/overview-settings.tsx` `lib/api/models.ts` | `models.py` | `ingestion/library_transfer/library_export.py` `ingestion/library_transfer/library_import.py` | `library.py` |
| Maintenance → schedule audits and inspect findings | `components/maintenance-panel.tsx` `components/audit-schedule-panel.tsx` | `maintenance.py` | `administration/vault_audit.py` `administration/audit_jobs.py` | `administration.py` |
| Trash → restore or purge, approve the removal of expired items | `lib/queries/settings-trash.ts` `lib/api/gc.ts` | `admin.py` `models.py` | `library/trash.py` `backups/gc_planner.py` `backups/backup/receipt_cleanup.py` `storage/storage_deletion.py` | `library.py` `backups.py` |
| Work → inspect executors and change lane limits | `components/background-work-panel.tsx` `features/work/queries.ts` | `work.py` | `administration/work_overview.py` `work/service.py` `work/executors.py` | `work.py` |
| Notifications → configure channels and event subscriptions | `components/notifications-panel.tsx` `components/insight-notification-settings.tsx` | `notifications.py` | `notifications/editing.py` `notifications/notifications.py` | `notifications.py` |
| Previews and GPU → configure rendering and worker limits | `components/preview-appearance.tsx` `components/mesh-workers-section.tsx` `components/gpu-server-status.tsx` | `config.py` `mesh_workers.py` `system.py` | `administration/mesh_workers_config.py` `media/compute_render.py` | `administration.py` |

**Shared URLs.** `/settings?section=design` selects appearance and startup preferences. All section keys live in `SETTINGS_SECTION_LABELS` in `frontend/src/lib/settings-sections.ts`. Change visibility in `SettingsPanel` in `frontend/src/components/settings-panel.tsx` and content in `frontend/src/components/settings/`. `/printers?tab=queue&job={id}` uses `FocusedFleetQueue`. The other fleet views are fleet, maintenance and analytics. For an individual printer, `allowedPrinterTab` in `frontend/src/components/printer-page/use-printer-tabs.ts` checks grants and capabilities. `/statistics?tab=costs&view=lots` opens the administrator ledger in `CostWorkspace` in `frontend/src/features/printers/cost-workspace.tsx`. Other cost views are reports, shipments and expenses.

### First tests by workflow

Run `mise run test:first library collection filter` from the root, or pass a symbol or path such as `python3 scripts/first_test.py backend/app/modules/library/document_creation.py`. Each “Start with” pair links an owner and a named assertion. For critical browser and end-to-end tests, try `mise run test:first backup recovery` or a [capability ID](critical-capabilities.json) such as `backup-local-api`. Add a runtime or test name to narrow an ambiguous result. The lookup prints one command and its resource requirements without running it. Check the stated outcome before using the command. If the lookup offers related workflows, use the exact heading to select one. Outside the map, use `python3 scripts/first_test.py --find` with two or more keywords to locate candidate assertions. Python targets use exact pytest node IDs, including the class when applicable. Explicit skip and expected-failure markers disqualify a target. To execute every mapped first test and check actual passes, run `mise run test:map`.

Start with the component for a UI decision, the HTTP test for server behavior or the browser test for the full interaction. Browser tests below use the running backend unless marked as fixtures.

**Library → filter models.** [ModelBrowser](frontend/src/components/model-grid.tsx) places the screen's regions. [useLibraryPages](frontend/src/components/library-browser/use-library-pages.ts) calls [useLibraryBrowse](frontend/src/features/library/browse.ts) with the filters [useLibraryAddress](frontend/src/components/library-browser/use-library-address.ts) reads from the URL. [browse_models](backend/app/api/v1/models.py) handles `GET /api/v1/models/browse` through [page_items](backend/app/modules/library/model_views/browse.py).

- **Component** — [forwards a recognised structured filter](frontend/src/components/__tests__/model-grid.test.tsx) checks the request’s `file_type` values.
- **Long filter lists** — [LibraryFilterResults](frontend/src/components/library-filter-results.tsx) passes each category to [LibraryFilterChoiceList](frontend/src/components/library-filter-choice-list.tsx), which draws only the rows near the reader above 100 values. [Row bounds and focus](frontend/src/components/__tests__/library-filter-choice-list.test.tsx) and [thousands of tags in the browser](frontend/tests/e2e/library-filter-choices.spec.ts) check it.
- **Filter picker on demand** — [LibraryFilterPicker](frontend/src/components/library-filter-picker.tsx) is the frame that opens at once and owns focus and the search text. [useOnDemand](frontend/src/lib/lazy-component.ts) loads LibraryFilterResults, and [PendingFilterResults](frontend/src/components/library-filter-pending.tsx) holds its place. [The button](frontend/src/components/__tests__/library-filter-control.test.tsx) and [slow or failed loading in the browser](frontend/tests/e2e/library-filter-on-demand.spec.ts) check it.
- **New collection** — [resolveLibraryNavigation](frontend/src/features/library/url.ts) consumes `newCollection=1` while keeping the validated filters and collection identity. Start with [uses the verified path without replaying the collection request](frontend/src/features/library/__tests__/url.test.ts).

  [New collection deep link](frontend/src/components/__tests__/model-grid.test.tsx) checks each URL replacement. [Library navigation](frontend/tests/e2e/library-navigation.spec.ts) checks focus, Back, Forward and reload.
- **Batch move → collection destination** — [batch_move_models](backend/app/modules/library/commands.py) rejects paths made only of slashes and spaces before committing the move. Start with [test_rejects_a_segmentless_destination_atomically](backend/tests/integration/api/v1/models/test_batch_actions.py).
- **Session → bearer precedence** — [require_user_or_browser_import_user](backend/app/core/browser_device_auth.py) verifies the supplied bearer even when the browser has a session cookie. Start with [test_invalid_bearer_cannot_fall_back_to_cookie](backend/tests/integration/core/test_browser_device_auth.py).
- **Collections → visible counts** — [list_collections](backend/app/api/v1/taxonomy.py) reports subtree counts scoped to the current reader. Start with [test_counts_each_visible_collection_by_identity](backend/tests/integration/api/v1/taxonomy/test_taxonomy_api.py).
- **Library → collection filter** — [page_items](backend/app/modules/library/model_views/browse.py) applies collection scope before the page limit. Start with [test_filters_collection_before_pagination](backend/tests/integration/api/v1/models/test_browse.py).
- **Model listing → pagination** — [page_items](backend/app/modules/library/model_views/browse.py) breaks ties across cursor pages when names differ only by case. Start with [test_continues_across_equal_names](backend/tests/integration/api/v1/models/test_browse.py).
- **Edit Revision → keep current recommendation** — [update_file_revision](backend/app/modules/library/commands.py) changes the recommended Revision only on explicit promotion. Start with [test_keeps_the_recommendation_when_recording_a_failure](backend/tests/integration/api/v1/models/test_revisions.py).
- **Revision → promotion during deletion** — [update_file_revision](backend/app/modules/library/commands.py) reserves the Model before reading the target. If SQLite reports a busy writer and the caller retries the deletion after promotion, the newest survivor becomes recommended. Start with [test_promotion_serializes_with_deletion_of_its_target](backend/tests/integration/modules/library/test_revisions.py).
- **Delete a Revision file** — [delete_file_revision](backend/app/api/v1/models.py) returns the Model without the removed Revision and keeps the other file visible. Start with [test_hides_the_revision_from_the_model](backend/tests/integration/api/v1/models/test_revisions.py).
- **Delete recommended Revision** — [remove_revision](backend/app/modules/library/revisions.py) promotes the newest surviving Revision. Start with [test_promotes_the_newest_surviving_revision](backend/tests/integration/modules/library/test_revisions.py).
- **Admin trash → delete a recommended G-code file** — [admin_delete_resource](backend/app/api/v1/admin.py) promotes the newest live Revision even when the same delete is repeated. Start with [test_promotes_the_newest_live_revision](backend/tests/integration/api/v1/test_admin.py).
- **Admin trash → restore the only Revision** — [restore_resource](backend/app/modules/library/trash.py) recommends the first G-code file to return. Start with [test_restores_the_only_revision](backend/tests/integration/api/v1/test_admin.py).
- **Admin trash → keep a newer recommendation** — [restore_resource](backend/app/modules/library/trash.py) preserves the current choice when a restored Revision still carries an old recommendation. Start with [test_discards_a_stale_recommendation_on_restore](backend/tests/integration/api/v1/test_admin.py).
- **Vault audit → repair missing recommendation** — [repair_finding](backend/app/modules/administration/vault_audit.py) preserves the Revision an editor chose after the scan. Start with [test_keeps_the_revision_chosen_since_the_audit](backend/tests/integration/api/v1/test_maintenance.py).
- **Vault audit → retry a failed repair** — [repair_recommendation](backend/app/db/revision_choices.py) changes the choice in the same transaction that resolves and records the finding. Start with [test_retries_after_audit_write_failure](backend/tests/integration/modules/administration/test_vault_audit.py).
- **Reset Model cover** — [reset_model_cover](backend/app/api/v1/models.py) restores the latest automatic thumbnail. Start with [test_reset_exposes_the_latest_automatic_thumbnail](backend/tests/integration/api/v1/models/test_cover.py).
- **Purge multipart guides** — [purge_multipart_model](backend/app/api/v1/multipart_models.py) detaches the guide and preserves its Document after purge. Start with [test_purge_detaches_guides](backend/tests/integration/api/v1/test_multipart_models.py).
- **G-code revision and print results on a card** — [card_revisions](backend/app/modules/library/model_views/card_revisions.py) answers a whole screen for [useCardRevision](frontend/src/features/library/card-revisions.ts). See [TestBrowseCardRevisions](backend/tests/integration/api/v1/models/test_browse.py). [Why cards share one read](docs/adr/0015-library-card-reads.md).
- **Printer access** — [preserves a stored admin view when a member applies it](frontend/src/components/__tests__/model-grid.test.tsx) checks that the request omits `printer_id` and the saved view stays intact. [test_denies_printer_filters_to_members](backend/tests/integration/api/v1/models/test_browse.py) expects 403 when a member supplies it directly.
- **Browser** — [filters a real Model through compact pickers](frontend/tests/e2e-real/library-filters.spec.ts) toggles **On a printer** and checks the uploaded Model disappears and returns.
- **Back and reload** — [Library roundtrip](frontend/tests/e2e-real/library-roundtrip.spec.ts) checks that the collection, G-code filter, URL and visible Models survive a visit to Model detail and a reload. From `frontend/`, run [`pnpm --silent test:e2e:library`](frontend/tests/e2e-real/README.md#library-roundtrip).
- **Cancel a New collection link** — [Seeded exploration](frontend/tests/e2e-real/exploration/library.spec.ts) checks that [Library URL handling](frontend/src/features/library/url.ts) preserves the filtered destination without replaying the dialog. See [desktop replay](frontend/tests/e2e-real/README.md#seeded-library-exploration).
- **Settings → Previews → Recreate all images** — [PreviewsSettings](frontend/src/components/settings/previews-settings.tsx) selects thumbnail alone or previews followed by thumbnail. Start with [Model image recreation across sessions](frontend/src/components/__tests__/settings-panel.test.tsx).
- **Previews → retry after resizing** — [Renderer](backend/app/modules/media/webgpu_render.py) rebuilds the previous texture size if a larger allocation failed. Start with [test_recovers_previous_dimensions_after_failed_resize](backend/tests/unit/modules/media/test_webgpu_render.py).
- **Previews → incomplete pixels** — [Renderer](backend/app/modules/media/webgpu_render.py) discards a short GPU readback before caching the frame. Start with [test_refuses_incomplete_native_pixels](backend/tests/unit/modules/media/test_webgpu_render.py).
- **Previews → GPU allocation retry** — [Postprocessor](backend/app/modules/media/gpu_postprocess.py) reuses the buffers for a resolution only after all six allocations succeed. Start with [test_retries_failed_filter_upload](backend/tests/unit/modules/media/test_gpu_postprocess.py).
- **Background work → lost execution** — [run_pass](backend/app/modules/work/reconciler.py) resubmits an interrupted Job with a new execution identity. Start with [test_resubmits_an_execution_the_engine_lost](backend/tests/integration/modules/work/test_reconciler.py).
- **Background work → ordered regeneration** — [useWorkMutation](frontend/src/features/work/queries.ts) keeps both requests in the initiating session and refreshes Background work after accepted changes. Start with [ordered regeneration](frontend/src/features/work/__tests__/queries.test.tsx).
- **Regeneration API** — [Work API](frontend/src/lib/api/work.ts) calls [POST /admin/work/derivatives/{kind}/regenerate](backend/app/api/v1/work.py). [regenerate_derivatives](backend/app/modules/derivatives/regeneration.py) records requests for enabled groups.
- **Shared link → public Model** — [get_shared_model](backend/app/api/v1/share.py) lets a visitor read the linked Model without signing in. Start with [test_serves_the_shared_model_without_credentials](backend/tests/integration/api/v1/test_share.py).
- **Share → retry an unavailable list** — [useModelShares](frontend/src/lib/queries/share.ts) refreshes the current Model’s links after a write. Start with [keeps the created link when the list refresh fails](frontend/src/components/model-detail/__tests__/share-dialog.test.tsx).
- **Share → revoke an older link** — [ActiveLinks](frontend/src/components/model-detail/share-dialog.tsx) lets the operator load older links without dropping the first page. Start with [revokes a link beyond the first page](frontend/src/components/model-detail/__tests__/share-dialog.test.tsx).
- **Share → continue after revocation** — [list_shares](backend/app/modules/identity/share.py) uses the last visible link’s timestamp and ID even if that link has since been revoked. Start with [test_continues_from_a_revoked_pivot](backend/tests/integration/modules/identity/test_share.py).
- **Share → damaged Revision selection** — [resolve_share](backend/app/modules/identity/share.py) rejects a link with an unreadable selection before counting a visit. Start with [test_refuses_a_share_with_a_damaged_selection](backend/tests/integration/api/v1/test_share.py).
- **Share → withdraw an unavailable link** — [ActiveLinks](frontend/src/components/model-detail/share-dialog.tsx) keeps revocation available for a damaged selection. Start with [lets the owner revoke an unavailable selection](frontend/src/components/model-detail/__tests__/share-dialog.test.tsx).
- **Share → count overlapping visits** — [record_access](backend/app/modules/identity/share.py) increments the link counter in SQL. Start with [test_counts_overlapping_views](backend/tests/integration/modules/identity/test_share.py).
- **Setup → wait for the first account** — [is_configured](backend/app/db/setup_state.py) checks for both completed setup and a User before scheduled work can start. Start with [test_stays_off_without_a_user](backend/tests/integration/modules/work/test_sources.py).
- **Statistics → duration votes** — [active_duration_findings](backend/app/modules/analytics/insights.py) reads feedback for the viewer and the current occurrence. Start with [test_limits_duration_votes_to_the_current_episode](backend/tests/integration/modules/analytics/test_insights.py).
- **Visual search → cancelled indexing** — [process](backend/app/modules/search/visual_index.py) checks the worker’s lease before preparing the encoder. Start with [test_skips_encoding_without_its_lease](backend/tests/integration/modules/search/test_visual_index.py).
- **Collection search → tied names** — [search](backend/app/modules/library/collection_tree.py) uses the collection ID to continue through names that differ only by case. Start with [test_pages_equal_search_names_by_id](backend/tests/integration/api/v1/taxonomy/test_collection_tree.py).
- **Any text search → names outside ASCII** — [contains_text](backend/app/db/text_search.py) ignores case in every alphabet on SQLite and PostgreSQL. Start with [test_ignores_case_outside_ascii](backend/tests/integration/api/v1/taxonomy/test_collection_tree.py).
- **Search → disable natural language filters** — [parse](backend/app/modules/search/parsing.py) checks the current settings before contacting the provider. Start with [test_honors_a_disable_during_admission](backend/tests/integration/modules/search/test_parsing.py).
- **Settings → Appearance → Language** — [SettingsSections](frontend/src/components/settings-panel.tsx) indexes native names from the locale registry so people can find the language picker in an unfamiliar interface. Start with [searching the settings](frontend/src/components/__tests__/settings-panel.test.tsx).
- **Profiles → New filament preset → Calculate from spool price** — [FilamentSpoolPrice](frontend/src/components/filament-spool-price.tsx) accepts either decimal separator and fills the draft cost per kilogram. Start with [FilamentSpoolPrice](frontend/src/components/__tests__/filament-spool-price.test.tsx).
- **Settings → Appearance** — [AppearanceSettings](frontend/src/components/settings/appearance-settings.tsx) saves model card metrics and metadata visibility in this browser. Start with [puts the metric the user chose into its slot](frontend/src/components/__tests__/settings-panel.test.tsx).

  [Card metrics](frontend/src/lib/card-metrics.ts) and [metadata preferences](frontend/src/lib/metadata-preferences.ts) handle browser storage. The domain decodes [metric slots](frontend/packages/domain/src/card-metrics.ts) and [field visibility](frontend/packages/domain/src/metadata-preferences.ts) without browser access. See [reload and reset](frontend/tests/e2e-real/customization.spec.ts) and [failed writes](frontend/src/lib/__tests__/metadata-preferences.test.ts).
- **Return to Library** — [useLastVaultHref](frontend/src/lib/last-collection.ts) reads the verified account’s browser preferences outside Home. Start with [only restores the current verified account](frontend/src/lib/__tests__/last-collection.test.tsx).

  The [PrintStash logo](frontend/src/components/sidebar-nav.tsx) uses [useWorkshopLibraryReturn](frontend/src/features/workshop-home/library-navigation.ts) to choose the destination.
- **Shared last-collection → return link** — [vaultHref](frontend/packages/domain/src/last-collection.ts) validates the tab and encodes the collection path. Start with [vaultHref](frontend/packages/domain/src/__tests__/last-collection.test.ts).
- **Sort models** — [Library timings](frontend/tests/performance/user-timings.spec.ts) uses the mock API to measure time to the first Model link and a change to **Best success rate**. It checks the browse response and the Model link’s return URL. From `frontend/`, run `pnpm test:perf user-timings.spec.ts`.

- **Library inspector → Show or hide details** — [useLibraryInspector](frontend/src/components/use-library-inspector.ts) owns the selected Model and open state for the current Library history entry. Start with [releases the inspector shortcut when Documents takes over](frontend/src/components/__tests__/model-grid.test.tsx).

  Render [LibraryInspectorToggle](frontend/src/components/library-inspector-toggle.tsx) when available. Pass `open`, `coversGrid` and `onToggle` to the button in the [TopBar](frontend/src/components/top-bar.tsx) slot. The shortcut calls the same toggle. Cards pass their Model ID and opener to `inspectModel`.

- **Browser with fixtures** — [keeps the active Model across a keyboard toggle](frontend/tests/e2e/library-inspector.spec.ts) checks the selected card, pressed state and focus. See Prepare print below for delivery.

**Saved views → Manage saved views.** [NavigationShellProvider](frontend/src/lib/navigation-shell-provider.tsx) shares the menu between the [sidebar](frontend/src/components/context-panels.tsx) and [SavedViewSelector](frontend/src/components/saved-view-selector.tsx). Search uses an independent picker.

- **Saved views → create** — [create_saved_view](backend/app/api/v1/saved_views.py) saves filters for the current user. Start with [test_persists_the_view_for_the_caller](backend/tests/integration/api/v1/test_saved_views.py).
- **Component** — [delivers a pending request only to the first mounted selector](frontend/src/components/__tests__/saved-view-selector.test.tsx) checks reopening after unmount.
- **Browser** — [desktop Saved views quick access](frontend/tests/e2e/navigation.spec.ts) checks focus and route changes with fixtures. [Save and apply filters](frontend/tests/e2e-real/saved-views.spec.ts) checks the restored URL and persisted edits.

**Model detail and documents.**

- **Model detail → compare Design Versions** — [weldCorners](frontend/src/lib/mesh-weld.ts) finds the distinct points to measure on a mesh. Start with [measures each shared corner of a mesh once](frontend/src/lib/__tests__/mesh-weld.test.ts).
- **Model detail → edit after an unconfirmed save** — [saveEdit](frontend/src/components/model-detail/use-model-edit.ts) blocks another write until review. Start with [keeps an unconfirmed draft blocked when review fails](frontend/src/components/model-detail/__tests__/index.test.tsx).
- **Markdown Document creation → retry after a lost reply** — [create_markdown](backend/app/modules/library/document_creation.py) returns the existing Document on a retry with the same idempotency key and payload. Start with [test_returns_the_document_it_already_created](backend/tests/integration/api/v1/test_documents.py).
- **Document name → blank rename** — [_require_document_name](backend/app/schemas/documents.py) rejects blank names before saving any edits. Start with [test_rejects_invalid_rename_without_modifying_the_document](backend/tests/integration/api/v1/test_documents.py).
- **Model Document access** — [get_document](backend/app/api/v1/documents.py) applies collection permissions again when the Model moves. Start with [test_model_document_access_follows_model](backend/tests/integration/api/v1/test_documents.py).
- **API validation → HTTP 422** — [PrintStashAPI](backend/app/api/validation.py) publishes the error envelope for generated validation responses. Start with [test_describes_request_refusals](backend/tests/integration/main/test_api_hardening.py).
- **Document timestamps → timezone** — [_item_for_scope](backend/app/api/v1/documents.py) returns UTC for stored instants. Start with [test_preserves_the_utc_instant_on_readback](backend/tests/integration/api/v1/test_documents.py).

  The [Document browser](frontend/src/components/document-browser.tsx) also accepts older UTC timestamps without an offset. Check the displayed age after a save and reload in [Documents](frontend/tests/e2e-real/documents.spec.ts).

**Prepare print → Revision.** [SendToButtons](frontend/src/components/model-detail/send-to-buttons.tsx) passes the direct selection to [sendToPrinter](frontend/src/lib/api/printers.ts). The [printer route](backend/app/api/v1/printers.py) accepts [SendToPrinter](backend/app/schemas/printers.py) at `POST /api/v1/printers/{printer_id}/send` and delegates to [send_to_printer](backend/app/modules/printing/dispatch.py).

- **Printer → sendToPrinter contract** — [sendToPrinter](frontend/src/lib/api/printers.ts) posts the selected file ID to the printer’s send endpoint. Start with [sends a library file](frontend/src/lib/api/__tests__/printers.test.ts).
- **Component** — In [Print revision draft](frontend/src/components/model-detail/__tests__/send-to-buttons.test.tsx), filter by `keeps the chosen revision after` to check the Revision, plate and destination after refresh in both send and queue commands. For the inspector, use `keeps a valid manual choice when the inspector drops its preselection`. A withdrawn Revision requires a fresh choice. In the same file, “follows the sole printer when the operator switches revision” checks the destination for a new file format.
- **HTTP** — [test_send_records_printer_file_inventory](backend/tests/integration/api/v1/printers/test_send.py) checks job state and remote filename with a simulated provider. [Trashed Revisions](backend/tests/integration/api/v1/printers/test_providers.py) must return the same 404 as missing files before printer I/O. [MCP enqueue](backend/tests/e2e/test_remote_mcp.py) uses the queue and checks the same rejection separately.
- **Printer materials → version check** — [replace_manual_state](backend/app/modules/printing/materials.py) accepts the same instant expressed in another time zone. Start with [test_accepts_returned_version_in_equivalent_timezones](backend/tests/integration/api/v1/printers/test_materials.py).
- **Materials → version conflict** — [replace_manual_state](backend/app/modules/printing/materials.py) rejects an outdated edit without changing the saved state. Start with [test_rejects_different_instant_without_writing](backend/tests/integration/api/v1/printers/test_materials.py).
- **Printer dashboard → active jobs** — [farm_dashboard](backend/app/api/v1/printers.py) counts live jobs on visible printers. Start with [test_counts_only_visible_active_jobs_without_loading_history](backend/tests/integration/api/v1/printers/test_status.py).
- **Fleet → maintenance count** — [active_maintenance_ids](backend/app/modules/printing/fleet.py) identifies printers with an active window for both routing and the fleet board. Start with [test_counts_only_displayed_printers_under_maintenance](backend/tests/integration/modules/printing/test_fleet_summary.py).
- **Maintenance log → service date** — [MaintenanceLogUpdate](backend/app/schemas/fleet.py) validates edits and converts the service date to UTC before storage. Start with [test_updates_the_utc_instant](backend/tests/integration/api/v1/test_fleet.py).
- **Manual print → start and finish times** — [ManualPrintJobCreate](backend/app/schemas/models.py) normalizes both instants for the job and its production attempt. Start with [test_records_the_same_utc_times_as_the_attempt](backend/tests/integration/api/v1/models/test_print_jobs.py).
- **Fleet queue → printer selection** — [choose_printer](backend/app/modules/printing/fleet.py) checks the active integration’s start and file format capabilities before assigning a printer. Start with [test_routes_using_the_serving_registry](backend/tests/integration/api/v1/fleet/test_providers.py).
- **Fleet queue → dispatch** — [dispatch_next](backend/app/modules/printing/printer_jobs.py) keeps a job queued when the integration can no longer start it. Start with [test_rechecks_eligibility_before_claiming_the_queue](backend/tests/integration/api/v1/fleet/test_providers.py).
- **Printer readiness** — [require_ready_to_start](backend/app/modules/printing/dispatch_readiness.py) refuses a busy printer before a direct send, remote start or queue dispatch. Start with [test_http_refuses_a_busy_printer](backend/tests/integration/modules/printing/test_dispatch_readiness.py).
- **Printer telemetry → chamber temperature history** — [from_snapshot](backend/app/modules/analytics/telemetry.py) records the sensor reported by Bambu LAN and Elegoo Centauri. Start with [test_preserves_chamber_temperature_in_history](backend/tests/integration/modules/analytics/test_telemetry_jobs.py).
- **Printer files → incomplete inventory** — [sync_files_on_printer](backend/app/api/v1/printers.py) preserves known files when a Moonraker listing is incomplete. Start with [test_incomplete_inventory_preserves_known_files](backend/tests/integration/api/v1/printers/test_files.py).
- **Printer files → damaged provider listing** — [sync_printer_files](backend/app/modules/printing/printer_files.py) reconciles only confirmed inventories. OctoPrint and PrusaLink must preserve known files after an invalid reply and apply a confirmed empty listing. Start with [test_refuses_unconfirmed_provider_inventory](backend/tests/integration/api/v1/printers/test_files.py).
- **Printer files → stale deletion** — [delete_file_on_printer](backend/app/api/v1/printers.py) calls `require_deletion_tag` to check the selected file before a remote delete, even when SQLite reuses its ID. Start with [test_rejects_a_recycled_file_selection](backend/tests/integration/api/v1/printers/test_files.py).
- **PrusaLink → storage change** — [PrusaLinkClient](backend/packages/printstash-core/src/printstash_core/printers/prusalink.py) refuses deletion on a different storage volume until a fresh sync. Start with [test_deletion_is_bound_to_the_listed_storage](backend/tests/integration/api/v1/printers/test_files.py).
- **Concurrent inventory reads → latest response** — [consume_read](backend/app/modules/work/fences.py) allows the latest ticket for each key to publish once, including after a rolled back attempt. Start with [test_consumes_only_the_latest_read](backend/tests/integration/modules/work/test_fences.py).
- **Printer files → start from storage** — [start_printer_file](backend/app/modules/printing/remote_start.py) records the print and reserves the printer before sending the start command. Start with [test_records_the_remote_start_before_contacting_the_provider](backend/tests/integration/api/v1/printers/test_files.py).
- **Printer settings → read Moonraker configuration** — [read_configuration](backend/app/modules/printing/printer_inspection.py) rejects malformed responses without returning partial documents. Start with [test_rejects_an_invalid_configuration_document](backend/tests/integration/api/v1/printers/test_config.py).
- **Printer monitor → invalid reply** — [PrinterHub](backend/app/modules/printing/printer_hub.py) clears the stale reading and waits for fresh status before requesting history. Start with [test_recovers_with_fresh_status_after_an_invalid_reply](backend/tests/integration/modules/printing/test_printer_hub.py).
- **Printer adapters → configuration isolation** — [PrinterProviderRegistry](backend/app/modules/printing/printer_provider.py) keeps each adapter and its configuration reader together. Start with [test_keeps_the_config_reader_of_each_registry](backend/tests/unit/modules/printing/printer_provider/test_registration.py).
- **Printer adapters → normalized snapshots** — [DelegatingProvider](backend/app/modules/printing/printer_provider.py) forwards normalized status updates and the caller's stop signal. Start with [test_observes_snapshots_until_stopped](backend/tests/unit/modules/printing/printer_provider/test_provider_conformance.py).
- **Telemetry → monthly archive** — [recorded_printers](backend/app/modules/analytics/duckdb_telemetry.py) finds the printers sampled at one instant. Start with [test_selects_exact_occurrences_by_utc_month](backend/tests/integration/modules/analytics/test_duckdb_telemetry.py).
- **Browser analytics** — [Telemetry](frontend/tests/e2e-real/analytics/telemetry.spec.ts) checks shared ranges, live updates and completed print history. [Insights](frontend/tests/e2e-real/analytics/insights.spec.ts) checks daily observations and saved votes. Run both with [the analytics configuration](frontend/playwright.analytics.config.ts).
- **Readiness in the queue** — The [provider adapter](backend/app/modules/printing/printer_provider.py) reads the status reply. [Occupied printers](backend/tests/e2e/test_start_on_occupied_printer.py) checks with emulators that the current print survives and the queued job waits. [The browser journey](frontend/tests/e2e-real/printing/occupied-printer.spec.ts) checks the disabled controls and the refusal.
- **Access during dispatch** — [DispatchAuthority](backend/app/modules/printing/dispatch_leases.py) checks the account, session version and grants before each pending upload or start without managed stock. [Dispatch sequences](backend/tests/integration/api/v1/printers/test_dispatch_sequences.py) cover revocation before and after commands. [Disabled requester](backend/tests/e2e/test_fleet_stock_dispatch.py) checks that the uploaded file stays in inventory and the printer is released.
- **Withdrawal during dispatch** — [transfer_artifact](backend/app/modules/printing/printer_jobs.py) records an acknowledged upload before attempting a start. [authorize_upload and begin_start](backend/app/modules/printing/dispatch_leases.py) check the Revision separately. See [test_withdrawal_stops_the_next_printer_command](backend/tests/integration/api/v1/printers/test_providers.py) for the 409 and retry, and [test_withdrawal_after_upload_releases_verified_stock](backend/tests/e2e/test_fleet_stock_dispatch.py) for the emulator and stock reservation.
- **Other requests during a send** — [WorkerThreadContext](backend/app/core/worker_context.py) prepares the file in a worker thread and removes the temporary copy even if the send is cancelled. [read_plate](backend/app/modules/printing/plate_reading.py) opens a sliced 3MF the same way before it is queued. See [TestTransferArtifact](backend/tests/integration/modules/printing/test_printer_jobs.py).
- **Lost start reply** — [_dispatch_claimed](backend/app/modules/printing/printer_jobs.py) keeps a reservation when a start may have reached the printer. Start with [test_dispatch_sequence](backend/tests/integration/api/v1/printers/test_dispatch_sequences.py).
- **Start recovery** — [Queue recovery](backend/tests/e2e/test_fleet_dispatch_recovery.py) checks that the printer stays reserved if the dispatcher dies or the database cannot save an accepted start. [HTTP start delivery](backend/packages/printstash-core/src/printstash_core/printers/http_start.py) classifies OctoPrint and PrusaLink responses. [Lost replies](backend/tests/e2e/test_printer_lost_start_reply.py) checks for one start and a retained printer reservation. [Centauri recovery](backend/tests/e2e/test_elegoo_start_uncertainty.py) checks that a lost start reply still blocks a retry after the printer returns to idle. [Moonraker start](backend/packages/printstash-core/src/printstash_core/printers/moonraker.py) distinguishes connection failures from possible delivery. [Queue replay](backend/tests/e2e/test_fleet_stock_dispatch.py) checks that a truncated response or server error after acceptance cannot trigger another start on retry. See [test_unknown_start_holds_stock_until_resolution](backend/tests/integration/api/v1/printers/test_providers.py) for the stock commitment and the operator’s confirmation that the print never started.
- **Protocol** — [test_send_to_printer_records_what_it_uploaded](backend/tests/contract/api/v1/test_printers.py) checks that the Moonraker emulator receives the upload before the start command.
- **Browser** — [Library inspector → Send to printer](frontend/src/components/library-model-inspector-content.tsx) opens the same dialog. [Library inspector delivery](frontend/tests/e2e-real/library-inspector-send.spec.ts) checks the chosen Revision's bytes on the Moonraker emulator after a refresh and verifies that cancellation sends nothing. On the Model page, [prints the selected plate of an attached revision](frontend/tests/e2e-real/gcode-plates.spec.ts) checks the revision ID, plate and started state.
- **[Seeded print preparation](frontend/tests/e2e-real/exploration/print-preparation.spec.ts)** checks Revision and plate selection across refresh, withdrawal, cancellation and repeated submission. From `frontend/`, [replay](frontend/tests/e2e-real/README.md#seeded-library-exploration) with `pnpm test:e2e:explore print 7` against the isolated emulator. [Command tests](frontend/tests/repo/library-explore.test.ts) check that an inconclusive run names its cause without a proposal.

**Printer files → Start.** [usePrinterFileStart](frontend/src/components/printer-page/use-printer-file-start.ts) sends the remote name and any linked `file_id` through [startPrinterFile](frontend/src/lib/api/printers.ts) to the [HTTP endpoint](backend/app/api/v1/printers.py) and [start_printer_file](backend/app/modules/printing/remote_start.py). [confirmed_revision_id](backend/app/modules/printing/printer_files.py) checks upload history and verified Vault markers. An explicit ID must agree with a confirmed link. Both use [require_live_gcode](backend/app/modules/printing/dispatch.py). [Provider tests](backend/tests/integration/api/v1/printers/test_providers.py) check that a withdrawn selection returns 404 before contacting the printer and 409 if withdrawn during the status query.

**Preview G-code → layers.** [GcodeViewer](frontend/src/components/gcode-viewer.tsx) loads `GET /api/v1/files/{file_id}/toolpath` and sends the text to the [parser worker](frontend/src/lib/gcode-worker.ts). [get_toolpath](backend/app/api/v1/files.py) delegates to [toolpath_response](backend/app/api/toolpath_response.py).

- **Worker** — [parseGcodeInWorker](frontend/src/lib/gcode-worker-client.ts) passes the height colours to the parser. [Client tests](frontend/src/lib/__tests__/gcode-worker-client.test.ts) cover cancellation and malformed replies. [Dependency tests](frontend/tests/repo/dependency-boundaries.test.ts) trace imports from worker entry points.
- **Component** — [jumps directly to a printable layer](frontend/src/components/__tests__/gcode-viewer.test.tsx) checks the layer number and height with an injected parser and canvas. In the same file, `isolates the layer selected with the rail` checks the slider and its accessible label after **Previous layer**.
- **Lifecycle** — [never starts parsing a download completed after replacement](frontend/src/components/__tests__/gcode-viewer.test.tsx) checks that only the current preview can start the parser. In the same file, `reuses buffers until their owning toolpath or bed changes` checks how [useToolpathResources](frontend/src/components/gcode-resources.ts) releases geometry and materials.
- **HTTP** — [test_ascii_toolpath_retains_original_bytes](backend/tests/integration/api/v1/files/test_toolpath.py) compares the response with the stored bytes.
- **Browser** — [previews a dense multiplate revision with side panel controls](frontend/tests/e2e-real/gcode-plates.spec.ts) checks parsed layers, rendered pixels and control visibility.

**3D viewer → compact mesh.** [STLViewer](frontend/src/components/stl-viewer.tsx) uses [useViewerMesh](frontend/src/lib/use-viewer-mesh.ts) to load the compact mesh when [Model detail](frontend/src/components/model-detail/index.tsx) supplies `viewer_mesh_url`. [file_viewer_mesh](backend/app/api/v1/files.py) serves the [mesh derivative](backend/app/modules/media/viewer_mesh.py) at `GET /api/v1/files/{file_id}/viewer-mesh`.

- **Component** — [reads the compact mesh instead of preparing the STL](frontend/src/components/__tests__/stl-viewer.test.tsx) checks the fetch and worker inputs.
- **HTTP** — [test_serves_a_welded_mesh_smaller_than_the_stl](backend/tests/integration/api/v1/files/test_viewer_mesh.py) checks mesh bounds, triangle count and payload size.
- **Browser fixture** — [translucent x-ray pixels](frontend/tests/browser/components/stl-viewer.spec.ts) compares solid and x-ray rendering in WebGL and WebGPU.
- **Screenshot** — `STLViewer` calls [the mesh renderer](frontend/src/lib/mesh-renderer.ts) to read pixels, then encodes a PNG. The [pending capture tests](frontend/tests/browser/components/stl-viewer.spec.ts) replace one preview during encoding and check that its screenshot is rejected while the other preview stays usable.
- **Browser** — [saved filament color in the 3D viewer](frontend/tests/e2e-real/viewer-stl.spec.ts) checks pixels from an uploaded 3MF.

- **Search → hidden multipart models** — [visible_subjects](backend/app/modules/search/access.py) excludes a trashed assembly even for an administrator. Start with [test_trashed_set_is_not_a_visible_search_subject](backend/tests/integration/modules/search/test_access.py).
- **Search → member visibility** — [visible_subjects](backend/app/modules/search/access.py) limits multipart results to the current member’s accessible collections. Start with [test_scopes_multipart_subjects_to_the_current_member](backend/tests/integration/modules/search/test_access.py).
- **Search → invalidate a passage** — [invalidate_passage](backend/app/modules/search/invalidation.py) removes every matching vector in bounded batches while preserving other passages. Start with [test_bounds_vector_cleanup_by_batch](backend/tests/integration/modules/search/test_invalidation.py).
- **Search → rebuild interruption** — [rebuild_partition](backend/app/modules/search/vector_index.py) writes index entries and their cursor in the caller's transaction. Start with [test_rolls_back_an_interrupted_rebuild_page](backend/tests/integration/modules/search/test_vector_index.py).
- **Search → refresh a title** — [sync_subject](backend/app/modules/search/passages.py) updates the normalized title while retaining the passage identity. Start with [test_refreshes_the_normalized_title_in_place](backend/tests/integration/modules/search/test_passages.py).
- **Similar models → Find similar** — [query_model](backend/app/modules/similarity/service.py) returns a page, the next cursor and the run to follow. Start with [test_query_cursor_continues_model_page](backend/tests/integration/api/v1/test_similarity.py).

  [The queue](frontend/src/components/similarity-queue.tsx) calls [useSimilarityCommands](frontend/src/lib/queries/similarity.ts) → [findModelSimilar](frontend/src/lib/api/similarity.ts) → `POST /api/v1/models/{model_id}/similar/query`. Pass the cursor to `GET /api/v1/models/{model_id}/similar` for the next page.

- **Similarity → stale Model vector** — [editable_vectors](backend/app/modules/similarity/vector_sources.py) checks that the Artifact still belongs to the Model named by the vector before using it to find neighbors. Start with [test_ignores_vectors_for_a_different_subject](backend/tests/integration/modules/similarity/test_semantic_search.py).
- **Similarity → component verification** — [proven_exact_files](backend/app/modules/similarity/verification_cache.py) checks whole-file evidence for this pair before skipping part comparisons. Start with [test_only_the_proven_pair_inherits_exact_equivalence](backend/tests/integration/modules/similarity/processing/test_processing.py).
- **Similarity → stored scope** — [revalidate_scope](backend/app/modules/similarity/runs.py) checks the selected scope again on read and during processing. Start with [test_rejects_unknown_stored_scope](backend/tests/integration/modules/similarity/test_runs.py).
- **Similar models → Review pairs** — [read_candidate](backend/app/api/v1/similarity.py) returns pair details even when a source is missing. Start with [test_preserves_missing_source](backend/tests/integration/api/v1/test_similarity.py).

  [listSimilarityCandidates and getSimilarityCandidate](frontend/src/lib/api/similarity.ts) read summaries and detail from the candidate routes. [Candidate projections](backend/app/modules/similarity/candidates.py) supply the [response schemas](backend/app/schemas/similarity.py). Run the [client contract test](frontend/tests/repo/similarity-contract.test.ts) and `pnpm typecheck` for the source keys and 4×4 alignment matrix.

**Similar models → Side by side / Overlay meshes.** [SimilarityComparison](frontend/src/components/similarity-comparison.tsx) shares a [camera](frontend/src/lib/comparison-camera.ts) across the two previews. [Scale and mirror tests](frontend/tests/e2e/similarity.spec.ts) check rendered silhouettes and source geometry. For viewer timings, run `pnpm test:perf viewers.spec.ts` from `frontend/`. The [viewer scenarios](frontend/tests/performance/viewers.spec.ts) compare single, paired and overlaid meshes, exercise G-code layers and reopen cancelled downloads.

**Queue → routing map.** [FleetRoutingCanvas](frontend/src/components/fleet-routing-canvas.tsx) uses [static route indicators](frontend/src/components/fleet-routing-canvas.css). [Printer tests](frontend/tests/e2e/printers.spec.ts) check printing, pause, keyboard focus and reduced motion. [Farm routing](frontend/tests/e2e-real/farm-routing.spec.ts) verifies a saved destination after reload and a live print with the emulator.

- **Queue → bed release** — [operator_decision](backend/app/modules/printing/fleet.py) records the operator’s decision to release or hold the printer. Start with [test_releases_the_gate_when_the_operator_says_the_machine_is_ready](backend/tests/integration/modules/printing/fleet/test_operator_decision.py).
- **Next queued print** — [dispatch_leases](backend/app/modules/printing/dispatch_leases.py) holds the printer until release. [Bed release](backend/tests/e2e/test_bed_release.py) checks that the next print waits on the emulator.

**Print result → spool.** [spool_consumption](backend/app/modules/printing/spool_consumption.py) claims each physical print once before Spoolman is told. [TestSpoolConsumption](backend/tests/integration/modules/printing/printer_hub/test_spool_consumption.py) checks that a print registered twice deducts once.

- **Sliced 3MF → estimated duration** — [inspect_sliced_archive](backend/app/modules/media/sliced_archive.py) preserves plate metadata when the rounded prediction exceeds the storage limit. Start with [test_bounds_rounded_plate_duration](backend/tests/unit/modules/media/test_sliced_archive.py).
- **Artifact → lost commit acknowledgement** — [persist_artifact](backend/app/modules/ingestion/ingestion.py) checks the persisted file and its metadata in a fresh session. Start with [test_commit_ack_loss_resolves_from_a_fresh_session](backend/tests/integration/modules/ingestion/ingestion/test_ingestion_atomicity.py).
- **Artifact → uncertain commit** — [persist_artifact](backend/app/modules/ingestion/ingestion.py) preserves the exact bytes and ownership through a keyed retry when verification also fails. Start with [test_unknown_commit_resolution_keeps_the_published_blob](backend/tests/integration/modules/ingestion/ingestion/test_ingestion_atomicity.py).
- **Upload → resume** — [resumeArtifactUpload](frontend/src/lib/artifact-upload.ts) fetches a fresh plan and sends only missing parts. Start with [resumes from a fresh plan without repeating received parts](frontend/src/lib/__tests__/artifact-upload.test.ts).

  [ArtifactUpload plans](backend/app/modules/ingestion/artifact_uploads/manager.py) say which parts are missing, and [the client](frontend/src/lib/artifact-upload.ts) sends only those. When the connection drops it [waits](docs/adr/0021-upload-connection-loss.md) and reads a fresh plan. See [TestArtifactUploads](backend/tests/integration/api/v1/test_artifact_uploads.py) and [the client tests](frontend/src/lib/__tests__/artifact-upload.test.ts).

  [ArtifactUpload plans](backend/app/modules/ingestion/artifact_uploads/manager.py) track received parts. See [test_resumes_an_out_of_order_upload_from_the_saved_plan](backend/tests/integration/api/v1/test_artifact_uploads.py) for server recovery.

- **Upload → abort** — [SqlArtifactUploadManager](backend/app/modules/ingestion/artifact_uploads/manager.py) protects the staged bytes once ingestion starts. Start with [test_abort_preserves_staging_during_ingestion](backend/tests/integration/modules/ingestion/artifact_uploads/test_manager.py).
- **Upload → cancel a Job or record another terminal result** — [_finish_ingestion](backend/app/modules/ingestion/artifact_uploads/handoff.py) updates the version and timestamp together. Start with [test_records_the_terminal_instant_once](backend/tests/integration/modules/ingestion/artifact_uploads/test_handoff.py).
- **Upload → target** — [require_ingest_target](backend/app/api/v1/ingest_target.py) checks the destination for direct and resumable uploads. Start with [test_finalize_rechecks_ingest_target](backend/tests/integration/api/v1/test_artifact_uploads.py).
- **Upload → state transition** — [require_transition](backend/app/modules/ingestion/artifact_uploads/state.py) decides whether an upload can change state or retry. Start with [test_upload_protocol](backend/tests/unit/modules/ingestion/artifact_uploads/test_state.py).

- **Provider metadata cache → reconnect** — [ProviderMetadataLookup](backend/app/modules/ingestion/provider_metadata_cache.py) discards a late cache write after the connection changes. Start with [test_invalidation_during_provider_fetch](backend/tests/integration/modules/ingestion/test_import_resolvers.py).

- **Mounted library → scan** — [find_moves](backend/app/modules/sources/external_library/mounted_files.py) recognises a file that changed its path, so the File and its Model keep their identities. Start with [test_a_moved_file_keeps_its_file](backend/tests/integration/modules/sources/external_library/test_scan_reconcile.py).

- **Storage → active cleanup plan** — [read_active_gc_plan](backend/app/api/v1/admin.py) returns the plan awaiting approval after reload. Start with [test_active_plan_lists_items_by_ascending_id](backend/tests/integration/api/v1/test_admin.py).
- **Trash → expiry** — [finalize_plan](backend/app/modules/backups/gc_planner.py) deletes unchanged candidates after quarantine. Start with [test_finalizes_only_the_unchanged_plan_after_quarantine](backend/tests/integration/modules/backups/test_gc_planner.py).

  The hourly run prepares a plan for administrator approval before quarantine. [Trash](backend/app/modules/library/trash.py) owns restoring and the purge that a user asks for.

- **Notification delivery → after commit** — [enqueue_for_event](backend/app/modules/notifications/notifications.py) schedules delivery after the caller commits. Start with [test_an_enqueued_event_is_delivered_once_its_transaction_commits](backend/tests/integration/modules/notifications/test_notifications.py).

**Storage → inventory.** The [Model and collection breakdowns](backend/app/modules/storage/storage_inventory.py) use [accessible_live_model_ids_stmt](backend/app/modules/identity/rbac.py) to scope totals to readable Models. [Inventory tests](backend/tests/e2e/test_storage_inventory.py) check that private collections stay hidden. [ownership_snapshot](backend/app/modules/storage/storage_utils.py) uses [cover_filename](backend/app/modules/storage/collection_images.py) to retain saved collection images [even in the trash](backend/tests/integration/modules/storage/test_storage_utils.py).

- **Storage → quota** — [CapacityPolicy](backend/app/modules/storage/capacity_policy.py) allows a write that exactly fits after reservations and headroom. Start with [test_allows_exact_remaining_capacity](backend/tests/unit/modules/storage/test_capacity_policy.py).

**Session → change account or lose access.** [The auth store](frontend/src/lib/auth-store.ts) announces a sign-in, sign-out or expiry, also from another tab. [The session transport](frontend/src/lib/session-transport.ts) then aborts the requests of the previous session. [SocketAccess](backend/app/api/live_access.py) closes a live connection whose grant was removed. The [session journeys](frontend/tests/e2e-real/README.md#sessions-and-accounts) check pending writes, drafts, withdrawn grants and reconnection. From `frontend/`, run `pnpm test:e2e:sessions`.

**Backup → restore into another installation.** [Settings commands](frontend/src/lib/queries/settings-backup-commands.ts) call [the backup routes](backend/app/api/v1/backup.py). [Restore](frontend/tests/e2e-real/installations/restore.spec.ts) moves a Library and its printer telemetry between two separate backends, and ends the sessions of the one it replaces. [Refused archives](frontend/tests/e2e-real/installations/rejected-archives.spec.ts) checks that a damaged archive, or one from another vault path, leaves the receiver unchanged. [Restored queue](frontend/tests/e2e-real/installations/restored-queue.spec.ts) checks that a print queued before the backup sends nothing until it is released. From `frontend/`, [run](frontend/tests/e2e-real/README.md#two-installations) `pnpm test:e2e:installations`. The [CI selector](scripts/ci_selection.py) runs it for changes that select the installations job. Check paths from the repository root with `python3 scripts/ci_selection.py --explain backend/app/modules/library/document_creation.py`.

- **Backup → restore receipts** — [bind_restored_database](backend/app/modules/backups/backup/restore_blobs.py) binds archive and cache receipts to the restored database. Start with [test_restore_preserves_sqlite_receipt_timestamps](backend/tests/integration/modules/backups/backup/test_core.py).
- **Restored queue** — [restore_queue](backend/app/modules/backups/backup/restore_queue.py) holds the staged database before the swap, and [restored_jobs](backend/app/modules/printing/restored_jobs.py) owns the hold and its release. [test_holds_a_queued_job](backend/tests/integration/modules/backups/backup/test_restore_queue.py) checks the hold, and [Restored queue](backend/tests/e2e/test_restored_queue.py) counts the commands two printer emulators receive. Run `mise run test:first restore queue` to locate the emulator assertion.
- **Restored access** — [restore_access](backend/app/modules/backups/backup/restore_access.py) compares the staged database with the live one before the swap, and [restored_access](backend/app/modules/identity/restored_access.py) owns which credentials survive. [Restored access](backend/tests/e2e/test_restored_access.py) checks a session, API keys and share links over the API. [Backup recovery](frontend/tests/e2e-real/backup-recovery.spec.ts) restores in the browser and signs in again.
- **Restored credentials** — [restore_secrets](backend/app/modules/backups/backup/restore_secrets.py) drops what the server has no key for from the staged database, and names it. [Restored secrets](backend/tests/integration/modules/backups/backup/test_restore_secrets.py) covers every encrypted column. [Another installation](frontend/tests/e2e-real/installations/restore.spec.ts) restores in the browser with its own key.

**Public shares.** [getSharedModel](frontend/src/lib/api/share.ts) reads the [public projection](backend/app/schemas/share.py). [HTTP tests](backend/tests/integration/api/v1/test_share.py) check token rejection and private fields. The [client contract test](frontend/tests/repo/public-share-contract.test.ts) checks the published fields against the TypeScript consumer. Run both Vitest and `pnpm typecheck` from `frontend/`.

**Backend contracts.** [PrintJobRead](backend/app/schemas/printers.py) supplies the [required print job fields](frontend/src/generated/print-job-fields.ts) for the [frontend projection](frontend/src/types/printers.ts). [Send refusal tests](backend/tests/integration/api/v1/printers/test_send.py) check both error variants of the send endpoint. [test_openapi_contract](backend/tests/repo/test_openapi_contract.py) compares the generated API with the [OpenAPI snapshot](backend/tests/fixtures/openapi_contract.json). [test_application_respects_its_recorded_boundaries](backend/tests/repo/test_architecture.py) checks module dependencies against the [architecture baseline](backend/architecture-debt.json). It also rejects mutual imports across the package boundaries listed in [ONE_WAY_OWNERS](backend/scripts/architecture.py), even when individual files form no cycle. The backend unit job runs Pyright and [the required ty check](CONTRIBUTING.md#required-ty-check). See [the module list](backend/ty-required.json) and [selection tests](backend/tests/repo/test_check_ty.py).

## 4. UI components

All paths in this section start at `frontend/`.

| Change | First files to open |
|---|---|
| Shell and navigation | `src/root-layout.tsx`, `src/components/app-shell.tsx`, `src/components/sidebar-nav.tsx`, `src/components/top-bar.tsx`, `src/components/bottom-nav-bar.tsx`, `src/components/mobile-nav-drawer.tsx` |
| Page structure and shortcuts | `src/components/ui/page-container.tsx`, `src/components/ui/page-header.tsx`, `src/components/ui/tabs.tsx`, `src/components/keyboard-shortcuts.tsx` |
| Forms and actions | `src/components/ui/form-field.tsx`, `src/components/ui/field-errors.tsx`, `src/lib/form-validation.ts`, `packages/ui/src/components/input.tsx`, `packages/ui/src/components/button.tsx` (`Button`, `buttonVariants`) |
| Dialogs and feedback | Localized `Modal` in `src/components/ui/modal.tsx` wraps `packages/ui/src/components/modal.tsx`. See `src/components/ui/confirm-modal.tsx`, `src/components/ui/drawer.tsx`, `src/components/toaster.tsx` and `src/components/route-error.tsx`. |

## 5. Design system

- [DESIGN.md](DESIGN.md) defines layout, hierarchy, forms and motion. Tierra palette steps and semantic roles live in `frontend/src/globals.css`. Check `frontend/tailwind.config.cjs` and `frontend/packages/ui/tailwind-preset.cjs` for utilities.
- Light, dark and system modes use `useThemeMode` and `setThemeMode` in `frontend/src/lib/theme.ts`. Initial paint uses `frontend/public/theme-bootstrap.js`. Preview rendering has separate preferences in `frontend/src/lib/preview-appearance.ts`.
- Inter and JetBrains Mono are defined in `frontend/src/fonts.css`. Japanese loads Noto Sans JP through `frontend/src/locales/registry.ts`. Icons use Lucide React. Brand geometry lives in `frontend/src/components/brand-mark.tsx`. Motion and cursors live in `frontend/packages/ui/src/motion.css` and `frontend/packages/ui/src/cursors.css`.
- Chart styling belongs in `frontend/src/lib/chart-style.ts` and `frontend/src/components/ui/chart.tsx`. Statistics trends, columns and outcomes share `frontend/src/components/statistics/plot.tsx`, with its geometry in `plot-frame.ts`. Chart entrances come from `frontend/src/lib/use-chart-entrance.ts`. Shared energy formatting lives in `frontend/src/lib/electricity.ts`. For localized copy follow `useI18n` in `frontend/src/lib/i18n.tsx` to `frontend/src/locales/registry.ts` and the catalogs in `frontend/src/locales/`.

## 6. Backend and APIs

`backend/app/api/v1/__init__.py` mounts the routers below under **`/api/v1`**. Each row gives one representative request and its Python handler. Open the router for all operations, request schemas, dependencies and response types. Router paths start at `backend/app/api/v1/`. The feature table identifies the matching services and SQLModel files.

| Router | Method and suffix | Handler |
|---|---|---|
| `admin.py` | `GET /admin/users` | `list_users` |
| `analytics.py` | `GET /analytics/series` | `printer_series` |
| `artifact_cache.py` | `GET /config/artifact-cache` | `read_cache` |
| `artifact_uploads.py` | `POST /artifact-uploads` | `create_artifact_upload` |
| `attempt_receipts.py` | `GET /print-jobs/{job_id}/attempts` | `list_attempts` |
| `auth.py` | `POST /auth/login` | `login` |
| `backup.py` | `POST /backups/{backup_id}/restore` | `restore_backup` |
| `captions.py` | `GET /subjects/{subject_type}/{subject_id}/caption` | `read_caption` |
| `config.py` | `GET /config` | `get_config` |
| `cost_lots.py` | `GET /cost-lots` | `list_lots` |
| `cost_reports.py` | `GET /cost-reports` | `cost_report` |
| `documents.py` | `GET /documents` | `list_documents` |
| `energy.py` | `GET /energy/connections` | `list_connections` |
| `energy_alerts.py` | `GET /printers/{printer_id}/energy-alerts` | `read_alerts` |
| `energy_tariffs.py` | `GET /printers/{printer_id}/energy-tariffs` | `get_schedule` |
| `expense_catalog.py` | `GET /expense-items` | `list_expense_items` |
| `external_libraries.py` | `GET /libraries/locations` | `discover_locations` |
| `filaments.py` | `GET /filament-profiles` | `list_filament_profiles` |
| `files.py` | `GET /files/{file_id}/viewer-mesh` | `file_viewer_mesh` |
| `fleet.py` | `GET /fleet/overview` | `get_fleet_overview` |
| `health.py` | `GET /health` | `health` |
| `home.py` | `GET /home/layout` | `read_layout` |
| `inbox.py` | `POST /inbox` | `capture` |
| `inference.py` | `GET /config/ai-search` | `read_settings` |
| `inference_models.py` | `GET /inference/models` | `list_models` |
| `ingest.py` | `POST /ingest/model` | `ingest_model` |
| `jobs.py` | `GET /jobs/{job_id}` | `get_job` |
| `maintenance.py` | `POST /maintenance/audits` | `start_audit` |
| `mesh_workers.py` | `GET /config/mesh-workers` | `read_mesh_workers` |
| `models.py` | `GET /models/browse` | `browse_models` |
| `multipart_builds.py` | `GET /multipart-builds` | `list_builds` |
| `multipart_models.py` | `GET /multipart-models` | `list_multipart_models` |
| `notifications.py` | `GET /notifications/channels` | `list_channels` |
| `outliner.py` | `GET /outliner/collections` | `collections` |
| `pricing_templates.py` | `GET /pricing-templates` | `list_templates` |
| `printer_cameras.py` | `GET /printer-camera-access` | `camera_printer_ids` |
| `printer_config_files.py` | `GET /printers/{printer_id}/config/files` | `list_printer_config_files` |
| `printer_inspection.py` | `GET /printers/{printer_id}/heater-history` | `printer_heater_history` |
| `printer_profiles.py` | `GET /printer-profiles` | `list_printer_profiles` |
| `printers.py` | `POST /printers/{printer_id}/send` | `send_to_printer` |
| `provider_connections.py` | `GET /provider-connections` | `list_connections` |
| `saved_views.py` | `GET /saved-views` | `list_saved_views` |
| `search.py` | `GET /search` | `search_library` |
| `setup.py` | `POST /setup` | `complete_setup` |
| `share.py` | `GET /share/{token}` | `get_shared_model` |
| `shipments.py` | `GET /shipments` | `list_shipments` |
| `similarity.py` | `GET /similarity/status` | `similarity_status` |
| `slicer_profiles.py` | `GET /slicer-profiles` | `list_slicer_profiles` |
| `source_archives.py` | `GET /source-archives` | `list_source_archives` |
| `spool_reservations.py` | `POST /spoolman/reservations/preview` | `preview` |
| `spoolman.py` | `GET /spoolman` | `get_status` |
| `spoolman_consumption.py` | `GET /spoolman/consumption-receipts` | `list_receipts` |
| `statistics_dashboards.py` | `GET /analytics/dashboards` | `list_dashboards` |
| `storage.py` | `GET /storage/providers` | `list_storage_providers` |
| `storage_connections.py` | `GET /storage-connections` | `list_connections` |
| `system.py` | `POST /system/restart` | `restart` |
| `taxonomy.py` | `GET /collections/children` | `list_collection_children` |
| `vault_migration.py` | `POST /storage/migrations/preflight` | `preflight` |
| `work.py` | `GET /admin/work` | `overview` |

- **Composition** — `backend/app/bootstrap/optional_features.py` conditionally installs search, captions, inference and similarity. `backend/app/main.py` also exposes `/metrics` and mounts remote MCP when configured. Startup and shutdown live in `backend/app/bootstrap/lifecycle.py`.
- **Persistence** — `backend/app/schemas/` holds transport schemas. `backend/app/db/session.py` defines `SessionFactory`. For table changes start at `backend/app/db/models/`, check enums in `backend/app/db/models/types.py` and the migration entry in `backend/app/db/migrate.py`. In `backend/tests/integration/db/migrations/`, `test_migrations.py::TestWholeChain` exercises the empty database round trip, `test_models_versus_chain.py` checks schema parity and `test_migration_snapshots.py` checks isolation of historical SQLite copies. A Model and its Files live in `backend/app/db/models/library.py`. Generated outputs have separate `ArtifactDerivative` rows in `backend/app/db/models/media.py`.
- **Bytes** — `StorageBackend` in `backend/app/modules/storage/storage_backend/contracts.py` separates local and S3 implementations. Read and download policy lives in `backend/app/modules/storage/artifact_delivery.py`. Ownership and pending physical deletion live in `backend/app/modules/storage/storage_ownership.py` and `backend/app/modules/storage/storage_deletion.py`. For local cleanup, trace `creation_matches` in [the local adapter](backend/app/modules/storage/storage_backend/local.py) to [ownership tests](backend/tests/integration/modules/storage/storage_backend/test_ownership.py). For recovery follow `verify_backup` and `restore_backup` in `backend/app/api/v1/backup.py` into `backend/app/modules/backups/backup/verification.py` and `backend/app/modules/backups/backup/restore.py`. Both paths validate manifest structure in [archive_format.py](backend/app/modules/backups/backup/archive_format.py). Start with [the archive contract tests](backend/tests/integration/modules/backups/backup/test_archive_contract.py) for malformed metadata, restore destinations and historical formats.

## 7. State management

- **Server data** — `QueryClientProvider` in `frontend/src/main.tsx` uses `frontend/src/lib/query-client.ts`. Start at feature hooks in §3 or `frontend/src/lib/queries.ts` and `frontend/src/lib/queries/`. Follow `getJson`, `sendJson` and `requestApi` in `frontend/src/lib/api/request.ts` for transport and errors.
- **Editing** — inspect `captureEditingBase`, `editHeaders` and `requireEditingReceipt` in `frontend/src/lib/api/editing.ts` alongside `backend/app/api/edit_preconditions.py` and `backend/app/modules/library/edit_preconditions.py` for stale writes. Preserve the editing version when saving a draft.
- **Navigation and local state** — `frontend/src/lib/navigation.ts` supplies URL hooks. Library filters and selection use `frontend/src/features/library/url.ts` and `frontend/src/features/library/navigation-state.ts`. For Library returns, follow `LibraryBackLink` in `frontend/src/features/library/navigation.tsx` to `resolveLibraryNavigation` and `libraryReplacement` in [url.ts](frontend/src/features/library/url.ts). `ModelBrowser` applies the replacement. Start with [URL decisions](frontend/src/features/library/__tests__/url.test.ts) and [return address](frontend/src/components/__tests__/model-grid.test.tsx). Startup destination is stored per user in the browser. Widget layout uses `saveHomeLayout` in `frontend/src/lib/api/home.ts` and the server’s `HomeLayout` row.
- **Live updates** — `subscribeEvents`, `followModel`, `followPrinterTelemetry` and `followAnalytics` in `frontend/src/lib/events.ts` connect via `POST /api/v1/events/ticket` and WebSocket `/api/v1/events/ws`. Inspect `backend/app/api/v1/jobs.py`, `backend/app/modules/work/events.py` and `backend/app/runtime/realtime.py` for publication and delivery. `SocketAccess` in `backend/app/api/live_access.py` ends an open socket whose access was revoked. Task progress uses `frontend/src/lib/task-center.ts`.

## 8. Authentication and permissions

- **Registration** — `complete_setup` in `backend/app/api/v1/setup.py` handles first-owner setup. `backend/app/modules/administration/setup_policy.py` controls eligibility. Deployment provisioning can replace browser setup. Subsequent local users and password resets go through Settings → Users and `backend/app/api/v1/admin.py`. There is no public signup page.
- **Session** — `LoginPage` → `AuthProvider` in `frontend/src/lib/auth-provider.tsx` → `frontend/src/lib/api/auth.ts`. Check `frontend/src/lib/auth-context.ts`, `frontend/src/lib/auth-store.ts` and `frontend/src/lib/session-transport.ts` for verification and session changes. Server login, refresh, logout, current user and API keys live in `backend/app/api/v1/auth.py`. Follow `authenticate_user`, `rotate_refresh_token` and revocation in `backend/app/modules/identity/auth.py` and cookies in `backend/app/core/session_cookie.py`.
- **SSO** — Settings → Single sign-on configures optional OIDC. Follow `/api/v1/auth/oidc/login` and `/api/v1/auth/oidc/callback` through `backend/app/modules/identity/oidc.py` and `frontend/src/features/auth/return-destination.ts`.
- **Authority** — check `require_auth` and `require_superuser` in `backend/app/core/security.py`. Collection roles (view, edit, admin) use `effective_collection_role` and `require_collection_role` in `backend/app/modules/identity/rbac.py`. Printer roles (view, print, control, admin) use `require_printer_role` in `backend/app/modules/identity/printer_rbac.py`. Camera grants are separate. See `backend/app/db/models/identity.py` and `backend/app/db/models/cameras.py`.
- **Sharing** — `backend/app/api/v1/share.py` separates authenticated link management from public token reads. Check `ShareLink` and `backend/app/modules/identity/share.py` before extending public content. Browser pairing uses `/api/v1/browser-pairings` and the provider connections router.

## 9. External integrations

| User entry | Implementation and limits |
|---|---|
| Browser popup, marketplace panel and help | `browser-extension/entrypoints/popup/main.ts`, `browser-extension/entrypoints/marketplace.ts`, `browser-extension/entrypoints/help/main.ts` and `browser-extension/entrypoints/background.ts`. Trace `browser-extension/capture-controller.ts` → `browser-extension/capture-transport.ts` → Inbox. See [extension support](browser-extension/README.md) for MakerWorld, Printables, Thingiverse, MyMiniFactory, Cults, Thangs, Creality Cloud and MakerOnline. Browser staging expires. |
| Source URL and slicer | `classify_page` in `backend/app/modules/ingestion/import_resolvers.py` and `backend/packages/printstash-core/src/printstash_core/imports/resolvers.py` handle source recognition. OrcaSlicer uploads use `POST /api/v1/ingest/orca` and `backend/app/modules/ingestion/orca.py`. Opening a slicer uses a file-specific URL. |
| Printer provider | `get_provider_client` in `backend/app/modules/printing/printer_provider.py` connects to protocols in `backend/packages/printstash-core/src/printstash_core/printers/`. Moonraker/Klipper is primary. Bambu LAN, PrusaLink, OctoPrint and Elegoo Centauri Carbon declare their own capabilities and limits. Check [provider support](docs/provider-support.md) before exposing controls. |
| Inventory and power | Spoolman reads and consumption writes have separate owners in §3. Meter adapters live in `backend/app/modules/printing/energy/home_assistant.py`, `backend/app/modules/printing/energy/shelly.py` and `backend/app/modules/printing/energy/tasmota.py`. |
| Notifications | Webhook, Discord, Telegram and ntfy payloads use `backend/packages/printstash-core/src/printstash_core/notifications/renderers.py`. Follow `enqueue_for_event` and `deliver` in `backend/app/modules/notifications/notifications.py`. |
| Remote storage | See `backend/app/modules/storage/transports/` for S3, SFTP, WebDAV and Google Drive. Check [provider roles](docs/storage-providers.md) for permitted source, vault and replica uses. For WebDAV publication follow `_webdav_move_create_only` in [the remote adapter](backend/app/modules/storage/remote_io_adapters.py) and [concurrent publication tests](backend/tests/contract/modules/storage/test_storage_opendal.py). |
| AI search | Local and remote execution live in `backend/app/modules/inference/local.py` and `backend/app/modules/inference/remote.py`. Similarity analysis defaults off. A suggested match requires human review. |
| Assistant connection | `frontend/src/components/workspace-mcp-menu.tsx` and `frontend/src/components/mcp-connection-card.tsx` expose setup. `build_remote_mcp` in `backend/app/bootstrap/mcp.py` builds the assistant server, `backend/app/bootstrap/mcp_route.py` serves it while `backend/app/modules/administration/mcp_access.py` says assistants may connect, `backend/app/bootstrap/mcp_library.py` registers catalog and discovery tools, `backend/app/bootstrap/mcp_organization.py` groups batch edits and multipart tools, `backend/app/bootstrap/mcp_admin.py` handles administration, `backend/app/bootstrap/mcp_printers.py` adds printer tools, `backend/app/bootstrap/mcp_uploads.py` adds uploads and `backend/app/modules/identity/mcp_oauth.py` owns grants. See [MCP guide](docs/mcp.md). |

## 10. Feature dependencies

- **Missing library cards** — `HomePage` → `ModelBrowser` → `useLibraryBrowse` → `listLibraryPage` in `frontend/src/lib/api/library-browse.ts` → `GET /api/v1/models/browse`. Check collection permissions, live/trash filtering and the browse revision before changing card rendering.
- **Missing preview** — ingestion stores the original. `backend/app/modules/derivatives/kinds.py` identifies the recipe, `backend/app/modules/derivatives/jobs.py` schedules production and the Files router serves results. Trace the Three.js viewer from `frontend/src/components/model-detail/index.tsx`. A changed producer output needs a new recipe version.
- **Queue versus direct send** — Builds use `useBuildCommands` with `queueBuildPart` in `frontend/src/lib/api/multipart-builds.ts` to reach `enqueue` in `backend/app/modules/printing/multipart_builds.py`. Fleet dispatch depends on a compatible revision, stock, grants, maintenance and provider capabilities. Scheduled jobs are limited to vault-backed plain-text G-code. A provider may support more formats for direct sends. Follow `PrintJob` → `ProductionAttempt` → `AttemptReceipt` for cost discrepancies.
- **Delayed work** — `submit` in `backend/app/modules/work/submission.py` and Work Sources in `backend/app/modules/work/sources.py` use durable database intent. `backend/app/bootstrap/work.py` wires definitions to `JobEngine` in `backend/app/modules/work/contracts.py`. DBOS stays in `backend/app/runtime/engine/`. A WebSocket update alone cannot establish completion.
- **Job step results** — [execute_job](backend/app/modules/work/runner.py) uses [StepRunner](backend/app/modules/work/contracts.py) for admission, execution and settlement. Check [the callback result type](backend/tests/integration/runtime/engine/test_dbos_engine.py) for both engines and [TestRunner](backend/tests/contract/runtime/engine/test_dbos_engine.py) for DBOS retries and replay.
- **Recovery after process death** — Start with [committed archive members](backend/tests/e2e/test_ingestion_batch_recovery.py), [unfinished staging files](backend/tests/e2e/test_ingestion_scratch_recovery.py) or [preview rendering](backend/tests/e2e/test_preview_recovery.py). The crash cases set [test queue polling intervals](backend/tests/e2e/_processes.py) before the first launch because DBOS persists them across restarts.
- **Recovery after a remount** — [startup](backend/app/modules/ingestion/staging_remount.py) accepts unchanged staged files whose volume has a new device number. Start with [test_a_remounted_file_can_be_dismissed](backend/tests/integration/modules/ingestion/test_staging_remount.py).
- **Shared behavior** — UI-independent currency and provenance helpers live in `frontend/packages/domain/src/currency.ts` and `frontend/packages/domain/src/provenance.ts`. Portable Python rules live under `backend/packages/printstash-core/src/printstash_core/`. The application supplies persistence, permissions and device access.

For deployment-specific gaps see [known limitations](docs/known-limitations.md). This is a source map. Hardware availability, external accounts and optional runtime capabilities depend on the installation.
