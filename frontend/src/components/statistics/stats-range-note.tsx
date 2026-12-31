import type { ReactNode } from "react";
import { COST_REPORT_MAX_DAYS } from "@/lib/api/cost-reports";
import { formatNumber } from "@/lib/format";
import { useUiLocale } from "@/lib/i18n";
import { Link } from "@/lib/link";
import { uiText } from "@/lib/locale";
import { enterReport, instantRange, readReportWindow } from "@/lib/report-period";
import type { StatsRange } from "@/lib/stats-range";
import { statsRangeName } from "@/lib/stats-range-name";
import type { LeftOutPrintsRead } from "@/types";

const REPORT_PARAMS = ["tab", "view", "report", "reportMetric", "reportGap", "lot"];

function Note({ children, href, action }: { children: ReactNode; href: string; action: string }) {
  return (
    <div
      role="note"
      className="flex flex-wrap items-center gap-x-3 gap-y-1 rounded-lg border bg-card px-4 py-2.5 text-sm"
    >
      <p className="min-w-0 flex-1 basis-80 text-pretty text-muted-foreground">{children}</p>
      <Link href={href} className="font-medium underline underline-offset-4">
        {action}
      </Link>
    </div>
  );
}

/** Costs shows other days than Statistics did, because a report cannot cover them. */
export function StatsRangeNote({ range, params }: { range: StatsRange; params: URLSearchParams }) {
  useUiLocale();
  const back = new URLSearchParams(params);
  for (const name of REPORT_PARAMS) back.delete(name);
  const name = statsRangeName(range);
  return (
    <Note href={`/statistics?${back}`} action={uiText("costReports.backToRange", { range: name })}>
      {uiText("costReports.rangeUncovered", { range: name, limit: COST_REPORT_MAX_DAYS })}
    </Note>
  );
}

/** A Statistics tab counts whole days, so it cannot show an exact report's hours. */
export function ExactReportNote({ range, params }: { range: StatsRange; params: URLSearchParams }) {
  const locale = useUiLocale();
  const exact = readReportWindow(params);
  if (!exact) return null;
  const back = new URLSearchParams(params);
  back.set("tab", "costs");
  back.set("view", "reports");
  return (
    <Note href={`/statistics?${back}`} action={uiText("stats.range.backToReport")}>
      {uiText("stats.range.reportWindow", {
        window: instantRange(exact.filters, locale),
        range: statsRangeName(range),
      })}
    </Note>
  );
}

/** Finished prints the totals skip, with the report that still counts them. */
export function LeftOutNote({
  prints,
  params,
}: {
  prints: LeftOutPrintsRead[];
  params: URLSearchParams;
}) {
  useUiLocale();
  if (prints.length === 0) return null;
  const report = enterReport(params);
  report.set("tab", "costs");
  report.set("view", "reports");
  report.set("report", "prints");
  return (
    <Note href={`/statistics?${report}`} action={uiText("stats.leftOut.compare")}>
      {prints.map(({ reason, completed, failed, cancelled }) => (
        <span key={reason} className="block">
          {uiText(`stats.leftOut.${reason}`, {
            completed: formatNumber(completed),
            failed: formatNumber(failed),
            cancelled: formatNumber(cancelled),
          })}
        </span>
      ))}
    </Note>
  );
}
