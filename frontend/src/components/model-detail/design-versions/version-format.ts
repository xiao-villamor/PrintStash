import { formatCalendarDate, parseApiInstant } from "@/lib/format";
import { uiText } from "@/lib/locale";
import type { DesignVersionRead } from "@/types";

/** "v5" or "v5 · Lightweight braces". */
export function versionName(version: Pick<DesignVersionRead, "number" | "label">): string {
  return version.label
    ? uiText("designVersions.namedVersion", { number: version.number, label: version.label })
    : uiText("designVersions.version", { number: version.number });
}

export function versionTag(version: Pick<DesignVersionRead, "number">): string {
  return uiText("designVersions.version", { number: version.number });
}

export type VersionState = "active" | "archived" | "untested" | null;

/** Untested: no recorded print of any of its Revisions yet. */
export function versionState(version: DesignVersionRead): VersionState {
  if (version.is_active) return "active";
  if (version.archived_at) return "archived";
  return version.prints.completed + version.prints.failed === 0 ? "untested" : null;
}

export function versionDate(version: DesignVersionRead): string {
  const instant = parseApiInstant(version.created_at);
  return instant ? formatCalendarDate(instant.toISOString()) : "—";
}

/** "From v3 + v4", "Original" or "Existing files". */
export function versionOrigin(version: DesignVersionRead): string {
  if (version.parents.length) {
    return uiText("designVersions.from", {
      parents: version.parents.map((parent) => versionTag(parent)).join(" + "),
    });
  }
  return uiText(
    version.origin === "migrated" ? "designVersions.existingFiles" : "designVersions.original",
  );
}

/** "No G-code" when nothing can be printed, else the recorded print count. */
export function versionUse(version: DesignVersionRead): string {
  if (version.gcode_count === 0) return uiText("designVersions.noGcode");
  const prints = version.prints.completed + version.prints.failed;
  return uiText("designVersions.prints", { count: prints });
}
