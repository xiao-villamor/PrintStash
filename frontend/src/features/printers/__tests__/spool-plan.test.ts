/** A repeat offers the previous spools only where the current inventory still holds them. */
// @vitest-environment node
import { describe, expect, it } from "vitest";

import {
  chooseSpool,
  currentSpool,
  planRows,
  planToSubmit,
  prefillPlan,
  spoolPlanTarget,
  type SpoolPlanRow,
} from "@/features/printers/spool-plan";
import { aSpool } from "@/test-support/factories";
import type { PrintJobSpoolsRead, SpoolRead } from "@/types";

const selectionTarget = `spoolman-target-e${"a".repeat(32)}-v2`;
const red = aSpool({ selection_target: selectionTarget });
const blue = aSpool({
  id: 15,
  filament_id: 5,
  filament_name: "PLA Blue",
  selection_target: selectionTarget,
});
const whole: SpoolPlanRow[] = [{ toolIndex: null, materialType: "PLA", colorHex: null }];
const twoTools: SpoolPlanRow[] = [
  { toolIndex: 0, materialType: "PLA", colorHex: "#FF0000" },
  { toolIndex: 1, materialType: "PLA", colorHex: "#0000FF" },
];

function previous(over: Partial<PrintJobSpoolsRead> = {}): PrintJobSpoolsRead {
  return { planned: [], reported: [], selection_target: selectionTarget, ...over };
}

function planned(toolIndex: number | null, spool: SpoolRead) {
  return {
    tool_index: toolIndex,
    spool_id: spool.id,
    spool_name: spool.filament_name,
    spool_filament_id: spool.filament_id,
  };
}

function reported(provider: string, spool: SpoolRead) {
  return {
    provider,
    spool_id: spool.id,
    spool_name: spool.filament_name,
    spool_filament_id: spool.filament_id,
  };
}

describe("planRows", () => {
  it("asks for one whole-print spool for a single-tool revision", () => {
    expect(planRows([{ tool_index: 0, material_type: "PETG", color_hex: null }])).toEqual([
      { toolIndex: null, materialType: "PETG", colorHex: null },
    ]);
  });

  it("asks for one whole-print spool when the revision declares no tools", () => {
    expect(planRows([])).toEqual([{ toolIndex: null, materialType: null, colorHex: null }]);
  });

  it("asks for a spool per declared tool in tool order", () => {
    const rows = planRows([
      { tool_index: 1, material_type: "PLA", color_hex: "#0000FF" },
      { tool_index: 0, material_type: "PLA", color_hex: "#FF0000" },
    ]);

    expect(rows.map((row) => row.toolIndex)).toEqual([0, 1]);
  });
});

describe("prefillPlan", () => {
  it("offers each tool its previous spool", () => {
    const entries = prefillPlan(
      twoTools,
      previous({ planned: [planned(0, red), planned(1, blue)] }),
      [red, blue],
    );

    expect([...entries.values()]).toEqual([
      { spoolId: 12, notice: null },
      { spoolId: 15, notice: null },
    ]);
  });

  it("offers a whole-print plan to a whole-print row", () => {
    const entries = prefillPlan(whole, previous({ planned: [planned(null, red)] }), [red]);

    expect(entries.get("print")).toEqual({ spoolId: 12, notice: null });
  });

  it("leaves a spool that left the inventory unset", () => {
    const entries = prefillPlan(whole, previous({ planned: [planned(null, red)] }), [blue]);

    expect(entries.get("print")).toEqual({
      spoolId: null,
      notice: { kind: "unavailable", spoolId: 12, spoolName: "PLA Red" },
    });
  });

  it("leaves a reused ID of another filament unset", () => {
    // Same ID, different filament: another catalogue or a recycled spool.
    const stranger = aSpool({ id: 12, filament_id: 9, filament_name: "PETG Black" });

    const entries = prefillPlan(whole, previous({ planned: [planned(null, red)] }), [stranger]);

    expect(entries.get("print")?.spoolId).toBeNull();
    expect(entries.get("print")?.notice?.kind).toBe("unavailable");
  });

  it("starts empty for an attempt that recorded no spools", () => {
    const entries = prefillPlan(twoTools, previous(), [red, blue]);

    expect([...entries.values()]).toEqual([
      { spoolId: null, notice: null },
      { spoolId: null, notice: null },
    ]);
  });

  it.each([
    { kind: "matching filament", inventory: [red] },
    { kind: "different filament", inventory: [{ ...red, filament_id: 999 }] },
    { kind: "no match", inventory: [] },
  ])("keeps reports out of prefill with $kind", ({ inventory }) => {
    const entries = prefillPlan(
      whole,
      previous({ reported: [reported("spoolman", red)] }),
      inventory,
    );
    expect(entries.get("print")).toEqual({ spoolId: null, notice: null });
  });

  it("never spreads a flat report over several tools", () => {
    const entries = prefillPlan(
      twoTools,
      previous({ reported: [reported("spoolman", red), reported("spoolman", blue)] }),
      [red, blue],
    );

    expect([...entries.values()].map((entry) => entry.spoolId)).toEqual([null, null]);
  });

  it("does not suggest from a report of several spools", () => {
    const entries = prefillPlan(
      whole,
      previous({ reported: [reported("spoolman", red), reported("spoolman", blue)] }),
      [red, blue],
    );

    expect(entries.get("print")).toEqual({ spoolId: null, notice: null });
  });

  it("does not match another provider's report against Spoolman", () => {
    const entries = prefillPlan(whole, previous({ reported: [reported("filaman", red)] }), [red]);

    expect(entries.get("print")).toEqual({ spoolId: null, notice: null });
  });

  it("prefers the operator's plan over the printer's report", () => {
    const entries = prefillPlan(
      whole,
      previous({ planned: [planned(null, blue)], reported: [reported("spoolman", red)] }),
      [red, blue],
    );

    expect(entries.get("print")).toEqual({ spoolId: 15, notice: null });
  });

  it.each([undefined, `spoolman-target-e${"b".repeat(32)}-v1`])(
    "keeps a historical plan with target %s as a hint",
    (target) => {
      const entries = prefillPlan(
        whole,
        previous({ planned: [planned(null, red)], selection_target: target }),
        [red],
      );
      expect(entries.get("print")).toEqual({
        spoolId: null,
        notice: { kind: "previous", spoolId: 12, spoolName: "PLA Red" },
      });
    },
  );
});

describe("planToSubmit", () => {
  it("keeps Unicode snapshot names within the write contract", () => {
    const label = "🧵".repeat(256);
    const spool = aSpool({ id: 701, filament_name: `${label}X` });
    expect(chooseSpool(spool)).toMatchObject({ spool_id: 701, spool_name: label });
  });
  it("submits each chosen spool with its inventory label", () => {
    expect(
      planToSubmit(twoTools, { "tool-0": chooseSpool(red), "tool-1": chooseSpool(blue) }),
    ).toEqual([
      { tool_index: 0, spool_id: 12, spool_name: "PLA Red", spool_filament_id: 4 },
      { tool_index: 1, spool_id: 15, spool_name: "PLA Blue", spool_filament_id: 5 },
    ]);
  });

  it("leaves out a row with no spool", () => {
    expect(planToSubmit(twoTools, { "tool-0": null, "tool-1": chooseSpool(blue) })).toEqual([
      { tool_index: 1, spool_id: 15, spool_name: "PLA Blue", spool_filament_id: 5 },
    ]);
  });

  it("labels a spool without a filament name by its ID", () => {
    const bare = aSpool({ id: 30, name: null, filament_name: null });

    expect(planToSubmit(whole, { print: chooseSpool(bare) })[0]?.spool_name).toBe("Spool 30");
  });
});

describe("spoolPlanTarget", () => {
  it("uses one top-level proof for a same-target plan", () => {
    expect(spoolPlanTarget([chooseSpool(red), chooseSpool(blue)])).toEqual({
      kind: "bound",
      target: selectionTarget,
    });
  });

  it.each([null, `spoolman-target-e${"b".repeat(32)}-v2`])(
    "refuses to combine a proof with target %s",
    (target) => {
      expect(
        spoolPlanTarget([chooseSpool(red), chooseSpool({ ...blue, selection_target: target })]),
      ).toEqual({ kind: "mixed" });
    },
  );

  it("allows an entirely tokenless plan", () => {
    expect(spoolPlanTarget([chooseSpool(aSpool()), chooseSpool(aSpool({ id: 15 }))])).toEqual({
      kind: "none",
    });
  });
});

describe("currentSpool", () => {
  it("does not rebind the same spool ID after a target change", () => {
    const changed = { ...red, selection_target: `spoolman-target-e${"b".repeat(32)}-v1` };
    expect(currentSpool(chooseSpool(red), [changed])).toBeUndefined();
  });
});
