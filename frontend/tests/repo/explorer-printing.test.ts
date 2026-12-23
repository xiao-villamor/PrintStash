/**
 * What an act about printers and prints asks for is what the observer expects of the printer, the
 * queue and the history. An act that asked for something else than its user does would blame a
 * sound product, or let a lost or doubled print pass.
 */
import type { Page } from "@playwright/test";
import { describe, expect, it } from "vitest";
import { actOf, type Bare } from "../e2e-real/explorer/domains";
import { intentOf } from "../e2e-real/explorer/offers";
import { printing } from "../e2e-real/explorer/printing/domain";
import type { Machine } from "../e2e-real/observer/workshop";
import type { Intent } from "../e2e-real/observer/world";

const printer = "Voron";
const file = { name: "wedge.gcode", sha256: "wedge" };
const ofModel = { model: "wedge", file, printer };
const ofPrint = { file: file.name, printer };

const ASKED: { step: Bare; asks: Intent }[] = [
  {
    step: { act: "queue-print", ...ofModel, copies: 2, priority: "rush" },
    asks: { do: "queue-print", ...ofModel, copies: 2, priority: "rush" },
  },
  {
    step: { act: "record-print", ...ofModel, as: "failed" },
    asks: { do: "record-print", ...ofModel, state: "failed" },
  },
  { step: { act: "send-file", ...ofModel }, asks: { do: "send-print", ...ofModel, start: false } },
  { step: { act: "send-print", ...ofModel }, asks: { do: "send-print", ...ofModel, start: true } },
  { step: { act: "start-file", file, printer }, asks: { do: "start-file", file, printer } },
  { step: { act: "delete-file", file, printer }, asks: { do: "delete-file", file, printer } },
  {
    step: { act: "pause-print", printer },
    asks: { do: "control-print", printer, control: "pause" },
  },
  {
    step: { act: "resume-print", printer },
    asks: { do: "control-print", printer, control: "resume" },
  },
  {
    step: { act: "cancel-print", printer },
    asks: { do: "control-print", printer, control: "cancel" },
  },
  { step: { act: "remove-print", ...ofPrint }, asks: { do: "remove-print", print: ofPrint } },
  {
    step: { act: "move-print", ...ofPrint, up: true },
    asks: { do: "move-print", print: ofPrint, up: true },
  },
  {
    step: { act: "reroute-print", ...ofPrint, to: "Prusa" },
    asks: { do: "edit-print", print: ofPrint, set: { printer: "Prusa" } },
  },
  {
    step: { act: "prioritize-print", ...ofPrint, priority: "low" },
    asks: { do: "edit-print", print: ofPrint, set: { priority: "low" } },
  },
  { step: { act: "retry-print", ...ofPrint }, asks: { do: "retry-print", print: ofPrint } },
  {
    step: { act: "resolve-print", ...ofPrint, as: "failed" },
    asks: { do: "control-print", printer, control: "cancel" },
  },
  { step: { act: "confirm-print", ...ofPrint }, asks: { do: "confirm-print", print: ofPrint } },
  {
    step: { act: "release-printer", ...ofPrint },
    asks: { do: "decide-print", print: ofPrint, decision: "release" },
  },
  {
    step: { act: "hold-printer", ...ofPrint },
    asks: { do: "decide-print", print: ofPrint, decision: "hold" },
  },
  {
    step: { act: "drain-printer", printer },
    asks: { do: "drain-printer", printer, on: true },
  },
  {
    step: { act: "undrain-printer", printer },
    asks: { do: "drain-printer", printer, on: false },
  },
  {
    step: { act: "printer-finishes", printer },
    asks: { do: "happen", printer, what: "finish", file: null },
  },
  {
    step: { act: "printer-fails", printer },
    asks: { do: "happen", printer, what: "fail", file: null },
  },
  {
    step: { act: "printer-pauses", printer },
    asks: { do: "happen", printer, what: "pause", file: null },
  },
  {
    step: { act: "printer-resumes", printer },
    asks: { do: "happen", printer, what: "resume", file: null },
  },
  {
    step: { act: "printer-cancels", printer },
    asks: { do: "happen", printer, what: "cancel", file: null },
  },
  {
    step: { act: "printer-starts", file, printer },
    asks: { do: "happen", printer, what: "start", file },
  },
  {
    step: { act: "printer-is-cleared", printer },
    asks: { do: "happen", printer, what: "clear", file: null },
  },
  {
    step: { act: "printer-goes-offline", printer },
    asks: { do: "connect", printer, line: "down" },
  },
  { step: { act: "printer-returns", printer }, asks: { do: "connect", printer, line: "up" } },
  { step: { act: "printer-gets-slow", printer }, asks: { do: "connect", printer, line: "slow" } },
  { step: { act: "printer-goes-mute", printer }, asks: { do: "connect", printer, line: "mute" } },
  { step: { act: "await-printer", printer }, asks: { do: "await-printer", printer } },
];

describe("what a printer still owes at the end of a journey", () => {
  const machine: Machine = {
    name: printer,
    does: "ready",
    asks: false,
    drained: false,
    line: "up",
    behind: null,
    received: [],
  };
  const waiting = {
    id: 1,
    file,
    fileId: 1,
    model: null,
    printer,
    state: "queued",
    known: null,
    priority: "normal",
    gate: "none",
    outside: false,
    due: null,
    anywhere: false,
    canRetry: false,
    counted: false,
    said: false,
    began: false,
  } as const;
  const owed = (changes: Partial<Machine>) => {
    const workshop = {
      machines: [{ ...machine, ...changes }],
      prints: [waiting],
    };
    const world = {
      models: [],
      trash: [],
      purged: [],
      collections: [],
      trashedCollections: [],
      orders: [],
      workshop,
    };
    const place = { page: "queue" as const };
    const situation = { world, place, tabs: 1, back: false, forward: false, serial: 1, lost: null };
    return printing.owes(situation).map(({ what }) => what);
  };
  it.each<{ when: string; changes: Partial<Machine>; count: number }>([
    { when: "it is free", changes: {}, count: 1 },
    { when: "PrintStash has not found it again", changes: { behind: 5 }, count: 1 },
    { when: "it prints", changes: { does: "printing" }, count: 0 },
    { when: "it is out of reach", changes: { line: "down" }, count: 0 },
    { when: "it is drained", changes: { drained: true }, count: 0 },
  ])("is $count starts when $when", ({ changes, count }) => {
    const starts = [`the start of ${file.name} on ${printer}`];
    expect(owed(changes)).toEqual(starts.slice(0, count));
  });
});

describe("the acts of printing", () => {
  it.each(ASKED)("ask for what their user does: $step.act", ({ step, asks }) => {
    expect(intentOf(step)).toEqual(asks);
  });
  it.each<Bare>([
    { act: "printer-finishes", printer },
    { act: "printer-goes-offline", printer },
    { act: "printer-starts", file, printer },
  ])("fail without the printers themselves: $act", async (step) => {
    const act = actOf(step);
    if (act.does !== "change") throw new Error("It changes something");
    const page: Page = JSON.parse("null");
    const { press } = await act.prepare(page, step, { twice: false, again: false, bench: null });
    await expect(press()).rejects.toThrow("without a bench");
  });
  it("are all named here, if they change something", () => {
    const changing = Object.entries(printing.acts).filter(([, { does }]) => does === "change");
    expect(new Set(ASKED.map(({ step }) => step.act))).toEqual(
      new Set(changing.map(([name]) => name)),
    );
  });
});
