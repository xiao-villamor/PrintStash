import { cn } from "../lib/utils";

/** A short, always visible single choice: one tray, one option filled. */
export function Segmented<T extends string>({
  label,
  value,
  options,
  onChange,
  disabled = false,
  fill = false,
  className,
}: {
  label: string;
  /** Undefined when the current value is none of the options, or still loading. */
  value: T | undefined;
  options: readonly { value: T; label: string }[];
  onChange: (value: T) => void;
  disabled?: boolean;
  fill?: boolean;
  className?: string;
}) {
  return (
    <div
      role="radiogroup"
      aria-label={label}
      className={cn(
        "max-w-full flex-wrap gap-0.5 rounded-md border border-border bg-card p-0.5",
        fill ? "flex" : "inline-flex",
        className,
      )}
    >
      {options.map((option) => {
        const selected = option.value === value;
        return (
          <button
            key={option.value}
            type="button"
            role="radio"
            aria-checked={selected}
            disabled={disabled}
            onClick={() => onChange(option.value)}
            className={cn(
              "h-7.5 shrink-0 whitespace-nowrap rounded-md px-3 text-sm font-medium transition-[color,background-color] duration-press focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring disabled:opacity-50",
              selected
                ? "bg-accent text-accent-foreground"
                : "text-muted-foreground hover:text-foreground",
              fill && "flex-1",
            )}
          >
            {option.label}
          </button>
        );
      })}
    </div>
  );
}
