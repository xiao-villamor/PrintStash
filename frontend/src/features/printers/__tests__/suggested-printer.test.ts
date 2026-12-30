/** A queue draft must not start on a printer that cannot take it while another can. */
import { describe, expect, it } from "vitest";

import { suggestPrinter } from "@/features/printers/suggested-printer";
import { aPrinter } from "@/test-support/factories";

const offline = aPrinter({ id: 1, status: "offline" });
const defaultOffline = aPrinter({ id: 2, status: "offline", is_default: true });
const ready = aPrinter({ id: 3, status: "ready" });
const defaultReady = aPrinter({ id: 4, status: "ready", is_default: true });
const drained = aPrinter({ id: 5, status: "ready", is_default: true, drain_mode: true });
const blocked = aPrinter({
  id: 6,
  status: "ready",
  start_block: "bambu_several_nozzles_unsupported",
});

describe("suggestPrinter", () => {
  it.each([
    ["the default when it is ready", [ready, defaultReady], 4],
    ["a ready one before an offline default", [defaultOffline, ready], 3],
    ["the default when none is ready", [offline, defaultOffline], 2],
    ["one that takes jobs before a stopped default", [drained, offline], 1],
    ["one that takes jobs before one that cannot start", [blocked, offline], 1],
    ["the default when none takes jobs", [blocked, drained], 5],
  ])("proposes %s", (_case, printers, id) => {
    expect(suggestPrinter(printers)?.id).toBe(id);
  });

  it("proposes nothing without printers", () => {
    expect(suggestPrinter([])).toBeUndefined();
  });
});
