/** A command that is not understood must say so, and never leave the answer of another run. */
// @vitest-environment node
import { EventEmitter } from "node:events";
import { existsSync, mkdtempSync, readdirSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import type { Step } from "../e2e-real/explorer/domains";
import { readCommand, untilAsked, Usage } from "../e2e-real/explorer/command";
import { corpus } from "../e2e-real/explorer/corpus";
import type { Replay } from "../e2e-real/explorer/report";

describe("the explorer's command", () => {
  let out = "";
  beforeEach(() => {
    out = mkdtempSync(join(tmpdir(), "explore-"));
  });
  afterEach(() => rmSync(out, { recursive: true, force: true }));
  const read = (...args: string[]) => readCommand(["--out", out, ...args], out);
  const explored = async (...args: string[]) => {
    const command = await read(...args);
    if (command.do !== "explore") throw new Error(`The command is to ${command.do}`);
    return command;
  };
  const stored = (name: string, content: Partial<Replay>) => {
    const file = join(out, name);
    writeFileSync(file, JSON.stringify(content));
    return file;
  };

  it.each([
    { domain: "library", starts: ["lived-in", "stocked", "empty"] },
    { domain: "printing", starts: ["workshop", "busy"] },
    { domain: "all", starts: ["lived-in", "stocked", "workshop", "busy"] },
  ])("explores the domain $domain from the starts that hold it", async ({ domain, starts }) => {
    const { plan } = await explored("--domain", domain);
    expect(plan.focus).toBe(domain);
    expect(new Set(plan.starts)).toEqual(new Set(starts));
  });
  it("explores the domain that a start is of", async () => {
    const { plan } = await explored("--domain", "printing", "--start", "busy");
    expect(plan).toMatchObject({ focus: "printing", starts: ["busy"] });
  });
  it("knows no other domain", async () => {
    await expect(read("--domain", "materials")).rejects.toThrow("Usage");
  });
  it("explores the Library until its budget is spent", async () => {
    const { plan, name, replayed } = await explored("--budget", "90s");
    expect(plan).toMatchObject({ seed: 1, budget: 90_000, most: Infinity, length: 8 });
    expect(plan.focus).toBe("library");
    expect(plan.homes.length).toBe(2);
    expect({ name, replayed }).toEqual({ name: "seeded", replayed: null });
  });
  it("goes on after the cases of the corpus only when it explores", async () => {
    const file = stored("stored.json", { seed: 7, startState: "empty", sequence: [] });
    expect((await explored()).plan.cases).toEqual(corpus());
    expect((await explored("--replay", file)).plan.cases).toEqual([]);
  });
  it("leaves no directory for a command that it only read", async () => {
    await explored();
    await expect(read("--generator", "fast-check")).rejects.toThrow("fast-check.ts");
    expect(readdirSync(out)).toEqual([]);
  });
  it("plays a stored sequence once from its own start", async () => {
    const sequence: Step[] = [{ act: "reload" }];
    const file = stored("stored.json", { seed: 7, startState: "empty", sequence });
    const { plan, name, replayed } = await explored("--replay", file);
    expect(plan).toMatchObject({ seed: 7, most: 1, starts: ["empty"] });
    expect(plan.homes.length).toBe(1);
    expect(name).toBe("replay");
    expect(replayed).toMatchObject({ sequence });
  });
  describe("with a result that found something", () => {
    const found = {
      commit: "0".repeat(40),
      changed: false,
      seed: 7,
      generator: { name: "seeded", version: "1" },
      startState: "stocked" as const,
      sequence: [{ act: "reload" } as const],
      discrepancies: [
        { kind: "missing" as const, subject: "Model a", expected: "there", found: "no" },
      ],
    };
    it("reduces it", async () => {
      const file = stored("found.json", found);
      expect(await read("--reduce", file, "--budget", "5m")).toEqual({
        do: "reduce",
        found,
        budget: 300_000,
        out,
      });
    });
    it("reduces it too when a replay has to be shortened", async () => {
      const file = stored("found.json", found);
      expect(await read("--replay", file, "--shorten")).toEqual(await read("--reduce", file));
    });
    it("explains that there is nothing to reduce in another one", async () => {
      const file = stored("clean.json", { ...found, discrepancies: [] });
      await expect(read("--reduce", file)).rejects.toThrow("no discrepancy to reduce");
    });
    it("reduces the result that is in the directory it writes to", async () => {
      const file = stored("result.json", found);
      expect(await read("--reduce", file)).toMatchObject({ do: "reduce" });
      expect(existsSync(file)).toBe(true);
    });
  });
  it("repeats the corpus, without the answer of an earlier time", async () => {
    const earlier = stored("corpus.json", {});
    expect(await read("--corpus")).toEqual({ do: "corpus", out });
    expect(existsSync(earlier)).toBe(false);
  });
  it.each([
    { wrong: "an unknown generator", args: ["--generator", "dice"] },
    { wrong: "an unknown start", args: ["--start", "crowded"] },
    { wrong: "a budget without a unit", args: ["--budget", "10"] },
    { wrong: "no journeys", args: ["--journeys", "0"] },
    { wrong: "something shorter without saying what", args: ["--shorten"] },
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

describe("a run that is asked to end", () => {
  it.each(["SIGINT", "SIGTERM", "SIGHUP"])("ends by %s", (name) => {
    const computer = new EventEmitter();
    const signal = untilAsked(computer);
    expect(signal.aborted).toBe(false);
    computer.emit(name);
    expect(signal.reason).toMatchObject({ message: `Cancelled by ${name}` });
  });
  it("is not killed by another signal while it cleans up", () => {
    const computer = new EventEmitter();
    const signal = untilAsked(computer);
    computer.emit("SIGHUP");
    expect(computer.emit("SIGHUP")).toBe(true);
    expect(computer.emit("SIGINT")).toBe(true);
    expect(signal.reason).toMatchObject({ message: "Cancelled by SIGHUP" });
  });
});
