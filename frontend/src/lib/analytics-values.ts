/** A UTC calendar sparkline gives every day a position, including missing days. */
export function dailyAnalyticsValues(
  from: string,
  to: string,
  rows: Iterable<readonly [string, number | null]>,
) {
  const byDay = new Map(rows);
  const dayMs = 86_400_000;
  const start = Date.parse(`${from.slice(0, 10)}T00:00:00Z`);
  const end = Date.parse(to);
  return Array.from(
    { length: Math.ceil((end - start) / dayMs) },
    (_, index) => byDay.get(new Date(start + index * dayMs).toISOString().slice(0, 10)) ?? null,
  );
}
