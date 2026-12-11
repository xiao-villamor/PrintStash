import { formatGrams } from "@/lib/format";
import { uiText } from "@/lib/locale";
import type { PreparePrintRead } from "@/types/printers";
import type { SpoolRead } from "@/types/spoolman";

import { ShelfSpoolCards } from "./shelf-spool-cards";

export function LoadedSpoolReview({
  setup,
  stock,
}: {
  setup: PreparePrintRead;
  stock?: readonly SpoolRead[] | null;
}) {
  return (
    <div className="space-y-3">
      {stock !== undefined && setup.tools.length > 0 && (
        <ShelfSpoolCards setup={setup} stock={stock} />
      )}
      <section aria-label={uiText("Loaded printer slots")} className="space-y-3">
        <div>
          <h3 className="text-sm font-medium">{uiText("Loaded printer slots")}</h3>
          {setup.slots.length === 0 ? (
            <p className="text-sm text-muted-foreground">{uiText("Slot state unavailable")}</p>
          ) : (
            <ul className="divide-y divide-border rounded-md border border-border">
              {setup.slots.map((slot) => (
                <li
                  key={slot.key}
                  className="flex flex-wrap justify-between gap-2 px-3 py-2 text-sm"
                >
                  <span>{slot.label}</span>
                  <span className="text-muted-foreground">
                    {[
                      slot.state === "loaded"
                        ? (slot.spool_name ?? uiText("Loaded"))
                        : slot.state === "empty"
                          ? uiText("Empty")
                          : slot.state === "stale"
                            ? uiText("Stale")
                            : uiText("Unknown"),
                      slot.spool_id !== null ? `#${slot.spool_id}` : null,
                      slot.material,
                      slot.remaining_weight_g !== null
                        ? formatGrams(slot.remaining_weight_g)
                        : null,
                    ]
                      .filter(Boolean)
                      .join(" · ")}
                  </span>
                </li>
              ))}
            </ul>
          )}
        </div>
        {(stock === undefined || setup.tools.length === 0) && (
          <div>
            <h3 className="text-sm font-medium">{uiText("Used by this plate")}</h3>
            {setup.tools.length === 0 ? (
              <p className="text-sm text-muted-foreground">{uiText("Tool usage unavailable")}</p>
            ) : (
              <ul className="space-y-1 text-sm">
                {setup.tools.map(({ requirement, match }) => {
                  const slot = match.slot;
                  const expected = requirement.color_hex?.toUpperCase();
                  const loaded = slot?.color_hex?.toUpperCase();
                  return (
                    <li key={requirement.tool_index}>
                      <span className="font-medium">
                        {uiText("T{value1} · {value2}", {
                          value1: String(requirement.tool_index),
                          value2: requirement.material_type,
                        })}
                      </span>
                      {" → "}
                      {match.state === "matched" && slot
                        ? [slot.label, slot.spool_name, `#${slot.spool_id}`]
                            .filter(Boolean)
                            .join(" · ")
                        : match.state === "material_mismatch" && slot
                          ? `${slot.label} · ${uiText("Material mismatch")}: ${slot.material}`
                          : uiText("Spool mapping unconfirmed")}
                      {expected &&
                        loaded &&
                        expected.replace(/^#/, "") !== loaded.replace(/^#/, "") && (
                          <span className="block text-muted-foreground">
                            {uiText("Sliced color {value1} · Loaded color {value2}", {
                              value1: expected,
                              value2: loaded,
                            })}
                          </span>
                        )}
                    </li>
                  );
                })}
              </ul>
            )}
          </div>
        )}
      </section>
    </div>
  );
}
