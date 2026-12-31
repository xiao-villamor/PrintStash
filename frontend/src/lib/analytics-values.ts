const DAY_MS = 86_400_000;

export interface DailyCount {
  bucket: string;
  flagged: number;
  rest: number;
}

export function dailyCounts(
  from: string,
  to: string,
  rows: readonly { bucket: string; flagged: number; total: number }[],
  leastDays = 30,
): DailyCount[] {
  const byDay = new Map(rows.map((row) => [row.bucket, row]));
  const end = Date.parse(to);
  const recent = end - leastDays * DAY_MS;
  const first = Math.min(...rows.map((row) => Date.parse(`${row.bucket}T00:00:00Z`)), recent);
  const start = Date.parse(
    `${new Date(Math.max(Date.parse(from), first)).toISOString().slice(0, 10)}T00:00:00Z`,
  );
  return Array.from({ length: Math.max(0, Math.ceil((end - start) / DAY_MS)) }, (_, index) => {
    const bucket = new Date(start + index * DAY_MS).toISOString().slice(0, 10);
    const day = byDay.get(bucket);
    return { bucket, flagged: day?.flagged ?? 0, rest: day ? day.total - day.flagged : 0 };
  });
}
