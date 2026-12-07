import { ArrowDown, ArrowUp, ArrowUpDown } from "lucide-react";

import type { SortDirection } from "@/lib/table-sort";
import { uiText } from "@/lib/locale";
import { cn } from "@/lib/utils";

/**
 * A column header that sorts its table: the active column shows its direction,
 * and choosing it again reverses it.
 */
export function SortableHeader({
  label,
  active,
  direction,
  onSort,
  align = "start",
  className,
}: {
  label: string;
  active: boolean;
  direction: SortDirection;
  onSort: () => void;
  align?: "start" | "end";
  className?: string;
}) {
  const Icon = !active ? ArrowUpDown : direction === "asc" ? ArrowUp : ArrowDown;
  return (
    <th
      scope="col"
      aria-sort={active ? (direction === "asc" ? "ascending" : "descending") : "none"}
      className={cn("font-medium", align === "end" ? "text-right" : "text-left", className)}
    >
      <button
        type="button"
        onClick={onSort}
        title={uiText("stats.sortBy", { column: label })}
        className={cn(
          "inline-flex items-center gap-1 rounded-sm py-0.5 hover:text-foreground",
          align === "end" && "flex-row-reverse",
          active && "text-foreground",
        )}
      >
        {label}
        <Icon aria-hidden className={cn("size-3", !active && "opacity-50")} />
      </button>
    </th>
  );
}
