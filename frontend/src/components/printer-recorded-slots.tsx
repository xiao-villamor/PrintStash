import { useQuery } from "@tanstack/react-query";
import { ChevronRight } from "lucide-react";
import { useId, useState } from "react";
import { MoonrakerSpoolReference } from "@/components/moonraker-spool-reference";
import { Button } from "@/components/ui/button";
import { printerMaterialsOptions } from "@/features/printers/materials";
import { spoolIdentityLabel } from "@/features/printers/spool-display";
import { parseApiInstant } from "@/lib/format";
import { useUiLocale } from "@/lib/i18n";
import { uiText } from "@/lib/locale";
import type { MaterialSlotRead } from "@/types";

function sourceLabel(slot: MaterialSlotRead): string {
  switch (slot.confidence) {
    case "operator_set":
      return uiText("Operator set");
    case "provider_reported":
      return uiText("Provider state");
    case "externally_tracked":
      return uiText("Tracked spool");
  }
}

function observationLabel(slot: MaterialSlotRead): string | null {
  if (slot.stale) return uiText("stale · treated as unknown");
  if (slot.state === "unknown") return uiText("Unknown");
  if (slot.state === "empty") return uiText("Empty");
  // An active-spool reference is tracking evidence, which cannot prove a physical load.
  return slot.confidence === "externally_tracked" ? null : uiText("Loaded");
}

function recordedSpool(slot: MaterialSlotRead): string | null {
  if (slot.stale || slot.state !== "loaded") return null;
  if (slot.spool_id !== null) return spoolIdentityLabel(slot.spool_id, slot.spool_name);
  return slot.material_type;
}

/** Observations about this printer carry no proof of the current inventory identity. */
export function PrinterRecordedSlots({ printerId }: { printerId: number }) {
  const locale = useUiLocale();
  const sectionId = useId();
  const [expanded, setExpanded] = useState(false);
  const state = useQuery(printerMaterialsOptions(printerId));
  const slots = state.isSuccess
    ? state.data.slots.filter(
        (slot) => slot.source !== "moonraker_spoolman" || slot.external_spool_id != null,
      )
    : [];
  if (!slots.length) return null;

  return (
    <div className="min-w-0 text-xs text-muted-foreground">
      <Button
        type="button"
        variant="ghost"
        size="sm"
        aria-expanded={expanded}
        aria-controls={sectionId}
        className="px-1"
        onClick={() => setExpanded(!expanded)}
      >
        <ChevronRight className={expanded ? "rotate-90" : undefined} size={14} aria-hidden />
        {uiText("materials.recordedSlots")}
      </Button>
      <ul id={sectionId} hidden={!expanded} className="space-y-2 py-1 ps-4">
        {slots.map((slot) => {
          const key = `${slot.source}:${slot.slot_key}`;
          if (slot.source === "moonraker_spoolman")
            return (
              <li key={key}>
                <MoonrakerSpoolReference slot={slot} />
              </li>
            );
          const observedAt = parseApiInstant(slot.observed_at);
          return (
            <li key={key} className="wrap-anywhere">
              <p className="font-medium text-foreground">{slot.label}</p>
              <p>
                {[sourceLabel(slot), observationLabel(slot), recordedSpool(slot)]
                  .filter(Boolean)
                  .join(" · ")}
                {" · "}
                {observedAt ? (
                  <time dateTime={observedAt.toISOString()}>
                    {observedAt.toLocaleString(locale)}
                  </time>
                ) : (
                  uiText("materials.slotObservationUnknown")
                )}
              </p>
            </li>
          );
        })}
      </ul>
    </div>
  );
}
