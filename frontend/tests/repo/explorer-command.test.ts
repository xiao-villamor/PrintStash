/** A command that is not understood must say so, and never leave the answer of another run. */
import { existsSync, mkdtempSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { STARTS } from "../e2e-real/explorer/colleague";
import { readCommand, Usage } from "../e2e-real/explorer/command";
import type { Step } from "../e2e-real/explorer/offers";
import type { Replay } from "../e2e-real/explorer/report";

describe("the explorer's command", () => {
  let out = "";
  beforeEach(() => {
    out = mkdtempSync(join(tmpdir(), "explore-"));
  });
  afterEach(() => rmSync(out, { recursive: true, force: true }));
  const read = (...args: string[]) => readCommand(["--out", out, ...args], out);
  const stored = (name: string, content: Partial<Replay>) => {
    const file = join(out, name);
    writeFileSync(file, JSON.stringify(content));
    return file;
  };

  it("explores from every start until its budget is spent", async () => {
    const { plan, name, ended } = await read("--budget", "90s");
    expect(plan).toMatchObject({ seed: 1, budget: 90_000, most: Infinity, length: 8 });
    expect(new Set(plan.starts)).toEqual(new Set(STARTS));
    expect(plan.homes.length).toBe(2);
    expect({ name, ended }).toEqual({ name: "seeded", ended: null });
  });
  it("plays a stored sequence once from its own start", async () => {
    const sequence: Step[] = [{ act: "reload" }];
    const file = stored("stored.json", { seed: 7, startState: "empty", sequence });
    const { plan, name } = await read("--replay", file);
    expect(plan).toMatchObject({ seed: 7, most: 1, starts: ["empty"] });
    expect(plan.homes.length).toBe(1);
    expect(name).toBe("replay");
    const shorter = await read("--replay", file, "--shorten");
    expect(shorter.plan.most).toBe(Infinity);
  });
  it.each([
    { wrong: "an unknown generator", args: ["--generator", "dice"] },
    { wrong: "an unknown start", args: ["--start", "crowded"] },
    { wrong: "a budget without a unit", args: ["--budget", "10"] },
    { wrong: "no journeys", args: ["--journeys", "0"] },
  ])("is explained when it asks for $wrong", async ({ args }) => {
    await expect(read(...args)).rejects.toBeInstanceOf(Usage);
  });
  it("is explained when it says no directory", async () => {
    await expect(readCommand([], out)).rejects.toThrow("Usage: node scripts/explore.ts");
  });
  it("leaves no earlier result when it cannot begin", async () => {
    const earlier = stored("result.json", {});
    await expect(read("--generator", "fast-check")).rejects.toThrow("fast-check.ts");
    expect(existsSync(earlier)).toBe(false);
  });
});
