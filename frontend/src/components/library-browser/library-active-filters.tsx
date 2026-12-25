import { X } from "lucide-react";
import { Button } from "@/components/ui/button";
import { uiText } from "@/lib/locale";
import type { ActiveFilter } from "./active-library-filters";

/** The filters in effect, each with its own way out. */
export function LibraryActiveFilters({
  filters,
  onClear,
}: {
  filters: ActiveFilter[];
  onClear: () => void;
}) {
  if (filters.length === 0) return null;
  return (
    <div className="flex flex-wrap items-center gap-2 border-b border-border px-4 py-3 sm:px-6">
      <span className="text-3xs font-mono uppercase tracking-wider text-muted-foreground">
        {uiText("Filters")}
      </span>
      {filters.map((item) => (
        <Button
          key={item.label}
          type="button"
          variant="ghost"
          size="xs"
          onClick={item.onRemove}
          className="gap-1.5 bg-accent text-accent-foreground"
          title={uiText("Remove {value1}", { value1: String(item.label) })}
        >
          {item.label}
          <X className="h-3 w-3" aria-hidden />
        </Button>
      ))}
      <Button type="button" variant="ghost" size="xs" onClick={onClear}>
        {uiText("Clear all")}
      </Button>
    </div>
  );
}
