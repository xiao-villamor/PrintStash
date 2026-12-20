/*
 * A comparison runs in two workers, one per direction, through the real
 * engine. Both directions are needed to see added and removed material; the
 * alignment is searched once; closing ends both workers.
 */
import { Matrix4 } from "three";
import { describe, expect, it } from "vitest";
import { openGeometryDiff } from "@/lib/geometry-diff-client";
import type { GeometryDiffRequest } from "@/lib/geometry-diff-protocol";
import { summarizeDeviation } from "@/lib/geometry-diff-summary";
import { inProcessWorkers } from "@/test-support/geometry-diff";
import { boxSoup, bracketSoup, joinSoups, moveSoup, teeSoup } from "@/test-support/meshes";

// The real engine measures in process, a few seconds a pair on a busy runner.
describe("openGeometryDiff", { timeout: 20_000 }, () => {
  const bracket = bracketSoup();
  const longer = joinSoups(bracket, boxSoup([0, 25, 0], [10, 29, 5]));

  it("measures both directions, so removed material shows too", async () => {
    const { factory } = inProcessWorkers();
    const session = openGeometryDiff(bracket, longer, factory);
    const pair = await session.prepared;
    const deviations = await session.measure(null);
    const summary = summarizeDeviation(pair, deviations, 0.1);
    expect(summary.maxAdded).toBeCloseTo(4, 3);
    expect(summary.maxRemoved).toBe(0);
    const reversed = openGeometryDiff(longer, bracket, factory);
    const back = summarizeDeviation(await reversed.prepared, await reversed.measure(null), 0.1);
    expect(back.maxRemoved).toBeCloseTo(4, 3);
    expect(back.maxAdded).toBe(0);
    expect(pair.compare.volume - pair.reference.volume).toBeCloseTo(200, 1);
    expect(pair.compare.bounds).toEqual({ min: [0, 0, 0], max: [30, 29, 8] });
    expect(deviations.compare.distances).toHaveLength(pair.compare.positions.length / 3);
    expect(deviations.reference.distances).toHaveLength(pair.reference.positions.length / 3);
    // The worker already read the removed side at every tolerance: none here.
    expect(deviations.reference.at(0.1).outsideCorners).toBe(0);
    session.dispose();
    reversed.dispose();
  });

  it("measures the reference with the inverse of the one alignment it searches", async () => {
    const log: GeometryDiffRequest["type"][] = [];
    const { factory } = inProcessWorkers(log);
    const moved = moveSoup(longer, new Matrix4().makeTranslation(50, -30, 8));
    const session = openGeometryDiff(bracket, moved, factory);
    const original = summarizeDeviation(await session.prepared, await session.measure(null), 0.1);
    expect(original.changedFraction).toBeGreaterThan(0.9);
    const { matrix } = await session.align();
    const aligned = summarizeDeviation(await session.prepared, await session.measure(matrix), 0.1);
    expect(aligned.maxAdded).toBeCloseTo(4, 2);
    expect(aligned.maxRemoved).toBeLessThan(0.05);
    expect(log.filter((type) => type === "align")).toHaveLength(1);
    session.dispose();
  });

  it("reads a rib added by a union as added only", async () => {
    const { factory } = inProcessWorkers();
    const session = openGeometryDiff(teeSoup(0), teeSoup(4), factory);
    const summary = summarizeDeviation(await session.prepared, await session.measure(null), 0.1);
    expect(summary.maxAdded).toBeCloseTo(4, 2);
    expect(summary.maxRemoved).toBe(0);
    session.dispose();
  });

  it("reports progress up to the end", async () => {
    const { factory } = inProcessWorkers();
    const session = openGeometryDiff(bracket, longer, factory);
    const progress: number[] = [];
    await session.measure(null, (fraction) => progress.push(fraction));
    expect(progress.at(-1)).toBe(1);
    session.dispose();
  });

  it("ends both workers when closed, refusing further measurements", async () => {
    const { factory, terminated } = inProcessWorkers();
    const session = openGeometryDiff(bracket, longer, factory);
    session.dispose();
    expect(terminated()).toBe(2);
    await expect(session.measure(null)).rejects.toThrow("Geometry comparison closed");
  });

  it("turns a worker's refusal into a rejected measurement", async () => {
    const { factory } = inProcessWorkers();
    const session = openGeometryDiff(new Float32Array(4), bracket, factory);
    await expect(session.prepared).rejects.toThrow("geometry_diff_mesh_invalid");
    session.dispose();
    const nan = openGeometryDiff(bracket, new Float32Array(9).fill(Number.NaN), factory);
    await expect(nan.prepared).rejects.toThrow("geometry_diff_mesh_invalid");
    nan.dispose();
  });
});
