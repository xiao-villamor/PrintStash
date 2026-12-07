/**
 * A thin trend line for a table cell. A bucket without a value is skipped, so
 * the line joins the measured points around it instead of dropping to zero.
 */
export function Sparkline({
  values,
  label,
  max = 1,
}: {
  values: readonly (number | null)[];
  label: string;
  /** The value drawn at the top edge; shares use the default of one. */
  max?: number;
}) {
  const top = max > 0 ? max : 1;
  const points = values
    .map((value, index) =>
      value === null
        ? null
        : `${(index / Math.max(1, values.length - 1)) * 100},${22 - (Math.min(value, top) / top) * 20}`,
    )
    .filter((point) => point !== null)
    .join(" ");
  return (
    <svg
      viewBox="0 0 100 24"
      preserveAspectRatio="none"
      className="h-6 w-full"
      role="img"
      aria-label={label}
    >
      <polyline
        points={points}
        fill="none"
        stroke="var(--chart-1)"
        strokeWidth={1.5}
        vectorEffect="non-scaling-stroke"
      />
    </svg>
  );
}
