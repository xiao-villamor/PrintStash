/** Every change to Home's grid yields a layout the server accepts: no overlap, no gap above. */
// @vitest-environment node
import { describe, expect, it } from "vitest";
import type { Placement } from "@/lib/api/home";
import {
  addWidget,
  compact,
  inReadingOrder,
  moveTo,
  removeWidget,
  resizeTo,
  rowHeight,
  ROW,
} from "@/features/workshop-home/grid/layout";

const storage: Placement = { widget: "storage", x: 0, y: 0, w: 4, h: 3 };
const inbox: Placement = { widget: "inbox", x: 4, y: 0, w: 4, h: 3 };
const models: Placement = { widget: "recent_models", x: 0, y: 3, w: 8, h: 7 };

function cells(items: Placement[]) {
  const seen = new Set<string>();
  for (const item of items)
    for (let x = item.x; x < item.x + item.w; x += 1)
      for (let y = item.y; y < item.y + item.h; y += 1) {
        const key = `${x}:${y}`;
        if (seen.has(key)) throw new Error(`overlap at ${key}`);
        seen.add(key);
      }
  return seen.size;
}

describe("Home grid layout", () => {
  it("preserves space for readings when the work area narrows", () => {
    expect(rowHeight(920)).toBe(ROW);
    expect(rowHeight(2200)).toBeGreaterThan(ROW);
  });

  it("lifts a widget into the empty rows above it", () => {
    expect(compact([{ ...models, y: 9 }])).toEqual([{ ...models, y: 0 }]);
  });

  it("pushes the widget a moved one lands on below it", () => {
    const moved = moveTo([storage, inbox, models], "recent_models", 0, 0);

    expect(moved.find((item) => item.widget === "recent_models")).toMatchObject({ x: 0, y: 0 });
    expect(moved.find((item) => item.widget === "storage")).toMatchObject({ y: 7 });
    expect(cells(moved)).toBe(4 * 3 + 4 * 3 + 8 * 7);
  });

  it("trades places with the one widget it is dropped mostly over", () => {
    const moved = moveTo([storage, inbox, models], "storage", 4, 0);

    expect(moved.find((item) => item.widget === "storage")).toMatchObject({ x: 4, y: 0 });
    expect(moved.find((item) => item.widget === "inbox")).toMatchObject({ x: 0, y: 0 });
    expect(moved.find((item) => item.widget === "recent_models")).toMatchObject({ y: 3 });
  });

  it("pushes a widget it only grazes down instead of trading", () => {
    const moved = moveTo([storage, inbox, models], "storage", 1, 0);

    expect(moved.find((item) => item.widget === "storage")).toMatchObject({ x: 1, y: 0 });
    expect(moved.find((item) => item.widget === "inbox")).toMatchObject({ x: 4, y: 3 });
    expect(cells(moved)).toBe(4 * 3 + 4 * 3 + 8 * 7);
  });

  it("keeps a moved widget inside the twelve columns", () => {
    const moved = moveTo([storage], "storage", 11, 0);

    expect(moved).toEqual([{ ...storage, x: 8 }]);
  });

  it("refuses to shrink a widget below its smallest readable size", () => {
    const resized = resizeTo([models], "recent_models", 1, 1);

    expect(resized).toEqual([{ ...models, y: 0, w: 4, h: 4 }]);
  });

  it("pushes neighbours down when a widget grows into them", () => {
    const grown = resizeTo([storage, models], "storage", 4, 5);

    expect(grown.find((item) => item.widget === "recent_models")).toMatchObject({ y: 5 });
  });

  it("adds a widget in the first free cell from the top left", () => {
    expect(addWidget([storage, inbox], "collections").at(-1)).toEqual({
      widget: "collections",
      x: 8,
      y: 0,
      w: 4,
      h: 3,
    });
  });

  it("closes the gap a removed widget leaves", () => {
    expect(removeWidget([storage, models], "storage")).toEqual([{ ...models, y: 0 }]);
  });

  it("reads widgets top to bottom, then left to right", () => {
    expect(inReadingOrder([models, inbox, storage]).map((item) => item.widget)).toEqual([
      "storage",
      "inbox",
      "recent_models",
    ]);
  });
});
