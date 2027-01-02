# PrintStash guides

See the [0.19.0 changelog](../CHANGELOG.md#0190) for what changed on
`main` and [GitHub Releases](https://github.com/xiao-villamor/PrintStash/releases/latest)
for the latest published build.

These pages are for people installing, using and operating PrintStash.
Check [GitHub Releases](https://github.com/xiao-villamor/PrintStash/releases/latest) for
published images and [upgrade notes](../UPGRADE.md) before updating.
The [documentation website](https://www.printstash.org/en/docs/) provides
the main user guide.

| Topic | Guides |
| --- | --- |
| Installation | [Deployment](deployment.md) · [First run](first-run.md) · [GPU and compute settings](compute.md) · [中文指南](zh-cn.md) |
| Printers | [Find printers on your network](printer-discovery.md) · [Printer cameras](cameras.md) · [Failure alerts](failure-alerts.md) · [Notification channels](notifications.md) · [Choose when a print starts](scheduled-start.md) · [Look after your printers](printer-maintenance.md) |
<<<<<<< HEAD
| Library | [Ready to print](ready-to-print.md) · [Design Versions](design-versions.md) · [Folders and NAS](library-sources.md) · [Similar Models](similar-models.md) · [Multipart builds](multipart-builds.md) · [Share with a link](sharing.md) · [Connect assistants with MCP](mcp.md) · [Dashboard totals](dashboards.md) |
| Files | [3MF capabilities](3mf-capabilities.md) · [BGCODE previews](bgcode-preview.md) · [Browser rendering](webgpu-preview.md) · [Slice in PrintStash](slicers.md#slice-in-printstash) · [Slicer uploads](slicers.md#send-g-code-from-your-slicer) · [OrcaSlicer plugin](orcaslicer.md) |
=======
| Library | [Ready to print](ready-to-print.md) · [Saved views, search and uploads](vault-maintenance-and-capture.md#saved-views) · [Design Versions](design-versions.md) · [Folders and NAS](library-sources.md) · [Similar Models](similar-models.md) · [Multipart builds](multipart-builds.md) · [Share with a link](sharing.md) · [Connect assistants with MCP](mcp.md) · [Dashboard totals](dashboards.md) |
| Files | [3MF capabilities](3mf-capabilities.md) · [BGCODE previews](bgcode-preview.md) · [Browser rendering](webgpu-preview.md) · [Slice in PrintStash](slicers.md#slice-in-printstash) · [Slicer uploads](slicers.md#send-g-code-from-your-slicer) · [OrcaSlicer hook](orcaslicer.md) |
>>>>>>> origin/main
| Materials | [Find a spool](provider-support.md#find-a-spool) · [Printer feeds](provider-support.md#material-and-tool-state) · [Consumption and reconciliation](provider-support.md#spoolman-consumption) |
| Statistics | [Metric definitions, coverage, and limits](statistics.md) |
| Transfers | [Uploads](artifact-uploads.md) · [Downloads](artifact-delivery.md) · [Remote cache](artifact-cache.md) |
| Storage | [Providers](storage-providers.md) · [Move storage](storage-migration.md) · [Capacity](storage-capacity.md) · [Data safety](storage-data-safety.md) |
| Maintenance | [Audits](vault-maintenance-and-capture.md) · [Scheduled audits](scheduled-audits.md) · [Disaster recovery](disaster-recovery.md) |
| Reference | [Lifecycles of a Print Job, a Pending Import and an upload](lifecycles.md) |
| Compatibility | [Printer and storage support](provider-support.md) · [Known limitations](known-limitations.md) · [Roadmap](roadmap.md) |
| Older installations | [0.13 migration](0.13.0-release-guide.md) · [MinIO migration](minio-migration.md) |

## Printer statistics

In **Statistics → Printer history**, select a registered printer and a period.
The success rate divides completed jobs by completed plus failed jobs.
Cancellations have their own count. Jobs use the finish time when available
and the recorded creation time otherwise. Each reprint counts as its own job.
Jobs with no known G-code revision appear under **Unknown revision**.

**Filament cost** sums the filament costs saved when jobs were completed.
Press a job to see its photo and say whether it came out well.
The coverage count shows how many completed jobs contributed a known amount.
Use **View jobs** on a revision to see the individual records. Use **Status**
in the job list to inspect a particular outcome. This report is available to
superusers and covers live records.

When recording a failed print, use **Failure category** to assign a cause.
To correct it later, select the category beside **Failed** in printer history, or
open the print in the Model's **Activity** tab. PrintStash recognizes specific Bambu filament
runout codes and Klipper heater errors. Other failures start as **Unknown**
unless you choose a category. The record keeps its original error or note.

### Monthly export from a source checkout

With direct database access, run from `backend/`:

```sh
uv sync --extra analytics
uv run --extra analytics python -m scripts.monthly_print_statistics
```

The command reads the configured vault and writes JSON to standard output.
It groups terminal jobs by UTC calendar month and registered printer, with a
separate unassigned group. It includes external jobs and uses the creation
time when the finish time is missing. Filament and cost sum the saved effective
grams and saved costs of completed jobs. Coverage counts distinguish known
values, including zero, from missing ones. The export only includes live records.
It uses an in-memory DuckDB snapshot and requires operator-level database access.

For development, see [CONTRIBUTING.md](../CONTRIBUTING.md).
