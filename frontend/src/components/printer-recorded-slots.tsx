import { useQuery } from "@tanstack/react-query";
import { useId } from "react";
import { FilamentDot } from "@/components/filament-dot";
import { MoonrakerSpoolReference } from "@/components/printer-material-observation";
import { ErrorState } from "@/components/ui/error-state";
import { printerMaterialsOptions } from "@/features/printers/materials";
import { FLEET_LIVE_REFRESH_MS } from "@/features/printers/queries";
import { groupSlots, reportedSlots } from "@/features/printers/slot-banks";
import { filamanSpoolReference } from "@/features/printers/spool-display";
import { userMessage } from "@/lib/errors";
import { useUiLocale } from "@/lib/i18n";
import { knownUiText, uiText } from "@/lib/locale";
import type { MaterialSlotRead } from "@/types";

const GRID = "grid grid-cols-4 gap-2";

function slotContents(slot: MaterialSlotRead): string {
  if (slot.stale) return knownUiText("unknown");
  if (slot.state !== "loaded") return knownUiText(slot.state);
  return slot.material_type ?? slot.spool_name ?? uiText("Loaded");
}

/** One position. `short` is what the machine prints beside it, `label` its full name. */
function Slot({ slot, short, label }: { slot: MaterialSlotRead; short?: string; label: string }) {
  const unknown = slot.stale || slot.state === "unknown";
  return (
    <li
      className="min-w-0 text-xs"
      title={
        slot.stale
          ? uiText("stale · treated as unknown")
          : (filamanSpoolReference(slot) ?? undefined)
      }
    >
      <span className="flex min-w-0 items-center gap-1.5 text-muted-foreground">
        <FilamentDot colorHex={!unknown && slot.state === "loaded" ? slot.color_hex : null} />
        {short ? (
          <>
            <span aria-hidden>{short}</span>
            <span className="sr-only">{label}</span>
          </>
        ) : (
          <span className="min-w-0 wrap-anywhere">{label}</span>
        )}
      </span>
      <span
        className={`block wrap-anywhere ${unknown || slot.state === "empty" ? "text-muted-foreground" : "font-medium"}`}
      >
        {slotContents(slot)}
      </span>
    </li>
  );
}

/**
 * What the chosen printer holds, at a glance. Observation times and spool
 * references stay in the printer's Materials tab.
 */
export function PrinterRecordedSlots({ printerId }: { printerId: number }) {
  useUiLocale();
  const headingId = useId();
  // An operator may load a spool while the dialog is open.
  const state = useQuery({
    ...printerMaterialsOptions(printerId),
    refetchInterval: ({ state: { status } }) =>
      status === "error" ? false : FLEET_LIVE_REFRESH_MS,
  });
  const slots = reportedSlots(state.data?.slots ?? []);
  const { banks, external, other } = groupSlots(slots);
  const references = other.filter((slot) => slot.source === "moonraker_spoolman");
  const loose = [...external, ...other.filter((slot) => slot.source !== "moonraker_spoolman")];

  return (
    <>
      {state.isError && (
        <ErrorState
          title={uiText("materials.loadFailed")}
          message={userMessage(state.error)}
          retryLabel={uiText("Retry")}
          onRetry={() => void state.refetch()}
          retrying={state.isFetching}
        />
      )}
      {slots.length > 0 && (
        <section aria-labelledby={headingId} className="min-w-0 space-y-2">
          <h4 id={headingId} className="text-sm font-medium">
            {uiText("materials.recordedSlots")}
          </h4>
          {banks.map(({ bank, name, slots: positions }) => (
            <section key={bank} aria-label={name} className="space-y-1">
              <p className="text-xs text-muted-foreground">{name}</p>
              <ul className={GRID}>
                {positions.map(({ position, label, slot }) => (
                  <Slot key={slot.slot_key} slot={slot} short={position} label={label} />
                ))}
              </ul>
            </section>
          ))}
          {loose.length > 0 && (
            <ul className={GRID}>
              {loose.map((slot) => (
                <Slot key={`${slot.source}:${slot.slot_key}`} slot={slot} label={slot.label} />
              ))}
            </ul>
          )}
          {references.map((slot) => (
            <MoonrakerSpoolReference key={slot.slot_key} slot={slot} />
          ))}
        </section>
      )}
    </>
  );
}
