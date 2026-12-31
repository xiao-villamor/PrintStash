/** An automatic destination must be able to take the print; otherwise a person chooses. */
import { describe, expect, it } from "vitest";

import {
  openingPrinters,
  suggestPrinter,
  suggestSendPrinter,
} from "@/features/printers/suggested-printer";
import type { PrinterRead } from "@/types";
import { aPrinter } from "@/test-support/factories";
import { aFleetRow, type FleetRow } from "@/test-support/fleet-summary";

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

const printing = aPrinter({ id: 7, status: "printing" });
const paused = aPrinter({ id: 8, status: "paused", is_default: true });
const unknown = aPrinter({ id: 9, status: "unknown" });
const faulty = aPrinter({ id: 10, status: "error" });

const rowsOf = (printers: readonly PrinterRead[], holds: Record<number, Partial<FleetRow>> = {}) =>
  new Map(printers.map((printer) => [printer.id, aFleetRow(printer, holds[printer.id])]));

describe("suggestSendPrinter", () => {
  it.each([
    ["the default when it is ready", [ready, defaultReady], 4],
    ["a ready one before an offline default", [defaultOffline, ready], 3],
    ["a ready one before a busy default", [paused, ready], 3],
    ["a busy one before an offline default", [defaultOffline, printing], 7],
    ["one that takes jobs before a stopped default", [drained, ready], 3],
    ["one that can start before one that cannot", [blocked, ready], 3],
    ["nothing when every printer is offline", [offline, defaultOffline], undefined],
    ["nothing on a printer in an unknown state", [unknown], undefined],
    ["nothing on a printer with an error", [faulty], undefined],
    ["nothing on a printer that takes no new jobs", [drained], undefined],
    ["nothing on a printer that cannot start prints", [blocked], undefined],
    ["nothing without printers", [], undefined],
  ])("proposes %s", (_case, printers, id) => {
    expect(suggestSendPrinter(printers, rowsOf(printers))?.id).toBe(id);
  });

  it.each([
    ["maintenance", { maintenance: true }],
    ["a finished part", { pending_operator_release: true }],
    ["a stop its own record does not show yet", { drain_mode: true }],
  ])("passes over a default held by %s", (_case, hold) => {
    const printers = [defaultReady, printing];
    expect(suggestSendPrinter(printers, rowsOf(printers, { 4: hold }))?.id).toBe(7);
    expect(suggestSendPrinter([defaultReady], rowsOf([defaultReady], { 4: hold }))).toBeUndefined();
  });

  it("proposes nothing before the summary is known", () => {
    expect(suggestSendPrinter([defaultReady], undefined)).toBeUndefined();
  });

  it("proposes only printers the summary reports", () => {
    expect(suggestSendPrinter([defaultReady, ready], rowsOf([ready]))?.id).toBe(3);
  });
});

describe("suggestPrinter", () => {
  it.each([
    ["the default when it is ready", [ready, defaultReady], 4],
    ["a ready one before an offline default", [defaultOffline, ready], 3],
    ["the default when none is ready", [offline, defaultOffline], 2],
    ["a busy one before an offline default", [defaultOffline, printing], 7],
    ["one that takes jobs before a stopped default", [drained, offline], 1],
    ["one that takes jobs before one that cannot start", [blocked, offline], 1],
    ["the default when none takes jobs", [blocked, drained], 5],
  ])("proposes %s", (_case, printers, id) => {
    expect(suggestPrinter(printers)?.id).toBe(id);
  });

  it.each([
    ["a free one before a default in maintenance", [defaultReady, offline], 1],
    ["the default when all are held", [defaultReady], 4],
  ])("proposes %s", (_case, printers, id) => {
    expect(suggestPrinter(printers, rowsOf(printers, { 4: { maintenance: true } }))?.id).toBe(id);
  });

  it("proposes nothing without printers", () => {
    expect(suggestPrinter([])).toBeUndefined();
  });
});

describe("openingPrinters", () => {
  const all = [offline, defaultReady];
  const failedOffline = { printer: { id: 1, name: "Workshop" } };

  it.each([
    ["the ready one", all, undefined, null, true, 4, 4],
    ["none for sending when all are offline", [offline], undefined, null, true, undefined, 1],
    ["none for sending when the sender must choose", all, undefined, null, false, undefined, 4],
    ["the only one even when the sender must choose", [ready], undefined, null, false, 3, 3],
    ["an offline one that was asked for", all, 1, null, true, 1, 1],
    ["the one asked for", all, 4, failedOffline, true, 4, 4],
    ["the one where the file last failed", all, undefined, failedOffline, true, 1, 1],
    [
      "none when the one that failed is gone",
      [ready],
      undefined,
      failedOffline,
      true,
      undefined,
      undefined,
    ],
    [
      "none when the one that failed is undisclosed",
      all,
      undefined,
      { printer: null },
      true,
      undefined,
      undefined,
    ],
  ])("opens on %s", (_case, printers, preselected, failed, mayChoose, send, queue) => {
    const opening = openingPrinters(printers, preselected, failed, mayChoose, rowsOf(printers));
    expect(opening.send?.id).toBe(send);
    expect(opening.queue?.id).toBe(queue);
  });
});
