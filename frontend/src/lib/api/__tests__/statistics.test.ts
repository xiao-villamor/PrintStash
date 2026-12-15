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
  vi.unstubAllGlobals();
});

describe("getPrintStatistics", () => {
  it("asks for the window the caller chose", async () => {
    respondWith({ total_cost: 0 });

    await getPrintStatistics({ period: "90d" });

    expectRequest("/api/v1/models/stats/prints?period=90d");
  });

  it("sends explicit bounds in place of a period", async () => {
    respondWith({ total_cost: 0 });

    await getPrintStatistics({ from: "2026-11-01T00:00:00.000Z", to: "2026-12-01T00:00:00.000Z" });

    expect(query().has("period")).toBe(false);
    expect(query().get("from")).toBe("2026-11-01T00:00:00.000Z");
    expect(query().get("to")).toBe("2026-12-01T00:00:00.000Z");
  });
});

describe("getPrinterPrintHistory", () => {
  it("names a bounded range's end as the history's end", async () => {
    respondWith({ end_at: "", totals: {}, revisions: [], has_more: false });

    await getPrinterPrintHistory(3, {
      window: { from: "2026-03-05T00:00:00.000Z", to: "2026-03-08T00:00:00.000Z" },
      offset: 0,
    });

    expect(new URL(lastCall().url, "http://localhost").pathname).toBe(
      "/api/v1/models/stats/prints/printers/3",
    );
    expect(query().get("from")).toBe("2026-03-05T00:00:00.000Z");
    expect(query().get("end_at")).toBe("2026-03-08T00:00:00.000Z");
    expect(query().has("to")).toBe(false);
  });

  it("keeps the first page's end for the pages after it", async () => {
    respondWith({ end_at: "", totals: {}, revisions: [], has_more: false });

    await getPrinterPrintHistory(3, {
      window: { period: "30d" },
      offset: 20,
      endAt: "2026-03-01T00:00:00Z",
    });

    expect(query().get("period")).toBe("30d");
    expect(query().get("offset")).toBe("20");
    expect(query().get("end_at")).toBe("2026-03-01T00:00:00Z");
  });
});
