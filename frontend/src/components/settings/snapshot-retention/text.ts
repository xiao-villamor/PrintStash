import { parseApiError, userMessage } from "@/lib/errors";
import { useFeatureText, type FeatureText } from "@/lib/feature-text";
import type english from "./messages/en.json";

type RetentionMessage = keyof typeof english;
export type RetentionText = FeatureText<RetentionMessage>;

const loaders = import.meta.glob<Record<RetentionMessage, string>>("./messages/*.json", {
  import: "default",
});

const REFUSALS = new Map<string, RetentionMessage>([
  ["rustic_busy", "failure.busy"],
  ["rustic_retention_busy", "failure.busy"],
  ["rustic_retention_restore_pending", "failure.restore"],
  ["rustic_retention_inventory_incomplete", "failure.inventory"],
  ["rustic_retention_not_owner", "failure.owner"],
  ["rustic_retention_unverified", "failure.unverified"],
  ["rustic_retention_nothing_to_remove", "failure.changed"],
  ["rustic_retention_prune_not_ready", "failure.changed"],
  ["rustic_retention_request_invalid", "failure.changed"],
  ["rustic_retention_stale", "failure.changed"],
  ["rustic_retention_token_expired", "failure.changed"],
  ["rustic_retention_token_invalid", "failure.changed"],
]);
const UNREADABLE = new Set([
  "rustic_connection_disabled",
  "rustic_listing_failed",
  "rustic_location_unavailable",
  "rustic_repository_unavailable",
  "rustic_storage_unavailable",
  "rustic_timeout",
]);
const REHEARSAL = "rustic_prune_preview_failed";
const CONFLICTS = [409, 422];

export function useRetentionText(): RetentionText | null {
  return useFeatureText("snapshot-retention", loaders);
}

function refusal(text: RetentionText, cause: unknown): string | null {
  const { code, status } = parseApiError(cause);
  const known = REFUSALS.get(code);
  if (known !== undefined) return text(known);
  return CONFLICTS.includes(status) ? text("failure.changed") : null;
}

export function previewFailure(text: RetentionText, cause: unknown): string {
  const { code } = parseApiError(cause);
  if (code === REHEARSAL) return text("failure.rehearsal");
  const unreadable = UNREADABLE.has(code);
  return refusal(text, cause) ?? (unreadable ? text("failure.unavailable") : userMessage(cause));
}

/** A cleanup that was not refused outright may have removed something before it failed. */
export function cleanupFailure(text: RetentionText, cause: unknown): string {
  const known = refusal(text, cause);
  if (known !== null) return known;
  const { status } = parseApiError(cause);
  return status >= 400 && status < 500 ? userMessage(cause) : text("failure.unfinished");
}
