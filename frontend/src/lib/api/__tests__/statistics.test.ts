/**
 * The print-statistics client.
 *
 * One call, one thing that can go wrong: the reporting window. The period is what
 * decides whether the numbers on the statistics page describe the last week or the
 * last year, and a dropped or misnamed parameter silently returns the server's
 * default — a page of plausible figures answering a question nobody asked.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { getPrintStatistics, getPrinterPrintHistory } from "@/lib/api/statistics";

import { expectRequest, fetchMock, lastCall, respondWith } from "./_wire";

function query() {
  return new URL(lastCall().url, "http://localhost").searchParams;
}

beforeEach(() => {
  vi.stubGlobal("fetch", fetchMock);
  fetchMock.mockReset();

  window.localStorage.clear();
});

afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

describe("getPrintStatistics", () => {
  it("asks for the window the caller chose", async () => {
    respondWith({ total_cost: 0 });

    await getPrintStatistics({ kind: "preset", preset: "90d" });

    expectRequest("/api/v1/models/stats/prints?period=90d");
  });

  it("sends a calendar range as its local-day bounds", async () => {
    vi.useFakeTimers({ toFake: ["Date"] });
    vi.setSystemTime(new Date(2026, 11, 15, 10));
    respondWith({ total_cost: 0 });

    await getPrintStatistics({ kind: "preset", preset: "lastMonth" });

    expect(query().has("period")).toBe(false);
    expect(query().get("from")).toBe(new Date(2026, 10, 1).toISOString());
    expect(query().get("to")).toBe(new Date(2026, 11, 1).toISOString());
  });

  it("sends a custom range through the day after its last day", async () => {
    respondWith({ total_cost: 0 });

    await getPrintStatistics({ kind: "custom", start: "2026-03-05", through: "2026-03-07" });

    expect(query().get("from")).toBe(new Date(2026, 2, 5).toISOString());
    expect(query().get("to")).toBe(new Date(2026, 2, 8).toISOString());
  });
});

describe("getPrinterPrintHistory", () => {
  it("names a bounded range's end as the history's end", async () => {
    respondWith({ end_at: "", totals: {}, revisions: [], has_more: false });

    await getPrinterPrintHistory(3, {
      range: { kind: "custom", start: "2026-03-05", through: "2026-03-07" },
      offset: 0,
    });

    expect(new URL(lastCall().url, "http://localhost").pathname).toBe(
      "/api/v1/models/stats/prints/printers/3",
    );
    expect(query().get("from")).toBe(new Date(2026, 2, 5).toISOString());
    expect(query().get("end_at")).toBe(new Date(2026, 2, 8).toISOString());
    expect(query().has("to")).toBe(false);
  });

  it("keeps the first page's end for the pages after it", async () => {
    respondWith({ end_at: "", totals: {}, revisions: [], has_more: false });

    await getPrinterPrintHistory(3, {
      range: { kind: "preset", preset: "30d" },
      offset: 20,
      endAt: "2026-03-01T00:00:00Z",
    });

    expect(query().get("period")).toBe("30d");
    expect(query().get("offset")).toBe("20");
    expect(query().get("end_at")).toBe("2026-03-01T00:00:00Z");
  });
});
