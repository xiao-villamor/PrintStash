import { parseApiError, userMessage } from "@/lib/errors";
import { useFeatureText, type FeatureText } from "@/lib/feature-text";
import type english from "./messages/en.json";

export type SnapshotMessage = keyof typeof english;
export type SnapshotText = FeatureText<SnapshotMessage>;

const loaders = import.meta.glob<Record<SnapshotMessage, string>>("./messages/*.json", {
  import: "default",
});

const PROBLEMS = {
  rustic_unavailable: "problem.unavailable",
  rustic_version_unsupported: "problem.version",
  rustic_busy: "problem.busy",
  rustic_revision_changed: "problem.changed",
  rustic_repository_not_locked: "problem.changed",
  rustic_read_only: "problem.readOnly",
  rustic_replica_read_only: "problem.readOnly",
  rustic_repository_not_ready: "problem.readOnly",
  rustic_location_overlap: "problem.overlap",
  rustic_root_overlap: "problem.overlap",
  rustic_location_unavailable: "problem.place",
  rustic_location_unwritable: "problem.place",
  rustic_workspace_unavailable: "problem.place",
  rustic_export_location_unsafe: "problem.place",
  rustic_repository_not_empty: "problem.notEmpty",
  rustic_repository_exists: "problem.exists",
  rustic_repository_missing: "problem.missing",
  rustic_target_changed: "problem.target",
  rustic_password_invalid: "problem.password",
  rustic_password_rejected: "problem.password",
  rustic_repository_damaged: "problem.damaged",
  rustic_check_failed: "problem.damaged",
  rustic_repository_incompatible: "problem.incompatible",
  rustic_connection_disabled: "problem.connection",
  rustic_connection_invalid: "problem.connection",
  rustic_connection_missing: "problem.connection",
  rustic_connection_not_backup: "problem.connection",
  rustic_connection_unsupported: "problem.connection",
  rustic_storage_credentials_expired: "problem.connection",
  rustic_storage_authentication_failed: "problem.connection",
  rustic_storage_access_denied: "problem.connection",
  rustic_storage_signature_invalid: "problem.connection",
  rustic_repository_unavailable: "problem.storage",
  rustic_storage_unavailable: "problem.storage",
  rustic_timeout: "problem.storage",
  rustic_listing_failed: "problem.storage",
  rustic_init_failed: "problem.storage",
  rustic_storage_full: "problem.full",
  rustic_export_too_large: "problem.full",
  rustic_snapshot_missing: "problem.snapshot",
  rustic_snapshot_unavailable: "problem.snapshot",
  rustic_manifest_invalid: "problem.contents",
  rustic_manifest_mismatch: "problem.contents",
  rustic_manifest_unavailable: "problem.contents",
  rustic_export_invalid: "problem.contents",
  rustic_export_unreadable: "problem.contents",
  rustic_export_changed: "problem.contents",
  rustic_export_failed: "problem.contents",
  rustic_storage_mismatch: "problem.paths",
  rustic_backup_failed: "problem.create",
  rustic_backup_incomplete: "problem.create",
  rustic_capture_failed: "problem.create",
  rustic_source_changed: "problem.source",
  rustic_source_invalid: "problem.source",
  rustic_source_missing: "problem.source",
  rustic_copy_failed: "problem.copy",
  rustic_copy_unconfirmed: "problem.copy",
  rustic_primary_unavailable: "problem.primary",
  rustic_has_replicas: "problem.replicas",
  rustic_retry_unavailable: "problem.retry",
  rustic_cancelled: "problem.cancelled",
  rustic_capture_cancelled: "problem.cancelled",
  rustic_interrupted: "problem.cancelled",
  rustic_export_expired: "problem.export",
  rustic_export_not_found: "problem.export",
  rustic_export_missing: "problem.export",
  rustic_ambiguous_snapshot: "problem.review",
  rustic_catalog_conflict: "problem.review",
  rustic_review_required: "problem.review",
  rustic_output_invalid: "problem.review",
  rustic_output_too_large: "problem.review",
  rustic_repository_conflict: "problem.exists",
  rustic_copy_same_repository: "problem.exists",
  rustic_repository_changed: "problem.target",
  rustic_open_existing_required: "problem.openExisting",
  rustic_source_unsupported: "problem.sourceRemote",
  rustic_primary_failed: "problem.primaryFailed",
  rustic_export_exists: "problem.export",
  rustic_snapshot_required: "problem.snapshot",
  rustic_snapshot_id_invalid: "problem.snapshot",
  rustic_task_missing: "problem.cancelled",
  rustic_forget_failed: "problem.maintenance",
  rustic_forget_unconfirmed: "problem.maintenance",
  rustic_prune_failed: "problem.maintenance",
  rustic_restored: "problem.restored",
  backup_operation_in_progress: "problem.busy",
  backup_restore_failed: "problem.restore",
  restore_in_progress: "problem.unfinished",
  restore_recovery_required: "problem.unfinished",
  restore_database_state_unknown: "problem.recovery",
  restore_journal_invalid: "problem.recovery",
  restore_journal_mismatch: "problem.recovery",
  rustic_location_invalid: "location.invalid",
  rustic_repository_locked: "locked.hint",
} satisfies Record<string, SnapshotMessage>;

export function useSnapshotText(): SnapshotText | null {
  return useFeatureText("snapshots", loaders);
}

function isKnownProblem(code: string): code is keyof typeof PROBLEMS {
  return Object.hasOwn(PROBLEMS, code);
}

export function snapshotProblem(text: SnapshotText, code: string): string {
  return isKnownProblem(code) ? text(PROBLEMS[code]) : userMessage(new Error(code));
}

export function snapshotFailure(text: SnapshotText, cause: unknown): string {
  const { code } = parseApiError(cause);
  return isKnownProblem(code) ? text(PROBLEMS[code]) : userMessage(cause);
}
