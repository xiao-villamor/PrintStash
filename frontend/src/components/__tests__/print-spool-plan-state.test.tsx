/** A previous numeric spool ID only preselects a spool in the same catalog. */
import { renderHook } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { usePrintSpoolPlan } from "@/components/print-spool-plan-state";
import type { SpoolRead } from "@/types";

const spool: SpoolRead = {
  id: 21,
  name: "Blue PLA",
  filament_name: "Blue PLA",
  filament_id: 5,
  vendor_name: null,
  color_hex: "3366ff",
  material: "PLA",
  location: "Slot 3",
  cost_per_kg: null,
  remaining_weight: 400,
  used_weight: 100,
  archived: false,
};

describe("print spool suggestions", () => {
  it("keeps selection unset after catalog change", () => {
    const { result } = renderHook(() =>
      usePrintSpoolPlan({
        scope: "revision",
        slots: [],
        spools: [spool],
        catalogKey: "new",
        previous: { planned_spools: [{ spool_id: 21, tool_key: "T0", catalog_key: "old" }] },
      }),
    );

    expect(result.current.selections.has("T0")).toBe(false);
  });

  it("suggests the registered spool for a known tool", () => {
    const { result } = renderHook(() =>
      usePrintSpoolPlan({
        scope: "revision",
        slots: [],
        spools: [spool],
        catalogKey: "current",
        previous: {
          reported_spools: [
            { spool_id: 21, tool_key: "T0", catalog_key: "current", provider: "spoolman" },
          ],
        },
      }),
    );

    expect(result.current.selections.get("T0")?.spool_id).toBe(21);
  });
});
