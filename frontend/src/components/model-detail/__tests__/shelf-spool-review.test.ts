/** Protect the per-plate stock recommendation and its one-spool-per-feed contract. */
import { describe, expect, it } from "vitest";

import type { PrepareLoadedSlot, PreparePrintRead } from "@/types/printers";
import type { SpoolRead } from "@/types/spoolman";

import { colorDistance, isCloseColor } from "../shelf-spool-match";
import { buildShelfReview } from "../shelf-spool-review";
import { assignShelfSpools, type SpoolCost } from "../shelf-spool-assignment";

const grey = "#888C90";
function spool(id: number, weight: number | null, overrides: Partial<SpoolRead> = {}): SpoolRead {
  return {
    id,
    filament_id: 3,
    name: "Grey",
    filament_name: "Grey",
    vendor_name: null,
    material: "PETG",
    color_hex: grey,
    cost_per_kg: null,
    remaining_weight: weight,
    used_weight: null,
    archived: false,
    location: null,
    ...overrides,
  };
}

function plate(weights: (number | null)[], color: string | null = grey): PreparePrintRead {
  return {
    slots: [],
    tools: weights.map((weight, tool_index) => ({
      requirement: { tool_index, material_type: "PETG", color_hex: color, weight_g: weight },
      match: { state: "unmapped", slot: null },
    })),
  };
}

describe("filament color distance", () => {
  it("ranks exact colors ahead of close or distant shades", () => {
    expect(colorDistance("#888c90", "888C90")).toBe(0);
    expect(colorDistance("FFFFFF", "000000")).toBeCloseTo(1);
    expect(isCloseColor(colorDistance("266990", "34769A"))).toBe(true);
    expect(isCloseColor(colorDistance("266990", "FFB900"))).toBe(false);
  });

  it("applies an inclusive distance cutoff to valid samples", () => {
    expect(colorDistance("888c90,000000", grey)).toBeNull();
    expect(colorDistance(null, grey)).toBeNull();
    expect(isCloseColor(0.08)).toBe(true);
    expect(isCloseColor(0.080001)).toBe(false);
  });
});

describe("shelf spool review", () => {
  it("matches the optimal cost of all small assignments", () => {
    type Score = [number, number, number, number];
    const compare = (a: Score, b: Score) =>
      a[0] - b[0] || a[1] - b[1] || a[2] - b[2] || a[3] - b[3];
    for (let mask = 0; mask < 512; mask++) {
      const rows = Array.from({ length: 3 }, (_, tool) => {
        const row = new Map<number, SpoolCost>();
        for (let id = 0; id < 3; id++) {
          if ((mask >> (tool * 3 + id)) & 1) {
            row.set(id, [Number(tool !== id), Math.abs(tool - id), 3 * id + tool]);
          }
        }
        return row;
      });
      const score = (ids: (number | null)[]): Score => {
        const result: Score = [0, 0, 0, 0];
        ids.forEach((id, tool) => {
          if (id === null) result[0]++;
          else {
            const [shade, distance, remaining] = rows[tool].get(id)!;
            result[1] += shade;
            result[2] += distance;
            result[3] += remaining;
          }
        });
        return result;
      };
      const candidates = rows.map((row) => [null, ...row.keys()]);
      let best: Score = [3, 0, 0, 0];
      for (const a of candidates[0]) {
        for (const b of candidates[1]) {
          for (const c of candidates[2]) {
            const ids = [a, b, c];
            const used = ids.filter((id) => id !== null);
            if (new Set(used).size !== used.length) continue;
            const candidate = score(ids);
            if (compare(candidate, best) < 0) best = candidate;
          }
        }
      }
      expect(score(assignShelfSpools(rows))).toEqual(best);
    }
  });

  it("recommends the lightest sufficient spool in a filament group", () => {
    const result = buildShelfReview(plate([90]), [
      spool(18, 60),
      spool(31, 700),
      spool(27, 120, { location: "Shelf 2" }),
      spool(32, 140, { filament_id: 8 }),
      spool(33, 160, { filament_id: null }),
      spool(34, 170, { filament_id: null }),
    ]);
    expect(result.counts.shelf).toBe(1);
    expect(result.rows[0].recommended?.spool.id).toBe(27);
    expect(result.rows[0].recommended?.spool.location).toBe("Shelf 2");
    expect(result.rows[0].groups.map((group) => group.map(({ spool }) => spool.id))).toEqual([
      [27, 31, 18],
      [32],
      [33],
      [34],
    ]);
  });

  it("does not confirm spools with unknown weight or ambiguous colors", () => {
    const result = buildShelfReview(plate([90]), [
      spool(1, 200, { material: "PLA" }),
      spool(2, 200, { archived: true }),
      spool(3, 200, { color_hex: "#FFFFFF" }),
      spool(4, 200, { is_multicolor: true }),
      spool(5, null),
      spool(6, 60),
      spool(7, 60),
    ]);
    expect(result.rows[0].status).toBe("unverified");
    expect(result.rows[0].recommended).toBeNull();
    expect(result.rows[0].groups.flat().map(({ spool }) => spool.id)).toEqual([6, 7, 5]);
  });

  it("maximizes coverage across distinct physical spools", () => {
    const needs = plate([30, 90]);
    const inventory = [spool(7, 100), spool(8, 50, { color_hex: "#909499" })];
    const result = buildShelfReview(needs, inventory);
    expect(result.rows.map((row) => row.recommended?.spool.id)).toEqual([8, 7]);
    expect(result.counts.shelf).toBe(2);
    expect(buildShelfReview(needs, [...inventory].reverse())).toEqual(result);
    expect(buildShelfReview(needs, [inventory[0], inventory[0]]).counts.shelf).toBe(1);
  });

  it("finds a complete assignment across more than four tools", () => {
    const weights = [20, 90, 50, 10, 60, 30];
    const result = buildShelfReview(
      plate(weights),
      [...weights].reverse().map((w, i) => spool(i + 1, w)),
    );
    expect(result.rows.map((row) => row.recommended?.spool.remaining_weight)).toEqual(weights);
  });

  it("adds shared-feed requirements without treating their spool as stock", () => {
    const slot: PrepareLoadedSlot = {
      key: "lane",
      label: "Lane 1",
      state: "loaded",
      spool_id: 1,
      spool_name: "Grey",
      spool_filament_id: 3,
      material: "PETG",
      color_hex: grey,
      remaining_weight_g: 80,
    };
    const setup = plate([40, 50]);
    setup.slots = [slot];
    for (const tool of setup.tools) tool.match = { state: "matched", slot };
    const result = buildShelfReview(setup, [spool(1, 80), spool(2, 110)]);
    expect(result.rows).toHaveLength(1);
    expect(result.rows[0]).toMatchObject({
      needed: 90,
      loaded: { remaining_weight_g: 80 },
      recommended: { spool: { id: 2 } },
    });
    setup.tools[1].requirement.weight_g = null;
    expect(buildShelfReview(setup, [spool(2, 110)]).rows[0].status).toBe("unverified");
    setup.tools[1].requirement.weight_g = 30;
    expect(buildShelfReview(setup, [spool(2, 110)]).rows[0].status).toBe("loaded");
    setup.tools[1].requirement.color_hex = "#FFFFFF";
    expect(buildShelfReview(setup, [spool(2, 110)]).rows[0].status).toBe("missing");
  });

  it("distinguishes unavailable inventory from a successfully empty inventory", () => {
    expect(buildShelfReview(plate([90]), null).rows[0].status).toBe("unverified");
    expect(buildShelfReview(plate([90]), []).rows[0].status).toBe("missing");
    expect(buildShelfReview(plate([null]), []).rows[0].status).toBe("unverified");
    expect(buildShelfReview(plate([90], null), []).rows[0].status).toBe("unverified");
  });
});
