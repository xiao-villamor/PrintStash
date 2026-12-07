import type { QueueAdvice } from "@/lib/api/fleet";
import { formatDuration } from "@/lib/format";
import { Link } from "@/lib/link";
import { uiText } from "@/lib/locale";

export function QueueHistoryAdvice({
  risk,
  printerId,
}: {
  risk: QueueAdvice["risk"];
  printerId: number;
}) {
  if (!risk) return null;
  return (
    <div role="status" className="space-y-1 rounded-md border border-warning/40 p-2 text-xs">
      <div className="font-medium text-warning">
        {uiText("{value1} of {value2} previous prints failed with this combination.", {
          value1: risk.failed,
          value2: risk.failed + risk.completed,
        })}
      </div>
      <Link
        target="_blank"
        rel="noopener"
        className="underline"
        href={`/printers/${printerId}?tab=jobs`}
      >
        {uiText("View print history")}
      </Link>
    </div>
  );
}

export function QueueCorrectedEstimate({
  estimate,
}: {
  estimate: NonNullable<QueueAdvice["estimate"]>;
}) {
  return (
    <>
      {formatDuration(estimate.corrected_seconds)}{" "}
      <span className="text-muted-foreground">{uiText("(corrected)")}</span>
    </>
  );
}
