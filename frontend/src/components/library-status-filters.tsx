import { Button } from "@/components/ui/button";
import { uiText } from "@/lib/locale";
import { useUiLocale } from "@/lib/i18n";
import type { FacetValueRead } from "@/types";

type Status = "known_good" | "needs_test" | "unmarked" | "failed";
const hiddenAtZero: ReadonlySet<Status | "all"> = new Set(["unmarked", "failed"]);

export function LibraryStatusFilters({
  value,
  counts,
  total,
  onChange,
  onIntent,
}: {
  value: string[];
  counts: FacetValueRead[] | undefined;
  total: number | undefined;
  onChange: (value: Status[]) => void;
  onIntent: () => void;
}) {
  useUiLocale();
  const options: { key: Status | "all"; label: string; count: number | undefined; dot?: string }[] =
    [
      { key: "all", label: uiText("All"), count: total },
      {
        key: "known_good",
        label: uiText("revision.ready"),
        count: counts && (counts.find((item) => item.value === "known_good")?.count ?? 0),
        dot: "library-status-ready",
      },
      {
        key: "needs_test",
        label: uiText("Needs test"),
        count: counts && (counts.find((item) => item.value === "needs_test")?.count ?? 0),
        dot: "library-status-test",
      },
      {
        key: "unmarked",
        label: uiText("Unmarked"),
        count: counts && (counts.find((item) => item.value === "unmarked")?.count ?? 0),
        dot: "bg-muted-foreground",
      },
      {
        key: "failed",
        label: uiText("revision.failed"),
        count: counts && (counts.find((item) => item.value === "failed")?.count ?? 0),
        dot: "library-status-failed",
      },
    ];
  const shown = options.filter(
    (item) =>
      item.key === "all" ||
      value.includes(item.key) ||
      !hiddenAtZero.has(item.key) ||
      (item.count ?? 0) > 0,
  );
  const active = value.length === 0 ? "all" : value.length === 1 ? value[0] : null;
  return (
    <div
      className="library-status-filters flex max-w-full flex-wrap items-center"
      role="radiogroup"
      aria-label={uiText("Filter models by status")}
      onFocusCapture={onIntent}
      onPointerDownCapture={onIntent}
      onKeyDown={(event) => {
        if (!["ArrowLeft", "ArrowRight", "Home", "End"].includes(event.key)) return;
        const buttons = Array.from(
          event.currentTarget.querySelectorAll<HTMLButtonElement>("button:not(:disabled)"),
        );
        const current = buttons.findIndex((button) => button === document.activeElement);
        const next =
          event.key === "Home"
            ? 0
            : event.key === "End"
              ? buttons.length - 1
              : (current + (event.key === "ArrowRight" ? 1 : -1) + buttons.length) % buttons.length;
        event.preventDefault();
        buttons[next]?.focus();
        buttons[next]?.click();
      }}
    >
      {shown.map((item, index) => (
        <Button
          key={item.key}
          type="button"
          variant="ghost"
          size="xs"
          role="radio"
          aria-checked={active === item.key}
          tabIndex={active === item.key || (active === null && index === 0) ? 0 : -1}
          onClick={() => onChange(item.key === "all" ? [] : [item.key])}
        >
          {item.dot && <span aria-hidden className={`h-1.5 w-1.5 rounded-full ${item.dot}`} />}
          {item.label}{" "}
          {item.count !== undefined && (
            <span className="font-mono text-xs text-muted-foreground">{item.count}</span>
          )}
        </Button>
      ))}
    </div>
  );
}
