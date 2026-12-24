import { Check, ChevronDown } from "lucide-react";
import { useState, type ReactNode } from "react";
import { DropdownMenu } from "@/components/ui/dropdown-menu";
import { cn } from "@/lib/utils";

export interface AccessLevel<T extends string> {
  value: T;
  label: string;
  detail: string;
}

/** The access one person holds on one thing, explained where it is chosen. */
export function AccessMenu<T extends string>({
  label,
  value,
  levels,
  onChange,
  muted = false,
  disabled = false,
  children,
}: {
  label: string;
  value: T;
  levels: readonly AccessLevel<T>[];
  onChange: (value: T) => void;
  /** Quiet the value when it means no access at all. */
  muted?: boolean;
  disabled?: boolean;
  /** Further menu items after the levels; `close` dismisses the menu. */
  children?: (close: () => void) => ReactNode;
}) {
  const [open, setOpen] = useState(false);
  return (
    <DropdownMenu
      open={open}
      onOpenChange={setOpen}
      align="end"
      role="menu"
      aria-label={label}
      portal
      contentClassName="settings-access-menu rounded-lg border border-border bg-popover p-1 text-popover-foreground shadow-lg"
      trigger={
        <button
          type="button"
          data-menu-trigger
          aria-label={`${label}: ${levels.find((level) => level.value === value)?.label ?? value}`}
          aria-haspopup="menu"
          aria-expanded={open}
          disabled={disabled}
          onClick={() => setOpen((shown) => !shown)}
          className={cn(
            "inline-flex h-8 min-w-31 items-center justify-between gap-2 rounded-md border border-transparent bg-muted pe-2.5 ps-3 text-field font-medium transition-[color,background-color,border-color] duration-press hover:bg-accent focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring disabled:opacity-50 aria-expanded:border-input aria-expanded:bg-accent",
            muted && "text-muted-foreground",
          )}
        >
          {levels.find((level) => level.value === value)?.label}
          <ChevronDown className="size-3.5 shrink-0 text-muted-foreground" aria-hidden />
        </button>
      }
    >
      {levels.map((level) => (
        <button
          key={level.value}
          type="button"
          role="menuitemradio"
          aria-checked={level.value === value}
          onClick={() => {
            setOpen(false);
            if (level.value !== value) onChange(level.value);
          }}
          className="settings-access-option"
        >
          <Check
            className={cn("mt-0.5 size-4", level.value !== value && "invisible")}
            aria-hidden
          />
          <span className="min-w-0">
            <span className="block text-sm font-medium">{level.label}</span>
            <span className="block text-field text-muted-foreground">{level.detail}</span>
          </span>
        </button>
      ))}
      {children?.(() => setOpen(false))}
    </DropdownMenu>
  );
}
