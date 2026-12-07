import { useQuery } from "@tanstack/react-query";

import { AnalyticsSparkline } from "@/components/analytics-sparkline";
import { dailyAnalyticsValues } from "@/lib/analytics-values";
import { getInsightSeries, type InsightSeriesMetric } from "@/lib/api/analytics";
import { uiText } from "@/lib/locale";
import { insightKeys } from "@/lib/queries/insights";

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
      <p className="text-xs text-muted-foreground">
        {uiText(isPending ? "Loading evidence…" : "No series is available.")}
      </p>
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
  return (
    <div>
      <p className="text-xs text-muted-foreground">{label}</p>
      <AnalyticsSparkline values={values} label={label} />
    </div>
  );
}
