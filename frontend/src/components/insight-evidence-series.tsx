import { useQuery } from "@tanstack/react-query";

import { Sparkline } from "@/components/statistics/sparkline";
import { dailyAnalyticsValues } from "@/lib/analytics-values";
import { getInsightSeries, type InsightSeriesMetric } from "@/lib/api/analytics";
import { uiText } from "@/lib/locale";
import { insightKeys } from "@/lib/queries/insights";

/** The days behind one finding, as a sparkline sized for a table cell. */
export function InsightEvidenceSeries({
  id,
  observedThrough,
  metric,
  label,
}: {
  id: number;
  observedThrough: string;
  metric: InsightSeriesMetric;
  label: string;
}) {
  const { data, isPending, isError } = useQuery({
    queryKey: [...insightKeys, "series", metric, id, observedThrough],
    queryFn: ({ signal }) => getInsightSeries(metric, id, observedThrough, signal),
    retry: false,
  });
  if (isError || !data?.rows.length) {
    return (
      <span className="text-xs text-muted-foreground">
        {isPending ? <span className="sr-only">{uiText("Loading evidence…")}</span> : "—"}
      </span>
    );
  }
  const values = dailyAnalyticsValues(
    data.from,
    data.to,
    data.rows.map(({ keys, values: { observation } }) => [
      keys.bucket,
      "value" in observation ? observation.value : observation.numerator / observation.denominator,
    ]),
  );
  const largest = Math.max(...values.flatMap((value) => (value === null ? [] : [value])));
  return <Sparkline values={values} label={label} max={Number.isFinite(largest) ? largest : 1} />;
}
