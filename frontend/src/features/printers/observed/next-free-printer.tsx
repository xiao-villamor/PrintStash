import type { FleetSummary } from "@/types";
import { finishTime, nextFreePrinter } from "./finish-time";
import { useObservedText } from "./text";

/** Where the next print can go, shown while every printer is taken. */
export function NextFreePrinter({ rows }: { rows: FleetSummary["printers"] }) {
  const t = useObservedText();
  const next = nextFreePrinter(rows);
  const when = finishTime(next?.remaining_minutes);
  if (!t || !next || !when) return null;
  return (
    <p className="min-w-0 wrap-anywhere text-sm text-muted-foreground">
      {t("finish.nextFree", { name: next.name, when })}
    </p>
  );
}
