"use client";

import {
  SETTINGS_SECTION_LABELS,
  settingsSection,
  type SettingsSection,
} from "@/lib/settings-sections";
import {
  SettingsNav,
  SettingsSectionsDrawer,
  type SettingsNavGroup,
} from "@/components/settings-nav";
import { SettingsToc } from "@/components/settings-toc";
import { useSettingsFrame } from "@/components/use-settings-frame";

import { useContentReveal } from "@/lib/use-content-reveal";

import { GettingStartedReminder } from "@/components/getting-started-reminder";

import { formatNumber, parseApiInstant } from "@/lib/format";
import { currentLocale } from "@/lib/locale";
import { uiText } from "@/lib/locale";
import { userMessage } from "@/lib/errors";
import { useUiLocale } from "@/lib/i18n";
import { useQuery } from "@tanstack/react-query";
import { auditHistoryOptions } from "@/lib/queries/settings-maintenance";

import { useState } from "react";
import {
  Bell,
  Boxes,
  CircleArrowUp,
  Cloud,
  Database,
  Download,
  Gpu,
  Files,
  FolderSync,
  HardDrive,
  HeartPulse,
  Activity,
  PlugZap,
  Info,
  Images,
  Palette,
  ShieldCheck,
  Search,
  Server,
  Users,
  CircleDollarSign,
} from "lucide-react";
import { Printer3D } from "@/components/ui/printer-3d";
import { FilamentSpool } from "@/components/ui/filament-spool";
import { ConfirmModal } from "@/components/ui/confirm-modal";
import { PageHeader } from "@/components/ui/page-header";
import { Button } from "@/components/ui/button";
import { TabBar } from "@/components/ui/tabs";
import { Localized } from "@/components/ui/localized";
import { cn } from "@/lib/utils";
import { useRouter, useSearchParams } from "@/lib/navigation";
import { ExternalLibrariesPanel } from "@/components/external-libraries-panel";
import { ImportCopyWarning } from "@/components/import-copy-warning";
import { NotificationsPanel } from "@/components/notifications-panel";
import { SpoolmanConnectCard } from "@/components/spoolman-connect-card";
import { SpoolmanConsumptionReview } from "@/components/spoolman-consumption-review";
import { OidcSettingsCard } from "@/components/oidc-settings-card";
import { AiSearchSettings } from "@/components/ai-search-settings";
import { MaintenancePanel } from "@/components/maintenance-panel";
import { TelemetrySamplingSettingsCard } from "@/components/telemetry-sampling";
import { TelemetryRetentionSettingsCard } from "@/components/telemetry-retention-settings";
import { addSampleCollection } from "@/lib/api/config";
import { BackgroundWorkPanel } from "@/components/background-work-panel";
import {
  downloadModelExport,
  downloadLibraryArchive,
  importLibraryArchive,
  restartPrintStash,
} from "@/lib/api";
import type { BackupMeta } from "@/lib/api";
import { EnergyConnectionsPanel } from "@/features/printers/energy";
import { useAuth } from "@/lib/auth-context";
import { useVaultStats } from "@/lib/queries";
import { toast } from "@/lib/toast";
import { useI18n, type MessageKey } from "@/lib/i18n";
import "./settings-panel.css";
import { AboutSettings } from "@/components/settings/about-settings";
import { AccessSettings } from "@/components/settings/access-settings";
import { AppearanceSettings } from "@/components/settings/appearance-settings";
import { BackupSettings } from "@/components/settings/backup-settings";
import { GpuSettings } from "@/components/settings/gpu-settings";
import { ImportsSettings } from "@/components/settings/imports-settings";
import { PreviewsSettings } from "@/components/settings/previews-settings";
import { PricingSettings } from "@/components/settings/pricing-settings";
import { RemoteStorageSettings } from "@/components/settings/remote-storage-settings";
import { StorageSettings } from "@/components/settings/storage-settings";
import { SystemReadErrors } from "@/components/settings/system-read-errors";
import { TrashSettings } from "@/components/settings/trash-settings";
import { useApiKeyIssuing } from "@/components/settings/use-api-key-issuing";
import { useBackupCatalog } from "@/components/settings/use-backup-catalog";
import { useSystemStatus } from "@/components/settings/use-system-status";
import { useVaultPreferences } from "@/components/settings/use-vault-preferences";
import { useViewerPreferences } from "@/components/settings/use-viewer-preferences";
import { VaultPreferenceReview } from "@/components/settings/vault-preference-review";
import { SettingsCard, SettingsNotice, SettingsStatus } from "@/components/settings-card";
import { SETTINGS_BUTTON } from "@/components/settings-controls";
import { GITHUB_REPO } from "@/lib/changelog";

const SETTINGS_SECTIONS: {
  id: SettingsSection;
  labelKey: MessageKey;
  icon: typeof Server;
}[] = [
  { id: "overview", labelKey: SETTINGS_SECTION_LABELS["overview"], icon: Server },
  { id: "access", labelKey: SETTINGS_SECTION_LABELS["access"], icon: Users },
  { id: "storage", labelKey: SETTINGS_SECTION_LABELS["storage"], icon: HardDrive },
  { id: "backup", labelKey: SETTINGS_SECTION_LABELS["backup"], icon: Database },
  { id: "remote-storage", labelKey: SETTINGS_SECTION_LABELS["remote-storage"], icon: Cloud },
  { id: "imports", labelKey: SETTINGS_SECTION_LABELS["imports"], icon: Download },
  { id: "ai-search", labelKey: SETTINGS_SECTION_LABELS["ai-search"], icon: Search },
  { id: "pricing", labelKey: SETTINGS_SECTION_LABELS.pricing, icon: CircleDollarSign },
  { id: "maintenance", labelKey: SETTINGS_SECTION_LABELS["maintenance"], icon: HeartPulse },
  { id: "work", labelKey: SETTINGS_SECTION_LABELS["work"], icon: Activity },
  { id: "libraries", labelKey: SETTINGS_SECTION_LABELS["libraries"], icon: FolderSync },
  { id: "notifications", labelKey: SETTINGS_SECTION_LABELS["notifications"], icon: Bell },
  { id: "sso", labelKey: SETTINGS_SECTION_LABELS["sso"], icon: ShieldCheck },
  { id: "energy", labelKey: SETTINGS_SECTION_LABELS.energy, icon: PlugZap },
  { id: "spoolman", labelKey: SETTINGS_SECTION_LABELS["spoolman"], icon: FilamentSpool },
  { id: "design", labelKey: SETTINGS_SECTION_LABELS["design"], icon: Palette },
  { id: "previews", labelKey: SETTINGS_SECTION_LABELS["previews"], icon: Images },
  { id: "gpu", labelKey: SETTINGS_SECTION_LABELS["gpu"], icon: Gpu },
  { id: "about", labelKey: SETTINGS_SECTION_LABELS["about"], icon: Info },
];

const SETTINGS_GROUPS: { labelKey: MessageKey; ids: SettingsSection[] }[] = [
  {
    labelKey: "Vault",
    ids: ["overview", "access", "storage", "backup", "remote-storage", "maintenance"],
  },
  { labelKey: "Library", ids: ["imports", "libraries", "previews", "ai-search", "pricing"] },
  { labelKey: "Integrations", ids: ["energy", "spoolman", "notifications", "sso"] },
  { labelKey: "This browser", ids: ["design", "gpu"] },
  { labelKey: "System", ids: ["work", "about"] },
];

const SETTINGS_SUBTITLES = {
  overview: "settings.subtitle.overview",
  access: "settings.subtitle.access",
  storage: "settings.subtitle.storage",
  backup: "settings.subtitle.backup",
  "remote-storage": "settings.subtitle.remoteStorage",
  imports: "settings.subtitle.imports",
  "ai-search": "settings.subtitle.aiSearch",
  pricing: "settings.subtitle.pricing",
  maintenance: "settings.subtitle.maintenance",
  work: "settings.subtitle.work",
  libraries: "settings.subtitle.libraries",
  notifications: "settings.subtitle.notifications",
  sso: "settings.subtitle.sso",
  energy: "energy.settingsHint",
  spoolman: "settings.subtitle.spoolman",
  design: "settings.subtitle.design",
  previews: "settings.subtitle.previews",
  gpu: "settings.subtitle.gpu",
  trash: "settings.subtitle.trash",
  about: "settings.subtitle.about",
} satisfies Record<SettingsSection, MessageKey>;

// Shared button styles — keep settings actions visually uniform and theme-aware.
const BTN_SECONDARY = SETTINGS_BUTTON;

function formatBytes(bytes: number | null | undefined): string {
  if (bytes == null) return "...";
  if (bytes === 0) return "0 B";
  const units = ["B", "KB", "MB", "GB", "TB"];
  const exponent = Math.min(Math.floor(Math.log(bytes) / Math.log(1024)), units.length - 1);
  const value = bytes / 1024 ** exponent;
  return `${formatNumber(value, { maximumFractionDigits: value >= 10 || exponent === 0 ? 0 : 1 })} ${units[exponent]}`;
}
function formatDateTime(value: string): string {
  return new Intl.DateTimeFormat(currentLocale(), {
    dateStyle: "medium",
    timeStyle: "short",
  }).format(parseApiInstant(value) ?? new Date(value));
}

export function SettingsPanel() {
  useUiLocale();
  const { user } = useAuth();
  const [addingSamples, setAddingSamples] = useState(false);
  const { t } = useI18n();
  const [headerActionHost, setHeaderActionHost] = useState<HTMLDivElement | null>(null);
  const router = useRouter();
  const searchParams = useSearchParams();
  // `?section=` is the single source of truth for the open section, so it is read
  // during render; mirroring it into state needed an effect to re-sync on every
  // deep link, back button, and replace.
  const activeSection = settingsSection(searchParams.get("section"));
  const sectionMotion = useContentReveal<HTMLElement>(activeSection, { scroll: "self" });
  const frame = useSettingsFrame(
    activeSection,
    searchParams.get("ai-view"),
    searchParams.get("server"),
  );
  const trashPage = activeSection === "trash";
  const system = useSystemStatus(!trashPage);
  const { health, releaseStatus, storageHealth } = system;
  // Vault totals refresh automatically when models change (model writes
  // invalidate queryKeys.vaultStats), so no manual refetch on this screen.
  const stats = useVaultStats(activeSection === "overview").data ?? null;
  const [exporting, setExporting] = useState<"json" | "csv" | null>(null);
  const [archiveBusy, setArchiveBusy] = useState<"export" | "import" | null>(null);
  const apiKeys = useApiKeyIssuing(activeSection === "access" || activeSection === "imports");
  const preferences = useVaultPreferences(activeSection);
  const { read: remoteConfig, config: remoteConfigData } = preferences;
  const viewer = useViewerPreferences();
  const catalog = useBackupCatalog(activeSection === "backup" || activeSection === "overview");
  const { read: ownedBackupRead, backups } = catalog;

  const overviewSafetyEnabled = !!user?.is_superuser && activeSection === "overview";
  const overviewAuditRead = useQuery({ ...auditHistoryOptions(), enabled: overviewSafetyEnabled });
  const latestBackup = backups.reduce<BackupMeta | null>(
    (latest, backup) => (!latest || backup.created_at > latest.created_at ? backup : latest),
    null,
  );
  const latestAudit = overviewAuditRead.data?.[0];
  const [restartConfirmOpen, setRestartConfirmOpen] = useState(false);
  const [restartBusy, setRestartBusy] = useState(false);
  const visibleSettingsSections = SETTINGS_SECTIONS.filter(
    (section) =>
      !["sso", "maintenance", "work", "ai-search", "pricing", "energy"].includes(section.id) ||
      user?.is_superuser,
  );

  const settingsNavGroups: SettingsNavGroup[] = SETTINGS_GROUPS.flatMap((group) => {
    const sections = group.ids.flatMap((id) => {
      const section = visibleSettingsSections.find((item) => item.id === id);
      return section ? [{ id: section.id, label: t(section.labelKey), icon: section.icon }] : [];
    });
    return sections.length ? [{ id: group.labelKey, label: uiText(group.labelKey), sections }] : [];
  });

  function changeSection(section: SettingsSection) {
    const params = new URLSearchParams(searchParams.toString());
    if (section === "overview") params.delete("section");
    else params.set("section", section);
    params.delete("view");
    params.delete("ai-view");
    params.delete("server");
    const query = params.toString();
    router.replace(query ? `/settings?${query}` : "/settings");
  }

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

  async function confirmRestart() {
    setRestartBusy(true);
    try {
      await restartPrintStash();
      setRestartConfirmOpen(false);
      toast.success(t("settings.restartSuccess"));
    } catch (e) {
      toast.error(e);
    } finally {
      setRestartBusy(false);
    }
  }

  // KPI tiles — the headline numbers, no overlap with the system list below.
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

  // System detail rows — configuration facts, distinct from the KPI tiles.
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
    <Localized>
      <div ref={frame} className="settings-frame">
        <ConfirmModal
          open={restartConfirmOpen}
          variant="default"
          onClose={() => {
            if (!restartBusy) setRestartConfirmOpen(false);
          }}
          onConfirm={confirmRestart}
          busy={restartBusy}
          title={t("settings.restartTitle")}
          description={t("settings.restartDescription")}
          confirmLabel={t("settings.restartConfirm")}
        />

        <PageHeader
          title={t(
            activeSection === "overview"
              ? "settings.title"
              : SETTINGS_SECTION_LABELS[activeSection],
          )}
          description={
            trashPage
              ? uiText(
                  "Review trashed items by name before restoring or permanently removing them.",
                )
              : t(SETTINGS_SUBTITLES[activeSection])
          }
          actions={
            trashPage ? (
              <div key="trash" ref={setHeaderActionHost} className="contents" />
            ) : activeSection === "spoolman" ? (
              <div
                key="spoolman"
                ref={setHeaderActionHost}
                className="flex flex-wrap items-center gap-2"
              />
            ) : undefined
          }
        />

        {!trashPage && (
          <div className="settings-section-picker flex items-center gap-2 border-b border-border pb-3 @min-[56rem]/page:hidden">
            <SettingsSectionsDrawer
              groups={settingsNavGroups}
              active={activeSection}
              onChange={(id) => changeSection(settingsSection(id))}
            />
            <TabBar
              label={uiText("Settings sections")}
              tabs={visibleSettingsSections.map((section) => {
                const Icon = section.icon;
                return {
                  key: section.id,
                  label: (
                    <>
                      <Icon
                        className="hidden size-4 shrink-0 @min-[32rem]/page:block"
                        aria-hidden
                      />
                      <span className="min-w-min text-balance">{t(section.labelKey)}</span>
                    </>
                  ),
                };
              })}
              active={activeSection}
              onChange={changeSection}
              className="min-w-0 flex-1 snap-x snap-mandatory overflow-x-auto [mask-image:none] [scrollbar-width:none]"
              tabClassName="inline-flex min-h-10 min-w-min shrink-0 basis-1/2 snap-start items-center justify-center gap-1.5 rounded-md px-1 py-1 text-field font-medium text-muted-foreground hover:bg-popover-hover hover:text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-inset @min-[30rem]/page:basis-1/3 @min-[42rem]/page:basis-1/4"
              activeTabClassName="bg-accent text-accent-foreground"
              showIndicator={false}
            />
          </div>
        )}

        <div
          className={
            trashPage
              ? "settings-layout settings-layout-single flex flex-col"
              : "settings-layout flex flex-col @min-[56rem]/page:grid @min-[56rem]/page:grid-cols-[14.5rem_minmax(0,1fr)] @min-[56rem]/page:grid-rows-[minmax(0,1fr)] @min-[56rem]/page:gap-8 @min-[70rem]/page:grid-cols-[14.5rem_minmax(0,1fr)_10.5rem]"
          }
        >
          {!trashPage && (
            <SettingsNav
              groups={settingsNavGroups}
              active={activeSection}
              onChange={(id) => changeSection(settingsSection(id))}
              account={
                user
                  ? {
                      name: user.username,
                      role: user.is_superuser ? uiText("Administrator") : uiText("Member"),
                    }
                  : undefined
              }
              onBack={() => router.push("/")}
            />
          )}

          <main ref={sectionMotion} className="settings-main min-w-0">
            <VaultPreferenceReview preferences={preferences} />

            <SystemReadErrors system={system} />
            {activeSection === "overview" &&
              releaseStatus?.update_available &&
              releaseStatus.latest_version && (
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
                          value1: String(releaseStatus.latest_version ?? ""),
                        })}
                      </p>
                      <p className="mt-0.5 text-xs text-muted-foreground">
                        {uiText(
                          "This vault is running v{value1}. Review release notes before updating your self-hosted installation.",
                          { value1: String(releaseStatus.current_version ?? "") },
                        )}
                      </p>
                    </div>
                  </div>
                  <a
                    href={
                      releaseStatus.release_url ??
                      `https://github.com/${GITHUB_REPO}/releases/latest`
                    }
                    target="_blank"
                    rel="noreferrer noopener"
                    className={BTN_SECONDARY}
                  >
                    {uiText("View release")}
                  </a>
                </div>
              )}

            {activeSection === "overview" && (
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
                  !ownedBackupRead.isPending &&
                  !ownedBackupRead.isError &&
                  !latestBackup && (
                    <SettingsNotice
                      tone="warning"
                      title={uiText("This Vault has never been backed up")}
                      action={
                        <Button size="sm" onClick={() => changeSection("backup")}>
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
                  <div className="grid grid-cols-2 gap-y-4 rounded-lg border border-border bg-card p-4 sm:p-5 @min-[40rem]:grid-cols-4">
                    {kpiItems.map((item) => (
                      <div
                        key={item.label}
                        className="min-w-0 border-l border-border px-4 first:border-l-0 first:pl-0 @max-[40rem]:odd:border-l-0 @max-[40rem]:odd:pl-0"
                      >
                        <p className="flex items-center justify-between gap-2 text-xs font-medium text-muted-foreground">
                          {item.label}
                          <item.icon
                            className="hidden h-3.5 w-3.5 shrink-0 @min-[20rem]:block"
                            aria-hidden
                          />
                        </p>
                        <p className="mt-1 break-words text-2xl font-semibold text-foreground">
                          {item.value}
                        </p>
                        <p className="mt-1 text-xs text-muted-foreground">{item.desc}</p>
                      </div>
                    ))}
                  </div>

                  <div className="settings-overview-pair settings-overview-summary">
                    {user?.is_superuser && (
                      <SettingsCard
                        title={t("Data safety")}
                        description={t("Review backups and file checks for this Vault.")}
                        footer={
                          <>
                            <Button
                              variant="outline"
                              size="sm"
                              onClick={() => changeSection("backup")}
                            >
                              {t("settings.backup")}
                            </Button>
                            <Button
                              variant="outline"
                              size="sm"
                              onClick={() => changeSection("maintenance")}
                            >
                              {t("settings.maintenance")}
                            </Button>
                          </>
                        }
                      >
                        <dl className="settings-safety-rows">
                          <div>
                            <dt>
                              {t("Last backup")}
                              <span className="settings-row-hint">
                                {uiText("Most recent backup in Backups")}
                              </span>
                            </dt>
                            <dd>
                              {ownedBackupRead.isPending ? (
                                t("Loading…")
                              ) : ownedBackupRead.isError ? (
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
                              <span className="settings-row-hint">
                                {uiText("Daily schedule in Backups")}
                              </span>
                            </dt>
                            <dd>
                              {remoteConfig.isPending
                                ? t("Loading…")
                                : !remoteConfigData || remoteConfig.isError
                                  ? t("Unavailable")
                                  : remoteConfigData.automatic_backups_enabled &&
                                      remoteConfigData.automatic_backup_time_utc
                                    ? uiText("{value1} UTC", {
                                        value1: remoteConfigData.automatic_backup_time_utc,
                                      })
                                    : remoteConfigData.automatic_backups_enabled
                                      ? t("Unavailable")
                                      : t("Off")}
                            </dd>
                          </div>
                          <div>
                            <dt>
                              {t("Last Vault audit")}
                              <span className="settings-row-hint">
                                {uiText("File check in Maintenance")}
                              </span>
                            </dt>
                            <dd>
                              {overviewAuditRead.isPending
                                ? t("Loading…")
                                : overviewAuditRead.isError
                                  ? t("Unavailable")
                                  : latestAudit
                                    ? formatDateTime(
                                        latestAudit.finished_at ?? latestAudit.created_at,
                                      )
                                    : t("Never")}
                            </dd>
                          </div>
                        </dl>
                      </SettingsCard>
                    )}
                    {/* System information */}
                    <SettingsCard
                      title={uiText("System")}
                      description={uiText("Server status and vault configuration")}
                      footer={
                        user?.is_superuser && health?.capabilities?.restart ? (
                          <Button
                            type="button"
                            variant="outline"
                            size="sm"
                            onClick={() => setRestartConfirmOpen(true)}
                          >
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
                  </div>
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
                            {archiveBusy === "export"
                              ? uiText("Exporting")
                              : uiText("Export full library")}
                          </button>
                          {user?.is_superuser && (
                            <label
                              className={`${BTN_SECONDARY} ${archiveBusy !== null ? "pointer-events-none opacity-50" : "cursor-action"}`}
                            >
                              <Download className="h-3.5 w-3.5 rotate-180" />{" "}
                              {archiveBusy === "import"
                                ? uiText("Importing")
                                : uiText("Import archive")}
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

                    {/* Data export */}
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
                  {user?.is_superuser && (
                    <div className="flex flex-wrap items-center justify-between gap-3 rounded-lg border border-dashed border-border px-4 py-3">
                      <p className="text-sm font-medium text-foreground">
                        {uiText("Sample collection")}
                      </p>

                      <Button
                        variant="outline"
                        size="sm"
                        loading={addingSamples}
                        onClick={async () => {
                          setAddingSamples(true);
                          try {
                            const { job_id } = await addSampleCollection();
                            toast.success(
                              uiText(
                                job_id
                                  ? "Sample collection queued"
                                  : "Sample collection already exists",
                              ),
                            );
                          } catch (error) {
                            toast.error(userMessage(error));
                          } finally {
                            setAddingSamples(false);
                          }
                        }}
                      >
                        {uiText("Add sample collection")}
                      </Button>
                    </div>
                  )}
                </div>
              </div>
            )}

            <AccessSettings active={activeSection === "access"} apiKeys={apiKeys} />

            <StorageSettings active={activeSection === "storage"} system={system} />

            <BackupSettings
              active={activeSection === "backup"}
              preferences={preferences}
              catalog={catalog}
            />

            {activeSection === "remote-storage" && <RemoteStorageSettings />}

            {activeSection === "imports" && <ImportsSettings apiKeys={apiKeys} />}

            {activeSection === "ai-search" && user?.is_superuser && <AiSearchSettings />}

            {activeSection === "pricing" && user?.is_superuser && (
              <PricingSettings preferences={preferences} />
            )}

            {activeSection === "maintenance" && user?.is_superuser && (
              <div className="settings-grouped">
                <MaintenancePanel />
                <TelemetrySamplingSettingsCard />
                <TelemetryRetentionSettingsCard />
              </div>
            )}

            {activeSection === "work" && user?.is_superuser && <BackgroundWorkPanel />}

            {activeSection === "libraries" && (
              <div className="space-y-6">
                <ExternalLibrariesPanel canEdit={!!user?.is_superuser} />
              </div>
            )}

            {activeSection === "notifications" && (
              <div className="space-y-6">
                <NotificationsPanel canEdit={!!user?.is_superuser} />
              </div>
            )}

            {activeSection === "sso" && user?.is_superuser && <OidcSettingsCard />}

            {activeSection === "energy" && user?.is_superuser && <EnergyConnectionsPanel />}

            {activeSection === "spoolman" && (
              <div className="space-y-6">
                <SpoolmanConsumptionReview />
                <SpoolmanConnectCard canEdit={!!user?.is_superuser} actionHost={headerActionHost} />
              </div>
            )}

            <AppearanceSettings
              active={activeSection === "design"}
              preferences={preferences}
              viewer={viewer}
            />

            <GpuSettings active={activeSection === "gpu"} viewer={viewer} />

            <PreviewsSettings
              active={activeSection === "previews"}
              preferences={preferences}
              viewer={viewer}
            />

            <TrashSettings
              active={trashPage}
              preferences={preferences}
              actionHost={headerActionHost}
            />

            {activeSection === "about" && <AboutSettings system={system} />}
            {activeSection === "overview" && (
              <div className="mt-6">
                <GettingStartedReminder />
              </div>
            )}
          </main>
          {!trashPage && <SettingsToc scope=".settings-main" section={activeSection} />}
        </div>
      </div>
    </Localized>
  );
}
