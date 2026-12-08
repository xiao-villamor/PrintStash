import { uiText } from "@/lib/locale";
import type { PlannedSpoolRead, ReportedSpoolRead } from "@/types";

// Product names for providers known to report spools; any other is shown as reported.
const PROVIDER_LABELS = new Map([
  ["spoolman", "Spoolman"],
  ["filaman", "FilaMan"],
]);

function spoolText(spool: { spool_id: number; spool_name: string | null }): string {
  return spool.spool_name ? `${spool.spool_name} (#${spool.spool_id})` : `#${spool.spool_id}`;
}

function plannedText(spool: PlannedSpoolRead): string {
  return spool.tool_index === null
    ? spoolText(spool)
    : `${uiText("Tool {value1}", { value1: String(spool.tool_index) })}: ${spoolText(spool)}`;
}

/**
 * An attempt's two spool records, kept apart: what the operator planned, and
 * what the printer reported tracking. A report is a flat list per provider
 * and never claims which tool used which spool.
 */
export function PrintJobSpools({
  planned,
  reported,
}: {
  planned: readonly PlannedSpoolRead[];
  reported: readonly ReportedSpoolRead[];
}) {
  if (planned.length === 0 && reported.length === 0) return null;
  const providers = [...new Set(reported.map((spool) => spool.provider))];
  return (
    <dl className="grid gap-0.5 text-sm text-muted-foreground">
      {planned.length > 0 && (
        <div className="flex flex-wrap gap-x-1.5">
          <dt>{uiText("Planned spools")}:</dt>
          <dd className="break-words">{planned.map(plannedText).join(" · ")}</dd>
        </div>
      )}
      {providers.map((provider) => (
        <div key={provider} className="flex flex-wrap gap-x-1.5">
          <dt>
            {uiText("Reported by {value1}", {
              value1: PROVIDER_LABELS.get(provider) ?? provider,
            })}
            :
          </dt>
          <dd className="break-words">
            {reported
              .filter((spool) => spool.provider === provider)
              .map(spoolText)
              .join(" · ")}
          </dd>
        </div>
      ))}
    </dl>
  );
}
