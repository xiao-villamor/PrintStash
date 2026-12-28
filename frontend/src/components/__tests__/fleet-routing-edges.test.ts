/**
 * The queue map stays readable only while it draws few lines. An unassigned job
 * can reach every printer, so a line too many here tangles the whole farm.
 */
import { describe, expect, it } from "vitest";
import { candidates, routes, turn } from "../fleet-routing-edges";

const printer = (printer_id: number, status = "ready", group: string | null = null) => ({
  printer_id,
  status,
  group,
});
const job = (id: number, changes: Partial<Parameters<typeof candidates>[0]> = {}) => ({
  id,
  printer_id: null,
  routing_strategy: "least_busy" as const,
  target_group: null,
  ...changes,
});
const farm = [printer(1), printer(2), printer(3)];
const lines = (...args: Parameters<typeof routes>) =>
  routes(...args).map(({ source, target, kind }) => `${source} > ${target}: ${kind}`);

describe("candidates", () => {
  it("offers every printer to a job without a group", () => {
    expect(candidates(job(1), farm)).toEqual(farm);
  });

  it("offers only the printers of the group", () => {
    const lab = printer(4, "ready", "Lab");
    expect(candidates(job(1, { target_group: "Lab" }), [...farm, lab])).toEqual([lab]);
  });

  it.each([
    ["an assigned job", { printer_id: 1 }],
    ["a manual job", { routing_strategy: "manual" as const }],
  ])("offers none to %s", (_name, changes) => {
    expect(candidates(job(1, changes), farm)).toEqual([]);
  });
});

describe("routes", () => {
  it("draws no line to a printer while waiting jobs are unassigned", () => {
    expect(lines(farm, [job(1), job(2)], undefined)).toEqual([
      "job-1 > rule-1: assigned",
      "job-2 > rule-2: assigned",
    ]);
  });

  it.each(["job-1", "rule-1"])("shows where the job can go when %s is selected", (selected) => {
    expect(lines(farm, [job(1), job(2)], selected)).toEqual([
      "job-1 > rule-1: selected",
      "rule-1 > printer-1: possible",
      "rule-1 > printer-2: possible",
      "rule-1 > printer-3: possible",
      "job-2 > rule-2: assigned",
    ]);
  });

  it("shows which jobs a selected printer can take", () => {
    const own = job(2, { printer_id: 2 });
    expect(lines(farm, [job(1), own], "printer-2")).toEqual([
      "job-1 > rule-1: assigned",
      "rule-1 > printer-2: possible",
      "job-2 > rule-2: selected",
      "rule-2 > printer-2: selected",
    ]);
  });

  it("leaves out an assigned printer that is not on the map", () => {
    expect(lines(farm, [job(1, { printer_id: 9 })], undefined)).toEqual([
      "job-1 > rule-1: assigned",
    ]);
  });

  it("joins the dispatcher only to the printers that run", () => {
    const rows = [printer(1, "printing"), printer(2, "paused"), printer(3)];
    expect(lines(rows, [], undefined)).toEqual([
      "running > dispatcher: printing",
      "dispatcher > printer-1: printing",
      "dispatcher > printer-2: assigned",
    ]);
  });

  it("puts queued jobs below the running lane", () => {
    const rows = [printer(1, "printing"), printer(2)];
    const own = job(1, { printer_id: 2 });
    expect(routes(rows, [own], undefined).map(({ lane }) => lane)).toEqual([0, 0, 1, 1]);
  });

  it("offers every printer of an idle farm with an empty queue", () => {
    expect(lines([printer(1), printer(2)], [], undefined)).toEqual([
      "inlet > dispatcher: possible",
      "dispatcher > printer-1: possible",
      "dispatcher > printer-2: possible",
    ]);
  });
});

describe("turn", () => {
  it.each([1, 2, 4])("gives each of %i lanes its own place in each direction", (lanes) => {
    const places = Array.from({ length: lanes }, (_, lane) => [
      turn(lane, lanes, true),
      turn(lane, lanes, false),
    ]).flat();
    expect(new Set(places).size).toBe(2 * lanes);
    expect(Math.min(...places)).toBeGreaterThan(0);
    expect(Math.max(...places)).toBeLessThan(1);
  });

  it("turns later the lane that parallel routes would otherwise cross", () => {
    expect(turn(0, 3, false)).toBeGreaterThan(turn(1, 3, false));
    expect(turn(0, 3, true)).toBeLessThan(turn(1, 3, true));
  });
});
