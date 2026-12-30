import { uiText } from "@/lib/locale";
import type { FileRevisionStatus } from "@/types";

const REVISION_STATUS_LABELS = {
  known_good: "Known good",
  needs_test: "Needs test",
  failed: "revision.failed",
  archived: "Archived",
} as const satisfies Record<FileRevisionStatus, string>;

export function revisionStatusLabel(status: FileRevisionStatus | null): string {
  return uiText(status ? REVISION_STATUS_LABELS[status] : "Unmarked");
}
