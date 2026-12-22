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
import { StorageConnectionReview } from "@/components/storage-connection-review";

import { captureEditingBase } from "@/lib/api/editing";
import type { EditingBase } from "@/types/editing";

import { GettingStartedReminder } from "@/components/getting-started-reminder";

import { formatNumber, parseApiInstant } from "@/lib/format";
import { currentLocale } from "@/lib/locale";
import { uiText } from "@/lib/locale";
import { parseApiError, userMessage } from "@/lib/errors";
import { useUiLocale } from "@/lib/i18n";
import { useQuery } from "@tanstack/react-query";
import {
  backupSourceKey,
  backupSourcesOptions,
  unownedLocalBackupsOptions,
  unownedS3BackupsOptions,
  unownedRemoteBackupsOptions,
} from "@/lib/queries/settings-backup-catalog";
import { useBackupCommand } from "@/lib/queries/settings-backup-commands";
import {
  storageConnectionsOptions,
  useStorageConnectionCommand,
} from "@/lib/queries/settings-storage";
import {
  settingsTrashOptions,
  trashRowKey,
  type TrashRow,
  type TrashRowKey,
  settingsGcOptions,
  useSettingsTrashCommand,
  type TrashReceipt,
} from "@/lib/queries/settings-trash";
import { auditHistoryOptions } from "@/lib/queries/settings-maintenance";
import { getSessionVersion } from "@/lib/session-transport";
import { accessDenied } from "@/lib/queries/settings-access";
import { holdSessionExpiry, onAuthChange } from "@/lib/auth-store";

import { useEffect, useRef, useState } from "react";
import { BackupRunHistory } from "@/components/backup-run-history";
import {
  Bell,
  Box,
  Boxes,
  Check,
  CircleArrowUp,
  Cloud,
  Database,
  Download,
  Eraser,
  Gpu,
  Files,
  FolderSync,
  HardDrive,
  HeartPulse,
  Activity,
  PlugZap,
  Info,
  Images,
  Loader2,
  Palette,
  ShieldCheck,
  RotateCcw,
  Trash2,
  Search,
  Server,
  Users,
  Clock,
  CircleDollarSign,
  Folder,
  RefreshCw,
  ClipboardCheck,
} from "lucide-react";
import { MultipartSet } from "@/components/ui/multipart-set";
import { Printer3D } from "@/components/ui/printer-3d";
import { FilamentSpool } from "@/components/ui/filament-spool";
import { ConfirmModal } from "@/components/ui/confirm-modal";
import { PageHeader } from "@/components/ui/page-header";
import { ErrorState } from "@/components/ui/error-state";
import { Button } from "@/components/ui/button";
import { TabBar } from "@/components/ui/tabs";
import { inputClasses } from "@/components/ui/input";
import { Checkbox } from "@/components/ui/checkbox";
import { BackupDestinationRow } from "@/components/settings-backup-destination";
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
import type {
  BackupMeta,
  UnownedBackupCandidate,
  UnownedRemoteBackupCandidate,
  UnownedS3BackupCandidate,
} from "@/lib/api";
import type { StorageConnection } from "@/types";
import { EnergyConnectionsPanel } from "@/features/printers/energy";
import { useAuth } from "@/lib/auth-context";
import { useVaultStats } from "@/lib/queries";
import { toast } from "@/lib/toast";
import { useI18n, type MessageKey } from "@/lib/i18n";
import "./settings-panel.css";
import { AboutSettings } from "@/components/settings/about-settings";
import { AccessSettings } from "@/components/settings/access-settings";
import { AppearanceSettings } from "@/components/settings/appearance-settings";
import { BackupRetentionCard } from "@/components/settings/backup-retention-card";
import { GpuSettings } from "@/components/settings/gpu-settings";
import { ImportsSettings } from "@/components/settings/imports-settings";
import { PreviewsSettings } from "@/components/settings/previews-settings";
import { PricingSettings } from "@/components/settings/pricing-settings";
import { RemoteStorageSettings } from "@/components/settings/remote-storage-settings";
import { StorageSettings } from "@/components/settings/storage-settings";
import { SystemReadErrors } from "@/components/settings/system-read-errors";
import { TrashRetentionForm } from "@/components/settings/trash-retention-form";
import { useApiKeyIssuing } from "@/components/settings/use-api-key-issuing";
import { useSystemStatus } from "@/components/settings/use-system-status";
import { useVaultPreferences } from "@/components/settings/use-vault-preferences";
import { useViewerPreferences } from "@/components/settings/use-viewer-preferences";
import { VaultPreferenceReview } from "@/components/settings/vault-preference-review";
import {
  SettingsCard,
  SettingsEmptyRow,
  SettingsNotice,
  SettingsStatus,
  SettingsSwitch,
} from "@/components/settings-card";
import {
  SETTINGS_BUTTON,
  SETTINGS_BUTTON_DANGER,
  SETTINGS_BUTTON_PRIMARY,
  SETTINGS_FIELD,
} from "@/components/settings-controls";
import { storageOperationMessage } from "@/lib/storage-operations";
import { GITHUB_REPO } from "@/lib/changelog";
import type { StorageCleanupStatus, TrashPurgeRead } from "@/types";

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

/**
 * What the trash panel is busy with: the typed identity of the single entry being purged, or a
 * label for one of the bulk retention actions.
 */
type TrashOperation = TrashRowKey | "expired" | "gc" | "selection";

/** Only a per-entry purge carries an identity; the bulk actions carry their label instead. */
function isModelPurge(operation: TrashOperation | null): operation is TrashRowKey {
  return (
    operation !== null && operation !== "expired" && operation !== "gc" && operation !== "selection"
  );
}

// Shared button styles — keep settings actions visually uniform and theme-aware.
const BTN_PRIMARY = SETTINGS_BUTTON_PRIMARY;
const BTN_SECONDARY = SETTINGS_BUTTON;
// Destructive actions keep the neutral outline; only the label carries the
// destructive token, like Remove and Revoke elsewhere in Settings.
const BTN_DANGER = SETTINGS_BUTTON_DANGER;
const INPUT = SETTINGS_FIELD;

function formatBytes(bytes: number | null | undefined): string {
  if (bytes == null) return "...";
  if (bytes === 0) return "0 B";
  const units = ["B", "KB", "MB", "GB", "TB"];
  const exponent = Math.min(Math.floor(Math.log(bytes) / Math.log(1024)), units.length - 1);
  const value = bytes / 1024 ** exponent;
  return `${formatNumber(value, { maximumFractionDigits: value >= 10 || exponent === 0 ? 0 : 1 })} ${units[exponent]}`;
}

function formatDate(value: string | null | undefined): string {
  if (!value) return uiText("Never");
  return new Intl.DateTimeFormat(currentLocale(), {
    month: "short",
    day: "numeric",
    year: "numeric",
  }).format(parseApiInstant(value) ?? new Date(value));
}

function formatDateTime(value: string): string {
  return new Intl.DateTimeFormat(currentLocale(), {
    dateStyle: "medium",
    timeStyle: "short",
  }).format(parseApiInstant(value) ?? new Date(value));
}

function backupFileCount(count: number | null | undefined): string {
  return count == null ? "—" : uiText("counts.files", { count });
}

function backupSourceDescription(backup: BackupMeta, t: ReturnType<typeof useI18n>["t"]): string {
  const source = backup.source_ref ?? "legacy source identity";
  const namespace = backup.namespace
    ? uiText(" · namespace {value1}", { value1: String(backup.namespace) })
    : "";
  const hash = backup.archive_sha256 ? ` · SHA-256 ${backup.archive_sha256.slice(0, 16)}…` : "";
  return t("settings.backupExactSource", {
    source: `${backup.location} · ${source}${namespace}${hash}`,
  });
}

function restoreSourceDescription(backup: BackupMeta, t: ReturnType<typeof useI18n>["t"]): string {
  return `${t("settings.backupRestoreWarning")} ${backupSourceDescription(backup, t)}`;
}

function shortOpaque(value: string | null | undefined): string {
  return value ? `${value.slice(0, 16)}…` : uiText("unavailable");
}

function cleanupStatusMessage(t: ReturnType<typeof useI18n>["t"], result: TrashPurgeRead): string {
  const status: StorageCleanupStatus = result.storage_cleanup_status ?? "completed";
  const retained = (result.storage_pending ?? 0) + (result.storage_blocked ?? 0);
  switch (status) {
    case "pending":
      return t("settings.trashCleanupPending", { count: String(retained) });
    case "blocked":
      return t("settings.trashCleanupBlocked", { count: String(retained) });
    case "partial":
      return t("settings.trashCleanupPartial");
    default:
      return t("settings.trashCleanupCompleted");
  }
}

function useDeadlineReached(deadline: string | null): boolean {
  const [reachedDeadline, setReachedDeadline] = useState<string | null>(null);

  useEffect(() => {
    const instant = parseApiInstant(deadline);
    if (!deadline || !instant) return;
    let timer: number;
    const poll = () => {
      const remaining = instant.getTime() - Date.now();
      if (remaining <= 0) {
        setReachedDeadline(deadline);
        return;
      }
      timer = window.setTimeout(poll, Math.min(remaining, 60_000));
    };
    timer = window.setTimeout(poll, 0);
    return () => window.clearTimeout(timer);
  }, [deadline]);

  return deadline !== null && reachedDeadline === deadline;
}

/** The GC plan's name for a Trash row's resource kind. */
function gcResourceKind(row: TrashRow): string {
  switch (row.kind) {
    case "model":
      return "model";
    case "multipart":
      return "multipart_model";
    case "collection":
      return "collection";
  }
}

/** What a Trash row says under its name: kind, size or contents, and expiry. */
function trashRowMeta(row: TrashRow): string[] {
  switch (row.kind) {
    case "model":
      return [uiText("counts.files", { count: row.file_count }), formatBytes(row.size_bytes)];
    case "multipart":
      return [
        uiText("multipart.trashLabel"),
        uiText("multipart.partsCount", { count: row.part_count }),
      ];
    case "collection":
      return [
        uiText("trash.collectionLabel"),
        row.parent_path
          ? uiText("trash.collectionIn", { value1: row.parent_path })
          : uiText("trash.collectionAtRoot"),
        ...(row.descendant_count > 0
          ? [
              uiText("trash.subfolderCount", {
                value1: String(row.descendant_count),
                count: row.descendant_count,
              }),
            ]
          : []),
      ];
  }
}

function trashRowSelectLabel(row: TrashRow): string {
  switch (row.kind) {
    case "model":
      return uiText("Select deleted model {value1}", { value1: row.name });
    case "multipart":
      return uiText("multipart.selectTrashed", { value1: row.name });
    case "collection":
      return uiText("trash.selectCollection", { value1: row.name });
  }
}

function gcCandidateName(kind: string, id: number): string {
  switch (kind) {
    case "model":
      return uiText("Model #{value1}", { value1: String(id) });
    case "multipart_model":
      return uiText("Multipart Model #{value1}", { value1: String(id) });
    case "file":
      return uiText("File #{value1}", { value1: String(id) });
    case "document":
      return uiText("Document #{value1}", { value1: String(id) });
    case "collection":
      return uiText("Collection #{value1}", { value1: String(id) });
    case "printer":
      return uiText("Printer #{value1}", { value1: String(id) });
    default:
      return uiText("Item #{value1}", { value1: String(id) });
  }
}

/** How long a trashed item has left; the last days take the destructive tone. */
function TrashExpiry({ expiresAt }: { expiresAt: string | null | undefined }) {
  useUiLocale();
  const [now] = useState(Date.now);
  const expiry = parseApiInstant(expiresAt);
  if (!expiry) return null;
  const days = Math.ceil((expiry.getTime() - now) / 86_400_000);
  return (
    <span
      className={cn(
        "mt-1.5 inline-flex h-5.5 items-center gap-1.5 rounded-full bg-foreground/10 px-2.5 text-xs font-medium",
        days <= 3 ? "text-destructive" : "text-foreground/80",
      )}
    >
      <Clock className="size-3" aria-hidden="true" />
      {days <= 0
        ? uiText("Expired")
        : days === 1
          ? uiText("1 day left")
          : uiText("{value1} days left", { value1: formatNumber(days) })}
    </span>
  );
}

export function SettingsPanel() {
  useUiLocale();
  const { user } = useAuth();
  const [addingSamples, setAddingSamples] = useState(false);
  const { t } = useI18n();
  const [spoolmanActionHost, setSpoolmanActionHost] = useState<HTMLDivElement | null>(null);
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
  const accountLive = useRef(true);
  const accountIdentity = useRef(user?.id ?? null);
  useEffect(() => {
    accountIdentity.current = user?.id ?? null;
  }, [user?.id]);
  function accountCurrent(session: number) {
    return (
      accountLive.current && session === getSessionVersion() && accountIdentity.current === user?.id
    );
  }
  const trashRead = useQuery({
    ...settingsTrashOptions(),
    enabled: !!user && activeSection === "trash",
  });
  const gcRead = useQuery({
    ...settingsGcOptions(),
    enabled: !!user?.is_superuser && activeSection === "trash",
  });
  const trashCommand = useSettingsTrashCommand();
  const trashItems =
    user && !(trashRead.isError && accessDenied(trashRead.error)) ? (trashRead.data ?? []) : [];
  const trashLoading = trashRead.isFetching;
  const [trashPurgeResult, setTrashPurgeResult] = useState<TrashPurgeRead | null>(null);
  const gcPlan =
    user?.is_superuser && !(gcRead.isError && accessDenied(gcRead.error))
      ? (gcRead.data ?? null)
      : null;
  const gcQuarantineReady = useDeadlineReached(
    gcPlan?.state === "quarantined" ? (gcPlan.quarantine_until ?? null) : null,
  );
  const [gcDigestConfirmation, setGcDigestConfirmation] = useState("");
  const [trashBusy, setTrashBusy] = useState<TrashOperation | null>(null);
  const preferences = useVaultPreferences(activeSection);
  const {
    read: remoteConfig,
    config: remoteConfigData,
    policy: backupPolicy,
    trashRetention,
  } = preferences;
  const viewer = useViewerPreferences();
  const [purgeTarget, setPurgeTarget] = useState<TrashRow | null>(null);
  const [trashSelection, setTrashSelection] = useState<ReadonlySet<TrashRowKey>>(() => new Set());
  const [purgeSelectionOpen, setPurgeSelectionOpen] = useState(false);
  const [purgeExpiredOpen, setPurgeExpiredOpen] = useState(false);
  const trashStorageTier = remoteConfigData?.storage_tier ?? "unguarded";
  const trashOperations = remoteConfigData?.storage_operations;
  const backupCommand = useBackupCommand();
  const backupConnectionCommand = useStorageConnectionCommand();
  const [backingUp, setBackingUp] = useState(false);
  const backupEnabled = !!user?.is_superuser && activeSection === "backup";
  const overviewSafetyEnabled = !!user?.is_superuser && activeSection === "overview";
  const ownedBackupRead = useQuery({
    ...backupSourcesOptions(),
    enabled: backupEnabled || overviewSafetyEnabled,
  });
  const overviewAuditRead = useQuery({ ...auditHistoryOptions(), enabled: overviewSafetyEnabled });
  const localBackupRead = useQuery({ ...unownedLocalBackupsOptions(), enabled: backupEnabled });
  const s3BackupRead = useQuery({ ...unownedS3BackupsOptions(), enabled: backupEnabled });
  const remoteBackupRead = useQuery({ ...unownedRemoteBackupsOptions(), enabled: backupEnabled });
  const backupConnectionRead = useQuery({ ...storageConnectionsOptions(), enabled: backupEnabled });
  const backupsDenied =
    ownedBackupRead.isError &&
    [401, 403, 404].includes(parseApiError(ownedBackupRead.error).status);
  const backups = user?.is_superuser && !backupsDenied ? (ownedBackupRead.data ?? []) : [];
  const latestBackup = backups.reduce<BackupMeta | null>(
    (latest, backup) => (!latest || backup.created_at > latest.created_at ? backup : latest),
    null,
  );
  const latestAudit = overviewAuditRead.data?.[0];
  const unownedBackups =
    user?.is_superuser && !localBackupRead.isError ? (localBackupRead.data ?? []) : [];
  const unownedS3Backups =
    user?.is_superuser && !s3BackupRead.isError ? (s3BackupRead.data ?? []) : [];
  const unownedRemoteBackups =
    user?.is_superuser && !remoteBackupRead.isError ? (remoteBackupRead.data ?? []) : [];
  const backupsLoading = [ownedBackupRead, localBackupRead, s3BackupRead, remoteBackupRead].some(
    (read) => read.isFetching,
  );
  const backupDiscoveryFailed =
    localBackupRead.isError || s3BackupRead.isError || remoteBackupRead.isError;
  const backupConfigUnavailable = !remoteConfigData || remoteConfig.isError;
  // Only deliberate edits live in these drafts; refreshed DTOs stay in Query.
  const [backupConnectionDrafts, setBackupConnectionDrafts] = useState<
    Record<
      number,
      {
        base: EditingBase;
        changes: Partial<
          Pick<StorageConnection, "manual_backup_enabled" | "automatic_backup_enabled">
        >;
      }
    >
  >({});
  const backupConnections = !backupConnectionRead.isError
    ? (backupConnectionRead.data ?? [])
        .filter((connection) => connection.purpose === "backup" || connection.purpose === "both")
        .map((connection) => ({ ...connection, ...backupConnectionDrafts[connection.id]?.changes }))
    : [];
  const automaticBackupsEnabled = backupPolicy.values?.automatic_backups_enabled ?? false;
  const automaticBackupTimeUtc = backupPolicy.values?.automatic_backup_time_utc ?? "02:00";
  const manualLocalBackupEnabled = backupPolicy.values?.manual_local_backup_enabled ?? true;
  const automaticLocalBackupEnabled = backupPolicy.values?.automatic_local_backup_enabled ?? true;
  const [backupPolicyBusy, setBackupPolicyBusy] = useState(false);
  const backupDestinationsDisabled =
    !user?.is_superuser ||
    backupPolicyBusy ||
    backupConnectionCommand.blocked ||
    backupsLoading ||
    backupConfigUnavailable ||
    backupConnectionRead.isError ||
    !backupConnectionRead.data;
  const [restoreTarget, setRestoreTarget] = useState<BackupMeta | null>(null);
  const [deleteBackupTarget, setDeleteBackupTarget] = useState<BackupMeta | null>(null);
  const [adoptTarget, setAdoptTarget] = useState<UnownedBackupCandidate | null>(null);
  const [adoptS3Target, setAdoptS3Target] = useState<UnownedS3BackupCandidate | null>(null);
  const [adoptRemoteTarget, setAdoptRemoteTarget] = useState<UnownedRemoteBackupCandidate | null>(
    null,
  );
  const [adoptingBackup, setAdoptingBackup] = useState(false);
  const [adoptingS3Backup, setAdoptingS3Backup] = useState(false);
  const [adoptingRemoteBackup, setAdoptingRemoteBackup] = useState(false);
  const [uploadingBackup, setUploadingBackup] = useState(false);
  const [restoringBackup, setRestoringBackup] = useState(false);
  const [deletingBackup, setDeletingBackup] = useState<string | null>(null);

  const [downloadingBackup, setDownloadingBackup] = useState<string | null>(null);
  const [restartConfirmOpen, setRestartConfirmOpen] = useState(false);
  const [restartBusy, setRestartBusy] = useState(false);
  useEffect(() => {
    accountLive.current = true;
    const release = onAuthChange(() => {
      setRestoreTarget(null);
      setDeleteBackupTarget(null);
      setAdoptTarget(null);
      setAdoptS3Target(null);
      setAdoptRemoteTarget(null);
      setBackupConnectionDrafts({});
      setTrashPurgeResult(null);
      setGcDigestConfirmation("");
      setPurgeTarget(null);
      setTrashSelection(new Set());
      setPurgeSelectionOpen(false);
      setTrashBusy(null);
    });
    return () => {
      accountLive.current = false;
      release();
    };
  }, []);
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

  async function loadTrash() {
    if (!user) return;
    await Promise.all([trashRead.refetch(), ...(user.is_superuser ? [gcRead.refetch()] : [])]);
  }

  async function loadBackups() {
    if (!user?.is_superuser) return;
    await Promise.all([
      ownedBackupRead.refetch(),
      localBackupRead.refetch(),
      s3BackupRead.refetch(),
      remoteBackupRead.refetch(),
      remoteConfig.refetch(),
      backupConnectionRead.refetch(),
    ]);
  }

  async function confirmAdoptBackup() {
    if (!adoptTarget) return;
    const target = adoptTarget;
    const session = getSessionVersion();
    setAdoptingBackup(true);
    try {
      await backupCommand.run({ kind: "adopt-local", session, target });
      if (!accountCurrent(session)) return;
      toast.success(t("settings.backupLegacyAdopted", { filename: target.filename }));
      setAdoptTarget(null);
    } catch (error) {
      if (accountCurrent(session)) toast.error(error);
    } finally {
      if (accountCurrent(session)) setAdoptingBackup(false);
    }
  }

  async function confirmAdoptS3Backup() {
    if (!adoptS3Target) return;
    const target = adoptS3Target;
    const session = getSessionVersion();
    setAdoptingS3Backup(true);
    try {
      await backupCommand.run({ kind: "adopt-s3", session, target });
      if (!accountCurrent(session)) return;
      toast.success(t("settings.backupLegacyAdopted", { filename: target.key }));
      setAdoptS3Target(null);
    } catch (error) {
      if (accountCurrent(session)) toast.error(error);
    } finally {
      if (accountCurrent(session)) setAdoptingS3Backup(false);
    }
  }

  async function confirmAdoptRemoteBackup() {
    if (!adoptRemoteTarget) return;
    const target = adoptRemoteTarget;
    const session = getSessionVersion();
    setAdoptingRemoteBackup(true);
    try {
      await backupCommand.run({ kind: "adopt-remote", session, target });
      if (!accountCurrent(session)) return;
      toast.success(t("settings.backupLegacyAdopted", { filename: target.key }));
      setAdoptRemoteTarget(null);
    } catch (error) {
      if (accountCurrent(session)) toast.error(error);
    } finally {
      if (accountCurrent(session)) setAdoptingRemoteBackup(false);
    }
  }

  async function handleBackupNow() {
    const session = getSessionVersion();
    setBackingUp(true);
    try {
      const receipt = await backupCommand.run({ kind: "create", session });
      if (!accountCurrent(session)) return;
      if (receipt.kind !== "saved") throw new Error("Expected a created backup receipt");
      const meta = receipt.backup;
      const mb = formatNumber(meta.size_bytes / 1024 / 1024, {
        maximumFractionDigits: 1,
        minimumFractionDigits: 1,
      });
      if (meta.outcome === "partial") toast.warning(t("settings.backupPartialNotice"));
      else
        toast.success(uiText("settings.backupCreatedFiles", { count: meta.file_count, size: mb }));
    } catch (error) {
      if (accountCurrent(session)) toast.error(error);
    } finally {
      if (accountCurrent(session)) setBackingUp(false);
    }
  }

  async function handleBackupUpload(file: File) {
    const session = getSessionVersion();
    setUploadingBackup(true);
    try {
      const receipt = await backupCommand.run({ kind: "upload", session, file });
      if (!accountCurrent(session)) return;
      if (receipt.kind !== "saved") throw new Error("Expected an uploaded backup receipt");
      toast.success(uiText("settings.backupUploadedFiles", { count: receipt.backup.file_count }));
    } catch (error) {
      if (accountCurrent(session)) toast.error(error);
    } finally {
      if (accountCurrent(session)) setUploadingBackup(false);
    }
  }

  function setBackupConnectionSelection(
    connectionId: number,
    field: "manual_backup_enabled" | "automatic_backup_enabled",
    value: boolean,
  ) {
    if (backupConnectionCommand.blocked) return;
    const connection = backupConnectionRead.data?.find((row) => row.id === connectionId);
    if (!connection) return;
    backupPolicy.begin();
    setBackupConnectionDrafts((current) => ({
      ...current,
      [connectionId]: {
        base: current[connectionId]?.base ?? captureEditingBase(connection),
        changes: { ...current[connectionId]?.changes, [field]: value },
      },
    }));
  }

  async function saveBackupPolicy(revised = false) {
    if (
      !user?.is_superuser ||
      backupConfigUnavailable ||
      backupConnectionRead.isError ||
      !backupConnectionRead.data ||
      backupPolicy.isPending ||
      backupConnectionCommand.isPending ||
      backupConnectionCommand.blocked ||
      (!revised && backupPolicy.blocked) ||
      backupPolicyBusy
    )
      return;
    const policy = backupPolicy.candidate(revised);
    const manualDestinationSelected =
      policy.manual_local_backup_enabled ||
      backupConnections.some(
        (connection) => connection.enabled && connection.manual_backup_enabled,
      );
    if (!manualDestinationSelected) {
      toast.error(t("settings.backupManualDestinationRequired"));
      return;
    }
    const automaticDestinationSelected =
      policy.automatic_local_backup_enabled ||
      backupConnections.some(
        (connection) => connection.enabled && connection.automatic_backup_enabled,
      );
    if (policy.automatic_backups_enabled && !automaticDestinationSelected) {
      toast.error(t("settings.backupAutomaticDestinationRequired"));
      return;
    }
    const session = getSessionVersion();
    const sent = backupConnectionDrafts;
    setBackupPolicyBusy(true);
    try {
      // These are separate server transactions. Publish every acknowledged part
      // through its owner before moving on; a later failure cannot undo it.
      await backupPolicy.save(revised);
      if (!accountCurrent(session)) return;
      for (const connection of backupConnections) {
        const changes = sent[connection.id];
        if (!changes) continue;
        await backupConnectionCommand.mutateAsync({
          kind: "update",
          session,
          id: connection.id,
          base: changes.base,
          payload: changes.changes,
        });
        if (!accountCurrent(session)) return;
        setBackupConnectionDrafts((current) => {
          if (current[connection.id] !== sent[connection.id]) return current;
          const next = { ...current };
          delete next[connection.id];
          return next;
        });
      }
      toast.success(t("settings.backupPolicySaved"));
    } catch (error) {
      if (accountCurrent(session)) toast.error(error);
    } finally {
      if (accountCurrent(session)) setBackupPolicyBusy(false);
    }
  }

  async function confirmRestoreBackup() {
    if (!restoreTarget) return;
    const session = getSessionVersion();
    const endSession = holdSessionExpiry();
    setRestoringBackup(true);
    try {
      const receipt = await backupCommand.run({ kind: "restore", session, target: restoreTarget });
      if (!accountCurrent(session)) {
        endSession();
        return;
      }
      if (receipt.kind !== "restored") throw new Error("Expected a restored backup receipt");
      toast.success(
        uiText("settings.backupRestoredFiles", { count: receipt.result.restored_files }),
      );
      setRestoreTarget(null);
      window.setTimeout(() => {
        endSession();
        if (accountCurrent(session)) window.location.reload();
      }, 800);
    } catch (error) {
      if (accountCurrent(session)) toast.error(error);
      endSession();
    } finally {
      if (accountCurrent(session)) setRestoringBackup(false);
    }
  }

  async function handleDownloadBackup(backup: BackupMeta) {
    const session = getSessionVersion();
    setDownloadingBackup(backupSourceKey(backup));
    try {
      await backupCommand.run({ kind: "download", session, target: backup });
      if (accountCurrent(session)) toast.success(uiText("Backup download started."));
    } catch (error) {
      if (accountCurrent(session)) toast.error(error);
    } finally {
      if (accountCurrent(session)) setDownloadingBackup(null);
    }
  }

  async function confirmDeleteBackup() {
    if (!deleteBackupTarget) return;
    const session = getSessionVersion();
    setDeletingBackup(backupSourceKey(deleteBackupTarget));
    try {
      await backupCommand.run({ kind: "delete", session, target: deleteBackupTarget });
      if (!accountCurrent(session)) return;
      setDeleteBackupTarget(null);
      toast.success(t("settings.backupDeleteSuccess"));
    } catch (error) {
      if (accountCurrent(session)) toast.error(error);
    } finally {
      if (accountCurrent(session)) setDeletingBackup(null);
    }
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

  async function restoreTrashItem(id: TrashRowKey) {
    const target = trashItems.find((item) => trashRowKey(item) === id);
    if (!target || trashRead.isError || trashBusy !== null) return;
    const session = getSessionVersion();
    setTrashBusy(id);
    try {
      await trashCommand.run({ kind: "restore", target, session });
      if (accountCurrent(session))
        toast.success(
          uiText(
            target.kind === "multipart"
              ? "multipart.restored"
              : target.kind === "collection"
                ? "trash.collectionRestored"
                : "Model restored.",
          ),
        );
    } catch (error) {
      if (accountCurrent(session)) toast.error(error);
    } finally {
      if (accountCurrent(session)) setTrashBusy(null);
    }
  }

  function purgeTrashItem(id: TrashRowKey) {
    const target = trashItems.find((item) => trashRowKey(item) === id);
    if (target && !trashRead.isError) setPurgeTarget(target);
  }

  async function confirmPurge() {
    if (!purgeTarget || trashRead.isError || trashBusy !== null) return;
    const target = purgeTarget;
    const session = getSessionVersion();
    setPurgeTarget(null);
    setTrashBusy(trashRowKey(target));
    try {
      const receipt = await trashCommand.run({
        kind: "purge",
        target,
        session,
        confirmStorageRisk:
          trashOperations?.catalog_purge.confirmation_required ?? trashStorageTier !== "verified",
      });
      if (!accountCurrent(session)) return;
      if (receipt.kind !== "purged") throw new Error("Expected a purge receipt");
      setTrashPurgeResult(receipt.result);
      if (receipt.result.storage_cleanup_status === "completed")
        toast.success(cleanupStatusMessage(t, receipt.result));
      else toast.warning(cleanupStatusMessage(t, receipt.result));
    } catch (error) {
      if (accountCurrent(session)) toast.error(error);
    } finally {
      if (accountCurrent(session)) setTrashBusy(null);
    }
  }

  const selectedTrash = trashItems.filter((item) => trashSelection.has(trashRowKey(item)));

  function toggleTrashItem(id: TrashRowKey) {
    setTrashSelection((current) => {
      const next = new Set(current);
      if (!next.delete(id)) next.add(id);
      return next;
    });
  }

  function toggleAllTrash() {
    setTrashSelection(
      selectedTrash.length === trashItems.length ? new Set() : new Set(trashItems.map(trashRowKey)),
    );
  }

  /** Runs one trash command per selected entry, in order, and keeps what failed selected. */
  async function runOnSelectedTrash(
    command: (target: TrashRow, session: number) => Promise<TrashReceipt>,
    done: (count: number) => string,
  ) {
    if (selectedTrash.length === 0 || trashRead.isError || trashBusy !== null) return;
    const session = getSessionVersion();
    setTrashBusy("selection");
    const finished = new Set<TrashRowKey>();
    let failure: unknown;
    try {
      for (const target of selectedTrash) {
        try {
          await command(target, session);
          finished.add(trashRowKey(target));
        } catch (error) {
          failure = error;
          break;
        }
      }
    } finally {
      if (accountCurrent(session)) {
        setTrashSelection((current) => new Set([...current].filter((id) => !finished.has(id))));
        setTrashBusy(null);
        if (finished.size > 0) toast.success(done(finished.size));
        if (failure !== undefined) toast.error(failure);
      }
    }
  }

  function restoreSelectedTrash() {
    void runOnSelectedTrash(
      (target, session) => trashCommand.run({ kind: "restore", target, session }),
      (count) => uiText("trash.restoredCount", { value1: String(count), count }),
    );
  }

  function confirmPurgeSelectedTrash() {
    setPurgeSelectionOpen(false);
    void runOnSelectedTrash(
      (target, session) =>
        trashCommand.run({
          kind: "purge",
          target,
          session,
          confirmStorageRisk:
            trashOperations?.catalog_purge.confirmation_required ?? trashStorageTier !== "verified",
        }),
      (count) => uiText("trash.purgedCount", { value1: String(count), count }),
    );
  }

  async function createExpiredGcPreview() {
    if (!user?.is_superuser || gcRead.isError || gcRead.isPending || trashBusy !== null) return;
    const session = getSessionVersion();
    setPurgeExpiredOpen(false);
    setTrashBusy("gc");
    try {
      const receipt = await trashCommand.run({ kind: "preview", session });
      if (!accountCurrent(session)) return;
      if (receipt.kind !== "plan") throw new Error("Expected a GC plan receipt");
      setGcDigestConfirmation("");
      if (receipt.plan.resource_count > 0) {
        toast.success(
          uiText("gc.previewCreated", {
            value1: String(receipt.plan.resource_count),
            count: receipt.plan.resource_count,
          }),
        );
      }
    } catch (error) {
      if (accountCurrent(session)) toast.error(error);
    } finally {
      if (accountCurrent(session)) setTrashBusy(null);
    }
  }

  async function approveExpiredGcPlan() {
    if (!gcPlan || gcPlan.resource_count === 0 || gcRead.isError || trashBusy !== null) return;
    const session = getSessionVersion();
    setTrashBusy("gc");
    try {
      await trashCommand.run({
        kind: "approve",
        plan: gcPlan,
        digest: gcDigestConfirmation,
        session,
      });
      if (!accountCurrent(session)) return;
      setGcDigestConfirmation("");
      toast.success(uiText("Backup verified. The plan is now in its recovery quarantine."));
    } catch (error) {
      if (accountCurrent(session)) toast.error(error);
    } finally {
      if (accountCurrent(session)) setTrashBusy(null);
    }
  }

  async function abortExpiredGcPlan() {
    if (!gcPlan || gcRead.isError || trashBusy !== null) return;
    const session = getSessionVersion();
    setTrashBusy("gc");
    try {
      await trashCommand.run({ kind: "abort", plan: gcPlan, session });
      if (!accountCurrent(session)) return;
      setGcDigestConfirmation("");
      toast.success(uiText("Cleanup review dismissed. Items remain in Trash."));
    } catch (error) {
      if (accountCurrent(session)) toast.error(error);
    } finally {
      if (accountCurrent(session)) setTrashBusy(null);
    }
  }

  async function finalizeExpiredGcPlan() {
    if (!gcPlan || gcRead.isError || trashBusy !== null) return;
    const session = getSessionVersion();
    setTrashBusy("gc");
    try {
      await trashCommand.run({ kind: "finalize", plan: gcPlan, session });
      if (accountCurrent(session))
        toast.success(uiText("GC plan finalized after all safety evidence was reverified."));
    } catch (error) {
      if (accountCurrent(session)) toast.error(error);
    } finally {
      if (accountCurrent(session)) setTrashBusy(null);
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

  const reviewExpiredButton = (
    <Button
      type="button"
      variant="outline"
      size="sm"
      onClick={() => setPurgeExpiredOpen(true)}
      disabled={
        !user?.is_superuser ||
        trashBusy === "gc" ||
        preferences.saving("trash-retention") ||
        trashRetention.days === null ||
        trashRetention.days < 0 ||
        gcRead.isError ||
        gcRead.isPending ||
        (gcPlan !== null && ["preview", "quarantined", "finalizing"].includes(gcPlan.state))
      }
    >
      <ClipboardCheck className="h-4 w-4" aria-hidden />
      {trashBusy === "gc" ? uiText("Preparing") : uiText("Review expired")}
    </Button>
  );

  const cleanupStates = {
    preview: "Preview ready",
    quarantined: "Recovery period",
    finalizing: "Cleanup in progress",
    completed: "Cleanup complete",
    aborted: "Review dismissed",
    blocked: "Cleanup blocked",
  } as const satisfies Record<NonNullable<typeof gcPlan>["state"], MessageKey>;

  const trashCleanupDetails = trashPage ? (
    <>
      {trashPurgeResult && (
        <div
          role="status"
          aria-live="polite"
          className={cn(
            "border-t border-border px-4 py-3 text-xs sm:px-5",
            (trashPurgeResult.storage_cleanup_status ?? "completed") === "completed"
              ? "text-foreground"
              : "settings-status text-xs",
          )}
        >
          {cleanupStatusMessage(t, trashPurgeResult)}
        </div>
      )}
      {gcPlan && (
        <section
          aria-label={uiText("Trash cleanup")}
          className="rounded-lg border border-border bg-card px-4 py-4 sm:px-5"
        >
          <div className="flex flex-wrap items-start justify-between gap-3">
            <div className="min-w-0 space-y-1">
              <h2 className="text-sm font-semibold">{uiText("Trash cleanup")}</h2>
              <p role="status" className="text-sm text-muted-foreground">
                {gcPlan.state === "preview" && gcPlan.resource_count === 0
                  ? uiText(
                      gcPlan.candidate_pool_count === 0
                        ? "No expired items were found."
                        : "No expired items fit within the cleanup limits.",
                    )
                  : uiText(cleanupStates[gcPlan.state])}
              </p>
              {gcPlan.resource_count > 0 && (
                <p className="text-sm text-muted-foreground">
                  {uiText("{value1} of {value2} expired items in this batch · {value3}", {
                    value1: formatNumber(gcPlan.resource_count),
                    value2: formatNumber(gcPlan.candidate_pool_count),
                    value3: String(formatBytes(gcPlan.size_bytes)),
                  })}
                </p>
              )}
            </div>
            {gcPlan.resource_count > 0 && (
              <span className="settings-status">
                {gcPlan.backup_id
                  ? uiText("backup verified")
                  : uiText("Awaiting backup verification")}
              </span>
            )}
          </div>
          {gcPlan.state === "preview" && gcPlan.resource_count > 0 && (
            <div className="mt-4 space-y-3">
              {gcPlan.items.length > 0 && (
                <ul
                  aria-label={uiText("Items in this cleanup preview")}
                  className="max-h-48 divide-y divide-border overflow-auto rounded-md border border-border"
                >
                  {gcPlan.items.map((candidate) => {
                    const row = trashItems.find(
                      (item) =>
                        item.id === candidate.resource_id &&
                        gcResourceKind(item) === candidate.resource_kind,
                    );
                    return (
                      <li
                        key={candidate.id}
                        className="flex justify-between gap-3 px-3 py-2 text-sm"
                      >
                        <span className="min-w-0 break-words">
                          {row?.name ??
                            gcCandidateName(candidate.resource_kind, candidate.resource_id)}
                        </span>
                        <span className="shrink-0 text-muted-foreground">
                          {formatBytes(candidate.size_bytes)}
                        </span>
                      </li>
                    );
                  })}
                </ul>
              )}
              <div className="space-y-1.5">
                <label htmlFor="cleanup-approval-code" className="block text-sm font-medium">
                  {uiText("Cleanup approval code")}
                </label>
                <code className="block break-all rounded-md border border-border bg-field-surface px-3 py-2 text-xs">
                  {gcPlan.digest}
                </code>
                <p className="text-sm text-muted-foreground">
                  {uiText(
                    "Paste this code to approve the exact list above. PrintStash checks storage and a recent independent S3 backup before starting the recovery period.",
                  )}
                </p>
                <input
                  className={INPUT}
                  id="cleanup-approval-code"
                  placeholder={uiText("Paste the approval code")}
                  value={gcDigestConfirmation}
                  disabled={gcRead.isError || gcRead.isPending || trashBusy === "gc"}
                  onChange={(event) => setGcDigestConfirmation(event.target.value.trim())}
                />
              </div>
            </div>
          )}
          {gcPlan.state === "quarantined" && gcPlan.quarantine_until && (
            <p className="mt-3 text-xs text-muted-foreground">
              {uiText(
                "Recovery quarantine ends {value1}. The plan and backup are reverified before final deletion.",
                { value1: String(formatDateTime(gcPlan.quarantine_until) ?? "") },
              )}
            </p>
          )}
          {gcPlan.last_error && (
            <p className="mt-3 text-xs text-destructive">{gcPlan.last_error}</p>
          )}
          <div className="mt-3 flex flex-wrap justify-end gap-2">
            {gcPlan.state === "preview" && gcPlan.resource_count > 0 && (
              <button
                type="button"
                className={BTN_PRIMARY}
                disabled={
                  gcRead.isError ||
                  gcRead.isPending ||
                  trashBusy === "gc" ||
                  gcDigestConfirmation !== gcPlan.digest
                }
                onClick={approveExpiredGcPlan}
              >
                <ShieldCheck className="h-3.5 w-3.5" />
                {uiText("Verify backup and quarantine")}
              </button>
            )}
            {gcPlan.state === "quarantined" && (
              <button
                type="button"
                className={BTN_PRIMARY}
                disabled={
                  gcRead.isError ||
                  gcRead.isPending ||
                  trashBusy === "gc" ||
                  !gcPlan.quarantine_until ||
                  !gcQuarantineReady
                }
                onClick={finalizeExpiredGcPlan}
              >
                <Eraser className="h-3.5 w-3.5" />
                {uiText("Reverify and finalize")}
              </button>
            )}
            {["preview", "quarantined"].includes(gcPlan.state) && (
              <button
                type="button"
                className={BTN_SECONDARY}
                disabled={gcRead.isError || gcRead.isPending || trashBusy === "gc"}
                onClick={abortExpiredGcPlan}
              >
                {uiText(gcPlan.resource_count === 0 ? "Dismiss review" : "Abort plan")}
              </button>
            )}
          </div>
        </section>
      )}
    </>
  ) : null;

  const trashItemsCard =
    activeSection === "trash" ? (
      <section
        aria-label={uiText("trash.itemsTitle")}
        className="overflow-hidden rounded-lg border border-border bg-card"
      >
        {trashItems.length > 0 && (
          <div
            role="group"
            aria-label={uiText("Trash selection")}
            className="flex flex-wrap items-center gap-3 border-b border-border bg-muted px-4 py-3 text-sm text-muted-foreground sm:px-5"
          >
            <span className="flex items-center gap-3 font-medium text-foreground">
              <Checkbox
                checked={selectedTrash.length === trashItems.length}
                onChange={toggleAllTrash}
                disabled={trashBusy !== null}
                ariaLabel={uiText("trash.selectAll")}
              />
              {uiText("trash.selectAll")}
            </span>
            <span>
              {selectedTrash.length > 0
                ? uiText("trash.selectedCount", {
                    value1: String(selectedTrash.length),
                    count: selectedTrash.length,
                  })
                : uiText("trash.itemsCount", {
                    value1: String(trashItems.length),
                    count: Number(trashItems.length),
                  })}
            </span>
            {selectedTrash.length > 0 && (
              <span className="flex flex-wrap gap-2">
                <button
                  type="button"
                  onClick={restoreSelectedTrash}
                  disabled={trashBusy !== null}
                  className={BTN_SECONDARY}
                >
                  <RotateCcw className="size-3.5" aria-hidden="true" />
                  {uiText("Restore selected")}
                </button>
                <button
                  type="button"
                  onClick={() => setPurgeSelectionOpen(true)}
                  disabled={trashBusy !== null}
                  className={BTN_DANGER}
                >
                  <Trash2 className="size-3.5" aria-hidden="true" />
                  {uiText("Delete selected")}
                </button>
              </span>
            )}
            {trashItems.some((item) => item.kind === "model") && (
              <span className="ml-auto text-xs tabular-nums">
                {t("Known model storage: {size}", {
                  size: formatBytes(
                    trashItems.reduce(
                      (total, item) => total + (item.kind === "model" ? item.size_bytes : 0),
                      0,
                    ),
                  ),
                })}
              </span>
            )}
          </div>
        )}
        <div className="divide-y divide-border">
          {!user ? (
            <p className="p-4 sm:p-5 text-sm text-muted-foreground">
              {uiText("Sign in to manage the trash.")}
            </p>
          ) : trashLoading ? (
            <p className="p-4 sm:p-5 text-sm text-muted-foreground">{uiText("Loading...")}</p>
          ) : trashRead.isError ? (
            <p role="alert" className="p-4 text-sm">
              {uiText("settings.trashLoadFailed")}
            </p>
          ) : trashItems.length === 0 ? (
            <SettingsEmptyRow className="px-5">
              <strong className="font-medium text-foreground">{uiText("Trash is empty.")}</strong>{" "}
              {uiText("trash.emptyHelp")}
            </SettingsEmptyRow>
          ) : (
            trashItems.map((item) => (
              <div
                key={trashRowKey(item)}
                className="grid grid-cols-[auto_auto_minmax(0,1fr)] items-center gap-3 p-4 sm:p-5 lg:grid-cols-[auto_auto_minmax(0,1fr)_auto]"
              >
                <Checkbox
                  checked={trashSelection.has(trashRowKey(item))}
                  onChange={() => toggleTrashItem(trashRowKey(item))}
                  disabled={trashBusy !== null}
                  ariaLabel={trashRowSelectLabel(item)}
                />
                <div
                  aria-hidden
                  className="flex size-12 items-center justify-center rounded-md border border-border bg-muted text-muted-foreground"
                >
                  {item.kind === "collection" ? (
                    <Folder className="h-5 w-5" />
                  ) : item.kind === "multipart" ? (
                    <MultipartSet className="h-5 w-5" />
                  ) : (
                    <Box className="h-5 w-5" />
                  )}
                </div>
                <div className="min-w-0">
                  <p className="settings-list-title break-words">{item.name}</p>
                  <p className="settings-list-meta">
                    {[
                      ...trashRowMeta(item),
                      item.expires_at
                        ? uiText("Deleted {value1} · Expires {value2}", {
                            value1: String(formatDate(item.deleted_at)),
                            value2: String(formatDate(item.expires_at)),
                          })
                        : uiText("Deleted {value1} · No expiry", {
                            value1: String(formatDate(item.deleted_at)),
                          }),
                    ].join(" · ")}
                  </p>
                  <TrashExpiry expiresAt={item.expires_at} />
                </div>
                <div className="col-start-3 flex flex-wrap gap-2 lg:col-start-auto lg:justify-end">
                  <button
                    type="button"
                    onClick={() => restoreTrashItem(trashRowKey(item))}
                    disabled={trashBusy !== null}
                    className={BTN_SECONDARY}
                  >
                    <RotateCcw className="size-3.5" aria-hidden="true" />
                    {uiText("Restore")}
                  </button>
                  <button
                    type="button"
                    onClick={() => purgeTrashItem(trashRowKey(item))}
                    disabled={trashBusy !== null}
                    className={BTN_DANGER}
                  >
                    <Trash2 className="size-3.5" aria-hidden="true" />
                    {uiText("Delete")}
                  </button>
                </div>
              </div>
            ))
          )}
        </div>
      </section>
    ) : null;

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
        <ConfirmModal
          open={purgeTarget !== null}
          onClose={() => setPurgeTarget(null)}
          onConfirm={confirmPurge}
          busy={isModelPurge(trashBusy)}
          title={
            (trashOperations?.physical_delete.allowed ?? trashStorageTier === "verified")
              ? uiText("Permanently delete?")
              : t("storage.catalogConfirmation")
          }
          description={
            (trashOperations?.physical_delete.allowed ?? trashStorageTier === "verified")
              ? uiText(
                  purgeTarget?.kind === "multipart"
                    ? "multipart.purgeHelp"
                    : purgeTarget?.kind === "collection"
                      ? "trash.collectionPurgeHelp"
                      : "This will delete the model and all its files immediately. This cannot be undone.",
                )
              : t("storage.catalogOnly")
          }
          confirmLabel={
            (trashOperations?.physical_delete.allowed ?? trashStorageTier === "verified")
              ? uiText("Delete forever")
              : t("storage.catalogConfirmAction")
          }
        />
        <ConfirmModal
          open={purgeSelectionOpen}
          onClose={() => setPurgeSelectionOpen(false)}
          onConfirm={confirmPurgeSelectedTrash}
          busy={trashBusy === "selection"}
          title={
            (trashOperations?.physical_delete.allowed ?? trashStorageTier === "verified")
              ? uiText("trash.purgeSelectedTitle", {
                  value1: String(selectedTrash.length),
                  count: selectedTrash.length,
                })
              : t("storage.catalogConfirmation")
          }
          description={
            (trashOperations?.physical_delete.allowed ?? trashStorageTier === "verified")
              ? uiText(
                  selectedTrash.some((row) => row.kind === "collection")
                    ? "trash.purgeSelectedHelp"
                    : selectedTrash.some((row) => row.kind === "multipart")
                      ? "multipart.purgeMixedHelp"
                      : "This will delete the selected models and all their files immediately. This cannot be undone.",
                )
              : t("storage.catalogOnly")
          }
          confirmLabel={
            (trashOperations?.physical_delete.allowed ?? trashStorageTier === "verified")
              ? uiText("Delete forever")
              : t("storage.catalogConfirmAction")
          }
        />
        <ConfirmModal
          open={purgeExpiredOpen}
          variant="default"
          onClose={() => setPurgeExpiredOpen(false)}
          onConfirm={createExpiredGcPreview}
          busy={trashBusy === "gc"}
          title={uiText("Review expired items?")}
          description={uiText(
            "Create a list of items whose retention period has ended. Their expiry dates stay the same. Permanent deletion requires separate approval and a verified backup.",
          )}
          confirmLabel={uiText("Create preview")}
        />
        <ConfirmModal
          open={restoreTarget !== null && !backupsDenied && !!user?.is_superuser}
          onClose={() => setRestoreTarget(null)}
          onConfirm={confirmRestoreBackup}
          busy={restoringBackup}
          title={uiText("Restore backup?")}
          description={
            restoreTarget
              ? restoreSourceDescription(restoreTarget, t)
              : t("settings.backupRestoreWarning")
          }
          confirmLabel={uiText("Restore")}
        />
        <ConfirmModal
          open={deleteBackupTarget !== null && !backupsDenied && !!user?.is_superuser}
          onClose={() => {
            if (deletingBackup === null) setDeleteBackupTarget(null);
          }}
          onConfirm={confirmDeleteBackup}
          busy={deletingBackup !== null}
          title={t("settings.backupDeleteConfirmTitle")}
          description={
            deleteBackupTarget
              ? t("settings.backupDeleteConfirmDescription", {
                  source: backupSourceDescription(deleteBackupTarget, t),
                })
              : ""
          }
          confirmLabel={t("settings.backupDeleteAction")}
        />
        <ConfirmModal
          open={adoptTarget !== null}
          variant="default"
          onClose={() => {
            if (!adoptingBackup) setAdoptTarget(null);
          }}
          onConfirm={confirmAdoptBackup}
          busy={adoptingBackup}
          title={t("settings.backupLegacyConfirmTitle")}
          description={
            adoptTarget
              ? t("settings.backupLegacyConfirmDescription", {
                  filename: adoptTarget.filename,
                  files: backupFileCount(adoptTarget.file_count),
                  size: formatBytes(adoptTarget.size_bytes),
                })
              : ""
          }
          confirmLabel={t("settings.backupLegacyAdoptAction")}
        />
        <ConfirmModal
          open={adoptS3Target !== null}
          variant="default"
          onClose={() => {
            if (!adoptingS3Backup) setAdoptS3Target(null);
          }}
          onConfirm={confirmAdoptS3Backup}
          busy={adoptingS3Backup}
          title={t("settings.backupS3ConfirmTitle")}
          description={
            adoptS3Target
              ? t("settings.backupS3ConfirmDescription", {
                  key: adoptS3Target.key,
                  namespace: adoptS3Target.namespace ?? uiText("unavailable"),
                  hash: adoptS3Target.archive_sha256?.slice(0, 16) ?? uiText("unavailable"),
                })
              : ""
          }
          confirmLabel={t("settings.backupLegacyAdoptAction")}
        />
        <ConfirmModal
          open={adoptRemoteTarget !== null}
          variant="default"
          onClose={() => {
            if (!adoptingRemoteBackup) setAdoptRemoteTarget(null);
          }}
          onConfirm={confirmAdoptRemoteBackup}
          busy={adoptingRemoteBackup}
          title={t("settings.backupRemoteConfirmTitle")}
          description={
            adoptRemoteTarget
              ? t("settings.backupRemoteConfirmDescription", {
                  key: adoptRemoteTarget.key,
                  connection: adoptRemoteTarget.connection_name,
                  hash: adoptRemoteTarget.archive_sha256?.slice(0, 16) ?? uiText("unavailable"),
                })
              : ""
          }
          confirmLabel={t("settings.backupLegacyAdoptAction")}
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
              <>
                <Button size="sm" variant="outline" onClick={loadTrash} disabled={trashLoading}>
                  <RefreshCw className="h-4 w-4" aria-hidden />
                  {t("Refresh")}
                </Button>
                {user?.is_superuser && reviewExpiredButton}
              </>
            ) : activeSection === "spoolman" ? (
              <div ref={setSpoolmanActionHost} className="flex flex-wrap items-center gap-2" />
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

            {activeSection === "backup" && (
              <div className="settings-grouped">
                {!user?.is_superuser && (
                  <p className="text-sm text-muted-foreground">
                    {t("settings.backupAdministratorRequired")}
                  </p>
                )}
                <StorageConnectionReview
                  review={backupConnectionCommand.review}
                  busy={backupConnectionCommand.isPending}
                  onReview={() => {
                    const session = getSessionVersion();
                    void backupConnectionCommand.reviewLatest().catch((error) => {
                      if (accountCurrent(session)) toast.error(error);
                    });
                  }}
                  onAdopt={() => {
                    const session = getSessionVersion();
                    void backupConnectionCommand
                      .adopt()
                      .then((row) => {
                        if (accountCurrent(session))
                          setBackupConnectionDrafts((current) => {
                            const next = { ...current };
                            delete next[row.id];
                            return next;
                          });
                      })
                      .catch((error) => {
                        if (accountCurrent(session)) toast.error(error);
                      });
                  }}
                  onSave={() => {
                    const session = getSessionVersion();
                    void backupConnectionCommand
                      .saveRevised()
                      .then((receipt) => {
                        if (accountCurrent(session) && receipt.kind === "saved")
                          setBackupConnectionDrafts((current) => {
                            const next = { ...current };
                            delete next[receipt.connection.id];
                            return next;
                          });
                      })
                      .catch((error) => {
                        if (accountCurrent(session)) toast.error(error);
                      });
                  }}
                />
                {backupPolicy.review.phase !== "idle" && (
                  <div role="alert" className="space-y-3 rounded border border-border p-4">
                    <p>
                      {uiText(
                        backupPolicy.review.problem === "conflict"
                          ? "library.editConflict"
                          : "library.saveUnconfirmed",
                      )}
                    </p>
                    <Button
                      size="sm"
                      variant="outline"
                      disabled={backupPolicy.review.phase === "loading" || backupPolicyBusy}
                      onClick={() => {
                        const session = getSessionVersion();
                        void backupPolicy.reviewLatest().catch((error) => {
                          if (accountCurrent(session)) toast.error(error);
                        });
                      }}
                    >
                      {uiText("library.reviewLatest")}
                    </Button>
                    {backupPolicy.review.phase === "ready" && !remoteConfig.isError && (
                      <section aria-label={uiText("library.latestVersion")} className="space-y-3">
                        <dl className="grid grid-cols-2 gap-2 text-sm">
                          <dt>{t("settings.backupAutomaticEnable")}</dt>
                          <dd>
                            {uiText(
                              backupPolicy.review.snapshot.automatic_backups_enabled
                                ? "Enabled"
                                : "Disabled",
                            )}
                          </dd>
                          <dt>{t("settings.backupAutomaticTime")}</dt>
                          <dd>{backupPolicy.review.snapshot.automatic_backup_time_utc}</dd>
                          <dt>{t("settings.backupLocalManual")}</dt>
                          <dd>
                            {uiText(
                              backupPolicy.review.snapshot.manual_local_backup_enabled
                                ? "Enabled"
                                : "Disabled",
                            )}
                          </dd>
                          <dt>{t("settings.backupLocalAutomatic")}</dt>
                          <dd>
                            {uiText(
                              backupPolicy.review.snapshot.automatic_local_backup_enabled
                                ? "Enabled"
                                : "Disabled",
                            )}
                          </dd>
                        </dl>
                        <Button
                          size="sm"
                          variant="outline"
                          disabled={backupPolicyBusy}
                          onClick={backupPolicy.adopt}
                        >
                          {uiText("library.useLatest")}
                        </Button>
                        <Button
                          size="sm"
                          variant="outline"
                          disabled={
                            backupPolicyBusy ||
                            backupConnectionCommand.blocked ||
                            backupConnectionRead.isError ||
                            !backupConnectionRead.data
                          }
                          onClick={() => void saveBackupPolicy(true)}
                        >
                          {uiText("library.retryDraft")}
                        </Button>
                      </section>
                    )}
                  </div>
                )}
                {(remoteConfig.isError || backupConnectionRead.isError) && (
                  <p role="alert" className="text-sm text-destructive">
                    {uiText("Could not load backup settings.")}
                  </p>
                )}
                <SettingsCard
                  title={uiText("Manual backup")}
                  description={t("settings.backupManualDescription")}
                  stackActionOnMobile
                  action={
                    <div className="flex flex-wrap gap-2">
                      <label
                        className={cn(
                          BTN_SECONDARY,
                          "cursor-action",
                          (!user?.is_superuser || uploadingBackup) &&
                            "pointer-events-none opacity-50",
                        )}
                      >
                        {uploadingBackup && <Loader2 className="h-3.5 w-3.5 animate-spin" />}
                        {uploadingBackup
                          ? t("settings.backupUploading")
                          : t("settings.backupUploadAction")}
                        <input
                          type="file"
                          className="sr-only"
                          aria-label={t("settings.backupUploadTitle")}
                          accept=".tar.gz,application/gzip"
                          disabled={!user?.is_superuser || uploadingBackup}
                          onChange={(event) => {
                            const file = event.target.files?.[0];
                            event.target.value = "";
                            if (file) void handleBackupUpload(file);
                          }}
                        />
                      </label>
                      <button
                        type="button"
                        onClick={handleBackupNow}
                        disabled={!user?.is_superuser || backingUp}
                        className={BTN_PRIMARY}
                      >
                        {backingUp ? (
                          <>
                            <Loader2 className="h-3.5 w-3.5 animate-spin" />
                            {uiText(" Backing up…")}
                          </>
                        ) : (
                          uiText(" Backup now")
                        )}
                      </button>
                    </div>
                  }
                >
                  <p className="settings-footnote pr-5">{t("settings.backupUploadDescription")}</p>
                </SettingsCard>

                <SettingsCard
                  title={t("settings.backupPolicyTitle")}
                  description={t("settings.backupPolicyDescription")}
                  stackActionOnMobile
                  footer={
                    <button
                      type="button"
                      onClick={() => void saveBackupPolicy()}
                      disabled={
                        !user?.is_superuser ||
                        backupPolicy.blocked ||
                        backupConnectionCommand.blocked ||
                        backupPolicyBusy ||
                        backupsLoading ||
                        backupConfigUnavailable ||
                        backupConnectionRead.isError ||
                        !backupConnectionRead.data
                      }
                      className={BTN_SECONDARY}
                    >
                      {backupPolicyBusy ? (
                        <Loader2 className="h-3.5 w-3.5 animate-spin" />
                      ) : (
                        <Check className="h-3.5 w-3.5" />
                      )}
                      {t("settings.backupPolicySave")}
                    </button>
                  }
                >
                  <div className="space-y-3">
                    <div>
                      <div className="settings-preference-row">
                        <span>
                          {t("settings.backupAutomaticEnable")}
                          <span className="settings-row-hint">
                            {t("settings.backupAutomaticEnableDescription")}
                          </span>
                        </span>
                        <SettingsSwitch
                          checked={automaticBackupsEnabled}
                          onChange={(value) =>
                            backupPolicy.edit("automatic_backups_enabled", value)
                          }
                          label={t("settings.backupAutomaticEnable")}
                          disabled={
                            !user?.is_superuser ||
                            backupPolicyBusy ||
                            backupConnectionCommand.blocked ||
                            backupsLoading ||
                            backupConfigUnavailable ||
                            backupConnectionRead.isError ||
                            !backupConnectionRead.data
                          }
                        />
                      </div>
                      <label className="settings-preference-row">
                        <span>{t("settings.backupAutomaticTime")}</span>
                        <input
                          type="time"
                          value={automaticBackupTimeUtc}
                          onChange={(event) =>
                            backupPolicy.edit("automatic_backup_time_utc", event.target.value)
                          }
                          disabled={
                            !user?.is_superuser ||
                            backupPolicyBusy ||
                            backupConnectionCommand.blocked ||
                            !automaticBackupsEnabled ||
                            backupConfigUnavailable ||
                            backupsLoading
                          }
                          className={cn(inputClasses, "w-full font-mono")}
                        />
                      </label>
                    </div>

                    <div className="@container/destinations">
                      <div className="hidden grid-cols-[minmax(0,1fr)_5.5rem_5.5rem] gap-2 border-b py-2 text-xs text-muted-foreground @min-[21rem]/destinations:grid">
                        <span>{t("settings.backupDestination")}</span>
                        <span className="text-center">{t("settings.backupManualColumn")}</span>
                        <span className="text-center">{t("settings.backupAutomaticColumn")}</span>
                      </div>
                      <div className="divide-y divide-border">
                        <BackupDestinationRow
                          name={t("settings.backupLocalDestination")}
                          description={t("settings.backupLocalRequired")}
                          disabled={backupDestinationsDisabled}
                          manual={{
                            checked: manualLocalBackupEnabled,
                            onChange: (value) =>
                              backupPolicy.edit("manual_local_backup_enabled", value),
                            ariaLabel: t("settings.backupLocalManual"),
                          }}
                          automatic={{
                            checked: automaticLocalBackupEnabled,
                            onChange: (value) =>
                              backupPolicy.edit("automatic_local_backup_enabled", value),
                            ariaLabel: t("settings.backupLocalAutomatic"),
                          }}
                        />
                        {backupConnections.map((connection) => (
                          <BackupDestinationRow
                            key={connection.id}
                            name={connection.name}
                            description={
                              connection.enabled
                                ? connection.kind
                                : `${connection.kind} · ${t("settings.backupDestinationPaused")}`
                            }
                            disabled={backupDestinationsDisabled}
                            manual={{
                              checked: connection.manual_backup_enabled,
                              onChange: (value) =>
                                setBackupConnectionSelection(
                                  connection.id,
                                  "manual_backup_enabled",
                                  value,
                                ),
                              ariaLabel: t("settings.backupUseManual", { name: connection.name }),
                            }}
                            automatic={{
                              checked: connection.automatic_backup_enabled,
                              onChange: (value) =>
                                setBackupConnectionSelection(
                                  connection.id,
                                  "automatic_backup_enabled",
                                  value,
                                ),
                              ariaLabel: t("settings.backupUseAutomatic", {
                                name: connection.name,
                              }),
                            }}
                          />
                        ))}
                        {backupConnections.length === 0 ? (
                          <SettingsEmptyRow>
                            {t("settings.backupNoRemoteDestinations")}
                          </SettingsEmptyRow>
                        ) : null}
                      </div>
                    </div>
                  </div>
                </SettingsCard>
                <BackupRetentionCard preferences={preferences} />

                {user?.is_superuser && (
                  <BackupRunHistory onPublished={() => void ownedBackupRead.refetch()} />
                )}
                <SettingsCard
                  title={uiText("Restore backup")}
                  description={uiText(
                    "Recover the vault database and stored files from a previous backup.",
                  )}
                  action={
                    <button
                      type="button"
                      onClick={() => void loadBackups()}
                      disabled={!user?.is_superuser || backupsLoading}
                      className={BTN_SECONDARY}
                    >
                      {backupsLoading ? (
                        <Loader2 className="h-3.5 w-3.5 animate-spin" aria-hidden />
                      ) : (
                        <RefreshCw className="h-4 w-4" aria-hidden />
                      )}
                      {uiText("Refresh backups")}
                    </button>
                  }
                >
                  <div className="divide-y divide-border">
                    {ownedBackupRead.isError && (
                      <p role="alert" className="p-4 text-sm text-destructive">
                        {uiText("Could not load backup sources.")}
                      </p>
                    )}
                    {backupDiscoveryFailed && (
                      <p role="alert" className="p-4 text-sm text-destructive">
                        {uiText("Some backup sources could not be loaded.")}
                      </p>
                    )}
                    {!user?.is_superuser ? (
                      <p className="p-4 sm:p-5 text-sm text-muted-foreground">
                        {uiText("Superuser access is required.")}
                      </p>
                    ) : backupsLoading ? (
                      <p className="p-4 sm:p-5 text-sm text-muted-foreground">
                        {uiText("Loading...")}
                      </p>
                    ) : !ownedBackupRead.isError &&
                      !backupDiscoveryFailed &&
                      backups.length === 0 &&
                      unownedBackups.length === 0 &&
                      unownedS3Backups.length === 0 &&
                      unownedRemoteBackups.length === 0 ? (
                      <p className="p-4 sm:p-5 text-sm text-muted-foreground">
                        {uiText("No backups found.")}
                      </p>
                    ) : (
                      <>
                        {unownedBackups.length > 0 && (
                          <div className="space-y-3 border-b border-border p-4 sm:p-5">
                            <div>
                              <p className="text-sm font-semibold text-foreground">
                                {t("settings.backupLegacyTitle")}
                              </p>
                              <p className="mt-1 text-xs leading-relaxed text-muted-foreground">
                                {t("settings.backupLegacyDescription")}
                              </p>
                            </div>
                            {unownedBackups.map((candidate) => (
                              <div
                                key={candidate.filename}
                                className="grid gap-3 rounded-lg border border-border p-3 lg:grid-cols-[1fr_auto] lg:items-center"
                              >
                                <div className="min-w-0">
                                  <p className="truncate font-mono text-xs text-foreground">
                                    {candidate.filename}
                                  </p>
                                  <p className="mt-1 text-xs text-muted-foreground">
                                    {t("settings.backupLegacySummary", {
                                      files: backupFileCount(candidate.file_count),
                                      size: formatBytes(candidate.size_bytes),
                                      version: candidate.app_version ?? "",
                                      date: formatDate(candidate.created_at),
                                    })}
                                  </p>
                                </div>
                                <button
                                  type="button"
                                  onClick={() => setAdoptTarget(candidate)}
                                  disabled={adoptingBackup || restoringBackup || backingUp}
                                  className={BTN_SECONDARY}
                                >
                                  {t("settings.backupLegacyAdoptAction")}
                                </button>
                              </div>
                            ))}
                          </div>
                        )}
                        {unownedS3Backups.length > 0 && (
                          <div className="space-y-3 border-b border-border p-4 sm:p-5">
                            <div>
                              <p className="text-sm font-semibold text-foreground">
                                {t("settings.backupS3Title")}
                              </p>
                              <p className="mt-1 text-xs leading-relaxed text-muted-foreground">
                                {t("settings.backupS3Description")}
                              </p>
                            </div>
                            {unownedS3Backups.map((candidate) => (
                              <div
                                key={candidate.source_ref ?? `${candidate.prefix}:${candidate.key}`}
                                className="grid gap-3 rounded-lg border border-border p-3 lg:grid-cols-[1fr_auto] lg:items-center"
                              >
                                <div className="min-w-0">
                                  <p className="truncate font-mono text-xs text-foreground">
                                    {candidate.key}
                                  </p>
                                  <p className="mt-1 text-xs text-muted-foreground">
                                    {t("settings.backupS3Namespace", {
                                      namespace: candidate.namespace ?? uiText("unavailable"),
                                    })}
                                  </p>
                                  <p className="mt-1 text-xs text-muted-foreground">
                                    {t("settings.backupProviderRef", {
                                      provider: shortOpaque(candidate.provider_ref),
                                    })}
                                  </p>
                                  <p className="mt-1 text-xs text-muted-foreground">
                                    {t("settings.backupS3Summary", {
                                      prefix: t("settings.backupPrefix", {
                                        prefix: candidate.prefix,
                                      }),
                                      files: backupFileCount(candidate.file_count),
                                      size: formatBytes(candidate.size_bytes),
                                      version: candidate.app_version ?? "",
                                    })}
                                  </p>
                                  {candidate.candidate_kind && (
                                    <p className="mt-1 text-xs text-muted-foreground">
                                      {t("settings.backupCandidateKind", {
                                        kind: candidate.candidate_kind,
                                      })}
                                    </p>
                                  )}
                                  <p className="mt-1 truncate font-mono text-2xs text-muted-foreground">
                                    {t("settings.backupSha256", {
                                      digest: `${candidate.archive_sha256?.slice(0, 16) ?? uiText("unavailable")}…`,
                                    })}
                                  </p>
                                </div>
                                <button
                                  type="button"
                                  onClick={() => setAdoptS3Target(candidate)}
                                  disabled={
                                    adoptingBackup ||
                                    adoptingS3Backup ||
                                    restoringBackup ||
                                    backingUp ||
                                    !candidate.source_ref ||
                                    !candidate.archive_sha256
                                  }
                                  className={BTN_SECONDARY}
                                >
                                  {t("settings.backupLegacyAdoptAction")}
                                </button>
                              </div>
                            ))}
                          </div>
                        )}
                        {unownedRemoteBackups.length > 0 && (
                          <div className="space-y-3 border-b border-border p-4 sm:p-5">
                            <div>
                              <p className="text-sm font-semibold text-foreground">
                                {t("settings.backupRemoteTitle")}
                              </p>
                              <p className="mt-1 text-xs leading-relaxed text-muted-foreground">
                                {t("settings.backupRemoteDescription")}
                              </p>
                            </div>
                            {unownedRemoteBackups.map((candidate) => (
                              <div
                                key={`${candidate.connection_id}:${candidate.key}`}
                                className="grid gap-3 rounded-lg border border-border p-3 lg:grid-cols-[1fr_auto] lg:items-center"
                              >
                                <div className="min-w-0">
                                  <p className="truncate font-mono text-xs text-foreground">
                                    {candidate.key}
                                  </p>
                                  <p className="mt-1 text-xs text-muted-foreground">
                                    {uiText("{value1} · {value2} · {value3} · v{value4}", {
                                      value1: String(candidate.connection_name ?? ""),
                                      value2: String(candidate.provider.toUpperCase() ?? ""),
                                      value3: String(formatBytes(candidate.size_bytes) ?? ""),
                                      value4: String(candidate.app_version ?? ""),
                                    })}
                                  </p>
                                  <p className="mt-1 truncate font-mono text-2xs text-muted-foreground">
                                    {t("settings.backupSha256", {
                                      digest: `${candidate.archive_sha256?.slice(0, 16) ?? uiText("unavailable")}…`,
                                    })}
                                  </p>
                                </div>
                                <button
                                  type="button"
                                  onClick={() => setAdoptRemoteTarget(candidate)}
                                  disabled={
                                    adoptingRemoteBackup ||
                                    restoringBackup ||
                                    backingUp ||
                                    uploadingBackup ||
                                    !candidate.source_ref ||
                                    !candidate.archive_sha256
                                  }
                                  className={BTN_SECONDARY}
                                >
                                  {t("settings.backupLegacyAdoptAction")}
                                </button>
                              </div>
                            ))}
                          </div>
                        )}
                        {backups.map((backup) => (
                          <div
                            key={backupSourceKey(backup)}
                            className="grid gap-3 p-4 sm:p-5 lg:grid-cols-[1fr_auto] lg:items-center"
                          >
                            <div className="min-w-0">
                              <div className="flex flex-wrap items-center gap-2">
                                <p className="truncate text-sm font-medium text-foreground">
                                  {formatDate(backup.created_at)}
                                </p>
                                <span className="settings-status">{backup.location}</span>
                                <span className="settings-status">
                                  {uiText("v{value1}", {
                                    value1: String(backup.app_version ?? ""),
                                  })}
                                </span>
                              </div>
                              <p className="mt-1 truncate font-mono text-2xs text-muted-foreground">
                                {backup.backup_id}
                              </p>
                              <p className="mt-1 truncate font-mono text-2xs text-muted-foreground">
                                {t("settings.backupSourceLocator", {
                                  source: backup.namespace
                                    ? `${backup.namespace} · ${backup.source_ref?.slice(0, 16) ?? "legacy source"}`
                                    : (backup.source_ref?.slice(0, 16) ?? "legacy source"),
                                })}
                              </p>
                              <p className="mt-1 truncate font-mono text-2xs text-muted-foreground">
                                {t("settings.backupProviderRef", {
                                  provider: shortOpaque(backup.provider_ref),
                                })}
                              </p>
                              {backup.key && (
                                <p className="mt-1 truncate font-mono text-2xs text-muted-foreground">
                                  {t("settings.backupExactKey", { key: backup.key })}
                                </p>
                              )}
                              {backup.prefix && (
                                <p className="mt-1 truncate font-mono text-2xs text-muted-foreground">
                                  {t("settings.backupPrefix", { prefix: backup.prefix })}
                                </p>
                              )}
                              {backup.archive_sha256 && (
                                <p className="mt-1 truncate font-mono text-2xs text-muted-foreground">
                                  {t("settings.backupSha256", {
                                    digest: shortOpaque(backup.archive_sha256),
                                  })}
                                </p>
                              )}
                              {backup.candidate_kind && (
                                <p className="mt-1 text-xs text-muted-foreground">
                                  {t("settings.backupCandidateKind", {
                                    kind: backup.candidate_kind,
                                  })}
                                </p>
                              )}
                              <p className="mt-1 text-xs text-muted-foreground">
                                {t("settings.backupSourceSummary", {
                                  files: backupFileCount(backup.file_count),
                                  size: formatBytes(backup.size_bytes),
                                  location: backup.location ?? "",
                                })}
                              </p>
                              {backup.operations &&
                                !backup.operations.automatic_retention.allowed && (
                                  <p className="mt-2 text-xs text-muted-foreground">
                                    {storageOperationMessage(
                                      backup.operations.automatic_retention.reason,
                                      t,
                                    )}
                                  </p>
                                )}
                              {backup.operations && !backup.operations.physical_delete.allowed && (
                                <p className="mt-1 text-xs text-muted-foreground">
                                  {storageOperationMessage(
                                    backup.operations.physical_delete.reason,
                                    t,
                                  )}
                                </p>
                              )}
                              {backup.operations && (
                                <p className="mt-1 text-xs text-muted-foreground">
                                  {storageOperationMessage(backup.operations.gc_witness.reason, t)}
                                </p>
                              )}
                            </div>
                            <div className="flex flex-wrap gap-2 lg:justify-end">
                              <button
                                type="button"
                                onClick={() => handleDownloadBackup(backup)}
                                disabled={
                                  downloadingBackup !== null ||
                                  restoringBackup ||
                                  backingUp ||
                                  !backup.source_ref
                                }
                                title={
                                  backup.source_ref
                                    ? undefined
                                    : t("settings.backupSourceUnavailable")
                                }
                                className={BTN_SECONDARY}
                              >
                                {downloadingBackup === backupSourceKey(backup) ? (
                                  <Loader2 className="h-3.5 w-3.5 animate-spin" />
                                ) : (
                                  <Download className="h-3.5 w-3.5" />
                                )}
                                {uiText("Download")}
                              </button>
                              <button
                                type="button"
                                onClick={() => setRestoreTarget(backup)}
                                disabled={
                                  downloadingBackup !== null ||
                                  restoringBackup ||
                                  backingUp ||
                                  !backup.source_ref
                                }
                                title={
                                  backup.source_ref
                                    ? undefined
                                    : t("settings.backupSourceUnavailable")
                                }
                                className={BTN_SECONDARY}
                              >
                                {uiText("Restore")}
                              </button>
                              <Button
                                type="button"
                                variant="danger"
                                size="sm"
                                onClick={() => setDeleteBackupTarget(backup)}
                                disabled={
                                  downloadingBackup !== null ||
                                  restoringBackup ||
                                  backingUp ||
                                  deletingBackup !== null ||
                                  backup.operations?.physical_delete.allowed === false ||
                                  !backup.source_ref
                                }
                                title={
                                  backup.source_ref
                                    ? undefined
                                    : t("settings.backupSourceUnavailable")
                                }
                                aria-label={t("settings.backupDeleteAction")}
                              >
                                {deletingBackup === backupSourceKey(backup) ? (
                                  <Loader2 className="h-3.5 w-3.5 animate-spin" />
                                ) : (
                                  <Trash2 className="h-3.5 w-3.5" />
                                )}
                                {t("settings.backupDeleteAction")}
                              </Button>
                            </div>
                          </div>
                        ))}
                      </>
                    )}
                  </div>
                </SettingsCard>
              </div>
            )}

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
                <SpoolmanConnectCard
                  canEdit={!!user?.is_superuser}
                  actionHost={spoolmanActionHost}
                />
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

            {activeSection === "trash" && (
              <div className="space-y-6">
                {gcRead.isError && user?.is_superuser && (
                  <div role="alert" className="flex items-center gap-2 text-sm">
                    <p>{uiText("settings.gcLoadFailed")}</p>
                    <Button size="sm" variant="outline" onClick={() => void gcRead.refetch()}>
                      {uiText("Retry cleanup plan")}
                    </Button>
                  </div>
                )}
                {user?.is_superuser && remoteConfig.isError && (
                  <ErrorState
                    message={t("settings.configLoadFailed")}
                    retryLabel={t("Retry")}
                    onRetry={() => void remoteConfig.refetch()}
                  />
                )}
                <TrashRetentionForm preferences={preferences} />
                {trashCleanupDetails}
                {trashItemsCard}
              </div>
            )}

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
