import { useQuery } from "@tanstack/react-query";
import { useId } from "react";
import { FilamentDot } from "@/components/filament-dot";
import { ErrorState } from "@/components/ui/error-state";
import {
  loadedFilament,
  type FilamentNeed,
  type LoadedFilament,
} from "@/features/printers/loaded-filament";
import { printerMaterialsOptions } from "@/features/printers/materials";
import { reportedSlots } from "@/features/printers/slot-banks";
import { userMessage } from "@/lib/errors";
import { formatNumber } from "@/lib/format";
import { useUiLocale } from "@/lib/i18n";
import { uiText } from "@/lib/locale";

export type FilamentNeedsRead =
  | { status: "loading" }
  | { status: "failed"; error: Error; retry: () => void; retrying: boolean }
  /** A G-code file lists what it was sliced with; a plate lists what it uses. */
  | { status: "ready"; scope: "plate" | "file"; needs: readonly FilamentNeed[] };

/** A filament the printer reports as needed stays silent. */
function notice(loaded: LoadedFilament | null): string | null {
  switch (loaded) {
    case null:
    case "reported":
      return null;
    case "other-color":
      return uiText("filamentNeeds.otherColor");
    case "missing":
      return uiText("filamentNeeds.missing");
    case "unconfirmed":
      return uiText("filamentNeeds.unconfirmed");
  }
}

/**
 * What a print needs, against what the chosen printer reports. It never blocks
 * the print. `PrinterRecordedSlots` stands beside it, keeps the shared report
 * current and shows a failed read.
 */
export function FilamentNeeds({ read, printerId }: { read: FilamentNeedsRead; printerId: number }) {
  useUiLocale();
  const state = useQuery(printerMaterialsOptions(printerId));
  const slots = reportedSlots(state.data?.slots ?? []);
  const headingId = useId();
  if (read.status === "loading") return null;
  if (read.status === "failed") {
    return (
      <ErrorState
        title={uiText("filamentNeeds.loadFailed")}
        message={userMessage(read.error)}
        retryLabel={uiText("Retry")}
        onRetry={read.retry}
        retrying={read.retrying}
      />
    );
  }
  if (read.needs.length === 0) {
    return slots.length > 0 ? (
      <p className="text-xs text-muted-foreground">{uiText("filamentNeeds.undeclared")}</p>
    ) : null;
  }

  const rows = read.needs.map((need) => ({ need, loaded: loadedFilament(need, slots) }));
  // A printer that confirms nothing says so once, not beside every filament.
  const unconfirmed = rows.every(({ loaded }) => loaded === "unconfirmed");

  return (
    <section aria-labelledby={headingId} className="min-w-0 space-y-2">
      <h4 id={headingId} className="text-sm font-medium">
        {uiText(read.scope === "plate" ? "filamentNeeds.plate" : "filamentNeeds.file")}
      </h4>
      <ul className="space-y-1.5">
        {rows.map(({ need, loaded }) => {
          const text = unconfirmed ? null : notice(loaded);
          return (
            <li key={need.toolIndex} className="flex min-w-0 items-center gap-2 text-sm">
              <span className="sr-only">
                {uiText("Filament {value1}", { value1: String(need.toolIndex + 1) })}
              </span>
              <span aria-hidden className="w-4 shrink-0 text-xs tabular-nums text-muted-foreground">
                {need.toolIndex + 1}
              </span>
              <span className="w-3 shrink-0">
                <FilamentDot colorHex={need.colorHex} />
              </span>
              <span className="min-w-0 flex-1 wrap-anywhere">
                {need.materialType ?? uiText("filamentNeeds.materialUnknown")}
              </span>
              {text && (
                <span
                  className={`shrink-0 text-xs ${loaded === "missing" ? "text-warning" : "text-muted-foreground"}`}
                >
                  {text}
                </span>
              )}
              {need.weightG !== null && (
                <span className="shrink-0 text-xs tabular-nums text-muted-foreground">
                  {uiText("materials.grams", { weight: formatNumber(need.weightG) })}
                </span>
              )}
            </li>
          );
        })}
      </ul>
      {unconfirmed && (
        <p className="text-xs text-muted-foreground">{uiText("filamentNeeds.unconfirmedAll")}</p>
      )}
    </section>
  );
}
