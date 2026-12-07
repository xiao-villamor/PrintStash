import type { TelemetryStep } from "@/lib/api/analytics";
import { STEP_MS } from "@/features/printers/telemetry-delta";

export function supportsTelemetryStep(step: TelemetryStep, from: number, to: number) {
  if (!Number.isFinite(from) || !Number.isFinite(to) || from >= to) return false;
  const width = STEP_MS[step];
  if (width <= STEP_MS["1h"]) {
    const count = Math.ceil(to / width) - Math.floor(from / width);
    return count >= 30 && count <= 2000;
  }
  // The backend uses civil boundaries for these two steps, in the same
  // timezone supplied by this browser. Count actual boundaries across DST.
  const first = new Date(from);
  const day = new Date(first.getFullYear(), first.getMonth(), first.getDate() - 1);
  const hours = width / STEP_MS["1h"];
  let previous: number | undefined;
  let count = 0;
  while (count <= 2000) {
    for (let hour = 0; hour < 24; hour += hours) {
      const boundary = new Date(day.getFullYear(), day.getMonth(), day.getDate(), hour).getTime();
      if (previous !== undefined && boundary > previous && boundary > from) count += 1;
      if (boundary >= to) return count >= 30 && count <= 2000;
      if (previous === undefined || boundary > previous) previous = boundary;
    }
    day.setDate(day.getDate() + 1);
  }
  return false;
}
