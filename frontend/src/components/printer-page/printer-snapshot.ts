import { activePrintState } from "@/features/printers/telemetry";
import type { PrinterSnapshot } from "@/types";
import type { ProviderJsonObject, ProviderJsonValue } from "@/types/printers";

/**
 * A nested printer object inside a snapshot. `instanceof Object` is false for every
 * JSON scalar and for null, and `Array.isArray` peels off `toolhead.position` and
 * friends, leaving exactly the values that are worth merging into.
 */
export function isSnapshotSection(value: ProviderJsonValue): value is ProviderJsonObject {
  return value instanceof Object && !Array.isArray(value);
}

function mergeSnapshotField(
  previous: ProviderJsonValue,
  next: ProviderJsonValue,
): ProviderJsonValue {
  if (!isSnapshotSection(previous) || !isSnapshotSection(next)) return next;
  const merged: ProviderJsonObject = { ...previous };
  for (const k of Object.keys(next)) merged[k] = mergeSnapshotField(previous[k], next[k]);
  return merged;
}

/**
 * Apply a Moonraker `update` patch to the held snapshot without dropping untouched fields.
 * A patch carries only what changed, so nested objects merge key-by-key while arrays and
 * scalars replace the previous value wholesale. A new print starts without the statistics
 * of the one before it: an idle frame may still name that job and report its final layer.
 */
export function mergeSnapshot(previous: PrinterSnapshot, patch: PrinterSnapshot): PrinterSnapshot {
  const previousState = previous.print_stats?.state;
  const startsNewPrint =
    previousState !== undefined &&
    !activePrintState(previousState) &&
    activePrintState(patch.print_stats?.state) !== null;
  const base: PrinterSnapshot = startsNewPrint
    ? { ...previous, print_stats: undefined, virtual_sdcard: undefined }
    : previous;
  const out: PrinterSnapshot = { ...base };
  for (const key of Object.keys(patch)) out[key] = mergeSnapshotField(base[key], patch[key]);
  return out;
}

type PrintStats = NonNullable<PrinterSnapshot["print_stats"]> & ProviderJsonObject;

/**
 * Whether the reports describe another print or another state of it. The fields match the
 * provider identity the hub uses. A repeated filename can still be a new attempt, including
 * for providers with only an elapsed clock.
 */
export function printChanged(previous: PrintStats, current: PrintStats) {
  return (
    [
      "state",
      "filename",
      "run_id",
      "run_started_at",
      "external_task_id",
      "external_subtask_id",
      "external_project_id",
    ].some((key) => previous[key] !== current[key]) ||
    (previous.print_duration != null &&
      current.print_duration != null &&
      current.print_duration < previous.print_duration)
  );
}
