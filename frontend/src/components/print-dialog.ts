import { formatPlateEstimate } from "@/components/model-detail/format-plate-estimate";
import type { GcodePlateMetadata } from "@/lib/api/plates";
import { uiText } from "@/lib/locale";
import type { JobPriority } from "@/types";

/**
 * One size for every way into a print, so the dialog stays still when the
 * reader changes between sending and queueing.
 */
export const printDialogSize = {
  className: "h-180 max-w-220",
  bodyClassName: "queue-compose-body flex-1 p-0",
};

type PlateEstimate = Partial<Pick<GcodePlateMetadata, "estimated_time_s" | "filament_weight_g">>;

/** What one copy takes: “11h 0m” and “260 g”, leaving out what is unknown. */
export function plateFacts(
  estimate: PlateEstimate | null | undefined,
  correctedSeconds?: number,
): string[] {
  const time =
    correctedSeconds === undefined
      ? estimate?.estimated_time_s != null &&
        formatPlateEstimate("estimated_time_s", estimate.estimated_time_s)
      : `${formatPlateEstimate("estimated_time_s", correctedSeconds)} ${uiText("(corrected)")}`;
  const filament =
    estimate?.filament_weight_g != null &&
    formatPlateEstimate("filament_weight_g", estimate.filament_weight_g);
  return [...(time ? [time] : []), ...(filament ? [filament] : [])];
}

/** “Goes last in the queue · 11h 0m · 260 g”, read before a print is queued. */
export function queueSummary({
  priority,
  start,
  copies,
  facts,
}: {
  priority: JobPriority;
  start: string | null;
  copies: number;
  /** What one copy takes. */
  facts: readonly string[];
}) {
  const place = start
    ? uiText("fleet.start.starts", { when: start })
    : uiText(priority === "rush" ? "queue.placeRush" : "queue.placeLast");
  return [place, ...facts.map((fact) => (copies > 1 ? `${copies} × ${fact}` : fact))].join(" · ");
}

/** The copies typed so far, or null while they are not a whole number above zero. */
export function copyCount(text: string): number | null {
  const count = Number(text);
  return Number.isSafeInteger(count) && count > 0 ? count : null;
}
