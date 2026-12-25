/**
 * A killed run cannot clean up. The next one must say what is left and how to remove it, and
 * must never point at an installation that somebody is still using.
 */
// @vitest-environment node
import { spawn, spawnSync, type ChildProcess } from "node:child_process";
import { once } from "node:events";
import { mkdirSync, mkdtempSync, readdirSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import {
  claimPlace,
  describeLeftover,
  leftoversOf,
  releasePlace,
} from "../e2e-real/explorer/leftovers";
import { HOME_VARIABLE, SERVICE_VARIABLE } from "../e2e-real/harness/processes";

describe("leftovers", () => {
  let out = "";
  let services: ChildProcess[] = [];
  beforeEach(() => {
    out = mkdtempSync(join(tmpdir(), "leftovers-"));
    services = [];
  });
  afterEach(() => {
    for (const service of services) service.kill("SIGKILL");
    rmSync(out, { recursive: true, force: true });
  });
  const over = () => spawnSync("true").pid;
  const placeOf = (pid: number, ...homes: string[]) => {
    const place = claimPlace(out, pid);
    for (const home of homes) mkdirSync(join(place, home));
    return place;
  };
  const running = async (home: string) => {
    const env = { ...process.env, [HOME_VARIABLE]: home, [SERVICE_VARIABLE]: "backend" };
    const service = spawn("sleep", ["60"], { env });
    services.push(service);
    await once(service, "spawn");
  };

  it("names the installations of a run that is over", () => {
    const pid = over();
    const place = placeOf(pid, "one", "two");
    expect(leftoversOf(out)).toEqual([
      { place, pid, homes: [join(place, "one"), join(place, "two")] },
    ]);
  });
  it("removes none of them", () => {
    const place = placeOf(over(), "one");
    leftoversOf(out);
    expect(readdirSync(place)).toContain("one");
  });
  it("names one that still runs for another directory of results", async () => {
    const place = placeOf(over(), "one");
    await running(join(place, "one"));
    expect(leftoversOf(join(out, "elsewhere"))).toMatchObject([{ homes: [join(place, "one")] }]);
  });
  it("names one that runs from a directory that is gone from the disk", async () => {
    const place = placeOf(over());
    await running(join(place, "one"));
    expect(leftoversOf(out)).toMatchObject([{ homes: [join(place, "one")] }]);
  });
  it("says how to remove them", () => {
    const place = placeOf(over(), "one");
    const text = leftoversOf(out).map(describeLeftover).join("\n");
    expect(text).toContain(`pnpm harness clean "${join(place, "one")}"`);
    expect(text).toContain(`rm -r "${place}"`);
  });
  it("says nothing of a run that goes on", async () => {
    const place = placeOf(process.pid, "one");
    await running(join(place, "one"));
    expect(leftoversOf(out)).toEqual([]);
  });
  it("takes a later process with the number of the run for another one", () => {
    const place = placeOf(process.pid, "one");
    writeFileSync(join(place, ".explorer"), JSON.stringify({ pid: process.pid, started: "1" }));
    expect(leftoversOf(out)).toMatchObject([{ place }]);
  });
  it.each([
    { what: "without an owner", mark: null },
    { what: "whose owner is not yet written down", mark: "" },
    { what: "of something else", mark: "{}" },
  ])("says nothing of a directory $what", ({ mark }) => {
    const place = join(out, "installation-other");
    mkdirSync(join(place, "one"), { recursive: true });
    if (mark !== null) writeFileSync(join(place, ".explorer"), mark);
    expect(leftoversOf(out)).toEqual([]);
  });
  it("says nothing of a run that left no installation", () => {
    placeOf(over());
    expect(leftoversOf(out)).toEqual([]);
  });
  it("lets go of a directory without installations", () => {
    releasePlace(claimPlace(out));
    expect(readdirSync(out)).toEqual([]);
  });
  it("keeps the owner of a directory that still has one", () => {
    const pid = over();
    releasePlace(placeOf(pid, "one"));
    expect(leftoversOf(out)).toMatchObject([{ pid }]);
  });
});
