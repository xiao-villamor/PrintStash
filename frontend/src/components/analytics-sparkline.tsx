import { Line, LineChart, ResponsiveContainer } from "recharts";

export function AnalyticsSparkline({
  values,
  label,
}: {
  values: readonly (number | null)[];
  label: string;
}) {
  return (
    <figure aria-label={label} className="min-w-0">
      <ResponsiveContainer width="100%" height={42}>
        <LineChart data={values.map((value) => ({ value }))} accessibilityLayer={false}>
          <Line
            dataKey="value"
            stroke="var(--chart-1)"
            strokeWidth={2}
            dot={{ r: 2, fill: "var(--chart-1)" }}
            connectNulls={false}
            isAnimationActive={false}
          />
        </LineChart>
      </ResponsiveContainer>
    </figure>
  );
}
