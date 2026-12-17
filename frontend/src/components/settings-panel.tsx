"use client";

import { StartupSetting } from "@/features/workshop-home/startup-setting";
import { CameraGrantField } from "@/features/printers/cameras";
import {
  SETTINGS_SECTION_LABELS,
  settingsSection,
  type SettingsSection,
} from "@/lib/settings-sections";
import { SettingsNav, type SettingsNavGroup } from "@/components/settings-nav";
import { SettingsToc } from "@/components/settings-toc";
import { CardMetricsEditor, ThemeTiles } from "@/components/settings-appearance-parts";

import { useContentReveal } from "@/lib/use-content-reveal";
import { StorageConnectionReview } from "@/components/storage-connection-review";

import { captureEditingBase } from "@/lib/api/editing";
import type { EditingBase } from "@/types/editing";
import type { PricingRates } from "@/types/production-costing";
import type { PreferenceIntent } from "@/lib/queries/settings-preferences";
import type { PreviewMode, ThumbnailSupersample } from "@/types/config";

import { PreviewAppearanceSettings } from "@/components/preview-appearance-settings";
import { GettingStartedReminder } from "@/components/getting-started-reminder";

import { knownUiText } from "@/lib/locale";
import { formatNumber, parseApiInstant, parseDecimalInput } from "@/lib/format";
import { currentLocale } from "@/lib/locale";
import { uiText } from "@/lib/locale";
import { setThemeMode, useThemeMode } from "@/lib/theme";
import { copyText } from "@/lib/clipboard";
import { parseApiError, userMessage } from "@/lib/errors";
import { useUiLocale } from "@/lib/i18n";
import { useQuery, useQueryClient } from "@tanstack/react-query";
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
  apiKeysOptions,
  adminUsersOptions,
  useApiKeyCommand,
  useAdminUserCommand,
  type ApiKeyReceipt,
} from "@/lib/queries/settings-account";
import {
  previewMode,
  savedPreference,
  useSettingsPreferenceCommand,
} from "@/lib/queries/settings-preferences";
import { GpuServerStatus } from "@/components/gpu-server-status";
import {
  settingsComputeOptions,
  settingsHealthOptions,
  settingsReleaseOptions,
  settingsSystemKeys,
} from "@/lib/queries/settings-system";
import {
  settingsTrashOptions,
  trashRowKey,
  type TrashRow,
  type TrashRowKey,
  settingsGcOptions,
  useSettingsTrashCommand,
  type TrashReceipt,
} from "@/lib/queries/settings-trash";
import { useBackupPolicyDraft } from "@/lib/queries/settings-backup-policy";
import { auditHistoryOptions } from "@/lib/queries/settings-maintenance";
import { getSessionVersion } from "@/lib/session-transport";
import {
  collectionAccessOptions,
  useCollectionAccessCommand,
  usePrinterAccessCommand,
  usePrinterAccess,
  accessDenied,
} from "@/lib/queries/settings-access";
import { onAuthChange } from "@/lib/auth-store";

import { useEffect, useRef, useState } from "react";
import { BackupRunHistory } from "@/components/backup-run-history";
import { CollectionPicker } from "@/components/collection-picker";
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
  Copy,
  Loader2,
  Palette,
  ShieldCheck,
  RotateCcw,
  Save,
  Trash2,
  Search,
  Server,
  Users,
  Clock,
  CircleDollarSign,
  Globe,
  Folder,
  RefreshCw,
  ClipboardCheck,
} from "lucide-react";
import { MultipartSet } from "@/components/ui/multipart-set";
import { Printer3D } from "@/components/ui/printer-3d";
import { FilamentSpool } from "@/components/ui/filament-spool";
import { ConfirmModal } from "@/components/ui/confirm-modal";
import { Modal } from "@/components/ui/modal";
import { DropdownMenu } from "@/components/ui/dropdown-menu";
import { PageHeader } from "@/components/ui/page-header";
import { Badge } from "@/components/ui/badge";
import { ErrorState } from "@/components/ui/error-state";
import { FieldErrors } from "@/components/ui/field-errors";
import { useFormValidation } from "@/lib/form-validation";
import { PasswordToggle } from "@/components/ui/password-toggle";
import { Button, buttonVariants } from "@/components/ui/button";
import { TabBar } from "@/components/ui/tabs";
import { FormField } from "@/components/ui/form-field";
import { Input, inputClasses } from "@/components/ui/input";
import { Checkbox } from "@/components/ui/checkbox";
import { Localized } from "@/components/ui/localized";
import { translateUiText } from "@/lib/locale";
import { cn } from "@/lib/utils";
import { useRouter, useSearchParams } from "@/lib/navigation";
import { Link } from "@/lib/link";
import { CURRENCY_OPTIONS } from "@/lib/currency";
import { ExternalLibrariesPanel } from "@/components/external-libraries-panel";
import { StorageInventoryPanel } from "@/components/storage-inventory-panel";
import { ArtifactCacheCard } from "@/components/artifact-cache-card";
import { StorageConfigCard } from "@/components/storage-config-card";
import { ImportCopyWarning } from "@/components/import-copy-warning";
import { VaultMigrationPanel } from "@/components/vault-migration-panel";
import { RemoteStorageConnections } from "@/components/remote-storage-connections";
import { MakerWorldConnectCard } from "@/components/makerworld-connect-card";
import { ProviderConnectionsPanel } from "@/components/provider-connections-panel";
import { NotificationsPanel } from "@/components/notifications-panel";
import { SpoolmanConnectCard } from "@/components/spoolman-connect-card";
import { SpoolmanConsumptionReview } from "@/components/spoolman-consumption-review";
import { McpConnectionCard } from "@/components/mcp-connection-card";
import { OidcSettingsCard } from "@/components/oidc-settings-card";
import { AiSearchSettings } from "@/components/ai-search-settings";
import { PricingTemplatePicker } from "@/components/pricing-templates";
import { MaintenancePanel } from "@/components/maintenance-panel";
import { TelemetrySamplingSettingsCard } from "@/components/telemetry-sampling";
import { TelemetryRetentionSettingsCard } from "@/components/telemetry-retention-settings";
import { addSampleCollection } from "@/lib/api/config";
import { BackgroundWorkPanel } from "@/components/background-work-panel";
import {
  downloadModelExport,
  downloadLibraryArchive,
  importLibraryArchive,
  regenerateDerivatives,
  restartPrintStash,
} from "@/lib/api";
import type {
  BackupMeta,
  UnownedBackupCandidate,
  UnownedRemoteBackupCandidate,
  UnownedS3BackupCandidate,
} from "@/lib/api";
import type { ApiKeyAccess, ApiKeyOptions, StorageConnection } from "@/types";
import { EnergyConnectionsPanel } from "@/features/printers/energy";
import { useAuth } from "@/lib/auth-context";
import { usePrinters, useVaultStats, useVaultConfig } from "@/lib/queries";
import {
  DEFAULT_METADATA_PREFERENCES,
  METADATA_FIELDS,
  MetadataPreferences,
  readMetadataPreferences,
  writeMetadataPreferences,
} from "@/lib/metadata-preferences";
import {
  CardMetricId,
  DEFAULT_CARD_METRICS,
  cardMetricsInDisplayOrder,
  readCardMetrics,
  writeCardMetrics,
} from "@/lib/card-metrics";
import { toast } from "@/lib/toast";
import { useI18n, type MessageKey } from "@/lib/i18n";
import { LocaleToggle } from "@/components/locale-toggle";
import "./settings-panel.css";
import {
  SettingsCard,
  SettingsGroupHead,
  SettingsEmptyRow,
  SettingsNotice,
  SettingsChoiceCards,
  SettingsStatus,
  SettingsRowMenu,
  SettingsScope,
  SettingsSegmented,
  SettingsSwitch,
} from "@/components/settings-card";
import {
  SETTINGS_BUTTON,
  SETTINGS_BUTTON_DANGER,
  SETTINGS_BUTTON_PRIMARY,
  SETTINGS_FIELD,
} from "@/components/settings-controls";
import { storageOperationMessage } from "@/lib/storage-operations";
import {
  usePrinterCardImagePreference,
  writePrinterCardImagePreference,
} from "@/lib/printer-card-display";
import { CHANGELOG, GITHUB_REPO, GITHUB_REPO_LABEL } from "@/lib/changelog";
import {
  readPreviewPreferences,
  writePreviewPreferences,
  type PreviewPreferences,
  type PreviewQuality,
  type MeshRendererPreference,
} from "@/lib/preview-preferences";
import {
  prepareBrowserExtensionSetup,
  discardBrowserExtensionSetup,
  type BrowserExtensionSetup,
} from "@/lib/browser-extension-setup";
import type {
  CollectionNodeRead,
  CollectionRole,
  PrinterRole,
  StorageCleanupStatus,
  StorageHealthRead,
  HealthResponse,
  TrashPurgeRead,
  VaultConfigRead,
  UserUpdate,
} from "@/types";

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
 * Resolve a `<select>` value back to the literal union it came from. The DOM hands
 * back the option's value as a plain string, so matching it against the option list
 * recovers the domain type without asserting. The fallback is only reachable if the
 * rendered `<option>`s ever drift from the list passed here.
 */
function selectedOption<T extends number | string>(
  options: readonly [T, ...T[]],
  value: number | string,
): T {
  return options.find((option) => option === value) ?? options[0];
}

const API_KEY_ACCESS = [
  "account",
  "library_read",
  "library_upload",
  "library_edit",
  "library_write",
] as const satisfies readonly ApiKeyAccess[];

function apiKeyAccessLabel(access: ApiKeyAccess): string {
  switch (access) {
    case "account":
      return uiText("Full account");
    case "library_read":
      return uiText("Read library");
    case "library_upload":
      return uiText("Read and upload");
    case "library_edit":
      return uiText("Read and edit");
    case "library_write":
      return uiText("Read, upload and edit");
  }
}

const COLLECTION_ROLES = ["view", "edit", "admin"] as const satisfies readonly CollectionRole[];
const PRINTER_ROLES = [
  "view",
  "print",
  "control",
  "admin",
] as const satisfies readonly PrinterRole[];
const PREVIEW_QUALITIES = [
  "performance",
  "balanced",
  "detail",
] as const satisfies readonly PreviewQuality[];
const MESH_RENDERERS = [
  "webgl",
  "auto",
  "webgpu",
] as const satisfies readonly MeshRendererPreference[];
/** Widths the vault offers; a legacy config value outside this list shows as "Custom". */
const MODEL_THUMBNAIL_WIDTHS = [320, 640, 1280] as const;
type ModelThumbnailWidth = (typeof MODEL_THUMBNAIL_WIDTHS)[number];
const THUMBNAIL_SUPERSAMPLES = [
  "1x",
  "1.5x",
  "2x",
] as const satisfies readonly ThumbnailSupersample[];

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
const BTN_ICON = buttonVariants({ variant: "outline", size: "icon-sm" });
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

interface RetentionDraft {
  text: string;
  base: EditingBase;
}

interface PricingDraft {
  rates: { [Rate in keyof PricingRates]: string };
  base: EditingBase;
}

function parsePricingRate(value: string, maximum: number): number | null {
  const rate = parseDecimalInput(value);
  return rate !== null && rate <= maximum ? rate : null;
}

function backupFileCount(count: number | null | undefined): string {
  return count == null ? "—" : uiText("counts.files", { count });
}

function parseTrashRetentionDays(value: string): number | null {
  if (!/^(?:-1|\d+)$/.test(value)) return null;
  const days = Number(value);
  return Number.isSafeInteger(days) ? days : null;
}
function previewModeLabel(mode: PreviewMode): string {
  return uiText(
    mode === "single"
      ? "One thumbnail"
      : mode === "oblique"
        ? "Angle views"
        : "Angle views + top and bottom",
  );
}
function preferenceLabel(intent: PreferenceIntent): string {
  switch (intent.kind) {
    case "multi-angle":
      return uiText("Multi-angle previews");
    case "recreate-embedded-covers":
      return uiText("Recreate embedded covers");
    case "auto-mark":
      return uiText("Auto-mark known good on successful print");
    case "currency":
      return uiText("Display currency");
    case "pricing":
      return uiText("Default pricing");
    case "thumbnail-width":
      return uiText("Model image quality");
    case "thumbnail-supersample":
      return uiText("Supersampling");
    case "backup-retention":
      return uiText("settings.backupRetentionTitle");
    case "trash-retention":
      return uiText("Trash retention");
  }
}
function parseBackupRetentionDays(value: string): number | null {
  if (!/^\d+$/.test(value)) return null;
  const days = Number(value);
  return days <= 365 ? days : null;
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

function shellQuote(value: string): string {
  return `'${value.replace(/'/g, "'\\''")}'`;
}

function storageHealthFrom(health: HealthResponse | null): StorageHealthRead | null {
  return health?.components?.storage ?? health?.storage ?? null;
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

const EMPTY_CREATE_USER = { username: "", email: "", password: "", confirmation: "" };

export function SettingsPanel() {
  useUiLocale();
  const { user } = useAuth();
  const [addingSamples, setAddingSamples] = useState(false);
  const { locale, t } = useI18n();
  const themeMode = useThemeMode();
  const [storageTab, setStorageTab] = useState<"location" | "usage" | "cache">("location");
  const [migrationOpen, setMigrationOpen] = useState(false);
  const [spoolmanActionHost, setSpoolmanActionHost] = useState<HTMLDivElement | null>(null);
  const router = useRouter();
  const searchParams = useSearchParams();
  const latestRelease = CHANGELOG[0];
  // `?section=` is the single source of truth for the open section, so it is read
  // during render; mirroring it into state needed an effect to re-sync on every
  // deep link, back button, and replace.
  const activeSection = settingsSection(searchParams.get("section"));
  const sectionMotion = useContentReveal<HTMLElement>(activeSection, { scroll: "self" });
  const trashPage = activeSection === "trash";
  const settingsTabsRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    const tabs = settingsTabsRef.current?.querySelector<HTMLElement>('[role="tablist"]');
    const selected = tabs?.querySelector<HTMLElement>('[data-active="true"]');
    if (tabs && selected) {
      tabs.scrollLeft = selected.offsetLeft - (tabs.clientWidth - selected.clientWidth) / 2;
    }
  }, [activeSection, user?.is_superuser]);
  const client = useQueryClient();
  const computeRead = useQuery({
    ...settingsComputeOptions(),
    enabled: !!user?.is_superuser && activeSection === "gpu",
  });
  const showHealth = !!user?.is_superuser && !trashPage;
  const healthRead = useQuery({ ...settingsHealthOptions(), enabled: showHealth });
  const releaseRead = useQuery({ ...settingsReleaseOptions(), enabled: showHealth });
  const health =
    user?.is_superuser && !(healthRead.isError && accessDenied(healthRead.error))
      ? (healthRead.data ?? null)
      : null;
  const releaseStatus =
    user?.is_superuser && !(releaseRead.isError && accessDenied(releaseRead.error))
      ? (releaseRead.data ?? null)
      : null;
  const releaseChecking = releaseRead.isFetching;
  // Vault totals refresh automatically when models change (model writes
  // invalidate queryKeys.vaultStats), so no manual refetch on this screen.
  const stats = useVaultStats(activeSection === "overview").data ?? null;
  const [exporting, setExporting] = useState<"json" | "csv" | null>(null);
  const [archiveBusy, setArchiveBusy] = useState<"export" | "import" | null>(null);
  const apiKeysQuery = useQuery({
    ...apiKeysOptions(user?.id ?? null),
    enabled: user !== null && (activeSection === "access" || activeSection === "imports"),
  });
  const usersQuery = useQuery({
    ...adminUsersOptions(user?.is_superuser ? user.id : null),
    enabled: !!user?.is_superuser && activeSection === "access",
  });
  const keyCommand = useApiKeyCommand();
  const userCommand = useAdminUserCommand();
  const keysDenied =
    apiKeysQuery.isError && [401, 403, 404].includes(parseApiError(apiKeysQuery.error).status);
  const usersDenied =
    usersQuery.isError && [401, 403, 404].includes(parseApiError(usersQuery.error).status);
  const apiKeys = user && !keysDenied ? (apiKeysQuery.data ?? []) : [];
  const users = user?.is_superuser && !usersDenied ? (usersQuery.data ?? []) : [];
  const usersBusy = userCommand.isPending
    ? userCommand.variables.kind === "create"
      ? "create"
      : userCommand.variables.id
    : null;
  const [createUserDraft, setCreateUserDraft] = useState(EMPTY_CREATE_USER);
  const [showNewUserPasswords, setShowNewUserPasswords] = useState(false);
  const createUserValidation = useFormValidation();
  const [deleteUserTarget, setDeleteUserTarget] = useState<number | null>(null);
  const [deleteUserError, setDeleteUserError] = useState<string | null>(null);
  const [createUserOpen, setCreateUserOpen] = useState(false);
  const [passwordTarget, setPasswordTarget] = useState<number | null>(null);
  const {
    username: newUsername,
    email: newUserEmail,
    password: newUserPassword,
    confirmation,
  } = createUserDraft;
  const passwordsMatch = newUserPassword === confirmation;
  const [passwordDrafts, setPasswordDrafts] = useState<Record<number, string>>({});
  const [grantAllCollections, setGrantAllCollections] = useState(false);
  const [allCollectionsConfirmOpen, setAllCollectionsConfirmOpen] = useState(false);
  const [includeDescendantsDraft, setIncludeDescendantsDraft] = useState<boolean | null>(null);
  const [accessCollection, setAccessCollection] = useState<CollectionNodeRead | null>(null);
  const [accessPickerOpen, setAccessPickerOpen] = useState(false);
  const [chosenAccessUserId, setAccessUserId] = useState<number | "">("");
  const accessUserId = users.some((row) => row.id === chosenAccessUserId && !row.is_superuser)
    ? chosenAccessUserId
    : "";
  const [accessRole, setAccessRole] = useState<CollectionRole>("view");
  const collectionCommand = useCollectionAccessCommand();
  const printerCommand = usePrinterAccessCommand();
  const accessBusy = collectionCommand.isPending
    ? collectionCommand.variables.kind !== "revoke"
      ? "save"
      : `${collectionCommand.variables.collectionId}:${collectionCommand.variables.targetUserId}`
    : null;
  const accessCollectionId = grantAllCollections ? null : (accessCollection?.id ?? null);
  const accessActorId = user?.is_superuser ? user.id : null;
  const collectionPermissionsQuery = useQuery({
    ...collectionAccessOptions(accessActorId, accessCollectionId),
    enabled: accessActorId !== null && accessCollectionId !== null && activeSection === "access",
  });
  const collectionPermissions =
    collectionPermissionsQuery.isError && accessDenied(collectionPermissionsQuery.error)
      ? []
      : (collectionPermissionsQuery.data ?? []);
  const selectedUserPermission = collectionPermissions.find((row) => row.user_id === accessUserId);
  const includeDescendants =
    includeDescendantsDraft ?? selectedUserPermission?.include_descendants ?? true;
  const canGrantCollectionAccess =
    !usersQuery.isError &&
    !usersQuery.isPending &&
    accessUserId !== "" &&
    accessBusy === null &&
    (grantAllCollections ||
      (accessCollection !== null &&
        !collectionPermissionsQuery.isPending &&
        !collectionPermissionsQuery.isError));
  const accessPrintersQuery = usePrinters({
    enabled: accessActorId !== null && activeSection === "access",
  });
  const accessPrinters =
    accessPrintersQuery.isError && accessDenied(accessPrintersQuery.error)
      ? []
      : (accessPrintersQuery.data ?? []);
  const [chosenPrinterAccessUserId, setPrinterAccessUserId] = useState<number | "">("");
  const printerAccessUserId = users.some(
    (row) => row.id === chosenPrinterAccessUserId && !row.is_superuser,
  )
    ? chosenPrinterAccessUserId
    : "";
  const [accessPrinterId, setAccessPrinterId] = useState<number | "">("");
  const [printerAccessRole, setPrinterAccessRole] = useState<PrinterRole>("view");
  const printerAccess = usePrinterAccess(
    accessActorId,
    accessPrinters,
    activeSection === "access" &&
      !!printerAccessUserId &&
      !usersQuery.isError &&
      !usersQuery.isPending &&
      !accessPrintersQuery.isError,
  );
  const printerPermissions = printerAccess.flatMap(({ query }) =>
    query.isError && accessDenied(query.error) ? [] : (query.data ?? []),
  );
  const selectedPrinterRead = printerAccess.find(
    ({ printer }) => printer.id === accessPrinterId,
  )?.query;
  const printerAccessBusy = printerCommand.isPending
    ? printerCommand.variables.kind === "grant"
      ? "save"
      : `${printerCommand.variables.printerId}:${printerCommand.variables.targetUserId}`
    : null;
  const [ownedReceipt, setOwnedReceipt] = useState<
    (ApiKeyReceipt & { handoff: BrowserExtensionSetup | null; extension: boolean }) | null
  >(null);
  const receipt =
    user &&
    !keysDenied &&
    ownedReceipt?.userId === user.id &&
    ownedReceipt.session === getSessionVersion()
      ? ownedReceipt
      : null;
  const newApiKey = receipt?.secret ?? null;
  const [keyName, setKeyName] = useState("Programmatic access");
  const [keyAccess, setKeyAccess] = useState<ApiKeyAccess>("account");
  const [keyExpiry, setKeyExpiry] = useState("");
  const keyBusy = keyCommand.isPending;
  const extensionSetupReady = receipt?.handoff !== null && receipt?.handoff !== undefined;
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
  function dismissReceipt() {
    if (receipt?.handoff) discardBrowserExtensionSetup(receipt.handoff);
    setOwnedReceipt(null);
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
  const [trashRetentionDraft, setTrashRetentionDraft] = useState<RetentionDraft | null>(null);
  const [pricingDraft, setPricingDraft] = useState<PricingDraft | null>(null);
  const remoteConfig = useVaultConfig({
    enabled:
      !!user?.is_superuser &&
      ["overview", "design", "previews", "backup", "trash", "pricing"].includes(activeSection),
    retry: false,
  });
  const configDenied =
    remoteConfig.isError && [401, 403, 404].includes(parseApiError(remoteConfig.error).status);
  const remoteConfigData = configDenied ? undefined : remoteConfig.data;
  const preferenceCommand = useSettingsPreferenceCommand();
  const preferenceIntent = preferenceCommand.intent;
  const preferenceReview = preferenceCommand.state;
  const pricingRates = pricingDraft?.rates ?? {
    margin_percent: String(remoteConfigData?.pricing_defaults?.margin_percent ?? 0),
    tax_percent: String(remoteConfigData?.pricing_defaults?.tax_percent ?? 0),
  };
  const margin = parsePricingRate(pricingRates.margin_percent, 99.99);
  const tax = parsePricingRate(pricingRates.tax_percent, 100);
  const parsedPricing =
    margin === null || tax === null ? null : { margin_percent: margin, tax_percent: tax };
  const marginInvalid = pricingRates.margin_percent !== "" && margin === null;
  const taxInvalid = pricingRates.tax_percent !== "" && tax === null;
  const pricingDisabled = !remoteConfigData || remoteConfig.isError || preferenceCommand.blocked;
  const selectedPreviewMode =
    preferenceIntent?.kind === "multi-angle"
      ? preferenceIntent.value
      : previewMode(remoteConfigData);
  const recreateEmbeddedCovers =
    preferenceIntent?.kind === "recreate-embedded-covers"
      ? preferenceIntent.value
      : (remoteConfigData?.prefer_rendered_3mf_preview ?? false);
  const autoMarkKnownGood =
    preferenceIntent?.kind === "auto-mark"
      ? preferenceIntent.value
      : (remoteConfigData?.auto_mark_known_good ?? false);
  const currency =
    preferenceIntent?.kind === "currency"
      ? preferenceIntent.value
      : (remoteConfigData?.currency ?? "");
  // Each reader falls back to its defaults when there is no `window`, so these are
  // safe as lazy initialisers on the server as well as in the browser.
  const [previewPreferences, setPreviewPreferences] = useState(readPreviewPreferences);
  const modelThumbnailWidth =
    preferenceIntent?.kind === "thumbnail-width"
      ? preferenceIntent.value
      : (remoteConfigData?.model_thumbnail_width ?? 640);
  const thumbnailSupersample =
    preferenceIntent?.kind === "thumbnail-supersample"
      ? preferenceIntent.value
      : remoteConfigData?.model_thumbnail_supersample;
  const [previewBusy, setPreviewBusy] = useState<"rebuild" | null>(null);
  const [purgeTarget, setPurgeTarget] = useState<TrashRow | null>(null);
  const [trashSelection, setTrashSelection] = useState<ReadonlySet<TrashRowKey>>(() => new Set());
  const [purgeSelectionOpen, setPurgeSelectionOpen] = useState(false);
  const [purgeExpiredOpen, setPurgeExpiredOpen] = useState(false);
  const trashRetentionText =
    trashRetentionDraft?.text ?? String(remoteConfigData?.trash_retention_days ?? 30);
  const parsedTrashRetentionDays = parseTrashRetentionDays(trashRetentionText);
  const trashRetentionDays =
    parsedTrashRetentionDays ?? remoteConfigData?.trash_retention_days ?? 30;
  const trashStorageTier = remoteConfigData?.storage_tier ?? "unguarded";
  const trashOperations = remoteConfigData?.storage_operations;
  const trashRetentionBusy =
    preferenceReview.phase === "saving" && preferenceReview.intent.kind === "trash-retention";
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
  const [backupRetentionDraft, setBackupRetentionDays] = useState<RetentionDraft | null>(null);
  const backupRetentionDays =
    backupRetentionDraft?.text ?? String(remoteConfigData?.backup_retention_days ?? 30);
  const parsedBackupRetentionDays = parseBackupRetentionDays(backupRetentionDays);
  const backupRetentionBusy =
    preferenceReview.phase === "saving" && preferenceReview.intent.kind === "backup-retention";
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
  const backupPolicy = useBackupPolicyDraft(remoteConfigData);
  const automaticBackupsEnabled = backupPolicy.values?.automatic_backups_enabled ?? false;
  const automaticBackupTimeUtc = backupPolicy.values?.automatic_backup_time_utc ?? "02:00";
  const manualLocalBackupEnabled = backupPolicy.values?.manual_local_backup_enabled ?? true;
  const automaticLocalBackupEnabled = backupPolicy.values?.automatic_local_backup_enabled ?? true;
  const [backupPolicyBusy, setBackupPolicyBusy] = useState(false);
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
  const [metadataPrefs, setMetadataPrefs] = useState(readMetadataPreferences);
  const [cardMetrics, setCardMetrics] = useState(readCardMetrics);
  const showPrinterCardImage = usePrinterCardImagePreference();
  const [printerImageWarningOpen, setPrinterImageWarningOpen] = useState(false);
  const [restartConfirmOpen, setRestartConfirmOpen] = useState(false);
  const [restartBusy, setRestartBusy] = useState(false);
  useEffect(() => {
    accountLive.current = true;
    const release = onAuthChange(() => {
      setCreateUserDraft(EMPTY_CREATE_USER);
      setShowNewUserPasswords(false);
      setDeleteUserTarget(null);
      setDeleteUserError(null);
      setCreateUserOpen(false);
      setPasswordDrafts({});
      setPasswordTarget(null);
      setStorageTab("location");
      setMigrationOpen(false);
      setOwnedReceipt(null);
      setAccessCollection(null);
      setGrantAllCollections(false);
      setAllCollectionsConfirmOpen(false);
      setIncludeDescendantsDraft(null);
      setAccessPickerOpen(false);
      setAccessUserId("");
      setAccessRole("view");
      setPrinterAccessUserId("");
      setAccessPrinterId("");
      setPrinterAccessRole("view");
      setRestoreTarget(null);
      setDeleteBackupTarget(null);
      setAdoptTarget(null);
      setAdoptS3Target(null);
      setAdoptRemoteTarget(null);
      setBackupRetentionDays(null);
      setTrashRetentionDraft(null);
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
    const query = params.toString();
    router.replace(query ? `/settings?${query}` : "/settings");
  }

  const storageHealth = storageHealthFrom(health);

  async function checkForUpdates(refresh = false) {
    if (!user?.is_superuser || releaseRead.isFetching) return;
    const session = getSessionVersion();
    await client.cancelQueries({ queryKey: settingsSystemKeys.release, exact: true });
    if (!accountCurrent(session)) return;
    try {
      await client.fetchQuery({ ...settingsReleaseOptions(refresh), staleTime: 0 });
    } catch (error) {
      if (accountCurrent(session)) toast.error(error);
    }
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

  function settlePreferenceDraft(intent: PreferenceIntent, receipt: VaultConfigRead) {
    if (intent.kind === "pricing") setPricingDraft(null);
    if (intent.kind !== "backup-retention" && intent.kind !== "trash-retention") return;
    const setter =
      intent.kind === "backup-retention" ? setBackupRetentionDays : setTrashRetentionDraft;
    setter((current) =>
      !current || current.text === intent.draft
        ? null
        : { ...current, base: captureEditingBase(receipt) },
    );
  }
  function adoptPreference() {
    const intent = preferenceCommand.intent;
    if (intent?.kind === "backup-retention") setBackupRetentionDays(null);
    if (intent?.kind === "trash-retention") setTrashRetentionDraft(null);
    if (intent?.kind === "pricing") setPricingDraft(null);
    preferenceCommand.adopt();
  }
  async function recoverPreference(action: "review" | "retry") {
    const session = getSessionVersion();
    try {
      if (action === "review") await preferenceCommand.review();
      else {
        let intent = preferenceCommand.intent;
        if (!intent) return;
        if (intent.kind === "backup-retention") {
          if (parsedBackupRetentionDays === null) return;
          intent = {
            kind: "backup-retention",
            value: parsedBackupRetentionDays,
            draft: backupRetentionDays,
          };
        } else if (intent.kind === "trash-retention") {
          if (parsedTrashRetentionDays === null) return;
          intent = {
            kind: "trash-retention",
            value: parsedTrashRetentionDays,
            draft: trashRetentionText,
          };
        }
        const receipt = await preferenceCommand.retry(intent);
        if (accountCurrent(session)) settlePreferenceDraft(intent, receipt);
      }
    } catch (error) {
      if (accountCurrent(session)) toast.error(error);
    }
  }
  async function saveAutoMarkKnownGood(next: boolean) {
    if (
      !user?.is_superuser ||
      !remoteConfigData ||
      remoteConfig.isError ||
      backupPolicy.isPending ||
      preferenceCommand.blocked
    )
      return;
    const session = getSessionVersion();
    try {
      await preferenceCommand.run({ kind: "auto-mark", value: next }, remoteConfigData);
      if (accountCurrent(session))
        toast.success(
          next ? uiText("Auto-mark known good enabled.") : uiText("Auto-mark known good disabled."),
        );
    } catch (error) {
      if (accountCurrent(session)) toast.error(error);
    }
  }
  async function saveCurrency(next: string) {
    if (
      !user?.is_superuser ||
      !remoteConfigData ||
      remoteConfig.isError ||
      backupPolicy.isPending ||
      preferenceCommand.blocked
    )
      return;
    const session = getSessionVersion();
    try {
      await preferenceCommand.run({ kind: "currency", value: next }, remoteConfigData);
      if (accountCurrent(session))
        toast.success(uiText("Currency set to {value1}.", { value1: next }));
    } catch (error) {
      if (accountCurrent(session)) toast.error(error);
    }
  }

  function updatePricingDraft(rate: keyof PricingRates, value: string) {
    if (!remoteConfigData) return;
    setPricingDraft((previous) => ({
      rates: { ...(previous?.rates ?? pricingRates), [rate]: value },
      base: previous?.base ?? captureEditingBase(remoteConfigData),
    }));
  }

  async function savePricingDefaults() {
    if (!pricingDraft || !parsedPricing || pricingDisabled) return;
    const session = getSessionVersion();
    try {
      const intent = { kind: "pricing", value: parsedPricing } as const;
      const receipt = await preferenceCommand.run(intent, pricingDraft.base);
      if (accountCurrent(session)) {
        settlePreferenceDraft(intent, receipt);
        toast.success(uiText("Default pricing saved."));
      }
    } catch (error) {
      if (accountCurrent(session)) toast.error(error);
    }
  }
  function savePreviewPreference(patch: Partial<PreviewPreferences>) {
    const next = { ...previewPreferences, ...patch };
    setPreviewPreferences(next);
    writePreviewPreferences(next);
    toast.success(uiText("Preview settings saved for this browser."));
  }

  async function saveModelThumbnailWidth(next: ModelThumbnailWidth) {
    if (
      !user?.is_superuser ||
      !remoteConfigData ||
      remoteConfig.isError ||
      backupPolicy.isPending ||
      preferenceCommand.blocked
    )
      return;
    const session = getSessionVersion();
    try {
      await preferenceCommand.run({ kind: "thumbnail-width", value: next }, remoteConfigData);
      if (accountCurrent(session))
        toast.success(uiText("Model image quality updated for new previews."));
    } catch (error) {
      if (accountCurrent(session)) toast.error(error);
    }
  }
  async function saveThumbnailSupersample(next: ThumbnailSupersample) {
    if (
      !user?.is_superuser ||
      !remoteConfigData ||
      remoteConfig.isError ||
      backupPolicy.isPending ||
      preferenceCommand.blocked
    )
      return;
    const session = getSessionVersion();
    try {
      await preferenceCommand.run({ kind: "thumbnail-supersample", value: next }, remoteConfigData);
      if (accountCurrent(session)) toast.success(uiText("Supersampling updated for new previews."));
    } catch (error) {
      if (accountCurrent(session)) toast.error(error);
    }
  }
  async function saveMultiAnglePreviews(next: PreviewMode) {
    if (
      !user?.is_superuser ||
      !remoteConfigData ||
      remoteConfig.isError ||
      backupPolicy.isPending ||
      preferenceCommand.blocked
    )
      return;
    const session = getSessionVersion();
    try {
      await preferenceCommand.run({ kind: "multi-angle", value: next }, remoteConfigData);
      if (accountCurrent(session)) toast.success(uiText("Multi-angle preview setting saved."));
    } catch (error) {
      if (accountCurrent(session)) toast.error(error);
    }
  }
  async function saveEmbeddedCoverPreference(value: boolean) {
    if (
      !user?.is_superuser ||
      !remoteConfigData ||
      remoteConfig.isError ||
      previewBusy !== null ||
      backupPolicy.isPending ||
      preferenceCommand.blocked
    )
      return;
    const session = getSessionVersion();
    try {
      await preferenceCommand.run({ kind: "recreate-embedded-covers", value }, remoteConfigData);
      if (accountCurrent(session)) toast.success(uiText("Embedded cover setting saved."));
    } catch (error) {
      if (accountCurrent(session)) toast.error(error);
    }
  }
  async function recreateModelImages() {
    setPreviewBusy("rebuild");
    try {
      // Every current preview stays visible until its replacement is ready.
      // Mark views first so each cover pass can render them from the same mesh load.
      if (selectedPreviewMode !== "single") await regenerateDerivatives("previews", "all");
      await regenerateDerivatives("thumbnail", "all");
      toast.success(uiText("Model preview recreation queued. Follow it in Background work."));
    } catch (e) {
      toast.error(e);
    } finally {
      setPreviewBusy(null);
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

  async function saveBackupRetention() {
    if (
      parsedBackupRetentionDays === null ||
      !remoteConfigData ||
      backupConfigUnavailable ||
      backupPolicy.isPending ||
      preferenceCommand.blocked
    )
      return;
    const session = getSessionVersion();
    const intent: PreferenceIntent = {
      kind: "backup-retention",
      value: parsedBackupRetentionDays,
      draft: backupRetentionDays,
    };
    try {
      const receipt = await preferenceCommand.run(
        intent,
        backupRetentionDraft?.base ?? captureEditingBase(remoteConfigData),
      );
      if (!accountCurrent(session)) return;
      settlePreferenceDraft(intent, receipt);
      toast.success(t("settings.backupRetentionSaved"));
    } catch (error) {
      if (accountCurrent(session)) toast.error(error);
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
    setRestoringBackup(true);
    try {
      const receipt = await backupCommand.run({ kind: "restore", session, target: restoreTarget });
      if (!accountCurrent(session)) return;
      if (receipt.kind !== "restored") throw new Error("Expected a restored backup receipt");
      toast.success(
        uiText("settings.backupRestoredFiles", { count: receipt.result.restored_files }),
      );
      setRestoreTarget(null);
      window.setTimeout(() => {
        if (accountCurrent(session)) window.location.reload();
      }, 800);
    } catch (error) {
      if (accountCurrent(session)) toast.error(error);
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

  async function issueApiKey(extension: boolean) {
    if (!user || keyBusy || receipt || apiKeysQuery.isError || apiKeysQuery.isPending) return;
    const session = getSessionVersion();
    const username = user.username;
    let handoffPrepared = false;
    try {
      const options: ApiKeyOptions = {};
      if (!extension && keyAccess !== "account") options.access = keyAccess;
      if (!extension && keyExpiry) options.expires_at = new Date(keyExpiry).toISOString();
      await keyCommand.mutateAsync({
        kind: "create",
        userId: user.id,
        session,
        name: extension ? "Browser extension" : keyName.trim() || "Programmatic access",
        options,
        receiveReceipt: (result) => {
          if (!accountCurrent(session)) return;
          setOwnedReceipt({ ...result, handoff: null, extension });
          if (extension) {
            try {
              const handoff = prepareBrowserExtensionSetup(
                window.location.origin,
                username,
                result.secret,
              );
              handoffPrepared = true;
              setOwnedReceipt({ ...result, handoff, extension });
            } catch {
              toast.error(t("settings.accountHandoffFailed"));
            }
          }
        },
      });
      if (!accountCurrent(session)) return;
      toast.success(
        handoffPrepared
          ? uiText("Extension setup prepared. Open the browser extension on this tab.")
          : uiText("API key created. Copy it now; it will not be shown again."),
      );
    } catch (error) {
      if (accountCurrent(session)) toast.error(error);
    }
  }
  function generateApiKey() {
    return issueApiKey(false);
  }
  function setupBrowserExtension() {
    return issueApiKey(true);
  }
  const [revokeKeyId, setRevokeKeyId] = useState<number | null>(null);
  async function deleteApiKey(id: number) {
    if (!user || keyBusy || apiKeysQuery.isError || apiKeysQuery.isPending) return;
    const session = getSessionVersion();
    try {
      await keyCommand.mutateAsync({ kind: "revoke", id, userId: user.id, session });
      if (!accountCurrent(session)) return;
      if (receipt?.keyId === id) dismissReceipt();
      toast.success(uiText("API key revoked."));
    } catch (error) {
      if (accountCurrent(session)) toast.error(error);
    }
  }

  async function copyApiKey() {
    if (!newApiKey) return;
    const session = getSessionVersion();
    try {
      await copyText(newApiKey);
      if (accountCurrent(session)) toast.success(uiText("API key copied."));
    } catch {
      if (accountCurrent(session))
        toast.error(uiText("Copy failed. Select the text and copy it manually."));
    }
  }

  async function copyOrcaCommand() {
    if (!newApiKey || !user) return;
    const baseUrl = window.location.origin;
    const command = [
      "/usr/bin/python3",
      "/path/to/printstash_orca_push.py",
      "--url",
      shellQuote(baseUrl),
      "--username",
      shellQuote(user.username),
      "--api-key",
      shellQuote(newApiKey),
    ].join(" ");
    const session = getSessionVersion();
    try {
      await copyText(command);
      if (accountCurrent(session)) toast.success(uiText("OrcaSlicer command copied."));
    } catch {
      if (accountCurrent(session))
        toast.error(uiText("Copy failed. Select the text and copy it manually."));
    }
  }

  async function saveCollectionAccess() {
    if (!user?.is_superuser || !canGrantCollectionAccess) return;
    const session = getSessionVersion();
    const grant = { actorId: user.id, session, targetUserId: accessUserId, role: accessRole };
    try {
      if (grantAllCollections) {
        await collectionCommand.mutateAsync({ ...grant, kind: "grant-all" });
        if (accountCurrent(session)) {
          setAllCollectionsConfirmOpen(false);
          toast.success(uiText("Access granted to all collections."));
        }
      } else if (accessCollection !== null) {
        await collectionCommand.mutateAsync({
          ...grant,
          kind: "grant",
          collectionId: accessCollection.id,
          includeDescendants,
        });
        if (accountCurrent(session)) toast.success(uiText("Collection access saved."));
      }
    } catch (error) {
      if (accountCurrent(session)) toast.error(error);
    }
  }
  async function removeCollectionAccess(collectionId: number, targetUserId: number) {
    if (
      !user?.is_superuser ||
      usersQuery.isError ||
      usersQuery.isPending ||
      collectionPermissionsQuery.isError ||
      collectionPermissionsQuery.isPending ||
      accessBusy !== null
    )
      return;
    const session = getSessionVersion();
    try {
      await collectionCommand.mutateAsync({
        kind: "revoke",
        actorId: user.id,
        session,
        collectionId,
        targetUserId,
      });
      if (accountCurrent(session)) toast.success(uiText("Collection access removed."));
    } catch (error) {
      if (accountCurrent(session)) toast.error(error);
    }
  }
  async function savePrinterAccess() {
    if (
      !user?.is_superuser ||
      usersQuery.isError ||
      usersQuery.isPending ||
      accessPrintersQuery.isError ||
      selectedPrinterRead?.isError ||
      !selectedPrinterRead?.isSuccess ||
      printerAccessBusy !== null ||
      !printerAccessUserId ||
      !accessPrinterId
    )
      return;
    const session = getSessionVersion();
    try {
      await printerCommand.mutateAsync({
        kind: "grant",
        actorId: user.id,
        session,
        printerId: accessPrinterId,
        targetUserId: printerAccessUserId,
        role: printerAccessRole,
      });
      if (accountCurrent(session)) toast.success(uiText("Printer access saved."));
    } catch (error) {
      if (accountCurrent(session)) toast.error(error);
    }
  }
  async function removePrinterAccess(printerId: number, targetUserId: number) {
    const read = printerAccess.find(({ printer }) => printer.id === printerId)?.query;
    if (
      !user?.is_superuser ||
      usersQuery.isError ||
      usersQuery.isPending ||
      accessPrintersQuery.isError ||
      read?.isError ||
      !read?.isSuccess ||
      printerAccessBusy !== null
    )
      return;
    const session = getSessionVersion();
    try {
      await printerCommand.mutateAsync({
        kind: "revoke",
        actorId: user.id,
        session,
        printerId,
        targetUserId,
      });
      if (accountCurrent(session)) toast.success(uiText("Printer access removed."));
    } catch (error) {
      if (accountCurrent(session)) toast.error(error);
    }
  }
  async function createUser() {
    if (!user?.is_superuser || usersBusy !== null || usersQuery.isError || usersQuery.isPending)
      return;
    const captured = createUserDraft;
    const username = captured.username.trim();
    const password = captured.password;
    if (username.length < 3 || password.length < 8 || password !== captured.confirmation) return;
    const session = getSessionVersion();
    try {
      await userCommand.mutateAsync({
        kind: "create",
        userId: user.id,
        session,
        payload: { username, password, email: captured.email.trim() || null },
      });
      if (!accountCurrent(session)) return;
      setCreateUserDraft((current) => (current === captured ? EMPTY_CREATE_USER : current));
      setCreateUserOpen(false);
      setShowNewUserPasswords(false);
      toast.success(uiText("User created."));
    } catch (error) {
      if (accountCurrent(session)) toast.error(error);
    }
  }
  async function patchUser(id: number, payload: UserUpdate) {
    if (!user?.is_superuser || usersBusy !== null || usersQuery.isError || usersQuery.isPending)
      return;
    const session = getSessionVersion();
    try {
      await userCommand.mutateAsync({ kind: "update", id, payload, userId: user.id, session });
      if (accountCurrent(session)) toast.success(uiText("User updated."));
    } catch (error) {
      if (accountCurrent(session)) toast.error(error);
    }
  }
  async function resetUserPassword(id: number) {
    if (!user?.is_superuser || usersBusy !== null || usersQuery.isError || usersQuery.isPending)
      return;
    const captured = passwordDrafts[id];
    const password = captured?.trim();
    if (!password || password.length < 8) return;
    const session = getSessionVersion();
    try {
      await userCommand.mutateAsync({ kind: "password", id, password, userId: user.id, session });
      if (!accountCurrent(session)) return;
      setPasswordDrafts((current) =>
        current[id] === captured ? { ...current, [id]: "" } : current,
      );
      setPasswordTarget(null);
      toast.success(uiText("Password reset."));
    } catch (error) {
      if (accountCurrent(session)) toast.error(error);
    }
  }
  async function deactivateUser(id: number) {
    if (!user?.is_superuser || usersBusy !== null || usersQuery.isError || usersQuery.isPending)
      return;
    const session = getSessionVersion();
    try {
      await userCommand.mutateAsync({ kind: "deactivate", id, userId: user.id, session });
      if (accountCurrent(session)) toast.success(uiText("User deactivated."));
    } catch (error) {
      if (accountCurrent(session)) toast.error(error);
    }
  }

  async function deleteUser(id: number) {
    if (!user?.is_superuser || id === user.id || usersBusy !== null || !usersQuery.isSuccess)
      return;
    setDeleteUserError(null);
    const session = getSessionVersion();
    try {
      await userCommand.mutateAsync({ kind: "remove", id, userId: user.id, session });
      if (!accountCurrent(session)) return;
      setDeleteUserTarget(null);
      toast.success(uiText("User deleted."));
    } catch (error) {
      if (accountCurrent(session)) setDeleteUserError(userMessage(error));
    }
  }

  function closeCreateUser() {
    if (usersBusy === "create") return;
    setCreateUserOpen(false);
    setShowNewUserPasswords(false);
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

  function updateMetadataPreference(field: keyof MetadataPreferences, visible: boolean) {
    const next = { ...metadataPrefs, [field]: visible };
    setMetadataPrefs(next);
    writeMetadataPreferences(next);
  }

  function resetMetadataPreferences() {
    setMetadataPrefs(DEFAULT_METADATA_PREFERENCES);
    writeMetadataPreferences(DEFAULT_METADATA_PREFERENCES);
    toast.success(uiText("Metadata display reset."));
  }

  function setAllMetadataPreferences(visible: boolean) {
    const next: MetadataPreferences = { ...metadataPrefs };
    for (const field of METADATA_FIELDS) next[field.id] = visible;
    setMetadataPrefs(next);
    writeMetadataPreferences(next);
  }

  function updateCardMetric(slot: 0 | 1 | 2, id: CardMetricId) {
    const next = cardMetricsInDisplayOrder(cardMetrics);
    next[slot] = id;
    setCardMetrics(next);
    writeCardMetrics(next);
    // Notify other components in this tab. Carry newValue: a storage-sync
    // listener (e.g. dev tools) treats a null newValue as a deletion and would
    // wipe the key we just wrote.
    window.dispatchEvent(
      new StorageEvent("storage", {
        key: "printstash.card.metrics",
        newValue: JSON.stringify(next),
      }),
    );
  }

  function resetCardMetrics() {
    setCardMetrics(DEFAULT_CARD_METRICS);
    writeCardMetrics(DEFAULT_CARD_METRICS);
    window.dispatchEvent(
      new StorageEvent("storage", {
        key: "printstash.card.metrics",
        newValue: JSON.stringify(DEFAULT_CARD_METRICS),
      }),
    );
    toast.success(uiText("Card metrics reset."));
  }

  function updatePrinterCardImagePreference(next: boolean) {
    writePrinterCardImagePreference(next);
    toast.success(
      next ? uiText("Printer card images enabled.") : uiText("Printer card images hidden."),
    );
  }

  async function saveTrashRetention() {
    if (
      !user?.is_superuser ||
      !remoteConfigData ||
      remoteConfig.isError ||
      parsedTrashRetentionDays === null ||
      preferenceCommand.blocked ||
      backupPolicy.isPending
    )
      return;
    const session = getSessionVersion();
    const intent: PreferenceIntent = {
      kind: "trash-retention",
      value: parsedTrashRetentionDays,
      draft: trashRetentionText,
    };
    try {
      const receipt = await preferenceCommand.run(
        intent,
        trashRetentionDraft?.base ?? captureEditingBase(remoteConfigData),
      );
      if (!accountCurrent(session)) return;
      settlePreferenceDraft(intent, receipt);
      toast.success(uiText("Trash retention updated."));
    } catch (error) {
      if (accountCurrent(session)) toast.error(error);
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

  const nonSuperUsers = users.filter((row) => !row.is_superuser);
  const activeAccessUser = accessUserId
    ? users.find((row) => row.id === Number(accessUserId))
    : null;
  const selectedUserPermissions = accessUserId
    ? collectionPermissions.filter((row) => row.user_id === Number(accessUserId))
    : [];
  const selectedPrinterPermissions = printerAccessUserId
    ? printerPermissions.filter((row) => row.user_id === Number(printerAccessUserId))
    : [];
  const printerById = new Map(accessPrinters.map((row) => [row.id, row]));
  const activePrinterAccessUser = printerAccessUserId
    ? users.find((row) => row.id === Number(printerAccessUserId))
    : null;

  const reviewExpiredButton = (
    <Button
      type="button"
      variant="outline"
      size="sm"
      onClick={() => setPurgeExpiredOpen(true)}
      disabled={
        !user?.is_superuser ||
        trashBusy === "gc" ||
        trashRetentionBusy ||
        parsedTrashRetentionDays === null ||
        trashRetentionDays < 0 ||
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

  const saveTrashRetentionDisabled =
    !user?.is_superuser ||
    !remoteConfigData ||
    remoteConfig.isError ||
    preferenceCommand.blocked ||
    backupPolicy.isPending ||
    parsedTrashRetentionDays === null;

  // On the Trash page the retention is one line above the list: with a long
  // list, a policy card below it is out of sight exactly when it matters.
  const trashRetentionBar =
    activeSection === "trash" ? (
      <form
        aria-label={uiText("Trash retention")}
        className="flex flex-wrap items-center gap-x-3 gap-y-2 rounded-lg border border-border bg-card px-4 py-3.5 text-sm sm:px-5"
        onSubmit={(event) => {
          event.preventDefault();
          if (!saveTrashRetentionDisabled) saveTrashRetention();
        }}
      >
        <span className="grid size-8 shrink-0 place-items-center rounded-md bg-foreground/10 text-muted-foreground">
          <Trash2 className="size-4" aria-hidden />
        </span>
        <label htmlFor="trash-retention-days" className="font-medium text-foreground">
          {uiText("Keep deleted items for")}
        </label>
        <input
          id="trash-retention-days"
          type="number"
          min={-1}
          inputMode="numeric"
          aria-describedby={
            parsedTrashRetentionDays === null
              ? "trash-retention-hint trash-retention-error"
              : "trash-retention-hint"
          }
          aria-invalid={parsedTrashRetentionDays === null}
          value={trashRetentionText}
          onChange={(event) => {
            const text = event.target.value;
            if (remoteConfigData)
              setTrashRetentionDraft((previous) => ({
                text,
                base: previous?.base ?? captureEditingBase(remoteConfigData),
              }));
          }}
          disabled={
            !user?.is_superuser || !remoteConfigData || remoteConfig.isError || trashRetentionBusy
          }
          className={cn(INPUT, "w-20 rounded-md font-mono")}
        />
        <span className="text-foreground">{uiText("days")}</span>
        <span id="trash-retention-hint" className="text-xs text-muted-foreground">
          {uiText(
            "Items become eligible for cleanup after this many days. Use -1 to keep them indefinitely.",
          )}
        </span>
        {parsedTrashRetentionDays === null && (
          <span id="trash-retention-error" role="alert" className="w-full text-xs text-destructive">
            {uiText("Enter a whole number of days, or -1 to keep items indefinitely.")}
          </span>
        )}
        <span className="ml-auto flex gap-2">
          {trashRetentionDraft !== null && (
            <button
              type="button"
              className={BTN_SECONDARY}
              disabled={trashRetentionBusy}
              onClick={() => setTrashRetentionDraft(null)}
            >
              {uiText("Cancel")}
            </button>
          )}
          <button
            type="submit"
            disabled={saveTrashRetentionDisabled || trashRetentionDraft === null}
            className={BTN_PRIMARY}
          >
            {trashRetentionBusy ? (
              uiText("Saving")
            ) : (
              <>
                <Save className="size-3.5" aria-hidden="true" />
                {uiText("Save retention")}
              </>
            )}
          </button>
        </span>
      </form>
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
      <div className="settings-frame">
        <ConfirmModal
          open={revokeKeyId !== null}
          onClose={() => setRevokeKeyId(null)}
          onConfirm={() => {
            const id = revokeKeyId;
            setRevokeKeyId(null);
            if (id !== null) void deleteApiKey(id);
          }}
          title={uiText("Revoke this API key?")}
          description={uiText(
            "Anything using this key stops working immediately. This cannot be undone.",
          )}
          confirmLabel={uiText("Revoke API key")}
        />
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
        <ConfirmModal
          open={printerImageWarningOpen}
          variant="default"
          onClose={() => setPrinterImageWarningOpen(false)}
          onConfirm={() => {
            updatePrinterCardImagePreference(true);
            setPrinterImageWarningOpen(false);
          }}
          title={uiText("Download third-party printer images?")}
          description={uiText(
            "Printer artwork will load from OrcaSlicer's GitHub repository. Images may be copyrighted or trademarked by their creators or printer manufacturers and remain subject to their original licenses. PrintStash does not own or redistribute them. Continue only if this use is permitted where you live.",
          )}
          confirmLabel={uiText("Download & enable")}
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
          <div ref={settingsTabsRef} className="border-b border-border pb-3 lg:hidden">
            <TabBar
              tabs={visibleSettingsSections.map((section) => {
                const Icon = section.icon;
                return {
                  key: section.id,
                  label: (
                    <>
                      <Icon className="h-4 w-4" />
                      {t(section.labelKey)}
                    </>
                  ),
                };
              })}
              active={activeSection}
              onChange={changeSection}
              className="gap-1 overflow-x-auto"
              tabClassName="inline-flex shrink-0 items-center gap-2 whitespace-nowrap rounded-md px-3 py-2 text-sm font-medium text-muted-foreground transition-[color,background-color,transform] duration-press active:scale-[0.99] hover:bg-popover-hover hover:text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-inset"
              activeTabClassName="bg-accent text-accent-foreground"
              showIndicator={false}
            />
          </div>
        )}

        <div
          className={
            trashPage
              ? "settings-layout settings-layout-single flex flex-col"
              : "settings-layout flex flex-col lg:grid lg:grid-cols-[14.5rem_minmax(0,1fr)] lg:grid-rows-[minmax(0,1fr)] lg:gap-8 xl:grid-cols-[14.5rem_minmax(0,1fr)_10.5rem]"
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
            {user?.is_superuser &&
              !configDenied &&
              preferenceReview.phase !== "idle" &&
              preferenceReview.phase !== "saving" && (
                <div
                  role="alert"
                  className="mb-6 space-y-3 rounded-lg border border-border p-4 text-sm"
                >
                  <p>
                    {uiText(
                      preferenceReview.problem === "conflict"
                        ? "library.editConflict"
                        : "library.saveUnconfirmed",
                    )}
                  </p>
                  <p>{preferenceLabel(preferenceReview.intent)}</p>
                  <Button
                    size="sm"
                    variant="outline"
                    disabled={preferenceReview.phase === "loading"}
                    onClick={() => void recoverPreference("review")}
                  >
                    {uiText("library.reviewLatest")}
                  </Button>
                  {preferenceReview.phase === "ready" && (
                    <section aria-label={uiText("library.latestVersion")} className="space-y-3">
                      <h3 className="font-semibold">{uiText("library.latestVersion")}</h3>
                      <p>
                        {preferenceReview.intent.kind === "multi-angle"
                          ? previewModeLabel(previewMode(preferenceReview.snapshot))
                          : String(
                              savedPreference(preferenceReview.snapshot, preferenceReview.intent),
                            )}
                      </p>
                      <div className="flex flex-wrap gap-2">
                        <Button
                          size="sm"
                          variant="outline"
                          disabled={remoteConfig.isError}
                          onClick={adoptPreference}
                        >
                          {uiText("library.useLatest")}
                        </Button>
                        <Button
                          size="sm"
                          disabled={
                            remoteConfig.isError ||
                            (preferenceReview.intent.kind === "backup-retention" &&
                              parsedBackupRetentionDays === null) ||
                            (preferenceReview.intent.kind === "trash-retention" &&
                              parsedTrashRetentionDays === null)
                          }
                          onClick={() => void recoverPreference("retry")}
                        >
                          {uiText("library.retryDraft")}
                        </Button>
                      </div>
                    </section>
                  )}
                </div>
              )}

            {showHealth && healthRead.isError && (
              <ErrorState
                message={uiText("settings.healthLoadFailed")}
                retryLabel={uiText("Retry health check")}
                onRetry={() => void healthRead.refetch()}
              />
            )}
            {showHealth && releaseRead.isError && (
              <ErrorState
                message={uiText("settings.releaseLoadFailed")}
                retryLabel={uiText("Retry update check")}
                onRetry={() => void checkForUpdates(true)}
              />
            )}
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
                  <div className="grid grid-cols-2 gap-y-4 rounded-lg border border-border bg-card p-4 sm:p-5 lg:grid-cols-4">
                    {kpiItems.map((item) => (
                      <div
                        key={item.label}
                        className="min-w-0 border-l border-border px-4 first:border-l-0 first:pl-0 max-lg:odd:border-l-0 max-lg:odd:pl-0"
                      >
                        <p className="flex items-center justify-between gap-2 text-xs font-medium text-muted-foreground">
                          {item.label}
                          <item.icon className="h-3.5 w-3.5 shrink-0" aria-hidden />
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

            {activeSection === "access" && (
              <div className="settings-grouped">
                {user?.is_superuser && (
                  <SettingsCard
                    title={uiText("Users")}
                    description={uiText("Manage accounts, administrator access, and passwords.")}
                    action={
                      <Button
                        size="sm"
                        onClick={() => setCreateUserOpen(true)}
                        disabled={usersQuery.isError}
                      >
                        {t("Create user")}
                      </Button>
                    }
                  >
                    <div className="space-y-4 py-4">
                      <Modal
                        open={createUserOpen}
                        onClose={closeCreateUser}
                        title={t("Create user")}
                        description={uiText(
                          "Choose the credentials this person will use to sign in.",
                        )}
                        className="settings-dialog sm:max-w-md"
                        footer={
                          <>
                            <Button
                              variant="outline"
                              onClick={closeCreateUser}
                              disabled={usersBusy === "create"}
                            >
                              {t("Cancel")}
                            </Button>
                            <Button
                              type="submit"
                              form="create-user-form"
                              loading={usersBusy === "create"}
                              disabled={usersBusy !== null || !usersQuery.isSuccess}
                            >
                              {uiText("Create")}
                            </Button>
                          </>
                        }
                      >
                        <form
                          id="create-user-form"
                          className="grid gap-4"
                          {...createUserValidation.formProps}
                          onSubmit={(event) =>
                            createUserValidation.handle(event, () => {
                              event.preventDefault();
                              void createUser();
                            })
                          }
                        >
                          <FieldErrors errors={createUserValidation.errors}>
                            <FormField htmlFor="new-user-username" label={uiText("Username")}>
                              <Input
                                id="new-user-username"
                                value={newUsername}
                                onChange={(event) =>
                                  setCreateUserDraft((current) => ({
                                    ...current,
                                    username: event.target.value,
                                  }))
                                }
                                minLength={3}
                                maxLength={128}
                                autoComplete="off"
                                required
                              />
                            </FormField>
                            <FormField htmlFor="new-user-email" label={uiText("Email")} optional>
                              <Input
                                id="new-user-email"
                                value={newUserEmail}
                                onChange={(event) =>
                                  setCreateUserDraft((current) => ({
                                    ...current,
                                    email: event.target.value,
                                  }))
                                }
                                type="email"
                                maxLength={255}
                                autoComplete="off"
                              />
                            </FormField>
                            <FormField
                              htmlFor="new-user-password"
                              label={uiText("Initial password")}
                              hint={uiText("Initial password: at least 8 characters.")}
                              hintId="new-user-password-help"
                            >
                              <div className="relative">
                                <Input
                                  id="new-user-password"
                                  value={newUserPassword}
                                  onChange={(event) =>
                                    setCreateUserDraft((current) => ({
                                      ...current,
                                      password: event.target.value,
                                    }))
                                  }
                                  className="pe-10"
                                  type={showNewUserPasswords ? "text" : "password"}
                                  minLength={8}
                                  maxLength={256}
                                  autoComplete="new-password"
                                  aria-describedby="new-user-password-help"
                                  required
                                />
                                <PasswordToggle
                                  visible={showNewUserPasswords}
                                  onToggle={() => setShowNewUserPasswords((visible) => !visible)}
                                  controls="new-user-password new-user-confirmation"
                                  label={uiText(
                                    showNewUserPasswords ? "Hide passwords" : "Show passwords",
                                  )}
                                />
                              </div>
                            </FormField>
                            <FormField
                              htmlFor="new-user-confirmation"
                              label={uiText("Confirm password")}
                              errorId="new-user-password-mismatch"
                              error={
                                confirmation !== "" && !passwordsMatch
                                  ? uiText("Passwords do not match.")
                                  : undefined
                              }
                            >
                              <Input
                                id="new-user-confirmation"
                                value={confirmation}
                                onChange={(event) =>
                                  setCreateUserDraft((current) => ({
                                    ...current,
                                    confirmation: event.target.value,
                                  }))
                                }
                                type={showNewUserPasswords ? "text" : "password"}
                                maxLength={256}
                                autoComplete="new-password"
                                aria-invalid={confirmation !== "" && !passwordsMatch}
                                aria-describedby={
                                  confirmation !== "" && !passwordsMatch
                                    ? "new-user-password-mismatch"
                                    : undefined
                                }
                                required
                              />
                            </FormField>
                          </FieldErrors>
                        </form>
                      </Modal>

                      <div className="space-y-2">
                        {usersQuery.isError && (
                          <div role="alert" className="flex items-center gap-2 text-sm">
                            <p>{t("settings.accountUsersFailed")}</p>
                            <Button
                              size="sm"
                              variant="outline"
                              onClick={() => void usersQuery.refetch()}
                            >
                              {t("Retry")}
                            </Button>
                          </div>
                        )}
                        {usersQuery.isPending ? (
                          <p role="status">{t("Loading…")}</p>
                        ) : usersQuery.isError && users.length === 0 ? null : users.length === 0 ? (
                          <p className="text-sm text-muted-foreground">{uiText("No users.")}</p>
                        ) : (
                          <div className="settings-users-table">
                            <div
                              aria-hidden
                              data-user-columns
                              className="items-center pb-3 text-sm text-muted-foreground"
                            >
                              <span>{uiText("User")}</span>
                              <span>{uiText("Role")}</span>
                              <span>{uiText("Created")}</span>
                              <span />
                            </div>
                            {users.map((row) => (
                              <div
                                key={row.id}
                                role="group"
                                aria-label={`${uiText("User")}: ${row.username}`}
                                data-user-columns
                                className="border-t border-border py-3"
                              >
                                <div data-user-columns className="items-center">
                                  <div className="flex min-w-0 items-center gap-3">
                                    <span
                                      aria-hidden
                                      className="flex size-8 shrink-0 items-center justify-center rounded-full bg-foreground/10 text-sm font-semibold uppercase"
                                    >
                                      {row.username.slice(0, 1)}
                                    </span>
                                    <div className="min-w-0">
                                      <div className="flex flex-wrap items-center gap-2">
                                        <p className="settings-list-title wrap-anywhere">
                                          {row.username}
                                        </p>
                                        {row.id === user?.id && (
                                          <Badge variant="secondary">{uiText("You")}</Badge>
                                        )}
                                      </div>
                                      <p className="settings-list-meta wrap-anywhere">
                                        {row.email || uiText("No email")}
                                      </p>
                                    </div>
                                  </div>
                                  <div className="flex items-center gap-2 text-sm">
                                    <span
                                      aria-hidden
                                      className={cn(
                                        "size-1.5 shrink-0 rounded-full",
                                        !row.is_active
                                          ? "bg-destructive"
                                          : row.is_superuser
                                            ? "bg-primary"
                                            : "bg-muted-foreground/50",
                                      )}
                                    />
                                    {!row.is_active
                                      ? uiText("Disabled")
                                      : row.is_superuser
                                        ? uiText("Admin")
                                        : uiText("Member")}
                                  </div>
                                  <p className="text-sm text-muted-foreground">
                                    {formatDate(row.created_at)}
                                  </p>
                                  <div className="flex flex-wrap items-center justify-end gap-1.5">
                                    <button
                                      type="button"
                                      disabled={
                                        usersBusy !== null ||
                                        usersQuery.isError ||
                                        usersQuery.isPending
                                      }
                                      onClick={() => setPasswordTarget(row.id)}
                                      className={BTN_SECONDARY}
                                    >
                                      {uiText("Reset password")}
                                    </button>
                                    <SettingsRowMenu
                                      label={uiText("More actions for {value1}", {
                                        value1: row.username,
                                      })}
                                      disabled={
                                        usersBusy !== null ||
                                        usersQuery.isError ||
                                        usersQuery.isPending
                                      }
                                      items={[
                                        {
                                          label: row.is_superuser
                                            ? uiText("Remove admin")
                                            : uiText("Make admin"),
                                          onSelect: () =>
                                            patchUser(row.id, { is_superuser: !row.is_superuser }),
                                        },
                                        {
                                          label: row.is_active
                                            ? uiText("Disable")
                                            : uiText("Enable"),
                                          danger: row.is_active,
                                          onSelect: () =>
                                            row.is_active
                                              ? deactivateUser(row.id)
                                              : patchUser(row.id, { is_active: true }),
                                        },
                                        ...(row.id === user.id
                                          ? []
                                          : [
                                              {
                                                label: uiText("Delete user…"),
                                                danger: true,
                                                onSelect: () => {
                                                  setDeleteUserError(null);
                                                  setDeleteUserTarget(row.id);
                                                },
                                              },
                                            ]),
                                      ]}
                                    />
                                  </div>
                                </div>
                                <ConfirmModal
                                  open={deleteUserTarget === row.id}
                                  onClose={() => {
                                    if (usersBusy !== row.id) setDeleteUserTarget(null);
                                  }}
                                  onConfirm={() => void deleteUser(row.id)}
                                  busy={usersBusy === row.id}
                                  confirmDisabled={!usersQuery.isSuccess || usersBusy !== null}
                                  title={uiText("Delete user")}
                                  description={uiText(
                                    "{value1} will lose access and disappear from the user list. Their activity history will be kept.",
                                    { value1: row.username },
                                  )}
                                  confirmLabel={uiText("Delete user")}
                                >
                                  {deleteUserTarget === row.id && deleteUserError && (
                                    <p role="alert" className="text-sm text-destructive">
                                      {deleteUserError}
                                    </p>
                                  )}
                                </ConfirmModal>
                                <ConfirmModal
                                  open={passwordTarget === row.id}
                                  onClose={() => setPasswordTarget(null)}
                                  onConfirm={() => void resetUserPassword(row.id)}
                                  variant="default"
                                  busy={usersBusy === row.id}
                                  title={uiText("Reset password")}
                                  description={uiText("Set a new password for {value1}.", {
                                    value1: row.username,
                                  })}
                                  confirmLabel={uiText("Reset password")}
                                  confirmDisabled={
                                    usersBusy !== null ||
                                    usersQuery.isError ||
                                    usersQuery.isPending ||
                                    (passwordDrafts[row.id]?.trim().length ?? 0) < 8
                                  }
                                >
                                  <label className="grid gap-2 text-sm font-medium">
                                    {uiText("New password")}
                                    <Input
                                      value={passwordDrafts[row.id] ?? ""}
                                      onChange={(event) =>
                                        setPasswordDrafts((current) => ({
                                          ...current,
                                          [row.id]: event.target.value,
                                        }))
                                      }
                                      type="password"
                                      autoComplete="new-password"
                                    />
                                  </label>
                                </ConfirmModal>
                              </div>
                            ))}
                          </div>
                        )}
                      </div>
                    </div>
                  </SettingsCard>
                )}

                {user?.is_superuser && (
                  <SettingsCard
                    title={uiText("Collection access")}
                    description={uiText(
                      "Assign view, edit, or admin access to collections for a user.",
                    )}
                  >
                    <div className="space-y-4 py-4">
                      <div className="settings-access-fields">
                        <label className="settings-preference-row">
                          <span className="text-field font-medium text-foreground">
                            {uiText("User")}
                          </span>
                          <select
                            value={accessUserId}
                            disabled={usersQuery.isError || usersQuery.isPending}
                            onChange={(event) => {
                              setAccessUserId(event.target.value ? Number(event.target.value) : "");
                              setIncludeDescendantsDraft(null);
                            }}
                            className={INPUT}
                          >
                            <option value="">{uiText("Select user")}</option>
                            {nonSuperUsers.map((row) => (
                              <option key={row.id} value={row.id}>
                                {row.username}
                              </option>
                            ))}
                          </select>
                        </label>
                        <div className="settings-preference-row">
                          <span className="text-field font-medium text-foreground">
                            {uiText("Collection")}
                          </span>
                          <DropdownMenu
                            open={accessPickerOpen}
                            onOpenChange={setAccessPickerOpen}
                            role="dialog"
                            aria-label={uiText("Collection access")}
                            align="start"
                            portal
                            contentClassName="w-80 max-w-[90vw] border border-border bg-popover p-2 text-popover-foreground shadow-lg"
                            trigger={
                              <button
                                type="button"
                                data-menu-trigger
                                disabled={grantAllCollections}
                                onClick={() => setAccessPickerOpen((open) => !open)}
                                aria-haspopup="dialog"
                                aria-expanded={accessPickerOpen}
                                className={cn(INPUT, "dropdown-field w-full truncate text-left")}
                              >
                                {grantAllCollections
                                  ? uiText("All collections")
                                  : (accessCollection?.display_path ?? uiText("Select collection"))}
                              </button>
                            }
                          >
                            <CollectionPicker
                              minRole="view"
                              selectedPath={accessCollection?.path ?? null}
                              emptyLabel={uiText("No collections found.")}
                              onSelect={(collection) => {
                                setAccessCollection(collection);
                                setIncludeDescendantsDraft(null);
                                setAccessPickerOpen(false);
                              }}
                            />
                          </DropdownMenu>
                        </div>
                        <label className="settings-preference-row">
                          <span className="text-field font-medium text-foreground">
                            {uiText("Role")}
                          </span>
                          <select
                            value={accessRole}
                            onChange={(event) =>
                              setAccessRole(selectedOption(COLLECTION_ROLES, event.target.value))
                            }
                            className={INPUT}
                            disabled={
                              usersQuery.isError ||
                              usersQuery.isPending ||
                              !accessUserId ||
                              (!grantAllCollections && !accessCollection)
                            }
                          >
                            <option value="view">{uiText("View")}</option>
                            <option value="edit">{uiText("Edit")}</option>
                            <option value="admin">{uiText("Admin")}</option>
                          </select>
                        </label>
                        <button
                          type="button"
                          onClick={() =>
                            grantAllCollections
                              ? setAllCollectionsConfirmOpen(true)
                              : void saveCollectionAccess()
                          }
                          disabled={!canGrantCollectionAccess}
                          className={`${BTN_PRIMARY} settings-access-submit`}
                        >
                          {accessBusy === "save" ? (
                            <Loader2 className="h-3.5 w-3.5 animate-spin" />
                          ) : (
                            <ShieldCheck className="h-3.5 w-3.5" />
                          )}
                          {uiText("Grant")}
                        </button>
                      </div>
                      <div className="flex flex-wrap gap-x-6 gap-y-3">
                        <label className="flex items-center gap-2 text-sm">
                          <Checkbox
                            ariaLabel={uiText("Select all collections")}
                            checked={grantAllCollections}
                            onChange={setGrantAllCollections}
                            disabled={accessBusy !== null}
                          />
                          {uiText("Select all collections")}
                        </label>
                        {!grantAllCollections && (
                          <label className="flex items-center gap-2 text-sm">
                            <Checkbox
                              ariaLabel={uiText("Include sub-collections")}
                              checked={includeDescendants}
                              onChange={setIncludeDescendantsDraft}
                              disabled={
                                accessBusy !== null ||
                                !accessCollection ||
                                collectionPermissionsQuery.isPending ||
                                collectionPermissionsQuery.isError
                              }
                            />
                            {uiText("Include sub-collections")}
                          </label>
                        )}
                      </div>
                      <ConfirmModal
                        open={allCollectionsConfirmOpen}
                        onClose={() => setAllCollectionsConfirmOpen(false)}
                        onConfirm={() => void saveCollectionAccess()}
                        title={uiText("Grant access to all collections?")}
                        description={uiText(
                          "This applies the selected role to every current top-level collection and its sub-collections. Existing grants on those top-level collections will be updated.",
                        )}
                        variant="default"
                        confirmLabel={uiText("Grant access")}
                        confirmDisabled={!canGrantCollectionAccess}
                        busy={accessBusy === "save"}
                      />
                      {(!accessUserId || (!grantAllCollections && !accessCollection)) && (
                        <p className="settings-row-hint">
                          {uiText("Choose a user and a collection to grant access.")}
                        </p>
                      )}

                      <div
                        role="list"
                        aria-label={uiText("Collection access")}
                        className="border-t border-border"
                      >
                        {grantAllCollections ? (
                          <p className="py-4 text-sm text-muted-foreground">
                            {uiText(
                              "All collections includes sub-collections. Select an individual collection to review its grants.",
                            )}
                          </p>
                        ) : !accessCollection ? (
                          <p className="py-4 text-sm text-muted-foreground">
                            {uiText("Select a collection to review grants.")}
                          </p>
                        ) : collectionPermissionsQuery.isError ? (
                          <div role="alert" className="flex items-center gap-2 py-4 text-sm">
                            <span>{uiText("Collection access could not be loaded.")}</span>
                            <Button
                              size="sm"
                              variant="outline"
                              onClick={() => void collectionPermissionsQuery.refetch()}
                            >
                              <RefreshCw className="h-4 w-4" aria-hidden />
                              {uiText("Retry")}
                            </Button>
                          </div>
                        ) : collectionPermissionsQuery.isPending ? (
                          <p role="status" className="py-4 text-sm text-muted-foreground">
                            {uiText("Loading…")}
                          </p>
                        ) : !accessUserId ? (
                          <p className="py-4 text-sm text-muted-foreground">
                            {uiText("Select a user to review collection grants.")}
                          </p>
                        ) : selectedUserPermissions.length === 0 ? (
                          <p className="py-4 text-sm text-muted-foreground">
                            {activeAccessUser?.username ?? uiText("User")}
                            {uiText(" has no direct collection access.")}
                          </p>
                        ) : (
                          selectedUserPermissions.map((row) => {
                            const busyKey = `${row.collection_id}:${row.user_id}`;
                            return (
                              <div
                                key={`${row.collection_id}:${row.user_id}`}
                                role="listitem"
                                className="settings-list-row"
                              >
                                <div className="min-w-0">
                                  <p className="settings-list-title truncate">
                                    {accessCollection?.display_path ??
                                      uiText("Collection #{value1}", {
                                        value1: String(row.collection_id),
                                      })}
                                  </p>
                                  <p className="settings-list-meta">
                                    {accessCollection?.model_count ?? 0}
                                    {uiText(" models")}
                                    {" · "}
                                    {row.include_descendants
                                      ? uiText("Includes sub-collections")
                                      : uiText("This collection only")}
                                  </p>
                                </div>
                                <div>
                                  <span className="settings-status">{row.role}</span>
                                  <button
                                    type="button"
                                    onClick={() =>
                                      removeCollectionAccess(row.collection_id, row.user_id)
                                    }
                                    disabled={
                                      usersQuery.isError ||
                                      usersQuery.isPending ||
                                      accessBusy !== null ||
                                      collectionPermissionsQuery.isError ||
                                      collectionPermissionsQuery.isPending
                                    }
                                    className={cn(BTN_SECONDARY, "text-destructive")}
                                    aria-label={uiText("Remove collection access")}
                                  >
                                    {accessBusy === busyKey && (
                                      <Loader2 className="h-3.5 w-3.5 animate-spin" />
                                    )}
                                    {uiText("Remove")}
                                  </button>
                                </div>
                              </div>
                            );
                          })
                        )}
                      </div>
                    </div>
                  </SettingsCard>
                )}

                {user?.is_superuser && (
                  <SettingsCard
                    title={uiText("Printer access")}
                    description={uiText(
                      "Grant access per printer. Roles build from view to print, machine control, and administration.",
                    )}
                  >
                    <div className="space-y-4 py-4">
                      <div className="settings-access-fields">
                        <label className="settings-preference-row">
                          <span className="text-field font-medium text-foreground">
                            {uiText("User")}
                          </span>
                          <select
                            value={printerAccessUserId}
                            onChange={(event) => {
                              setPrinterAccessUserId(
                                event.target.value ? Number(event.target.value) : "",
                              );
                              setAccessPrinterId("");
                            }}
                            className={INPUT}
                            disabled={usersQuery.isError || usersQuery.isPending}
                          >
                            <option value="">{uiText("Choose printer user")}</option>
                            {nonSuperUsers.map((row) => (
                              <option key={row.id} value={row.id}>
                                {row.username}
                              </option>
                            ))}
                          </select>
                        </label>
                        <label className="settings-preference-row">
                          <span className="text-field font-medium text-foreground">
                            {uiText("Printer")}
                          </span>
                          <select
                            value={accessPrinterId}
                            onChange={(event) => {
                              const printerId = event.target.value
                                ? Number(event.target.value)
                                : "";
                              setAccessPrinterId(printerId);
                              const existing = printerPermissions.find(
                                (row) =>
                                  row.printer_id === printerId &&
                                  row.user_id === Number(printerAccessUserId),
                              );
                              setPrinterAccessRole(existing?.role ?? "view");
                            }}
                            className={INPUT}
                            disabled={
                              usersQuery.isError ||
                              usersQuery.isPending ||
                              !printerAccessUserId ||
                              accessPrintersQuery.isPending ||
                              accessPrintersQuery.isError
                            }
                          >
                            <option value="">{uiText("Select printer")}</option>
                            {accessPrinters.map((row) => (
                              <option key={row.id} value={row.id}>
                                {row.name}
                              </option>
                            ))}
                          </select>
                        </label>
                        <div className="settings-preference-row">
                          <span>
                            <label htmlFor="printer-access-role">{uiText("Role")}</label>
                            <span
                              id="printer-access-role-hint"
                              className="settings-row-hint sr-only"
                            >
                              {uiText(
                                "View: status and history · Print: send and start jobs · Control: pause, cancel, temperatures, homing, emergency stop · Admin: settings, files, routing, and maintenance",
                              )}
                            </span>
                          </span>
                          <select
                            id="printer-access-role"
                            aria-describedby="printer-access-role-hint"
                            value={printerAccessRole}
                            onChange={(event) =>
                              setPrinterAccessRole(
                                selectedOption(PRINTER_ROLES, event.target.value),
                              )
                            }
                            className={INPUT}
                            disabled={
                              usersQuery.isError ||
                              usersQuery.isPending ||
                              !printerAccessUserId ||
                              !accessPrinterId ||
                              !selectedPrinterRead?.isSuccess ||
                              selectedPrinterRead.isError ||
                              accessPrintersQuery.isPending ||
                              accessPrintersQuery.isError
                            }
                          >
                            <option value="view">{uiText("View")}</option>
                            <option value="print">{uiText("Print")}</option>
                            <option value="control">{uiText("Control")}</option>
                            <option value="admin">{uiText("Admin")}</option>
                          </select>
                        </div>
                        <button
                          type="button"
                          onClick={savePrinterAccess}
                          disabled={
                            usersQuery.isError ||
                            usersQuery.isPending ||
                            !printerAccessUserId ||
                            !accessPrinterId ||
                            printerAccessBusy !== null ||
                            accessPrintersQuery.isError ||
                            !selectedPrinterRead?.isSuccess ||
                            selectedPrinterRead.isError
                          }
                          className={`${BTN_PRIMARY} settings-access-submit`}
                        >
                          {printerAccessBusy === "save" ? (
                            <Loader2 className="h-3.5 w-3.5 animate-spin" />
                          ) : (
                            <ShieldCheck className="h-3.5 w-3.5" />
                          )}
                          {uiText("Save")}
                        </button>
                      </div>
                      {printerAccessUserId && accessPrinterId && (
                        <CameraGrantField
                          key={`${accessPrinterId}:${printerAccessUserId}`}
                          printer={Number(accessPrinterId)}
                          user={Number(printerAccessUserId)}
                        />
                      )}
                      <dl className="grid gap-2 sm:grid-cols-2 xl:grid-cols-4">
                        {[
                          {
                            key: "view",
                            role: uiText("View"),
                            detail: uiText("Status and history"),
                          },
                          {
                            key: "print",
                            role: uiText("Print"),
                            detail: uiText("Send and start jobs"),
                          },
                          {
                            key: "control",
                            role: uiText("Control"),
                            detail: uiText("Pause, cancel, temperatures, homing, emergency stop"),
                          },
                          {
                            key: "admin",
                            role: uiText("Admin"),
                            detail: uiText("Settings, files, routing, and maintenance"),
                          },
                        ].map(({ key, role, detail }) => (
                          <div
                            key={key}
                            className="rounded-md border border-border bg-muted/30 px-3 py-2"
                          >
                            <dt className="text-sm font-semibold">{role}</dt>
                            <dd className="mt-0.5 text-sm text-muted-foreground">{detail}</dd>
                          </div>
                        ))}
                      </dl>

                      {accessPrintersQuery.isError && (
                        <div role="alert" className="flex items-center gap-2 text-sm">
                          <p>{t("settings.accessPrintersFailed")}</p>
                          <Button
                            size="sm"
                            variant="outline"
                            onClick={() => void accessPrintersQuery.refetch()}
                          >
                            {t("Retry")}
                          </Button>
                        </div>
                      )}
                      {accessPrintersQuery.isPending && <p role="status">{t("Loading…")}</p>}
                      {printerAccessUserId &&
                        printerAccess.map(({ printer, query }) =>
                          query.isError ? (
                            <div
                              key={printer.id}
                              role="alert"
                              className="flex items-center gap-2 text-sm"
                            >
                              <p>{t("settings.accessPrinterFailed", { name: printer.name })}</p>
                              <Button
                                size="sm"
                                variant="outline"
                                onClick={() => void query.refetch()}
                              >
                                {t("Retry")}
                              </Button>
                            </div>
                          ) : query.isPending ? (
                            <p key={printer.id} role="status">
                              {t("settings.accessPrinterLoading", { name: printer.name })}
                            </p>
                          ) : null,
                        )}

                      <div
                        role="list"
                        aria-label={uiText("Printer access")}
                        className="border-t border-border"
                      >
                        {!printerAccessUserId ? (
                          <p className="py-4 text-sm text-muted-foreground">
                            {uiText("Select a user to review printer grants.")}
                          </p>
                        ) : accessPrintersQuery.isError ||
                          accessPrintersQuery.isPending ||
                          (printerAccess.some(({ query }) => query.isError || query.isPending) &&
                            selectedPrinterPermissions.length ===
                              0) ? null : selectedPrinterPermissions.length === 0 ? (
                          <p className="py-4 text-sm text-muted-foreground">
                            {activePrinterAccessUser?.username ?? uiText("User")}
                            {uiText(" has no direct printer access.")}
                          </p>
                        ) : (
                          selectedPrinterPermissions.map((row) => {
                            const printer = printerById.get(row.printer_id);
                            const busyKey = `${row.printer_id}:${row.user_id}`;
                            return (
                              <div key={busyKey} role="listitem" className="settings-list-row">
                                <div className="min-w-0">
                                  <p className="settings-list-title truncate">
                                    {printer?.name ??
                                      uiText("Printer #{value1}", {
                                        value1: String(row.printer_id),
                                      })}
                                  </p>
                                  <p className="settings-list-meta">
                                    {printer?.group || uiText("Ungrouped")}
                                  </p>
                                </div>
                                <div>
                                  <span className="settings-status">{row.role}</span>
                                  <button
                                    type="button"
                                    onClick={() => removePrinterAccess(row.printer_id, row.user_id)}
                                    disabled={
                                      usersQuery.isError ||
                                      usersQuery.isPending ||
                                      printerAccessBusy !== null ||
                                      accessPrintersQuery.isError ||
                                      printerAccess.find(
                                        ({ printer }) => printer.id === row.printer_id,
                                      )?.query.isError
                                    }
                                    className={cn(BTN_SECONDARY, "text-destructive")}
                                    aria-label={uiText("Remove printer access")}
                                  >
                                    {printerAccessBusy === busyKey && (
                                      <Loader2 className="h-3.5 w-3.5 animate-spin" />
                                    )}
                                    {uiText("Remove")}
                                  </button>
                                </div>
                              </div>
                            );
                          })
                        )}
                      </div>
                    </div>
                  </SettingsCard>
                )}

                <SettingsCard
                  title={uiText("API keys")}
                  description={uiText(
                    "Create and revoke credentials for scripts and integrations.",
                  )}
                >
                  <div className="space-y-4 py-4">
                    {!user ? (
                      <p className="text-sm text-muted-foreground">
                        {uiText("Sign in to create API keys.")}
                      </p>
                    ) : (
                      <>
                        <div className="grid gap-2 sm:grid-cols-[minmax(0,1fr)_minmax(0,1fr)_minmax(0,1fr)_auto] sm:items-end">
                          <FormField htmlFor="api-key-name" label={uiText("Key name")}>
                            <Input
                              id="api-key-name"
                              value={keyName}
                              onChange={(event) => setKeyName(event.target.value)}
                              className="max-w-none"
                              maxLength={128}
                            />
                          </FormField>
                          <FormField htmlFor="api-key-access" label={uiText("Permissions")}>
                            <select
                              id="api-key-access"
                              className={cn(INPUT, "max-w-none")}
                              value={keyAccess}
                              onChange={(event) =>
                                setKeyAccess(selectedOption(API_KEY_ACCESS, event.target.value))
                              }
                            >
                              {API_KEY_ACCESS.map((access) => (
                                <option key={access} value={access}>
                                  {apiKeyAccessLabel(access)}
                                </option>
                              ))}
                            </select>
                          </FormField>
                          <FormField
                            htmlFor="api-key-expiry"
                            label={uiText("Expires at (optional)")}
                          >
                            <Input
                              id="api-key-expiry"
                              type="datetime-local"
                              value={keyExpiry}
                              onChange={(event) => setKeyExpiry(event.target.value)}
                              className="max-w-none"
                            />
                          </FormField>
                          <Button
                            type="button"
                            onClick={generateApiKey}
                            disabled={
                              keyBusy ||
                              receipt !== null ||
                              apiKeysQuery.isError ||
                              apiKeysQuery.isPending
                            }
                          >
                            {uiText("Generate")}
                          </Button>
                        </div>

                        {newApiKey && !receipt?.extension && (
                          <div className="border border-primary/40 bg-primary/10 rounded p-3 space-y-2">
                            <p className="text-xs text-muted-foreground">
                              {uiText("Copy this key now. It will only be shown once.")}
                            </p>
                            <Button size="sm" variant="ghost" onClick={dismissReceipt}>
                              {t("settings.accountDismissSecret")}
                            </Button>
                            <div className="flex items-center gap-2">
                              <code className="flex-1 min-w-0 overflow-x-auto whitespace-nowrap rounded bg-muted px-3 py-2 text-xs text-foreground">
                                {newApiKey}
                              </code>
                              <button
                                type="button"
                                onClick={copyApiKey}
                                className={BTN_ICON}
                                title={uiText("Copy API key")}
                              >
                                <Copy className="h-4 w-4" />
                              </button>
                              {apiKeys.find((key) => key.id === receipt?.keyId)?.access ===
                                "account" && (
                                <button
                                  type="button"
                                  onClick={copyOrcaCommand}
                                  className={BTN_SECONDARY}
                                  title={uiText("Copy OrcaSlicer post-processing command")}
                                >
                                  <Copy className="h-3.5 w-3.5" />
                                  {uiText("Orca command")}
                                </button>
                              )}
                            </div>
                          </div>
                        )}

                        <div>
                          {apiKeysQuery.isError && (
                            <div role="alert" className="flex items-center gap-2 text-sm">
                              <p>{t("settings.accountKeysFailed")}</p>
                              <Button
                                size="sm"
                                variant="outline"
                                onClick={() => void apiKeysQuery.refetch()}
                              >
                                {t("Retry")}
                              </Button>
                            </div>
                          )}
                          {apiKeys.length > 0 && (
                            <div
                              aria-hidden
                              className="grid grid-cols-[minmax(0,1fr)_11rem_7rem_6rem] gap-3 pb-2 text-sm text-muted-foreground"
                            >
                              <span>{uiText("Name")}</span>
                              <span>{uiText("Token")}</span>
                              <span>{uiText("Last used")}</span>
                              <span />
                            </div>
                          )}
                          {apiKeysQuery.isPending ? (
                            <p role="status">{t("Loading…")}</p>
                          ) : apiKeysQuery.isError &&
                            apiKeys.length === 0 ? null : apiKeys.length === 0 ? (
                            <p className="text-sm text-muted-foreground">
                              {uiText("No active API keys.")}
                            </p>
                          ) : (
                            apiKeys.map((key) => (
                              <div
                                key={key.id}
                                role="group"
                                aria-label={`${uiText("API key")}: ${key.name}`}
                                className="grid grid-cols-[minmax(0,1fr)_11rem_7rem_6rem] items-center gap-3 border-t border-border py-2.5"
                              >
                                <div className="min-w-0">
                                  <p className="truncate text-sm font-medium text-foreground">
                                    {key.name}
                                  </p>
                                  <p className="text-sm text-muted-foreground">
                                    {apiKeyAccessLabel(key.access)}
                                    {key.expires_at &&
                                      ` · ${uiText("Expires {value1}", { value1: formatDateTime(key.expires_at) })}`}
                                  </p>
                                </div>
                                <p className="font-mono text-sm text-muted-foreground">
                                  {key.prefix}…
                                </p>
                                <p className="text-sm text-muted-foreground">
                                  {key.last_used_at ? uiText("Used") : uiText("Never used")}
                                </p>
                                <button
                                  type="button"
                                  onClick={() => setRevokeKeyId(key.id)}
                                  disabled={
                                    keyBusy || apiKeysQuery.isError || apiKeysQuery.isPending
                                  }
                                  className={cn(BTN_DANGER, "justify-self-end")}
                                  aria-label={uiText("Revoke API key")}
                                >
                                  {uiText("settings.pairedBrowsers.revokeAction")}
                                </button>
                              </div>
                            ))
                          )}
                        </div>

                        <div className="border-t border-border pt-3">
                          <p className="text-sm text-muted-foreground leading-relaxed">
                            {uiText("Use your username with this API key on")}{" "}
                            <code className="font-mono">/api/v1/auth/login</code>
                            {uiText(
                              ". The hook exchanges it for a JWT Bearer token, then uploads with the normal",
                            )}{" "}
                            <code className="font-mono">{uiText("Authorization")}</code>
                            {uiText(" header.")}
                          </p>
                        </div>
                      </>
                    )}
                  </div>
                </SettingsCard>
                {user && <McpConnectionCard key={user.id} userId={user.id} />}
              </div>
            )}

            {activeSection === "storage" && (
              <div className="settings-storage space-y-5">
                <TabBar
                  variant="framed"
                  tabs={[
                    { key: "location", label: t("Location") },
                    ...(user?.is_superuser
                      ? [
                          { key: "usage" as const, label: t("Usage") },
                          { key: "cache" as const, label: t("Remote cache") },
                        ]
                      : []),
                  ]}
                  active={storageTab}
                  onChange={setStorageTab}
                />
                <div className="settings-storage-pane" hidden={storageTab !== "location"}>
                  <StorageConfigCard storageHealth={storageHealth} migrationManaged />
                  {user?.is_superuser && (
                    <SettingsCard
                      title={t("migration.title")}
                      description={t("migration.description")}
                      action={
                        <Button
                          variant="outline"
                          size="sm"
                          aria-expanded={migrationOpen}
                          onClick={() => setMigrationOpen((open) => !open)}
                        >
                          {t("Plan migration")}
                        </Button>
                      }
                    >
                      <div hidden={!migrationOpen}>
                        <VaultMigrationPanel />
                      </div>
                    </SettingsCard>
                  )}
                </div>
                <div className="settings-storage-pane" hidden={storageTab !== "usage"}>
                  {user?.is_superuser && <StorageInventoryPanel />}
                </div>
                <div className="settings-storage-pane" hidden={storageTab !== "cache"}>
                  {user?.is_superuser && <ArtifactCacheCard />}
                </div>
              </div>
            )}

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

                    <div className="overflow-hidden">
                      <div className="grid grid-cols-[minmax(0,1fr)_5.5rem_5.5rem] gap-2 border-b py-2 text-xs text-muted-foreground">
                        <span>{t("settings.backupDestination")}</span>
                        <span className="text-center">{t("settings.backupManualColumn")}</span>
                        <span className="text-center">{t("settings.backupAutomaticColumn")}</span>
                      </div>
                      <div className="divide-y divide-border">
                        <div className="grid grid-cols-[minmax(0,1fr)_5.5rem_5.5rem] items-center gap-2 py-3">
                          <div className="min-w-0">
                            <p className="text-sm font-medium text-foreground">
                              {t("settings.backupLocalDestination")}
                            </p>
                            <p className="text-xs text-muted-foreground">
                              {t("settings.backupLocalRequired")}
                            </p>
                          </div>
                          <div className="flex justify-center">
                            <Checkbox
                              checked={manualLocalBackupEnabled}
                              onChange={(value) =>
                                backupPolicy.edit("manual_local_backup_enabled", value)
                              }
                              ariaLabel={t("settings.backupLocalManual")}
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
                          <div className="flex justify-center">
                            <Checkbox
                              checked={automaticLocalBackupEnabled}
                              onChange={(value) =>
                                backupPolicy.edit("automatic_local_backup_enabled", value)
                              }
                              ariaLabel={t("settings.backupLocalAutomatic")}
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
                        </div>
                        {backupConnections.map((connection) => (
                          <div
                            key={connection.id}
                            className="grid grid-cols-[minmax(0,1fr)_5.5rem_5.5rem] items-center gap-2 py-3"
                          >
                            <div className="min-w-0">
                              <p className="truncate text-sm font-medium text-foreground">
                                {connection.name}
                              </p>
                              <p className="text-xs text-muted-foreground">
                                {connection.kind}
                                {!connection.enabled
                                  ? ` · ${t("settings.backupDestinationPaused")}`
                                  : ""}
                              </p>
                            </div>
                            <div className="flex justify-center">
                              <Checkbox
                                checked={connection.manual_backup_enabled}
                                onChange={(value) =>
                                  setBackupConnectionSelection(
                                    connection.id,
                                    "manual_backup_enabled",
                                    value,
                                  )
                                }
                                ariaLabel={t("settings.backupUseManual", {
                                  name: connection.name,
                                })}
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
                            <div className="flex justify-center">
                              <Checkbox
                                checked={connection.automatic_backup_enabled}
                                onChange={(value) =>
                                  setBackupConnectionSelection(
                                    connection.id,
                                    "automatic_backup_enabled",
                                    value,
                                  )
                                }
                                ariaLabel={t("settings.backupUseAutomatic", {
                                  name: connection.name,
                                })}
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
                          </div>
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
                <SettingsCard
                  title={t("settings.backupRetentionTitle")}
                  description={t("settings.backupRetentionDescription")}
                  stackActionOnMobile
                  footer={
                    <button
                      type="button"
                      onClick={saveBackupRetention}
                      disabled={
                        !user?.is_superuser ||
                        backupRetentionBusy ||
                        backupConfigUnavailable ||
                        parsedBackupRetentionDays === null ||
                        preferenceCommand.blocked ||
                        backupPolicy.isPending
                      }
                      className={BTN_SECONDARY}
                    >
                      {backupRetentionBusy ? (
                        <Loader2 className="h-3.5 w-3.5 animate-spin" />
                      ) : (
                        <Check className="h-3.5 w-3.5" />
                      )}
                      {t("settings.backupRetentionSave")}
                    </button>
                  }
                >
                  <div>
                    <div className="settings-preference-row">
                      <span>
                        <label htmlFor="backup-retention-days">
                          {t("settings.backupRetentionLabel")}
                        </label>
                        <span id="backup-retention-hint" className="settings-row-hint">
                          {uiText("Between 0 and 365 days.")}
                        </span>
                      </span>
                      <input
                        id="backup-retention-days"
                        type="number"
                        min={0}
                        max={365}
                        value={backupRetentionDays}
                        disabled={
                          !user?.is_superuser || backupRetentionBusy || backupConfigUnavailable
                        }
                        onChange={(event) => {
                          const text = event.target.value;
                          if (remoteConfigData)
                            setBackupRetentionDays((previous) => ({
                              text,
                              base: previous?.base ?? captureEditingBase(remoteConfigData),
                            }));
                        }}
                        aria-invalid={parsedBackupRetentionDays === null}
                        aria-describedby={
                          parsedBackupRetentionDays === null
                            ? "backup-retention-hint backup-retention-error"
                            : "backup-retention-hint"
                        }
                        className={cn(inputClasses, "w-full font-mono")}
                      />
                    </div>
                    {parsedBackupRetentionDays === null && (
                      <p
                        id="backup-retention-error"
                        role="alert"
                        className="mt-2 text-xs text-destructive"
                      >
                        {t("settings.backupRetentionError")}
                      </p>
                    )}
                  </div>
                </SettingsCard>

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

            {activeSection === "remote-storage" && (
              <div className="settings-grouped">
                <RemoteStorageConnections disabled={!user?.is_superuser} />
                <SettingsCard
                  title={uiText("What you can connect")}
                  description={uiText(
                    "Each connection can serve library sources, backup replicas, or both.",
                  )}
                >
                  <ul className="grid gap-3 py-4 sm:grid-cols-2">
                    {[
                      {
                        key: "s3",
                        Icon: Cloud,
                        name: uiText("S3-compatible object storage"),
                        detail: uiText("R2, B2, Wasabi, MinIO, Garage"),
                      },
                      {
                        key: "webdav",
                        Icon: Globe,
                        name: uiText("Nextcloud and WebDAV"),
                        detail: uiText("Any WebDAV server"),
                      },
                      {
                        key: "sftp",
                        Icon: Server,
                        name: uiText("NAS over SFTP"),
                        detail: uiText("Synology, TrueNAS, QNAP, Unraid"),
                      },
                      {
                        key: "drive",
                        Icon: Folder,
                        name: uiText("Google Drive"),
                        detail: uiText("Library sources"),
                      },
                    ].map(({ key, Icon, name, detail }) => (
                      <li
                        key={key}
                        className="flex items-start gap-3 rounded-lg border border-border bg-muted/30 p-3"
                      >
                        <Icon
                          className="mt-0.5 size-4 shrink-0 text-muted-foreground"
                          aria-hidden
                        />
                        <div>
                          <p className="text-sm font-semibold">{name}</p>
                          <p className="text-sm text-muted-foreground">{detail}</p>
                        </div>
                      </li>
                    ))}
                  </ul>
                </SettingsCard>
              </div>
            )}

            {activeSection === "imports" && (
              <div className="settings-imports">
                <MakerWorldConnectCard />
                <ProviderConnectionsPanel />
                {user && (
                  <SettingsCard
                    title={uiText("Browser extension")}
                    description={uiText(
                      "Install the extension, prepare a connection here, then open the extension in this tab to finish.",
                    )}
                    action={
                      !extensionSetupReady && (
                        <Button
                          variant="outline"
                          size="sm"
                          onClick={setupBrowserExtension}
                          loading={keyBusy}
                          disabled={
                            receipt !== null || apiKeysQuery.isError || apiKeysQuery.isPending
                          }
                        >
                          {uiText("Set up extension")}
                        </Button>
                      )
                    }
                  >
                    <div
                      className="space-y-3 py-3"
                      hidden={!apiKeysQuery.isError && !receipt?.extension}
                    >
                      {apiKeysQuery.isError && (
                        <div role="alert" className="flex items-center gap-2 text-sm">
                          <p>{t("settings.accountKeysFailed")}</p>
                          <Button
                            size="sm"
                            variant="outline"
                            onClick={() => void apiKeysQuery.refetch()}
                          >
                            {t("Retry")}
                          </Button>
                        </div>
                      )}
                      {extensionSetupReady ? (
                        <div role="status" className="space-y-1">
                          <span className="settings-status">{uiText("Setup prepared")}</span>
                          <p className="text-sm text-muted-foreground">
                            {uiText(
                              "Open the PrintStash extension on this tab to finish the verified connection.",
                            )}
                          </p>
                        </div>
                      ) : receipt?.extension && newApiKey ? (
                        <div className="space-y-2">
                          <p className="text-xs text-muted-foreground">
                            {uiText("Copy this key now. It will only be shown once.")}
                          </p>
                          <div className="flex items-center gap-2">
                            <code className="min-w-0 flex-1 overflow-x-auto whitespace-nowrap rounded bg-muted p-2 text-xs">
                              {newApiKey}
                            </code>
                            <button
                              type="button"
                              onClick={copyApiKey}
                              className={BTN_ICON}
                              title={uiText("Copy API key")}
                            >
                              <Copy className="h-4 w-4" />
                            </button>
                          </div>
                        </div>
                      ) : null}
                      {receipt?.extension && (
                        <Button size="sm" variant="ghost" onClick={dismissReceipt}>
                          {t("settings.accountDismissSecret")}
                        </Button>
                      )}
                    </div>
                  </SettingsCard>
                )}
              </div>
            )}

            {activeSection === "ai-search" && user?.is_superuser && <AiSearchSettings />}

            {activeSection === "pricing" && user?.is_superuser && (
              <SettingsCard
                title={uiText("Default pricing")}
                action={
                  <Button asChild variant="outline" size="sm">
                    <Link href="/profiles?tab=pricing">{uiText("Pricing templates")}</Link>
                  </Button>
                }
              >
                <form
                  aria-label={uiText("Default pricing")}
                  className="space-y-4 p-4"
                  onSubmit={(event) => {
                    event.preventDefault();
                    void savePricingDefaults();
                  }}
                >
                  <fieldset disabled={pricingDisabled} className="grid gap-4 sm:grid-cols-2">
                    <FormField
                      label={uiText("Default profit margin (%)")}
                      hint={uiText("Profit as a share of the price before tax.")}
                      error={marginInvalid ? uiText("Enter a margin from 0 to 99.99.") : undefined}
                    >
                      <Input
                        inputMode="decimal"
                        value={pricingRates.margin_percent}
                        aria-invalid={marginInvalid || undefined}
                        onChange={(event) =>
                          updatePricingDraft("margin_percent", event.target.value)
                        }
                        required
                      />
                    </FormField>
                    <FormField
                      label={uiText("Default sales tax (%)")}
                      hint={uiText("Applied to the price before tax.")}
                      error={taxInvalid ? uiText("Enter a tax rate from 0 to 100.") : undefined}
                    >
                      <Input
                        inputMode="decimal"
                        value={pricingRates.tax_percent}
                        aria-invalid={taxInvalid || undefined}
                        onChange={(event) => updatePricingDraft("tax_percent", event.target.value)}
                        required
                      />
                    </FormField>
                    <PricingTemplatePicker
                      rates={parsedPricing}
                      onApply={(rates) => {
                        if (!remoteConfigData) return;
                        setPricingDraft((previous) => ({
                          rates: {
                            margin_percent: String(rates.margin_percent),
                            tax_percent: String(rates.tax_percent),
                          },
                          base: previous?.base ?? captureEditingBase(remoteConfigData),
                        }));
                      }}
                    />
                  </fieldset>
                  <div className="flex justify-end gap-2">
                    {pricingDraft && (
                      <Button
                        type="button"
                        size="sm"
                        variant="ghost"
                        disabled={pricingDisabled}
                        onClick={() => setPricingDraft(null)}
                      >
                        {uiText("Cancel")}
                      </Button>
                    )}
                    <Button
                      type="submit"
                      size="sm"
                      disabled={pricingDisabled || pricingDraft === null || parsedPricing === null}
                      loading={
                        preferenceReview.phase === "saving" && preferenceIntent?.kind === "pricing"
                      }
                    >
                      {uiText("Save default pricing")}
                    </Button>
                  </div>
                </form>
              </SettingsCard>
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

            {activeSection === "design" && (
              <div className="settings-grouped">
                {user?.is_superuser && remoteConfig.isError && (
                  <ErrorState
                    message={t("settings.configLoadFailed")}
                    retryLabel={t("Retry")}
                    onRetry={() => void remoteConfig.refetch()}
                  />
                )}
                {user?.is_superuser && remoteConfig.isPending && (
                  <p role="status">{t("Loading…")}</p>
                )}

                <SettingsCard
                  title={t("Theme and language")}
                  description={t("Theme and language apply to this browser.")}
                  action={<SettingsScope scope="browser" />}
                >
                  <div className="pt-4">
                    <div className="pb-4">
                      <ThemeTiles value={themeMode} onChange={setThemeMode} />
                    </div>
                    <div className="settings-preference-row border-t border-border">
                      <span>{t("locale.label")}</span>
                      <LocaleToggle variant="field" />
                    </div>
                  </div>
                </SettingsCard>

                <StartupSetting />
                <SettingsCard
                  title={uiText("Printers and prints")}
                  description={uiText(
                    "Choose whether printer cards include a visual. Plain cards remain more compact and information-dense.",
                  )}
                >
                  <div className="settings-preference-fields">
                    <div className="settings-preference-row">
                      <div>
                        <p className="text-sm font-medium text-foreground">
                          {uiText("Show printer image on printer cards")}
                        </p>
                        <p className="mt-0.5 text-sm text-muted-foreground">
                          {uiText("Shows a printer portrait in Fleet and printer details.")}
                        </p>
                      </div>
                      <SettingsSwitch
                        checked={showPrinterCardImage}
                        onChange={(next) => {
                          if (!next) updatePrinterCardImagePreference(false);
                          else setPrinterImageWarningOpen(true);
                        }}
                        label={uiText("Show printer image on printer cards")}
                      />
                    </div>
                    <div className="settings-preference-row">
                      <div>
                        <p className="text-sm font-medium text-foreground">
                          {uiText("Auto-mark known good on successful print")}
                        </p>
                        <p className="mt-0.5 text-sm text-muted-foreground">
                          {uiText(
                            "Automatically promote a revision to known-good after its first successful print. A manual failed/archived verdict is never overridden.",
                          )}
                        </p>
                      </div>
                      <SettingsSwitch
                        checked={autoMarkKnownGood}
                        disabled={
                          !user?.is_superuser ||
                          !remoteConfigData ||
                          remoteConfig.isError ||
                          preferenceCommand.blocked ||
                          backupPolicy.isPending
                        }
                        onChange={(next) => saveAutoMarkKnownGood(next)}
                        label={uiText("Auto-mark known good on successful print")}
                      />
                    </div>
                  </div>
                </SettingsCard>

                {/* Currency for cost tracking */}
                <SettingsCard
                  title={uiText("Currency")}
                  description={uiText(
                    "Currency used to display cost figures in statistics and filament pricing.",
                  )}
                >
                  <div className="settings-preference-fields">
                    <div className="settings-preference-row">
                      <label htmlFor="display-currency" className="text-field text-foreground">
                        {uiText("Display currency")}
                      </label>
                      <select
                        id="display-currency"
                        value={currency}
                        onChange={(event) => saveCurrency(event.target.value)}
                        disabled={
                          !user?.is_superuser ||
                          !remoteConfigData ||
                          remoteConfig.isError ||
                          preferenceCommand.blocked ||
                          backupPolicy.isPending
                        }
                        className={INPUT}
                      >
                        {CURRENCY_OPTIONS.map((opt) => (
                          <option key={opt.code} value={opt.code}>
                            {opt.label}
                          </option>
                        ))}
                      </select>
                    </div>
                  </div>
                </SettingsCard>

                {/* Card metrics picker */}
                <section
                  className="settings-card scroll-mt-4"
                  role="group"
                  aria-label={uiText("Model card metrics")}
                >
                  <SettingsGroupHead
                    placement="outside"
                    title={uiText("Model card metrics")}
                    description={uiText(
                      "Select a sample value to change the metric shown on your model cards.",
                    )}
                    action={
                      <button type="button" onClick={resetCardMetrics} className={BTN_SECONDARY}>
                        {uiText("Reset metrics")}
                      </button>
                    }
                  />
                  <CardMetricsEditor
                    metrics={cardMetricsInDisplayOrder(cardMetrics)}
                    onChange={updateCardMetric}
                    showPreviewLabel={previewPreferences.showCardPreviewLabel}
                    onShowPreviewLabelChange={(showCardPreviewLabel) =>
                      savePreviewPreference({ showCardPreviewLabel })
                    }
                  />
                </section>

                <SettingsCard
                  title={uiText("Model metadata")}
                  description={uiText("Choose which metadata fields appear on model detail pages.")}
                  action={
                    <>
                      <button
                        type="button"
                        onClick={() => setAllMetadataPreferences(true)}
                        className={BTN_SECONDARY}
                      >
                        {uiText("Show all")}
                      </button>
                      <button
                        type="button"
                        onClick={() => setAllMetadataPreferences(false)}
                        className={BTN_SECONDARY}
                      >
                        {uiText("Hide all")}
                      </button>
                      <button
                        type="button"
                        onClick={resetMetadataPreferences}
                        className={BTN_SECONDARY}
                      >
                        {uiText("Reset")}
                      </button>
                    </>
                  }
                >
                  <div className="space-y-3 py-4">
                    <p className="text-sm text-muted-foreground">
                      {uiText("{value1} of {value2} shown", {
                        value1: String(METADATA_FIELDS.filter((f) => metadataPrefs[f.id]).length),
                        value2: String(METADATA_FIELDS.length),
                      })}
                    </p>
                    <div className="grid gap-2 sm:grid-cols-2 lg:grid-cols-3">
                      {METADATA_FIELDS.map((field) => (
                        <label
                          key={field.id}
                          className="flex min-h-9 items-center gap-2 rounded-md border border-border bg-muted/30 px-3 py-1.5 text-sm text-foreground"
                        >
                          <Checkbox
                            checked={metadataPrefs[field.id]}
                            onChange={(visible) => updateMetadataPreference(field.id, visible)}
                            ariaLabel={field.label}
                          />
                          {field.label}
                        </label>
                      ))}
                    </div>
                  </div>
                </SettingsCard>
              </div>
            )}

            {activeSection === "gpu" && (
              <div className="settings-grouped">
                {user?.is_superuser && (
                  <SettingsCard
                    title={t("gpu.server.title")}
                    description={t("gpu.server.description")}
                    action={
                      <Button
                        variant="outline"
                        size="sm"
                        loading={computeRead.isFetching && !computeRead.isPending}
                        onClick={() => void computeRead.refetch()}
                      >
                        {t("gpu.server.refresh")}
                      </Button>
                    }
                  >
                    <GpuServerStatus read={computeRead} />
                  </SettingsCard>
                )}
                <SettingsCard
                  title={uiText("3D rendering")}
                  description={uiText("Choose how 3D models are rendered in this browser.")}
                  action={<SettingsScope scope="browser" />}
                >
                  <SettingsChoiceCards
                    label={uiText("Mesh renderer")}
                    value={previewPreferences.meshRenderer}
                    onChange={(value) =>
                      savePreviewPreference({
                        meshRenderer: selectedOption(MESH_RENDERERS, value),
                      })
                    }
                    options={[
                      {
                        value: "webgl",
                        label: uiText("WebGL compatibility"),
                        detail: uiText("Works on every supported browser."),
                      },
                      {
                        value: "auto",
                        label: uiText("Automatic · experimental"),
                        detail: uiText(
                          "WebGPU requires HTTPS or localhost. Unavailable devices use WebGL.",
                        ),
                      },
                      {
                        value: "webgpu",
                        label: uiText("WebGPU · experimental"),
                        detail: uiText("Fastest on recent GPUs. Unavailable devices use WebGL."),
                      },
                    ]}
                  />
                </SettingsCard>
              </div>
            )}

            {activeSection === "previews" && (
              <div className="settings-grouped">
                {user?.is_superuser && remoteConfig.isError && (
                  <ErrorState
                    message={t("settings.configLoadFailed")}
                    retryLabel={t("Retry")}
                    onRetry={() => void remoteConfig.refetch()}
                  />
                )}
                {user?.is_superuser && remoteConfig.isPending && (
                  <p role="status">{t("Loading…")}</p>
                )}

                <SettingsCard
                  title={uiText("Interactive previews")}
                  description={uiText(
                    "Balance sharpness against GPU use in the 3D Model and G-code viewers. This preference is saved in this browser.",
                  )}
                  action={<SettingsScope scope="browser" />}
                >
                  <div className="settings-preference-fields">
                    <div className="settings-preference-row">
                      <span>
                        {uiText("Preview quality")}
                        <span className="settings-row-hint">
                          {uiText("Performance 1× · Balanced 1.5× · High detail 2×")}
                        </span>
                      </span>
                      <SettingsSegmented
                        label={uiText("Preview quality")}
                        value={previewPreferences.previewQuality}
                        onChange={(value) =>
                          savePreviewPreference({
                            previewQuality: selectedOption(PREVIEW_QUALITIES, value),
                          })
                        }
                        options={[
                          { value: "performance", label: uiText("Performance · 1×") },
                          { value: "balanced", label: uiText("Balanced · 1.5×") },
                          { value: "detail", label: uiText("High detail · 2×") },
                        ]}
                      />
                    </div>
                  </div>
                </SettingsCard>

                <SettingsCard
                  title={uiText("Model preview images")}
                  description={uiText(
                    "Choose the resolution of generated Model card images. Higher settings take longer to render and use more memory and storage.",
                  )}
                  action={
                    <>
                      <SettingsScope scope="vault" />
                      <button
                        type="button"
                        onClick={recreateModelImages}
                        disabled={!user?.is_superuser || previewBusy !== null}
                        className={BTN_SECONDARY}
                      >
                        {previewBusy === "rebuild" && (
                          <Loader2 className="h-3.5 w-3.5 animate-spin" />
                        )}
                        {uiText("Recreate all images")}
                      </button>
                    </>
                  }
                >
                  <div className="settings-preference-fields">
                    <div className="settings-preference-row">
                      <span>
                        {uiText("Model image quality")}
                        <span className="settings-row-hint">
                          {uiText("Compact 320 × 240 · Standard 640 × 480 · High 1280 × 960")}
                        </span>
                      </span>
                      <SettingsSegmented
                        label={uiText("Model image quality")}
                        value={String(modelThumbnailWidth)}
                        onChange={(value) =>
                          saveModelThumbnailWidth(
                            selectedOption(MODEL_THUMBNAIL_WIDTHS, Number(value)),
                          )
                        }
                        disabled={
                          !user?.is_superuser ||
                          !remoteConfigData ||
                          remoteConfig.isError ||
                          previewBusy !== null ||
                          preferenceCommand.blocked ||
                          backupPolicy.isPending
                        }
                        options={[
                          ...(modelThumbnailWidth !== 320 &&
                          modelThumbnailWidth !== 640 &&
                          modelThumbnailWidth !== 1280
                            ? [
                                {
                                  value: String(modelThumbnailWidth),
                                  label: `${translateUiText(locale, "Custom")} · ${modelThumbnailWidth} × ${Math.round((modelThumbnailWidth * 3) / 4)}`,
                                },
                              ]
                            : []),
                          { value: "320", label: uiText("Compact · 320 × 240") },
                          { value: "640", label: uiText("Standard · 640 × 480") },
                          { value: "1280", label: uiText("High · 1280 × 960") },
                        ]}
                      />
                    </div>
                    <div className="settings-preference-row">
                      <span>
                        {uiText("Supersampling")}
                        <span className="settings-row-hint">
                          {uiText(
                            "Smoother edges take longer to render. Applies to Compact and Standard; High always renders at 1×.",
                          )}
                        </span>
                      </span>
                      <SettingsSegmented
                        label={uiText("Supersampling")}
                        value={thumbnailSupersample}
                        onChange={(value) =>
                          saveThumbnailSupersample(selectedOption(THUMBNAIL_SUPERSAMPLES, value))
                        }
                        disabled={
                          !user?.is_superuser ||
                          !remoteConfigData ||
                          remoteConfig.isError ||
                          previewBusy !== null ||
                          preferenceCommand.blocked ||
                          backupPolicy.isPending
                        }
                        options={[
                          { value: "1x", label: uiText("1×") },
                          { value: "1.5x", label: uiText("1.5×") },
                          { value: "2x", label: uiText("2×") },
                        ]}
                      />
                    </div>
                    <div className="settings-preference-row settings-preference-row--stack">
                      <span>
                        {uiText("Multi-angle previews")}
                        <span className="settings-row-hint">
                          {uiText(
                            "Start with one thumbnail for faster imports. Enable four angle views, optionally adding top and bottom. Existing Models update in the background.",
                          )}
                        </span>
                      </span>
                      <div
                        role="radiogroup"
                        aria-label={uiText("Multi-angle previews")}
                        className="grid w-full gap-2 @min-[36rem]:grid-cols-3"
                      >
                        {(["single", "oblique", "oblique-poles"] as const).map((mode) => {
                          const selected = selectedPreviewMode === mode;
                          return (
                            <button
                              key={mode}
                              type="button"
                              role="radio"
                              aria-checked={selected}
                              disabled={
                                !user?.is_superuser ||
                                !remoteConfigData ||
                                remoteConfig.isError ||
                                previewBusy !== null ||
                                preferenceCommand.blocked ||
                                backupPolicy.isPending
                              }
                              onClick={() => void saveMultiAnglePreviews(mode)}
                              className={cn(
                                "flex items-center gap-2.5 rounded-lg border px-3 py-2.5 text-left text-sm transition-colors duration-press focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring disabled:opacity-50",
                                selected
                                  ? "border-primary bg-primary/10"
                                  : "border-border bg-muted/30 hover:bg-popover-hover",
                              )}
                            >
                              <span
                                aria-hidden
                                className={cn(
                                  "flex size-4 shrink-0 items-center justify-center rounded-full border",
                                  selected ? "border-primary" : "border-border",
                                )}
                              >
                                {selected && <span className="size-2 rounded-full bg-primary" />}
                              </span>
                              {previewModeLabel(mode)}
                            </button>
                          );
                        })}
                      </div>
                    </div>
                    <div className="settings-preference-row">
                      <span>
                        {uiText("Recreate embedded covers")}
                        <span className="settings-row-hint">
                          {uiText(
                            "Turn on to render new covers for 3MF files with a built-in picture. Turning off restores the built-in pictures. Covers update in the background.",
                          )}
                        </span>
                      </span>
                      <SettingsSwitch
                        label={uiText("Recreate embedded covers")}
                        checked={recreateEmbeddedCovers}
                        onChange={(value) => void saveEmbeddedCoverPreference(value)}
                        disabled={
                          !user?.is_superuser ||
                          !remoteConfigData ||
                          remoteConfig.isError ||
                          previewBusy !== null ||
                          preferenceCommand.blocked ||
                          backupPolicy.isPending
                        }
                      />
                    </div>
                    <p className="settings-footnote">
                      {uiText(
                        "Quality changes apply to new images. Recreate all images to update existing Models in the background.",
                      )}
                    </p>
                  </div>
                </SettingsCard>

                {user?.is_superuser && remoteConfigData?.preview_look && (
                  <PreviewAppearanceSettings
                    config={remoteConfigData}
                    disabled={
                      remoteConfig.isError ||
                      previewBusy !== null ||
                      preferenceCommand.blocked ||
                      backupPolicy.isPending
                    }
                  />
                )}
              </div>
            )}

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
                {trashRetentionBar}
                {trashCleanupDetails}
                {trashItemsCard}
              </div>
            )}

            {activeSection === "about" && (
              <div className="settings-grouped">
                <SettingsCard
                  title={uiText("Version")}
                  description={uiText(
                    "A self-hosted 3D printing workspace, from model library to printer.",
                  )}
                  action={
                    <div className="flex flex-wrap gap-2">
                      <a
                        href={`https://github.com/${GITHUB_REPO}`}
                        target="_blank"
                        rel="noreferrer noopener"
                        className={BTN_SECONDARY}
                      >
                        GitHub
                      </a>
                      <button
                        type="button"
                        onClick={() => void checkForUpdates(true)}
                        disabled={!user?.is_superuser || releaseChecking}
                        className={BTN_SECONDARY}
                      >
                        {releaseChecking && <Loader2 className="h-3.5 w-3.5 animate-spin" />}
                        {releaseChecking ? uiText("Checking") : uiText("Check for updates")}
                      </button>
                    </div>
                  }
                >
                  <div className="pb-2">
                    {releaseStatus?.status === "update_available" &&
                      releaseStatus.latest_version && (
                        <div
                          role="status"
                          className="my-2 flex flex-wrap items-center justify-between gap-3 rounded-md border border-border p-3"
                        >
                          <div className="flex min-w-0 items-start gap-2">
                            <CircleArrowUp
                              className="mt-0.5 h-4 w-4 shrink-0 text-foreground"
                              aria-hidden
                            />
                            <div>
                              <p className="text-field font-semibold text-foreground">
                                {uiText("Update available: v")}
                                {releaseStatus.latest_version}
                              </p>
                              <p className="settings-row-hint">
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
                    <div className="settings-readonly-row">
                      <div>
                        <p className="text-field font-medium text-foreground">
                          {uiText("Installed")}
                        </p>
                        <p className="settings-row-hint">
                          {releaseStatus?.status === "up_to_date"
                            ? uiText("Latest published release installed.")
                            : releaseStatus?.status === "unavailable"
                              ? uiText("Release check unavailable. Try again later.")
                              : uiText("API server status and version")}
                        </p>
                      </div>
                      <span className="font-mono text-field text-foreground">
                        {health?.version
                          ? uiText("v{value1}", { value1: health.version })
                          : uiText("Loading…")}
                      </span>
                    </div>
                    <div className="settings-readonly-row">
                      <p className="text-field font-medium text-foreground">{uiText("Source")}</p>
                      <span className="font-mono text-field text-foreground">
                        {GITHUB_REPO_LABEL}
                      </span>
                    </div>
                  </div>
                </SettingsCard>

                <SettingsCard
                  title={uiText("Latest changes")}
                  description={uiText("What changed in the current release")}
                >
                  {latestRelease && (
                    <div className="max-w-[80ch] py-4">
                      <p className="text-sm font-semibold text-foreground">
                        {uiText("v{value1}", { value1: String(latestRelease.version ?? "") })}
                        <span className="font-normal text-muted-foreground">
                          {" · "}
                          {knownUiText(latestRelease.date)}
                        </span>
                      </p>
                      <ul className="mt-2 list-disc space-y-1.5 pl-5 text-field text-foreground marker:text-muted-foreground">
                        {latestRelease.changes.map((change, i) => (
                          <li key={i}>{knownUiText(change)}</li>
                        ))}
                      </ul>
                    </div>
                  )}
                </SettingsCard>
              </div>
            )}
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
