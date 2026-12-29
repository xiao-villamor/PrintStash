import type { EditingBase } from "./editing";
import type { PricingRates } from "./production-costing";

/** Supersampling of generated studio covers; `2x` is the profile default. */
export type ThumbnailSupersample = "1x" | "1.5x" | "2x";

export type PreviewMode = "single" | "oblique" | "oblique-poles";

export interface SetupStatus {
  configured: boolean;
  setup_available?: boolean;
  recovery_required?: boolean;
  /** An owner was provisioned from VAULT_SETUP_ADMIN_* and must still choose storage. */
  storage_choice_required?: boolean;
  /** Why browser registration is refused on an unconfigured installation. */
  unavailable_reason?:
    | "disabled"
    | "untrusted_host"
    | "environment"
    | "admin_credentials_missing"
    | "admin_credentials_invalid"
    | "admin_credentials_without_environment_mode";
  /** Variables to fix when the first-run settings contradict each other (names only). */
  unavailable_variables?: string[];
  /** The host PrintStash saw, echoed so the explainer can name it. */
  observed_host?: string;
  user_count: number;
  default_data_dir?: string;
  default_thumb_dir?: string;
  current_data_dir?: string;
  current_thumb_dir?: string;
  current_storage_backend?: string;
  current_storage_provider?: string;
  current_storage_provider_config?: StorageProviderConfigValues;
  current_s3_bucket?: string;
  current_s3_endpoint_url?: string;
  current_s3_region?: string;
  current_backup_retention_days?: number;
  current_backup_s3_bucket?: string;
  current_backup_s3_endpoint_url?: string;
  current_backup_s3_region?: string;
  preview_appearance?: PreviewAppearance;
  preview_mode?: PreviewMode;
  telemetry_sampling?: SetupTelemetryStatus;
  /** The detection model this installation can run. Absent when it cannot. */
  failure_model?: SetupFailureModel;
  configured_at?: string | null;
}

export interface SetupFailureModel {
  size_bytes: number;
  source_url: string;
}

/** Whether and how often printer telemetry is sampled, chosen in the wizard. */
export interface SetupTelemetrySampling {
  enabled: boolean;
  interval: "5s" | "15s" | "30s" | "60s";
}

/** The wizard's starting telemetry choice, and whether this deployment can sample. */
export interface SetupTelemetryStatus extends SetupTelemetrySampling {
  available: boolean;
}

export interface SetupRequest {
  username: string;
  password: string;
  email?: string;
  preview_appearance?: PreviewAppearance;
  preview_mode?: PreviewMode;
  telemetry_sampling?: SetupTelemetrySampling;
  watch_prints?: boolean;
  storage_backend?: string;
  storage_provider?: string;
  storage_provider_config?: StorageProviderConfigValues;
  data_dir?: string;
  thumb_dir?: string;
  s3_bucket?: string;
  s3_endpoint_url?: string;
  s3_region?: string;
  s3_access_key?: string;
  s3_secret_key?: string;
  backup_retention_days?: number;
  backup_s3_bucket?: string;
  backup_s3_endpoint_url?: string;
  backup_s3_region?: string;
  backup_s3_access_key?: string;
  backup_s3_secret_key?: string;
}

export type SetupStorageRequest = Omit<
  SetupRequest,
  | "username"
  | "password"
  | "email"
  | "preview_appearance"
  | "preview_mode"
  | "telemetry_sampling"
  | "watch_prints"
>;

export interface SetupStorageCheck {
  ready: boolean;
  storage_provider: string;
  checks: { code: string; free_bytes: number | null }[];
}

export interface SetupResponse {
  storage_ready: boolean;
  configured: boolean;
  user_id: number;
  username: string;
  storage_backend: string;
  storage_provider: string;
  data_dir: string;
  thumb_dir: string;
  access_token: string;
  token_type: string;
}

export type PreviewLook =
  | "sky"
  | "printstash_blue"
  | "slate"
  | "graphite"
  | "sand"
  | "sage"
  | "clay"
  | "plum";

export interface PreviewAppearance {
  preview_look: PreviewLook;
  preview_floor_grid: boolean;
}

export interface VaultConfigRead extends EditingBase, PreviewAppearance {
  derivatives_mesh_enabled: boolean;
  derivatives_gcode_enabled: boolean;
  derivatives_toolpath_enabled: boolean;
  derivatives_previews_enabled: boolean;
  derivatives_previews_include_poles: boolean;
  prefer_rendered_3mf_preview: boolean;

  storage_backend: string;
  storage_provider: string;
  storage_provider_config: StorageProviderConfigValues;
  /** The stored provider row is damaged; storage stays offline until it is repaired. */
  storage_provider_unreadable: boolean;
  storage_tier: StorageTier;
  storage_operations?: StorageOperations;
  storage_warnings: string[];
  storage_unverified_acknowledged: boolean;
  data_dir: string;
  thumb_dir: string;
  s3_bucket: string;
  s3_endpoint_url: string;
  s3_region: string;
  s3_access_key: string;
  s3_secret_key: string;
  has_s3_access_key: boolean;
  has_s3_secret_key: boolean;
  backup_retention_days: number;
  automatic_backups_enabled: boolean;
  automatic_backup_time_utc: string;
  automatic_backup_last_attempt_at: string | null;
  manual_local_backup_enabled: boolean;
  automatic_local_backup_enabled: boolean;
  trash_retention_days: number;
  backup_s3_bucket: string;
  backup_s3_endpoint_url: string;
  backup_s3_region: string;
  backup_s3_access_key: string;
  backup_s3_secret_key: string;
  has_backup_s3_access_key: boolean;
  has_backup_s3_secret_key: boolean;
  has_backup_s3: boolean;
  auto_mark_known_good: boolean;
  external_libraries_enabled: boolean;
  currency: string;
  pricing_defaults: PricingRates;
  model_thumbnail_width: number;
  model_thumbnail_supersample: ThumbnailSupersample;
  oidc_enabled: boolean;
  oidc_issuer_url: string;
  oidc_client_id: string;
  has_oidc_client_secret: boolean;
  oidc_scopes: string;
  oidc_username_claim: string;
  oidc_groups_claim: string;
  oidc_admin_groups: string;
  oidc_display_name: string;
  oidc_redirect_uri: string;
  oidc_allow_insecure_http: boolean;
}

export interface VaultConfigUpdate extends Partial<PreviewAppearance> {
  derivatives_mesh_enabled?: boolean | null;
  derivatives_gcode_enabled?: boolean | null;
  derivatives_toolpath_enabled?: boolean | null;
  derivatives_previews_enabled?: boolean | null;
  derivatives_previews_include_poles?: boolean | null;
  prefer_rendered_3mf_preview?: boolean | null;

  storage_backend?: string;
  storage_provider?: string;
  storage_provider_config?: StorageProviderConfigValues;
  data_dir?: string;
  thumb_dir?: string;
  s3_bucket?: string;
  s3_endpoint_url?: string;
  s3_region?: string;
  s3_access_key?: string;
  s3_secret_key?: string;
  backup_retention_days?: number;
  automatic_backups_enabled?: boolean;
  automatic_backup_time_utc?: string;
  manual_local_backup_enabled?: boolean;
  automatic_local_backup_enabled?: boolean;
  trash_retention_days?: number;
  backup_s3_bucket?: string;
  backup_s3_endpoint_url?: string;
  backup_s3_region?: string;
  backup_s3_access_key?: string;
  backup_s3_secret_key?: string;
  auto_mark_known_good?: boolean;
  external_libraries_enabled?: boolean;
  currency?: string;
  pricing_defaults?: PricingRates;
  model_thumbnail_width?: 320 | 640 | 1280;
  model_thumbnail_supersample?: ThumbnailSupersample;
  oidc_enabled?: boolean;
  oidc_issuer_url?: string;
  oidc_client_id?: string;
  oidc_client_secret?: string;
  oidc_scopes?: string;
  oidc_username_claim?: string;
  oidc_groups_claim?: string;
  oidc_admin_groups?: string;
  oidc_display_name?: string;
  oidc_redirect_uri?: string;
  oidc_allow_insecure_http?: boolean;
}

export type StorageTier = "verified" | "guarded" | "unguarded";

/** Whether new files are accepted, and what has to happen if not; mirrors `StorageWriteState`. */
export type StorageWriteState = "ready" | "roots_unconfirmed" | "restart_pending" | "blocked";

export interface StorageHealthRead {
  ok: boolean;
  write_state?: StorageWriteState;
  backend?: string | null;
  provider?: string | null;
  data_dir?: string | null;
  thumb_dir?: string | null;
  tier?: StorageTier | string | null;
  warnings?: string[];
  diagnostics?: {
    root_bindings?: Record<string, string>;
    roots_ready?: boolean;
    probed?: boolean;
    /** Local storage only: whether staged imports reach the library by hard link. */
    staged_hardlink?: boolean;
    staging?: {
      role: "staging";
      path: string;
      fs_kind: string;
      hardlink: boolean;
      exclusive_create: boolean;
      directory_fsync: boolean;
    };
  };
}

export type StorageRootRole = "data" | "thumb";

export interface StorageRootEnrollmentRead {
  enrolled: boolean;
  role: StorageRootRole;
  restart_required: boolean;
}

export interface HealthResponse {
  status: string;
  name: string;
  version: string;
  capabilities?: {
    restart?: boolean;
  };
  storage?: StorageHealthRead;
  components?: {
    database?: { ok: boolean };
    storage?: StorageHealthRead;
  };
}

export type StorageProviderConfigValue = string | number | string[];
export type StorageProviderConfigValues = Record<string, StorageProviderConfigValue>;

export type ProviderCategory =
  | "this_machine"
  | "s3_compatible"
  | "nextcloud_webdav"
  | "nas_sftp"
  | "consumer_cloud";

export interface StorageProviderField {
  name: string;
  label: string;
  help: string;
  input_type: "text" | "password" | "url" | "number" | "path";
  required: boolean;
  secret: boolean;
  default?: string | number | null;
  options?: string[];
}

export interface StorageProvider {
  id: string;
  label: string;
  category: ProviderCategory;
  description: string;
  expected_tier: StorageTier;
  expected_tier_note: string;
  consequences: string[];
  documentation_url: string;
  available: boolean;
  selectable: boolean;
  /** Product maturity, independent from the measured storage safety tier. */
  support_level?: "stable" | "beta" | string;
  disabled_reason?: string | null;
  fields: StorageProviderField[];
  fields_by_use?: Record<string, StorageProviderField[]>;
  transport?: string;
  setup_guidance?: string;
  provider_documentation_url?: string;
  evidence?: "transport_tested" | "endpoint_required";
  delivery?: {
    signed_get: boolean;
    requires_endpoint_proof: boolean;
    requires_cors_proof: boolean;
    same_origin_fallback: boolean;
  };
  requirements?: Array<{ kind: string; fields: string[]; value?: string; message: string }>;
  uses?: Record<string, StorageUseAvailability>;
}

export interface StorageOperationResult {
  allowed: boolean;
  reason: string;
  confirmation_required: boolean;
}

export type StorageOperations = Record<
  "catalog_purge" | "physical_delete" | "automatic_retention" | "gc_witness",
  StorageOperationResult
>;

export interface StorageUseAvailability {
  dependency_installed: boolean;
  service_compiled: boolean;
  supported: boolean;
  available: boolean;
  endpoint_proven: boolean;
  reason: string;
}

export type ExternalLibraryCollectionMode = "mirror" | "single";

/** ignore: archive files are left out; list: each is shown in its folder for download. */
export type ExternalLibraryArchiveMode = "ignore" | "list" | "index";

// auto: watch only on local filesystems; events: always watch; off: never watch.
export type ExternalLibraryWatchMode = "auto" | "events" | "off";
export type LibrarySourceKind = "mounted" | "s3" | "webdav" | "sftp" | "gdrive";
export type StorageConnectionPurpose = "library" | "backup" | "both";
export type StorageConnectionConfigurationValue = string | number | boolean | null;
export type StorageConnectionConfiguration = Record<string, StorageConnectionConfigurationValue>;

export interface StorageConnection extends EditingBase {
  id: number;
  name: string;
  kind: Exclude<LibrarySourceKind, "mounted">;
  purpose: StorageConnectionPurpose;
  configuration: StorageConnectionConfiguration;
  secret_fields_set: string[];
  enabled: boolean;
  manual_backup_enabled: boolean;
  automatic_backup_enabled: boolean;
  uses?: Record<string, StorageUseAvailability>;
  source_operations?: StorageOperations;
}

// Detected filesystem class backing the root path.
export type ExternalLibraryFsKind = "local" | "network" | "unknown";

export type ExternalLibraryBindingState =
  | "bound"
  | "unbound"
  | "missing"
  | "unreadable"
  | "invalid"
  | "mismatch";

export interface ExternalLibraryScanSummary {
  added: number;
  updated: number;
  removed: number;
  skipped: number;
  /** Indexed files found at a new path (same bytes) and followed, not re-added. */
  moved?: number;
  /** Archive files the scan listed; absent from summaries of older scans. */
  archives?: number;
  /** Parts of indexed archives the scan could not open, counted by reason. */
  archive_skips?: Record<string, number>;
  /** Up to 20 sorted "archive/path: reason" lines from those skipped parts. */
  archive_skip_sample?: string[];
  errors: string[];
  error: string | null;
  aborted: boolean;
  /** Removals the absence guard refused; set when error is "mass_removal_blocked". */
  pending_removals?: number | null;
  /** Up to 20 sorted keys of the files the blocked scan found missing. */
  missing_sample?: string[];
  /** A finished remote scan that saw no model file at all (empty or wrong folder). */
  no_files_found?: boolean;
}

export interface ExternalLibrary extends EditingBase {
  id: number;
  name: string;
  root_path: string;
  source_kind?: LibrarySourceKind;
  connection_id?: number | null;
  source_prefix?: string;
  /** Read-only unless switched on: new revisions of its Models go to the vault. */
  writeback_enabled: boolean;
  enabled: boolean;
  scan_interval_minutes: number;
  scan_schedule: string;
  watch_mode: ExternalLibraryWatchMode;
  fs_kind: ExternalLibraryFsKind | null;
  watch_active: boolean;
  binding_state: ExternalLibraryBindingState;
  binding_reason: string | null;
  root_enrollable: boolean;
  /** Missing files a blocked full scan proposes to remove; null when nothing awaits approval. */
  pending_removal_count: number | null;
  /** Removals approved for the next full scan; null when none. */
  approved_removal_count: number | null;
  collection_mode: ExternalLibraryCollectionMode;
  target_collection_id: number | null;
  archive_mode: ExternalLibraryArchiveMode;
  last_scanned_at: string | null;
  // "partial" = scan completed but one or more files failed to index (terminal,
  // like "ok"); the backend uses it so a green status never hides a per-file error.
  last_scan_status: "ok" | "error" | "running" | "partial" | null;
  last_scan_summary: ExternalLibraryScanSummary | null;
}

export interface ExternalLibraryRootEnrollment {
  confirm_root_path: string;
}

export interface ExternalLibraryCreate {
  name: string;
  root_path?: string;
  source_kind?: LibrarySourceKind;
  connection_id?: number | null;
  source_prefix?: string;
  enabled?: boolean;
  scan_schedule?: string;
  watch_mode?: ExternalLibraryWatchMode;
  collection_mode?: ExternalLibraryCollectionMode;
  target_collection_id?: number | null;
  archive_mode?: ExternalLibraryArchiveMode;
}

export interface ExternalLibraryUpdate {
  name?: string;
  root_path?: string;
  source_prefix?: string;
  enabled?: boolean;
  writeback_enabled?: boolean;
  scan_schedule?: string;
  watch_mode?: ExternalLibraryWatchMode;
  collection_mode?: ExternalLibraryCollectionMode;
  target_collection_id?: number | null;
  archive_mode?: ExternalLibraryArchiveMode;
}

/** The format an archive file's name says it is. */
export type SourceArchiveFormat = "zip" | "tar" | "7z" | "rar";

/** An archive file a Library source holds, listed in its folder for download. */
export interface SourceArchive {
  id: number;
  name: string;
  format: SourceArchiveFormat;
  size_bytes: number;
  /** When the source last changed it; null when the source does not say. */
  modified_at: string | null;
  /** The folder's collection; null at the library root. */
  collection_id: number | null;
  library_id: number;
  library_name: string;
}

export interface SourceArchivePage {
  items: SourceArchive[];
  /** Archives in the folder, across every page. */
  total: number;
}

export interface OidcCheckRequest {
  issuer_url: string;
  allow_insecure_http: boolean;
}

/** What PrintStash found at a sign-in provider's public configuration. */
export type OidcCheckOutcome =
  | "ready"
  | "invalid_issuer"
  | "unreachable"
  | "issuer_mismatch"
  | "invalid_configuration";

export interface OidcCheckRead {
  outcome: OidcCheckOutcome;
}
