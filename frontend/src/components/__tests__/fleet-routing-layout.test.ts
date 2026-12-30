/** The map keeps its stations at reading size: a bigger farm makes it longer, never smaller. */
// @vitest-environment node
import { describe, expect, it } from "vitest";

import { routingLayout } from "@/components/fleet-routing-layout";

const desktop = { width: 1300, height: 420 };
const idle = (count: number) => Array.from({ length: count }, () => false);
const STATION = 56;
const PROGRESS = 44;

describe("routingLayout", () => {
  it.each([1, 6, 24, 60])("draws %i printers at reading size inside the map", (count) => {
    const layout = routingLayout(desktop, 1, idle(count), 1);
    expect(layout.mode).toBe("wide");
    expect(layout.viewport.zoom).toBe(1);
    expect(layout.canvas.width).toBeLessThanOrEqual(desktop.width);
    const last = layout.position("printer", count - 1);
    expect(last.y + STATION + layout.viewport.y).toBeLessThanOrEqual(layout.canvas.height);
    expect(layout.position("printer", 0).y + layout.viewport.y).toBeGreaterThanOrEqual(0);
  });

  it("leaves room for the progress of a printer that prints", () => {
    const layout = routingLayout(desktop, 1, [true, false, false], 1);
    const [printing, second, third] = [0, 1, 2].map((i) => layout.position("printer", i).y);
    expect(second - printing).toBeGreaterThan(STATION + PROGRESS);
    expect(third - second).toBeGreaterThan(STATION);
    expect(third - second).toBeLessThan(STATION + PROGRESS);
  });

  it("keeps the jobs beside the first printers of a long farm", () => {
    const layout = routingLayout(desktop, 4, idle(40), 1);
    expect(layout.position("job", 3).y + STATION).toBeLessThanOrEqual(desktop.height);
    expect(layout.position("rule", 3).y).toBe(layout.position("job", 3).y);
  });

  it.each([900, 1024, 1920])("keeps the three columns apart at %i px", (width) => {
    const layout = routingLayout({ width, height: 420 }, 1, idle(3), 1);
    const columns = (["job", "rule", "printer"] as const).map((k) => layout.position(k, 0).x);
    expect(columns[1] - columns[0]).toBeGreaterThan(layout.stationWidth);
    expect(columns[2] - columns[1]).toBeGreaterThan(layout.stationWidth);
    expect(columns[2] + layout.stationWidth).toBeLessThanOrEqual(width);
  });

  it("grows past the stage when the user zooms in", () => {
    const [near, far] = [1.6, 1].map((zoom) => routingLayout(desktop, 1, idle(8), zoom));
    expect(near.canvas.width).toBeGreaterThan(desktop.width);
    expect(near.canvas.height).toBeGreaterThan(far.canvas.height);
  });

  it.each([
    [380, "stacked"],
    [700, "split"],
  ])("puts the stations in fewer columns at %i px", (width, mode) => {
    const layout = routingLayout({ width, height: 420 }, 1, idle(2), 1);
    expect(layout.mode).toBe(mode);
    expect(layout.stationWidth).toBeLessThan(width);
  });
});
