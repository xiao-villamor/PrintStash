import { cn } from "@/lib/utils";

/** A compact single choice for a chart's time window, shown in the section heading. */
export function RangeSegments<T extends string>({
  label,
  value,
  options,
  onChange,
}: {
  label: string;
  /** Undefined when the shown window is none of the options, such as a zoom. */
  value: T | undefined;
  options: readonly { value: T; label: string }[];
  onChange: (value: T) => void;
}) {
  return (
    <div
      role="radiogroup"
      aria-label={label}
      className="inline-flex max-w-full flex-wrap gap-0.5 rounded-md border border-border bg-card p-0.5"
    >
      {options.map((option) => {
        const selected = option.value === value;
        return (
          <button
            key={option.value}
            type="button"
            role="radio"
            aria-checked={selected}
            onClick={() => onChange(option.value)}
            className={cn(
              "h-6 shrink-0 whitespace-nowrap rounded px-2 text-xs font-medium tabular-nums transition-[color,background-color] duration-press focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring",
              selected
                ? "bg-accent text-accent-foreground"
                : "text-muted-foreground hover:text-foreground",
            )}
          >
            {option.label}
          </button>
        );
      })}
    </div>
  );
}
