import type { MessageKey } from "@/lib/locale";
import type { ArchiveSkipReason } from "@/types";

/** Why a part of an archive was not opened, as a review or a scan reports it. */
export const ARCHIVE_SKIP_REASONS = {
  layer_limit: "Inside too many archives",
  encrypted: "Password-protected",
  corrupt: "Damaged or unreadable",
  unsupported_format: "Archive format not supported",
  format_unavailable: "This server can't extract this format",
  too_many_entries: "Too many files",
  too_large: "Too large when extracted",
  compression_ratio: "Expands far more than its size",
  path_too_deep: "File paths too long or too deep",
  unsafe_entry: "Contains an unsafe file path",
  duplicate_entry: "Paths clash with other files",
} as const satisfies Record<ArchiveSkipReason, MessageKey>;

export function isArchiveSkipReason(value: string): value is ArchiveSkipReason {
  return Object.hasOwn(ARCHIVE_SKIP_REASONS, value);
}
