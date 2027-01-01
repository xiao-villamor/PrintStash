/** A failed browser run must keep what its servers wrote, or a 500 has no known cause. */
import { existsSync, mkdtempSync, readFileSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import ServerLogReporter from "../server-log-reporter";

describe("serverLogReporter", () => {
  let root: string;
  let reporter: ServerLogReporter;
  const log = () => join(root, "test-results", "servers.log");

  beforeEach(() => {
    root = mkdtempSync(join(tmpdir(), "printstash-server-log-"));
    reporter = new ServerLogReporter();
    reporter.onBegin({ configFile: join(root, "playwright.real.config.ts") });
  });
  afterEach(() => rmSync(root, { recursive: true, force: true }));

  it("keeps the output of the servers beside the traces", () => {
    reporter.onStdOut("[WebServer] Traceback\n");
    reporter.onStdErr(Buffer.from("[WebServer] KeyError: 7\n"));

    expect(readFileSync(log(), "utf8")).toBe("[WebServer] Traceback\n[WebServer] KeyError: 7\n");
  });

  it("leaves the output of a test to the report of that test", () => {
    reporter.onStdErr("from a test", { id: "one" });

    expect(existsSync(log())).toBe(false);
  });
});
