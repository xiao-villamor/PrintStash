import { formatCalendarDate, formatNumber, formatPercent, parseApiInstant } from "@/lib/format";
import { uiText } from "@/lib/locale";
import type { DesignVersionRead } from "@/types";
import { formatPlateEstimate } from "../format-plate-estimate";

/** "v5" or "v5 · Lightweight braces". */
export function versionName(version: Pick<DesignVersionRead, "number" | "label">): string {
  return version.label
    ? uiText("designVersions.namedVersion", { number: version.number, label: version.label })
    : uiText("designVersions.version", { number: version.number });
}

export function versionTag(version: Pick<DesignVersionRead, "number">): string {
  return uiText("designVersions.version", { number: version.number });
}

export type VersionState = "active" | "archived" | "latest" | null;

/**
 * Latest: the newest version of its branch, which no version is based on yet.
 * Those are the candidates to try or activate; whether a version has printed
 * is already in its row.
 */
export function versionState(version: DesignVersionRead, tip: boolean): VersionState {
  if (version.is_active) return "active";
  if (version.archived_at) return "archived";
  return tip ? "latest" : null;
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

/** "3 of 4 succeeded · 75%", or why there is nothing to count. */
export function printOutcome(version: DesignVersionRead): string {
  const { completed, failed } = version.prints;
  const total = completed + failed;
  if (total === 0) return uiText("designVersions.notPrinted");
  return uiText("designVersions.printOutcome", {
    completed: formatNumber(completed),
    total: formatNumber(total),
    rate: formatPercent((completed / total) * 100),
  });
}

/**
 * Filament and time from the version's sliced G-code, each only when the
 * slicer recorded it; a version without G-code says so instead.
 */
export function slicerEstimate(version: DesignVersionRead): string {
  if (version.gcode_count === 0) return uiText("designVersions.noGcodeYet");
  const parts = [
    version.estimated_filament_g === null
      ? null
      : formatPlateEstimate("filament_weight_g", version.estimated_filament_g),
    version.estimated_time_s === null
      ? null
      : formatPlateEstimate("estimated_time_s", version.estimated_time_s),
  ].filter((part) => part !== null);
  return parts.length ? parts.join(" · ") : uiText("designVersions.estimateNotRecorded");
}
