import { useQuery } from "@tanstack/react-query";

import { dayLabel } from "@/components/statistics/chart-format";
import { OUTCOMES, OutcomesChart } from "@/components/statistics/outcomes-chart";
import { StatsPanel } from "@/components/statistics/stats-panel";
import { ErrorState } from "@/components/ui/error-state";
import { dailyCounts } from "@/lib/analytics-values";
import { getInsightSeries } from "@/lib/api/analytics";
import { formatNumber } from "@/lib/format";
import {
  comparisonHeading,
  comparisonOf,
  dayWords,
  insightLabel,
  type MeasuredInsight,
} from "@/lib/insight-comparison";
import { isDuration } from "@/lib/insight-groups";
import { uiText } from "@/lib/locale";
import { insightKeys } from "@/lib/queries/insights";
import { cn } from "@/lib/utils";

const CHART_HEIGHT = 150;

function percent(value: number) {
  return formatNumber(value, { style: "percent", maximumFractionDigits: 1 });
}

function intervalText(side: string, rate: MeasuredInsight["cohort"]) {
  return uiText("insights.sideInterval", {
    side,
    rate: percent(rate.value),
    low: percent(rate.ci95[0]),
    high: percent(rate.ci95[1]),
  });
}

export function InsightDayChart({
  finding,
  subject,
}: {
  finding: MeasuredInsight;
  subject: string;
}) {
  const metric = isDuration(finding) ? "duration_accuracy" : finding.metric;
  const series = useQuery({
    queryKey: [...insightKeys, "series", metric, finding.id, finding.observed_through],
    queryFn: ({ signal }) => getInsightSeries(metric, finding.id, finding.observed_through, signal),
    retry: false,
  });
  const words = dayWords(finding);
  const named = { completed: words.rest, failed: words.flagged };
  const title = uiText("insights.dayByDay", { finding: insightLabel(finding) });
  const heading = comparisonHeading(comparisonOf(finding));
  const days = series.data
    ? dailyCounts(
        series.data.from,
        series.data.to,
        series.data.rows.flatMap(({ keys, values: { observation } }) =>
          "numerator" in observation && keys.bucket
            ? [
                {
                  bucket: String(keys.bucket),
                  flagged: observation.numerator,
                  total: observation.denominator,
                },
              ]
            : [],
        ),
      )
    : [];
  const recorded = days.some((day) => day.flagged + day.rest > 0);
  return (
    <StatsPanel
      title={
        <>
          {title} <span className="font-normal text-muted-foreground">{subject}</span>
        </>
      }
      status={
        <ul className="flex flex-wrap items-center gap-x-4 gap-y-1">
          {OUTCOMES.map(({ key, swatch }) =>
            key === "cancelled" ? null : (
              <li key={key} className="flex items-center gap-1.5">
                <span aria-hidden className={cn("size-2 rounded-sm", swatch)} />
                {named[key]}
              </li>
            ),
          )}
        </ul>
      }
    >
      <figure aria-label={title} className="m-0 space-y-2 px-4 pt-2 pb-3">
        <div className="grid items-center" style={{ minHeight: CHART_HEIGHT }}>
          {series.isError ? (
            <ErrorState
              message={uiText("insights.daysFailed")}
              onRetry={() => void series.refetch()}
            />
          ) : recorded ? (
            <OutcomesChart
              rows={days.map(({ bucket, flagged, rest }) => ({
                bucket,
                completed: rest,
                failed: flagged,
                cancelled: 0,
              }))}
              step="day"
              label={title}
              height={CHART_HEIGHT}
              formatBucket={dayLabel}
              words={named}
            />
          ) : (
            <p role="status" className="text-sm text-muted-foreground">
              {series.isPending ? uiText("Loading evidence…") : uiText("insights.noDays")}
            </p>
          )}
        </div>
        <figcaption className="flex flex-wrap gap-x-4 gap-y-1 text-xs text-muted-foreground">
          <span>{intervalText(heading.cohort, finding.cohort)}</span>
          <span>{intervalText(heading.reference, finding.reference)}</span>
        </figcaption>
      </figure>
    </StatsPanel>
  );
}
