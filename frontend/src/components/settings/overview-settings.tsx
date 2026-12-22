import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { Boxes, CircleArrowUp, Download, Files, HardDrive } from "lucide-react";
import { GettingStartedReminder } from "@/components/getting-started-reminder";
import { ImportCopyWarning } from "@/components/import-copy-warning";
import { SettingsCard, SettingsNotice, SettingsStatus } from "@/components/settings-card";
import { SETTINGS_BUTTON as BTN_SECONDARY } from "@/components/settings-controls";
import { formatBytes, formatDateTime } from "@/components/settings/settings-format";
import type { BackupCatalog } from "@/components/settings/use-backup-catalog";
import type { SystemStatus } from "@/components/settings/use-system-status";
import type { VaultPreferences } from "@/components/settings/use-vault-preferences";
import { Button } from "@/components/ui/button";
import { ConfirmModal } from "@/components/ui/confirm-modal";
import { Printer3D } from "@/components/ui/printer-3d";
import {
  downloadLibraryArchive,
  downloadModelExport,
  importLibraryArchive,
  restartPrintStash,
  type BackupMeta,
} from "@/lib/api";
import { addSampleCollection } from "@/lib/api/config";
import { useAuth } from "@/lib/auth-context";
import { GITHUB_REPO } from "@/lib/changelog";
import { userMessage } from "@/lib/errors";
import { useI18n, useUiLocale } from "@/lib/i18n";
import { uiText } from "@/lib/locale";
import { useVaultStats } from "@/lib/queries";
import { auditHistoryOptions } from "@/lib/queries/settings-maintenance";
import type { SettingsSection } from "@/lib/settings-sections";
import { toast } from "@/lib/toast";
import { cn } from "@/lib/utils";
import "./overview-settings.css";
import type { VaultStatsRead } from "@/types";

function newestBackup(backups: BackupMeta[]): BackupMeta | null {
  return backups.reduce<BackupMeta | null>(
    (latest, backup) => (!latest || backup.created_at > latest.created_at ? backup : latest),
    null,
  );
}

function VaultTotals({ stats }: { stats: VaultStatsRead | null }) {
  useUiLocale();
  const kpiItems = [
    {
      get label() {
        return uiText("Models");
      },
      value: stats ? `${stats.model_count}` : "...",
      desc: uiText("Live library entries"),
      icon: Boxes,
    },
    {
      get label() {
        return uiText("Files");
      },
      value: stats ? `${stats.file_count}` : "...",
      desc: uiText("{value1} source · {value2} G-code", {
        value1: String(stats?.source_file_count ?? 0),
        value2: String(stats?.gcode_file_count ?? 0),
      }),
      icon: Files,
    },
    {
      get label() {
        return uiText("Storage used");
      },
      value: stats ? formatBytes(stats.storage.total_size_bytes) : "...",
      desc: stats
        ? uiText("{value1} stored objects", { value1: String(stats.storage.object_count) })
        : uiText("Backend usage"),
      icon: HardDrive,
    },
    {
      get label() {
        return uiText("Printers");
      },
      value: stats ? `${stats.printer_count}` : "...",
      desc: uiText("Configured devices"),
      icon: Printer3D,
    },
  ];
  return (
    <div className="grid grid-cols-2 gap-y-4 rounded-lg border border-border bg-card p-4 sm:p-5 @min-[40rem]:grid-cols-4">
      {kpiItems.map((item) => (
        <div
          key={item.label}
          className="min-w-0 border-l border-border px-4 first:border-l-0 first:pl-0 @max-[40rem]:odd:border-l-0 @max-[40rem]:odd:pl-0"
        >
          <p className="flex items-center justify-between gap-2 text-xs font-medium text-muted-foreground">
            {item.label}
            <item.icon className="hidden h-3.5 w-3.5 shrink-0 @min-[20rem]:block" aria-hidden />
          </p>
          <p className="mt-1 break-words text-2xl font-semibold text-foreground">{item.value}</p>
          <p className="mt-1 text-xs text-muted-foreground">{item.desc}</p>
        </div>
      ))}
    </div>
  );
}

function DataSafetyCard({
  preferences,
  catalog,
  audits,
  onOpenSection,
}: {
  preferences: VaultPreferences;
  catalog: BackupCatalog;
  audits: ReturnType<typeof useAuditHistory>;
  onOpenSection: (section: SettingsSection) => void;
}) {
  const { t } = useI18n();
  const latestBackup = newestBackup(catalog.backups);
  const latestAudit = audits.data?.[0];
  return (
    <SettingsCard
      title={t("Data safety")}
      description={t("Review backups and file checks for this Vault.")}
      footer={
        <>
          <Button variant="outline" size="sm" onClick={() => onOpenSection("backup")}>
            {t("settings.backup")}
          </Button>
          <Button variant="outline" size="sm" onClick={() => onOpenSection("maintenance")}>
            {t("settings.maintenance")}
          </Button>
        </>
      }
    >
      <dl className="settings-safety-rows">
        <div>
          <dt>
            {t("Last backup")}
            <span className="settings-row-hint">{uiText("Most recent backup in Backups")}</span>
          </dt>
          <dd>
            {catalog.read.isPending ? (
              t("Loading…")
            ) : catalog.read.isError ? (
              t("Unavailable")
            ) : latestBackup ? (
              formatDateTime(latestBackup.created_at)
            ) : (
              <SettingsStatus tone="warning">{t("Never")}</SettingsStatus>
            )}
          </dd>
        </div>
        <div>
          <dt>
            {t("Next automatic backup")}
            <span className="settings-row-hint">{uiText("Daily schedule in Backups")}</span>
          </dt>
          <dd>
            {preferences.read.isPending
              ? t("Loading…")
              : !preferences.config || preferences.read.isError
                ? t("Unavailable")
                : preferences.config.automatic_backups_enabled &&
                    preferences.config.automatic_backup_time_utc
                  ? uiText("{value1} UTC", {
                      value1: preferences.config.automatic_backup_time_utc,
                    })
                  : preferences.config.automatic_backups_enabled
                    ? t("Unavailable")
                    : t("Off")}
          </dd>
        </div>
        <div>
          <dt>
            {t("Last Vault audit")}
            <span className="settings-row-hint">{uiText("File check in Maintenance")}</span>
          </dt>
          <dd>
            {audits.isPending
              ? t("Loading…")
              : audits.isError
                ? t("Unavailable")
                : latestAudit
                  ? formatDateTime(latestAudit.finished_at ?? latestAudit.created_at)
                  : t("Never")}
          </dd>
        </div>
      </dl>
    </SettingsCard>
  );
}

function SystemFactsCard({
  stats,
  health,
  onRestart,
}: {
  stats: VaultStatsRead | null;
  health: SystemStatus["health"];
  onRestart: () => void;
}) {
  const { user } = useAuth();
  const { t } = useI18n();
  const systemItems = [
    ...(user?.is_superuser
      ? [
          {
            get label() {
              return uiText("Vault version");
            },
            value: health ? `${health.name} v${health.version}` : uiText("Loading..."),
          },
          {
            get label() {
              return uiText("Database");
            },
            value: health?.components?.database
              ? health.components.database.ok
                ? uiText("Connected")
                : uiText("Unavailable")
              : health?.status === "ok"
                ? uiText("Connected")
                : uiText("Unknown"),
            text: true,
          },
        ]
      : []),
    {
      get label() {
        return uiText("Storage backend");
      },
      value: stats
        ? stats.storage.backend === "local"
          ? uiText("Local")
          : stats.storage.backend.toUpperCase()
        : "...",
      detail: stats?.storage.bucket ?? stats?.storage.prefix,
      text: true,
    },
    {
      get label() {
        return uiText("Indexed files");
      },
      value: stats ? formatBytes(stats.indexed_size_bytes) : "...",
    },
    {
      get label() {
        return uiText("Collections");
      },
      value: stats ? `${stats.collection_count}` : "...",
    },
    {
      get label() {
        return uiText("Tags");
      },
      value: stats ? `${stats.tag_count}` : "...",
    },
  ];
  return (
    <SettingsCard
      title={uiText("System")}
      description={uiText("Server status and vault configuration")}
      footer={
        user?.is_superuser && health?.capabilities?.restart ? (
          <Button type="button" variant="outline" size="sm" onClick={onRestart}>
            {t("settings.restartAction")}
          </Button>
        ) : undefined
      }
    >
      <dl className="settings-overview-facts">
        {systemItems.map((item) => (
          <div key={item.label}>
            <dt className="text-sm font-medium text-foreground">{item.label}</dt>
            <dd>
              <span
                className={cn(
                  "text-sm text-foreground",
                  !("text" in item && item.text) && "font-mono",
                )}
              >
                {item.value}
              </span>
              {"detail" in item && item.detail && (
                <span className="settings-row-hint mt-1 block">{item.detail}</span>
              )}
            </dd>
          </div>
        ))}
      </dl>
    </SettingsCard>
  );
}

function useAuditHistory(enabled: boolean) {
  return useQuery({ ...auditHistoryOptions(), enabled });
}

function useRestart() {
  const { t } = useI18n();
  const [open, setOpen] = useState(false);
  const [busy, setBusy] = useState(false);
  async function confirm() {
    setBusy(true);
    try {
      await restartPrintStash();
      setOpen(false);
      toast.success(t("settings.restartSuccess"));
    } catch (e) {
      toast.error(e);
    } finally {
      setBusy(false);
    }
  }
  return { open, setOpen, busy, confirm };
}

function useLibraryTransfers() {
  const [exporting, setExporting] = useState<"json" | "csv" | null>(null);
  const [archiveBusy, setArchiveBusy] = useState<"export" | "import" | null>(null);
  async function exportData(format: "json" | "csv") {
    setExporting(format);
    try {
      await downloadModelExport(format);
    } catch (e) {
      toast.error(e);
    } finally {
      setExporting(null);
    }
  }

  async function exportArchive() {
    setArchiveBusy("export");
    try {
      await downloadLibraryArchive(2);
    } catch (e) {
      toast.error(e);
    } finally {
      setArchiveBusy(null);
    }
  }

  async function importArchive(file: File) {
    setArchiveBusy("import");
    try {
      const result = await importLibraryArchive(file);
      toast.success(
        uiText("Library import queued ({value1}). Follow it in activity.", {
          value1: String(result.job_id.slice(0, 8)),
        }),
      );
    } catch (e) {
      toast.error(e);
    } finally {
      setArchiveBusy(null);
    }
  }
  return { exporting, archiveBusy, exportData, exportArchive, importArchive };
}

function LibraryTransferCards({
  exporting,
  archiveBusy,
  exportData,
  exportArchive,
  importArchive,
}: ReturnType<typeof useLibraryTransfers>) {
  useUiLocale();
  const { user } = useAuth();
  return (
    <div className="settings-overview-pair">
      <SettingsCard
        title={uiText("Library migration")}
        description={uiText(
          "Portable archive with models, metadata, print history, and original artifacts",
        )}
        footer={
          <>
            <button
              type="button"
              onClick={() => void exportArchive()}
              disabled={archiveBusy !== null}
              className={BTN_SECONDARY}
            >
              <Download className="h-3.5 w-3.5" />{" "}
              {archiveBusy === "export" ? uiText("Exporting") : uiText("Export full library")}
            </button>
            {user?.is_superuser && (
              <label
                className={`${BTN_SECONDARY} ${archiveBusy !== null ? "pointer-events-none opacity-50" : "cursor-action"}`}
              >
                <Download className="h-3.5 w-3.5 rotate-180" />{" "}
                {archiveBusy === "import" ? uiText("Importing") : uiText("Import archive")}
                <input
                  type="file"
                  accept=".zip,application/zip"
                  className="sr-only"
                  disabled={archiveBusy !== null}
                  onChange={(event) => {
                    const file = event.target.files?.[0];
                    if (file) void importArchive(file);
                    event.target.value = "";
                  }}
                />
              </label>
            )}
          </>
        }
      >
        <p className="py-4 text-sm leading-relaxed text-muted-foreground">
          {uiText(
            "Export a versioned archive for migration to another PrintStash installation. Accounts, credentials, settings, and trash are excluded.",
          )}
        </p>
      </SettingsCard>

      <SettingsCard
        title={uiText("Data export")}
        description={uiText("Metadata only — no raw STL/3MF/G-code files")}
        footer={
          <>
            <button
              type="button"
              onClick={() => exportData("json")}
              disabled={exporting !== null}
              className={BTN_SECONDARY}
            >
              <Download className="h-3.5 w-3.5" />
              {exporting === "json" ? uiText("Exporting") : "JSON"}
            </button>
            <button
              type="button"
              onClick={() => exportData("csv")}
              disabled={exporting !== null}
              className={BTN_SECONDARY}
            >
              <Download className="h-3.5 w-3.5" />
              {exporting === "csv" ? uiText("Exporting") : uiText("CSV")}
            </button>
          </>
        }
      >
        <p className="py-4 text-sm leading-relaxed text-muted-foreground">
          {uiText(
            "Download your searchable library context for spreadsheets, audits, migrations, or local AI prompts.",
          )}
        </p>
      </SettingsCard>
    </div>
  );
}

function ReleaseNotice({ release }: { release: SystemStatus["releaseStatus"] }) {
  useUiLocale();
  if (!release?.update_available || !release.latest_version) return null;
  return (
    <div
      role="status"
      aria-live="polite"
      className="mb-6 flex flex-col gap-4 rounded-lg border border-border bg-card p-4 sm:flex-row sm:items-center"
    >
      <div className="flex min-w-0 flex-1 items-start gap-3">
        <CircleArrowUp className="mt-0.5 h-4 w-4 shrink-0 text-foreground" />
        <div>
          <p className="text-sm font-semibold text-foreground">
            {uiText("PrintStash v{value1} is available", {
              value1: String(release.latest_version ?? ""),
            })}
          </p>
          <p className="mt-0.5 text-xs text-muted-foreground">
            {uiText(
              "This vault is running v{value1}. Review release notes before updating your self-hosted installation.",
              { value1: String(release.current_version ?? "") },
            )}
          </p>
        </div>
      </div>
      <a
        href={release.release_url ?? `https://github.com/${GITHUB_REPO}/releases/latest`}
        target="_blank"
        rel="noreferrer noopener"
        className={BTN_SECONDARY}
      >
        {uiText("View release")}
      </a>
    </div>
  );
}

function SampleCollection({ adding, onAdd }: { adding: boolean; onAdd: () => Promise<void> }) {
  useUiLocale();
  return (
    <div className="flex flex-wrap items-center justify-between gap-3 rounded-lg border border-dashed border-border px-4 py-3">
      <p className="text-sm font-medium text-foreground">{uiText("Sample collection")}</p>

      <Button variant="outline" size="sm" loading={adding} onClick={onAdd}>
        {uiText("Add sample collection")}
      </Button>
    </div>
  );
}

/**
 * The state of the Vault at a glance, with the transfers in and out of it.
 *
 * It stays mounted while another section is open, so a transfer in progress and an
 * open confirmation outlast the visit. The totals follow every Model write through
 * their query, so nothing here has to refetch them.
 */
export function OverviewSettings({
  active,
  system,
  preferences,
  catalog,
  onOpenSection,
}: {
  active: boolean;
  system: SystemStatus;
  preferences: VaultPreferences;
  catalog: BackupCatalog;
  onOpenSection: (section: SettingsSection) => void;
}) {
  const { user } = useAuth();
  const { t } = useI18n();
  const stats = useVaultStats(active).data ?? null;
  const audits = useAuditHistory(!!user?.is_superuser && active);
  const transfers = useLibraryTransfers();
  const restart = useRestart();
  const [addingSamples, setAddingSamples] = useState(false);
  const { storageHealth } = system;

  async function addSamples() {
    setAddingSamples(true);
    try {
      const { job_id } = await addSampleCollection();
      toast.success(
        uiText(job_id ? "Sample collection queued" : "Sample collection already exists"),
      );
    } catch (error) {
      toast.error(userMessage(error));
    } finally {
      setAddingSamples(false);
    }
  }

  return (
    <>
      <ConfirmModal
        open={restart.open}
        variant="default"
        onClose={() => {
          if (!restart.busy) restart.setOpen(false);
        }}
        onConfirm={restart.confirm}
        busy={restart.busy}
        title={t("settings.restartTitle")}
        description={t("settings.restartDescription")}
        confirmLabel={t("settings.restartConfirm")}
      />
      {active && (
        <>
          <ReleaseNotice release={system.releaseStatus} />
          <div className="space-y-6">
            {storageHealth && !storageHealth.ok && (
              <SettingsNotice
                tone="warning"
                role="alert"
                title={t("settings.storageUnavailableTitle")}
              >
                <p>{t("settings.storageUnavailableDescription")}</p>
              </SettingsNotice>
            )}
            <ImportCopyWarning storageHealth={storageHealth} />
            {user?.is_superuser &&
              !catalog.read.isPending &&
              !catalog.read.isError &&
              catalog.backups.length === 0 && (
                <SettingsNotice
                  tone="warning"
                  title={uiText("This Vault has never been backed up")}
                  action={
                    <Button size="sm" onClick={() => onOpenSection("backup")}>
                      {uiText("Open Backups")}
                    </Button>
                  }
                >
                  <p>
                    {uiText(
                      "Create a backup before upgrading or moving storage. Automatic backups are off.",
                    )}
                  </p>
                </SettingsNotice>
              )}
            <div className="space-y-6">
              <VaultTotals stats={stats} />
              <div className="settings-overview-pair settings-overview-summary">
                {user?.is_superuser && (
                  <DataSafetyCard
                    preferences={preferences}
                    catalog={catalog}
                    audits={audits}
                    onOpenSection={onOpenSection}
                  />
                )}
                <SystemFactsCard
                  stats={stats}
                  health={system.health}
                  onRestart={() => restart.setOpen(true)}
                />
              </div>
              <LibraryTransferCards {...transfers} />
              {user?.is_superuser && <SampleCollection adding={addingSamples} onAdd={addSamples} />}
            </div>
          </div>
          <div className="mt-6">
            <GettingStartedReminder />
          </div>
        </>
      )}
    </>
  );
}
