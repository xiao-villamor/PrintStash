/**
 * A start is typed in the browser's time zone and stored as an instant. The draft
 * keeps what was typed, and a job that already waits is only moved by an edit that
 * changed its start.
 */
import { describe, expect, it } from "vitest";
import {
  changesStart,
  cheapestStartText,
  jobStartDraft,
  localMinute,
  newStartDraft,
  resolveStart,
  START_LIMIT,
  startTime,
  upcomingStart,
  waitsForStart,
} from "@/features/printers/start-schedule";
import { aPrintJob } from "@/test-support/factories";

const NOW = new Date("2026-06-01T10:20:00Z");
const later = (hours: number) => new Date(NOW.getTime() + hours * 3_600_000);

describe("newStartDraft", () => {
  it("suggests whole hours ahead", () => {
    const draft = newStartDraft(NOW);

    expect(draft.mode).toBe("asap");
    expect(new Date(draft.at)).toEqual(new Date("2026-06-01T12:00:00Z"));
    expect(new Date(draft.latest)).toEqual(new Date("2026-06-02T11:00:00Z"));
  });
});

describe("resolveStart", () => {
  const typed = (hours: number) => localMinute(later(hours));

  it("sends the typed time as an instant", () => {
    expect(resolveStart({ mode: "at_time", at: typed(8), latest: "" }, NOW).request).toEqual({
      mode: "at_time",
      at: later(8).toISOString(),
    });
  });

  it("sends only the latest start for cheap electricity", () => {
    expect(resolveStart({ mode: "cheapest", at: "", latest: typed(30) }, NOW).request).toEqual({
      mode: "cheapest",
      latest_start_at: later(30).toISOString(),
    });
  });

  it("ignores both times when the job starts as soon as possible", () => {
    expect(resolveStart({ mode: "asap", at: "", latest: "" }, NOW).request).toEqual({
      mode: "asap",
    });
  });

  it.each([
    { label: "an empty time", mode: "at_time", value: "", problem: "fleet.start.choose" },
    { label: "a past time", mode: "at_time", value: typed(-1), problem: "fleet.start.past" },
    { label: "this very minute", mode: "cheapest", value: typed(0), problem: "fleet.start.past" },
    {
      label: "a time beyond a year",
      mode: "at_time",
      value: localMinute(new Date(NOW.getTime() + START_LIMIT.at_time + 60_000)),
      problem: "fleet.start.tooLate",
    },
    {
      label: "a latest start beyond two weeks",
      mode: "cheapest",
      value: localMinute(new Date(NOW.getTime() + START_LIMIT.cheapest + 60_000)),
      problem: "fleet.start.tooLate",
    },
  ] as const)("refuses $label", ({ mode, value, problem }) => {
    expect(resolveStart({ mode, at: value, latest: value }, NOW)).toEqual({
      request: null,
      problem,
    });
  });
});

describe("changesStart", () => {
  const cheapest = aPrintJob({
    start_mode: "cheapest",
    scheduled_start_at: "2026-06-02T02:00:00Z",
    latest_start_at: "2026-06-02T08:00:00Z",
  });

  it("keeps a job whose start was not edited", () => {
    expect(changesStart(jobStartDraft(cheapest), cheapest)).toBe(false);
  });

  it("ignores the suggested time of the choice that is not selected", () => {
    expect(changesStart({ ...jobStartDraft(cheapest), at: "2030-01-01T00:00" }, cheapest)).toBe(
      false,
    );
  });

  it.each([
    { label: "another latest start", edit: { latest: "2030-01-01T00:00" } },
    { label: "as soon as possible", edit: { mode: "asap" } },
  ] as const)("moves a job edited to $label", ({ edit }) => {
    expect(changesStart({ ...jobStartDraft(cheapest), ...edit }, cheapest)).toBe(true);
  });

  it("reads the time of a job that starts at a time", () => {
    const job = aPrintJob({ start_mode: "at_time", scheduled_start_at: "2026-06-02T02:00:00" });

    expect(new Date(jobStartDraft(job).at)).toEqual(new Date("2026-06-02T02:00:00Z"));
  });
});

describe("upcomingStart", () => {
  it("names the weekday of a start within days", () => {
    const start = new Date(2026, 5, 2, 2, 0);

    expect(upcomingStart(start.toISOString(), new Date(2026, 5, 1, 12, 0))).toBe(
      "Starts Tue 02:00",
    );
  });

  it("names the date of a start further away", () => {
    expect(startTime(new Date(2026, 5, 20, 2, 0), new Date(2026, 5, 1, 12, 0))).toBe(
      "Jun 20 02:00",
    );
  });

  it.each([
    { label: "without a time", start: null },
    { label: "whose time has come", start: NOW.toISOString() },
  ])("says nothing for a job $label", ({ start }) => {
    expect(upcomingStart(start, NOW)).toBeNull();
  });
});

describe("waitsForStart", () => {
  it.each([
    { label: "a start ahead", job: { scheduled_start_at: later(1).toISOString() }, waits: true },
    { label: "a start that came", job: { scheduled_start_at: NOW.toISOString() }, waits: false },
    { label: "no start", job: {}, waits: false },
    {
      label: "a missed latest start",
      job: { scheduled_start_at: NOW.toISOString(), hold_reason: "start_window_missed" },
      waits: true,
    },
    {
      label: "a start ahead on a finished job",
      job: { scheduled_start_at: later(1).toISOString(), state: "cancelled" },
      waits: false,
    },
  ] as const)("answers $waits for $label", ({ job, waits }) => {
    expect(waitsForStart(aPrintJob(job), NOW)).toBe(waits);
  });
});

describe("cheapestStartText", () => {
  const now = new Date(2026, 5, 1, 12, 0);
  const start = {
    status: "available",
    start_at: new Date(2026, 5, 2, 2, 0).toISOString(),
    saving_percent: 38.42,
    saving_amount: null,
    currency: "EUR",
  } as const;

  it.each([
    {
      label: "a percentage without the printer's power",
      answer: start,
      text: "Starts Tue 02:00, 38% cheaper than starting now",
    },
    {
      label: "money when the power is known",
      answer: { ...start, saving_amount: 0.4 },
      text: "Starts Tue 02:00, 0.40 EUR cheaper than starting now",
    },
    {
      label: "only the time when the price now is unknown",
      answer: { ...start, saving_percent: null },
      text: "Starts Tue 02:00",
    },
    {
      label: "that now is the cheapest moment",
      answer: { ...start, saving_percent: 0, saving_amount: 0 },
      text: "Electricity is cheapest now, so it starts right away.",
    },
  ])("says $label", ({ answer, text }) => {
    expect(cheapestStartText(answer, now)).toBe(text);
  });
});
