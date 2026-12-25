/**
 * The analytics API client: telemetry history, business series and fleet history.
 *
 * Each read is a query string the backend validates strictly, so what these tests defend
 * is which optional filter becomes which parameter. A filter that silently drops out of
 * the URL widens the chart to the whole vault without any error to say so.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import {
  getBusinessSeries,
  getFleetHistory,
  getMetricReport,
  getTelemetrySeries,
  saveTelemetryRetention,
  saveTelemetrySampling,
} from "@/lib/api/analytics";

import { fetchMock, lastBody, lastCall, respondWith } from "./_wire";

beforeEach(() => {
  vi.stubGlobal("fetch", fetchMock);
  fetchMock.mockReset();
  window.localStorage.clear();
  respondWith({ rows: [] });
});

afterEach(() => {
  vi.unstubAllGlobals();
});

function query() {
  const url = new URL(lastCall().url, "http://localhost");
  return { path: url.pathname, params: Object.fromEntries(url.searchParams) };
}

describe("getTelemetrySeries", () => {
  it("continues an explicit range from the last finalized bucket", async () => {
    await getTelemetrySeries(
      { printerId: 5, from: "2026-03-01T10:00:00Z", to: "2026-03-01T11:00:00Z" },
      ["nozzle", "fan"],
      "1m",
      "Europe/Madrid",
      { cursor: { at: "2026-03-01T10:58:00Z", step: "1m" } },
    );

    expect(query()).toEqual({
      path: "/api/v1/analytics/series",
      params: {
        printer_id: "5",
        series: "nozzle,fan",
        step: "1m",
        tz: "Europe/Madrid",
        from: "2026-03-01T10:00:00Z",
        to: "2026-03-01T11:00:00Z",
        since: "2026-03-01T10:58:00Z",
        since_step: "1m",
      },
    });
  });

  it("reads one print by its job", async () => {
    await getTelemetrySeries({ printerId: 5, jobId: 41 }, ["bed"], "auto", "UTC");

    expect(query().params).toEqual({
      printer_id: "5",
      series: "bed",
      step: "auto",
      tz: "UTC",
      job_id: "41",
    });
  });
});

describe("getBusinessSeries", () => {
  it("sends every filter it was given", async () => {
    await getBusinessSeries(
      "print_cost",
      {
        step: "week",
        timezone: "UTC",
        weekStart: 6,
        from: "2026-03-01T00:00:00Z",
        to: "2026-04-01T00:00:00Z",
        printer: "4",
        model: "8",
        collection: "3",
        material: "PETG",
        spoolFilamentId: 17,
        slicer: "OrcaSlicer",
      },
      new AbortController().signal,
    );

    expect(query()).toEqual({
      path: "/api/v1/analytics/metrics/print_cost/series",
      params: {
        step: "week",
        tz: "UTC",
        week_start: "6",
        from: "2026-03-01T00:00:00Z",
        to: "2026-04-01T00:00:00Z",
        printer_id: "4",
        model_id: "8",
        collection_id: "3",
        material_type: "PETG",
        spool_filament_id: "17",
        slicer_name: "OrcaSlicer",
      },
    });
  });

  it("leaves out the filters it was not given", async () => {
    await getBusinessSeries(
      "success_rate",
      { step: "month", timezone: "UTC", weekStart: 0 },
      new AbortController().signal,
    );

    expect(query().params).toEqual({ step: "month", tz: "UTC", week_start: "0" });
  });
});

describe("getFleetHistory", () => {
  it("reads the period in the browser's timezone", async () => {
    await getFleetHistory("7d", "Asia/Tokyo", new AbortController().signal);

    expect(query()).toEqual({
      path: "/api/v1/analytics/fleet/history",
      params: { period: "7d", tz: "Asia/Tokyo" },
    });
  });
});

describe("saveTelemetryRetention", () => {
  it("confirms a reduction against the settings it was shown", async () => {
    const expected = {
      effective: { mode: "forever" },
      inherited: { mode: "forever" },
      source: "default",
      selection: { mode: "inherit" },
    } as const;

    await saveTelemetryRetention({ mode: "days", days: 30 }, expected, true);

    expect(lastCall().url).toBe("/api/v1/analytics/telemetry/retention");
    expect(lastCall().init.method).toBe("PUT");
    expect(lastBody()).toEqual({
      selection: { mode: "days", days: 30 },
      expected,
      confirm_reduction: true,
    });
  });
});

describe("saveTelemetrySampling", () => {
  it("writes the whole choice", async () => {
    await saveTelemetrySampling({ enabled: false, interval: "60s" });

    expect(lastCall().url).toBe("/api/v1/analytics/telemetry/sampling");
    expect(lastCall().init.method).toBe("PUT");
    expect(lastBody()).toEqual({ enabled: false, interval: "60s" });
  });
});

describe("getMetricReport", () => {
  it("reads one metric over a period for one printer", async () => {
    await getMetricReport(
      "failures_by_category",
      { from: "2026-03-01T00:00:00Z", to: "2026-04-01T00:00:00Z", printer: "3" },
      new AbortController().signal,
    );

    expect(query()).toEqual({
      path: "/api/v1/analytics/metrics/failures_by_category",
      params: { from: "2026-03-01T00:00:00Z", to: "2026-04-01T00:00:00Z", printer_id: "3" },
    });
  });

  it("reads all history without bounds", async () => {
    await getMetricReport("failures_by_category", {}, new AbortController().signal);

    expect(query().params).toEqual({});
  });

  it("asks for the first groups in the metric's own order", async () => {
    await getMetricReport("top_models", {}, new AbortController().signal, {
      limit: 8,
      direction: "desc",
    });

    expect(query().params).toEqual({ limit: "8", direction: "desc" });
  });

  it("asks for the first groups by another column", async () => {
    await getMetricReport("collection_totals", {}, new AbortController().signal, {
      limit: 8,
      sortBy: "total_cost",
      direction: "asc",
    });

    expect(query().params).toEqual({ limit: "8", sort_by: "total_cost", direction: "asc" });
  });
});
