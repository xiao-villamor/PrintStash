import { useRef, useState, type ReactNode } from "react";
import { useQuery } from "@tanstack/react-query";
import {
  AlertTriangle,
  Boxes,
  ChevronRight,
  CircleArrowUp,
  Download,
  Files,
  HardDrive,
  RotateCw,
  Upload,
} from "lucide-react";
import { ImportCopyWarning } from "@/components/import-copy-warning";
import { SettingsCard, SettingsNotice, SettingsStatus } from "@/components/settings-card";
import { SETTINGS_BUTTON as BTN_SECONDARY } from "@/components/settings-controls";
import { latestBackup } from "@/components/settings/backup-format";
import { formatUtcTime } from "@/components/settings/backup-time";
import { formatBytes, formatDateTime } from "@/components/settings/settings-format";
import { SettingsBanner } from "@/components/settings/settings-banner";
import type { BackupArchives } from "@/components/settings/use-backup-archives";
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
} from "@/lib/api";
import { useAuth } from "@/lib/auth-context";
import { GITHUB_REPO } from "@/lib/changelog";
import { useI18n, useUiLocale } from "@/lib/i18n";
import { currentLocale, uiText } from "@/lib/locale";
import { useVaultStats } from "@/lib/queries";
import { auditHistoryOptions } from "@/lib/queries/settings-maintenance";
import type { SettingsSection } from "@/lib/settings-sections";
import { toast } from "@/lib/toast";
import "./overview-settings.css";
import type { VaultStatsRead } from "@/types";

function VaultTotals({ stats }: { stats: VaultStatsRead | null }) {
  useUiLocale();
  const kpiItems = [
    {
      get label() {
        return uiText("Models");
      },
      value: stats ? `${stats.model_count}` : "...",
      desc: uiText("In your library"),
      icon: Boxes,
    },
    {
      get label() {
        return uiText("Files");
      },
      value: stats ? `${stats.file_count}` : "...",
      desc: uiText("{value1} source, {value2} G-code", {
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

/** One fact about the Vault that opens the section it comes from. */
function FactLink({
  label,
  children,
  onOpen,
}: {
  label: string;
  children: ReactNode;
  onOpen: () => void;
}) {
  return (
    <button type="button" className="settings-fact settings-fact-link" onClick={onOpen}>
      <span className="font-medium">{label}</span>
      <span className="settings-fact-value">
        {children}
        <ChevronRight className="size-4 shrink-0 text-muted-foreground" aria-hidden />
      </span>
    </button>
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
  const latest = latestBackup(catalog.backups);
  const latestAudit = audits.data?.[0];
  const { config } = preferences;
  return (
    <SettingsCard title={t("Data safety")}>
      <FactLink label={t("Last backup")} onOpen={() => onOpenSection("backup")}>
        {catalog.read.isPending ? (
          t("Loading…")
        ) : catalog.read.isError ? (
          t("Unavailable")
        ) : latest ? (
          formatDateTime(latest.backup.created_at)
        ) : (
          <SettingsStatus tone="warning">{t("Never")}</SettingsStatus>
        )}
      </FactLink>
      <FactLink label={uiText("Automatic backups")} onOpen={() => onOpenSection("backup")}>
        {preferences.read.isPending
          ? t("Loading…")
          : !config || preferences.read.isError
            ? t("Unavailable")
            : config.automatic_backups_enabled
              ? t("backup.dailyAt", { time: formatUtcTime(config.automatic_backup_time_utc) })
              : t("Off")}
      </FactLink>
      <FactLink label={uiText("Last file check")} onOpen={() => onOpenSection("maintenance")}>
        {audits.isPending
          ? t("Loading…")
          : audits.isError
            ? t("Unavailable")
            : latestAudit
              ? formatDateTime(latestAudit.finished_at ?? latestAudit.created_at)
              : t("Never")}
      </FactLink>
      <FactLink label={uiText("Encryption key")} onOpen={() => onOpenSection("backup")}>
        <span className="text-muted-foreground">{uiText("How to keep a copy")}</span>
      </FactLink>
    </SettingsCard>
  );
}

function Fact({ label, children }: { label: string; children: ReactNode }) {
  return (
    <div className="settings-fact">
      <dt className="font-medium">{label}</dt>
      <dd className="settings-fact-value">{children}</dd>
    </div>
  );
}

function databaseStatus(health: SystemStatus["health"]): ReactNode {
  const database = health?.components?.database;
  if (database ? database.ok : health?.status === "ok")
    return <SettingsStatus tone="success">{uiText("Connected")}</SettingsStatus>;
  return database ? (
    <SettingsStatus tone="danger">{uiText("Unavailable")}</SettingsStatus>
  ) : (
    uiText("Unknown")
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
  const admin = user?.is_superuser ?? false;
  const place = stats?.storage.bucket ?? stats?.storage.prefix;
  const backend =
    stats?.storage.backend === "local" ? uiText("Local") : stats?.storage.backend.toUpperCase();
  return (
    <SettingsCard
      title={uiText("System")}
      action={
        admin && health?.capabilities?.restart ? (
          <Button variant="outline" size="sm" onClick={onRestart}>
            <RotateCw className="size-3.5" aria-hidden />
            {t("settings.restartAction")}
          </Button>
        ) : undefined
      }
    >
      <dl>
        {admin && (
          <>
            <Fact label="PrintStash">
              <span className="font-mono text-field">
                {health ? health.version : uiText("Loading…")}
              </span>
            </Fact>
            <Fact label={uiText("Database")}>{databaseStatus(health)}</Fact>
          </>
        )}
        <Fact label={uiText("Storage")}>
          {stats
            ? t("overview.storage", {
                backend: place ? `${backend} (${place})` : (backend ?? ""),
                size: formatBytes(stats.indexed_size_bytes),
              })
            : uiText("Loading…")}
        </Fact>
        <Fact label={uiText("Library")}>
          {stats
            ? new Intl.ListFormat(currentLocale(), { type: "unit" }).format([
                t("access.collections", { count: stats.collection_count }),
                t("overview.tags", { count: stats.tag_count }),
              ])
            : uiText("Loading…")}
        </Fact>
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

/** Text about an export on the left, the ways to run it on the right. */
function TransferRow({
  title,
  detail,
  children,
}: {
  title: string;
  detail: string;
  children: ReactNode;
}) {
  return (
    <div className="settings-list-row">
      <div>
        <p className="text-sm font-medium">{title}</p>
        <p className="text-field text-muted-foreground">{detail}</p>
      </div>
      <div>{children}</div>
    </div>
  );
}

function LibraryTransferCard({
  exporting,
  archiveBusy,
  exportData,
  exportArchive,
  importArchive,
}: ReturnType<typeof useLibraryTransfers>) {
  useUiLocale();
  const { user } = useAuth();
  const picker = useRef<HTMLInputElement>(null);
  return (
    <SettingsCard title={uiText("Move or export your library")}>
      <TransferRow
        title={uiText("Full library archive")}
        detail={uiText(
          "Models, files, metadata and print history, to move to another PrintStash. Accounts, settings and trash stay out.",
        )}
      >
        {user?.is_superuser && (
          <>
            <input
              ref={picker}
              type="file"
              accept=".zip,application/zip"
              className="sr-only"
              tabIndex={-1}
              aria-label={uiText("Import archive")}
              disabled={archiveBusy !== null}
              onChange={(event) => {
                const file = event.target.files?.[0];
                event.target.value = "";
                if (file) void importArchive(file);
              }}
            />
            <Button
              variant="outline"
              size="sm"
              loading={archiveBusy === "import"}
              disabled={archiveBusy !== null}
              onClick={() => picker.current?.click()}
            >
              <Upload className="size-3.5" aria-hidden />
              {uiText("Import")}
            </Button>
          </>
        )}
        <Button
          variant="outline"
          size="sm"
          loading={archiveBusy === "export"}
          disabled={archiveBusy !== null}
          aria-label={uiText("Export full library")}
          onClick={() => void exportArchive()}
        >
          <Download className="size-3.5" aria-hidden />
          {uiText("Export")}
        </Button>
      </TransferRow>
      <TransferRow
        title={uiText("Metadata only")}
        detail={uiText(
          "The searchable details without STL, 3MF or G-code files, for spreadsheets or scripts.",
        )}
      >
        {(
          [
            ["json", "JSON"],
            ["csv", "CSV"],
          ] as const
        ).map(([format, label]) => (
          <Button
            key={format}
            variant="outline"
            size="sm"
            loading={exporting === format}
            disabled={exporting !== null}
            onClick={() => void exportData(format)}
          >
            <Download className="size-3.5" aria-hidden />
            {label}
          </Button>
        ))}
      </TransferRow>
    </SettingsCard>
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
  archives,
  onOpenSection,
}: {
  active: boolean;
  system: SystemStatus;
  preferences: VaultPreferences;
  archives: BackupArchives;
  onOpenSection: (section: SettingsSection) => void;
}) {
  const { user } = useAuth();
  const { t } = useI18n();
  const { catalog, creating } = archives;
  const stats = useVaultStats(active).data ?? null;
  const audits = useAuditHistory(!!user?.is_superuser && active);
  const transfers = useLibraryTransfers();
  const restart = useRestart();
  const { storageHealth } = system;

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
                <SettingsBanner
                  icon={AlertTriangle}
                  tone="warning"
                  title={uiText("This Vault has never been backed up")}
                  detail={uiText("Create a backup before upgrading or moving storage.")}
                >
                  <Button size="sm" loading={creating} onClick={() => void archives.create()}>
                    {creating ? uiText("Backing up…") : uiText("Back up now")}
                  </Button>
                </SettingsBanner>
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
              <LibraryTransferCard {...transfers} />
            </div>
          </div>
        </>
      )}
    </>
  );
}
