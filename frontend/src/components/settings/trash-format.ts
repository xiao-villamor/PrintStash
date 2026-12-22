import { formatBytes } from "@/components/settings/settings-format";
import type { useI18n } from "@/lib/i18n";
import { uiText } from "@/lib/locale";
import type { TrashRow } from "@/lib/queries/settings-trash";
import type { StorageCleanupStatus, TrashPurgeRead } from "@/types";

export function cleanupStatusMessage(
  t: ReturnType<typeof useI18n>["t"],
  result: TrashPurgeRead,
): string {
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

/** The GC plan's name for a Trash row's resource kind. */
export function gcResourceKind(row: TrashRow): string {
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
export function trashRowMeta(row: TrashRow): string[] {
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

export function trashRowSelectLabel(row: TrashRow): string {
  switch (row.kind) {
    case "model":
      return uiText("Select deleted model {value1}", { value1: row.name });
    case "multipart":
      return uiText("multipart.selectTrashed", { value1: row.name });
    case "collection":
      return uiText("trash.selectCollection", { value1: row.name });
  }
}

export function gcCandidateName(kind: string, id: number): string {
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
