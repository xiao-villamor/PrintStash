/** The page supplies a visible label when the progress needs its own announcement. */
export function PrinterProgress({ value, labelledBy }: { value: number; labelledBy?: string }) {
  const percent = Math.max(0, Math.min(100, value));
  return (
    <div
      aria-hidden={labelledBy ? undefined : true}
      role={labelledBy ? "progressbar" : undefined}
      aria-labelledby={labelledBy}
      aria-valuenow={labelledBy ? percent : undefined}
      className="h-1.5 overflow-hidden bg-muted"
    >
      <div
        className="h-full origin-left bg-chart-blue transition-transform duration-fast ease-out motion-reduce:transition-none"
        style={{ transform: `scaleX(${percent / 100})` }}
      />
    </div>
  );
}
