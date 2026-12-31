/**
 * The address of a cost report carries the period another screen read. When
 * this goes red a report opened from a figure shows different amounts, or the
 * Statistics tabs drift apart without saying so.
 */
// @vitest-environment node
import { afterEach, describe, expect, it, vi } from "vitest";

import type { ReportCut } from "@/lib/api/cost-reports";
import { COST_REPORT_METRICS } from "@/lib/api/dashboards";
import {
  calendarDays,
  clearReportWindow,
  costReportHref,
  enterReport,
  firstReportDay,
  instantRange,
  leaveReport,
  readReportWindow,
  reportDaysOf,
  uncoveredRange,
} from "@/lib/report-period";
import { readStatsRange } from "@/lib/stats-range";

const NOW = new Date(2026, 11, 30, 17, 40);
const CUT: ReportCut = {
  start: "2026-12-23T16:40:00.000Z",
  end: "2026-12-30T16:40:00.000Z",
  as_of: "2026-12-30T16:40:01.123456Z",
  timezone: "Europe/Madrid",
  currency: "EUR",
};
const search = (href: string) => new URLSearchParams(href.split("?")[1]);

afterEach(() => vi.unstubAllEnvs());

describe("costReportHref", () => {
  it.each(COST_REPORT_METRICS)("names the exact window of a %s figure", (metric) => {
    expect(readReportWindow(search(costReportHref(metric, CUT)))).toEqual({
      filters: {
        start: CUT.start,
        end: CUT.end,
        timezone: CUT.timezone,
        currency: CUT.currency,
      },
      asOf: CUT.as_of,
    });
  });
});

describe("readReportWindow", () => {
  it.each([
    ["an end before its start", { reportEnd: "2026-12-01T00:00:00Z" }],
    ["an unreadable start", { reportStart: "soon" }],
    ["an unknown time zone", { reportZone: "Mars/Olympus" }],
    ["a currency that is no code", { currency: "euro" }],
  ])("ignores %s", (_label, change) => {
    const params = search(costReportHref("manufacturing", CUT));
    for (const [name, value] of Object.entries(change)) params.set(name, value);

    expect(readReportWindow(params)).toBeNull();
  });
});

describe("clearReportWindow", () => {
  it("keeps the view the report was on", () => {
    const cleared = clearReportWindow(search(costReportHref("attempt_energy", CUT)));

    expect(Object.fromEntries(cleared)).toEqual({
      tab: "costs",
      view: "reports",
      report: "trends",
      reportMetric: "attemptEnergy",
      currency: "EUR",
    });
  });
});

describe("instantRange", () => {
  it("shows both hours in the window's own time zone", () => {
    expect(instantRange(CUT, "en").replace(/\s/gu, " ")).toBe(
      "Dec 23, 2026, 5:40 PM – Dec 30, 2026, 5:40 PM",
    );
  });
});

describe("calendarDays", () => {
  it.each([
    ["America/Los_Angeles", "2026-09-29", "2026-12-30"],
    ["America/Los_Angeles", "2026-01-01", "2026-04-03"],
    ["UTC", "2026-09-29", "2026-12-30"],
  ])("counts 93 dates in %s from %s", (zone, start, through) => {
    vi.stubEnv("TZ", zone);

    expect(calendarDays(start, through)).toBe(93);
    expect(firstReportDay(through)).toBe(start);
  });
});

describe("reportDaysOf", () => {
  it.each([
    ["range=7d", { start: "2026-12-24", through: "2026-12-30" }],
    ["range=90d", { start: "2026-10-02", through: "2026-12-30" }],
    ["range=1y", null],
    ["range=all", null],
    ["range=custom&from=2026-09-29&to=2026-12-30", { start: "2026-09-29", through: "2026-12-30" }],
    ["range=custom&from=2026-09-28&to=2026-12-30", null],
  ])("gives a report the days of %s", (params, days) => {
    expect(reportDaysOf(readStatsRange(new URLSearchParams(params)), NOW)).toEqual(days);
  });
});

describe("enterReport", () => {
  it("opens the report on the range Statistics shows", () => {
    const params = new URLSearchParams(
      "tab=costs&range=7d&reportFrom=2026-03-01&through=2026-03-31&currency=EUR",
    );

    expect(enterReport(params).toString()).toBe("tab=costs&range=7d&currency=EUR");
  });

  it("keeps the exact window of a report still open", () => {
    const params = search(costReportHref("manufacturing", CUT));

    expect(enterReport(params).toString()).toBe(params.toString());
  });
});

describe("leaveReport", () => {
  it("shows the report's own days in the other tabs", () => {
    const params = new URLSearchParams("reportFrom=2026-03-01&through=2026-03-31&currency=EUR");

    const next = leaveReport(params);

    expect(readStatsRange(next)).toEqual({
      kind: "custom",
      start: "2026-03-01",
      through: "2026-03-31",
    });
    expect(next.has("reportFrom")).toBe(false);
  });

  it("keeps a Statistics range the report never replaced", () => {
    expect(leaveReport(new URLSearchParams("range=1y")).toString()).toBe("range=1y");
  });

  it("drops report days that cannot be read", () => {
    expect(
      leaveReport(new URLSearchParams("reportFrom=soon&through=2026-03-31&range=7d")).toString(),
    ).toBe("range=7d");
  });
});

describe("uncoveredRange", () => {
  it("names the range a report cannot cover", () => {
    expect(uncoveredRange(new URLSearchParams("range=1y"), NOW)).toEqual({
      kind: "preset",
      preset: "1y",
    });
  });

  it.each(["range=7d", "range=1y&reportFrom=2026-03-01&through=2026-03-31"])(
    "says nothing for %s",
    (params) => {
      expect(uncoveredRange(new URLSearchParams(params), NOW)).toBeNull();
    },
  );
});
