import { useUiLocale } from "@/lib/i18n";
import { uiText } from "@/lib/locale";
import type { PlannedSpoolRead, ReportedSpoolRead } from "@/types";

// Product names for providers known to report spools; any other is shown as reported.
const SPOOLMAN_PROVIDER = "spoolman";
const PROVIDER_LABELS = new Map([["filaman", "FilaMan"]]);

function spoolText(spool: { spool_id: number; spool_name: string | null }): string {
  return spool.spool_name ? `${spool.spool_name} (#${spool.spool_id})` : `#${spool.spool_id}`;
}

function plannedText(spool: PlannedSpoolRead): string {
  return spool.tool_index === null
    ? spoolText(spool)
    : uiText("printJob.toolSpool", { tool: spool.tool_index, spool: spoolText(spool) });
}

function reportedSpoolmanNumbers(reported: readonly ReportedSpoolRead[]): string {
  const numbers = new Set(
    reported.filter((spool) => spool.provider === SPOOLMAN_PROVIDER).map((spool) => spool.spool_id),
  );
  return [...numbers].map((number) => `#${number}`).join(" · ");
}

export function ReportedSpoolmanHint({ reported }: { reported: readonly ReportedSpoolRead[] }) {
  useUiLocale();
  const numbers = reportedSpoolmanNumbers(reported);
  if (!numbers) return null;
  return (
    <p className="wrap-anywhere text-xs text-muted-foreground">
      {uiText("printJob.unverifiedSpoolmanNumbers")} {numbers}
    </p>
  );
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
  useUiLocale();
  if (planned.length === 0 && reported.length === 0) return null;
  const providers = [...new Set(reported.map((spool) => spool.provider))];
  return (
    <dl className="grid gap-0.5 text-sm text-muted-foreground">
      {planned.length > 0 && (
        <div className="flex flex-wrap gap-x-1.5">
          <dt>{uiText("printJob.plannedSpoolsLabel")}</dt>
          <dd className="break-words">{planned.map(plannedText).join(" · ")}</dd>
        </div>
      )}
      {providers.map((provider) => (
        <div key={provider} className="flex flex-wrap gap-x-1.5">
          <dt>
            {provider === SPOOLMAN_PROVIDER
              ? uiText("printJob.unverifiedSpoolmanNumbers")
              : uiText("printJob.reportedSpoolsLabel", {
                  provider: PROVIDER_LABELS.get(provider) ?? provider,
                })}
          </dt>
          <dd className="break-words">
            {provider === SPOOLMAN_PROVIDER
              ? reportedSpoolmanNumbers(reported)
              : reported
                  .filter((spool) => spool.provider === provider)
                  .map(spoolText)
                  .join(" · ")}
          </dd>
        </div>
      ))}
    </dl>
  );
}
