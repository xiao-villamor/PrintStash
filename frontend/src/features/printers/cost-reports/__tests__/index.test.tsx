/** Drives the administrative report through its period picker, drill-ins, receipt dialogs and authenticated ZIP read. */
import { act, screen, waitFor, within } from "@testing-library/react";
import { StrictMode } from "react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { PrinterRead } from "@/types";
import type { AttemptReceipt } from "@/lib/api/attempt-receipts";
import type {
  AttemptReport,
  AttemptTotals,
  CostReport,
  EnergyTotal,
  ReportTotals,
} from "@/lib/api/cost-reports";
import { retirePrivateSessionScope } from "@/lib/auth-store";
import { aPrinter } from "@/test-support/factories";
import { reading } from "@/test-support/readings";
import { json, memberSession, renderApp, type RenderAppOptions } from "@/test-support/render";
import { CostReportsPanel } from "..";
import { reportText } from "../text";

const path = "/api/v1/cost-reports";
const cutoff = "2026-03-15T13:00:00.123456Z";
const finished = "2026-03-08T19:00:00Z";
const coverage = { n: 1, eligible: 2 };
const energy: EnergyTotal = {
  known_kwh: "0.000000000137",
  complete_kwh: null,
  measured_kwh: "0.000000000137",
  estimated_kwh: null,
  manual_kwh: null,
  coverage,
  pending_review: 1,
  by_source: { provider: "0.000000000137" },
};

const attempts: AttemptTotals = {
  energy,
  cost_coverage: coverage,
  counter_coverage: { observed_seconds: "28.1", possible_seconds: "60", attempts: coverage },
  power_coverage: {
    observed_seconds: null,
    possible_seconds: null,
    attempts: { n: 0, eligible: 0 },
  },
  known_cost: "0.000000",
  material_cost: "0.000000",
  material_coverage: { n: 1, eligible: 1 },
};

const ledger = {
  entry_count: 1,
  technical_amount: "4.123456",
  posted_amount: null,
  unknown_entries: 0,
};

const totals: ReportTotals = {
  attempts,
  by_outcome: {
    completed: attempts,
    failed: { ...attempts, known_cost: null },
    cancelled: { ...attempts, known_cost: null },
    unknown: { ...attempts, cost_coverage: { n: 0, eligible: 0 } },
  },
  manufacturing: {
    lot_count: 2,
    produced_units: "3",
    accepted_units: "2",
    rejected_units: "1",
    technical_cost: "8.123456",
    loss_lot_count: 1,
    loss_lot_cost: "2.123456",
    failed_attempt_count: 1,
    failed_attempt_cost: "2.123456",
    energy,
    kwh_per_accepted_unit: null,
    by_category: { material: "8.123456" },
  },
  delivered: {
    shipments: 1,
    units: "2",
    posted_cost: "12.01",
    by_category: { shipping: "5.01", manufacturing: "7.00" },
  },
  adjustments: { ...ledger, technical_amount: null, posted_amount: "-1.01" },
  returned_units: "1",
  restocked_units: "0",
  period_expenses: ledger,
  ledger: { period: ledger },
};

const attempt: AttemptReport = {
  attempt_id: 3,
  historical_job_id: 12,
  job_id: 12,
  receipt_id: 91,
  receipt_version: 2,
  finished_at: finished,
  started_at: null,
  printer_id: null,
  state: "completed",
  receipt_state: "closed",
  currency: "EUR",
  known_cost: "0.000000",
  complete_cost: "0.000000",
  material_cost: "0.000000",
  estimated_cost: false,
  missing: [],
  energy_kwh: "0.000000000137",
  energy_source: "provider",
  energy_estimated: false,
  energy_requires_review: false,
  possible_seconds: "60",
  counter_seconds: "28.1",
  power_seconds: null,
  tariff_version: 3,
};

const receipt: AttemptReceipt = {
  attempt_id: 3,
  receipt_id: 91,
  version: 2,
  previous_id: 90,
  state: "closed",
  currency: "EUR",
  total: "9.000001",
  estimated: false,
  missing: [],
  reason: null,
  breakdown: {},
  lines: [],
  preview_hash: "hash",
  created_at: finished,
  manual: { currency: null, material: null, machine: null, electricity: null },
  energy: {
    source: "provider",
    energy_mwh: 100,
    estimated: false,
    requires_review: false,
    counter_mwh: null,
    power_mwh: null,
    counter_coverage: null,
    power_coverage: null,
    alternatives: {},
    diagnostics: [],
    evidence: {},
    tariff_version: null,
    tariff_currency: null,
    tariff_amount: null,
  },
};

function payload(url: string): CostReport {
  const values = new URL(url, "http://localhost").searchParams;
  return {
    schema_version: 1,
    cut: {
      currency: values.get("currency") ?? "EUR",
      timezone: values.get("timezone") ?? "UTC",
      start: values.get("start") ?? finished,
      end: values.get("end") ?? cutoff,
      as_of: cutoff,
    },
    limits: {
      max_days: 93,
      max_source_rows: 1000,
      max_detail_rows: 10000,
      max_readings: 10000,
      max_export_bytes: 8388608,
    },
    totals,
    days: [
      { ...totals, day: "2026-03-08" },
      { ...totals, day: "2026-03-10", attempts: { ...attempts, known_cost: null } },
    ],
    attempts: [attempt],
    lots: [
      {
        lot_id: 20,
        receipt_version: 3,
        closed_at: finished,
        attempts: [attempt],
        totals: totals.manufacturing,
      },
    ],
    shipments: [
      {
        shipment_id: 4,
        dispatch_version: 4,
        allocation_version: 1,
        issued_version: 1,
        dispatched_at: finished,
        totals: totals.delivered,
        lots: [
          {
            lot_id: 20,
            receipt_version: 3,
            units: "2",
            posted_cost: "12.01",
            by_category: totals.delivered.by_category,
          },
        ],
      },
    ],
    adjustments: [
      {
        shipment_id: 4,
        revision: 5,
        kind: "credit",
        effective_at: cutoff,
        posted_amount: "-1.01",
        returned_units: "0",
        restocked_units: "0",
      },
    ],
    periods: [{ period_id: 8, effective_at: finished, technical_amount: "4.123456" }],
  };
}

type ReportView = "summary" | "prints" | "trends" | "records";

/** The Costs tab on one report view, over the payload's days. */
function reportAt(view: ReportView, search = "from=2026-03-07&through=2026-03-15") {
  return `/statistics?tab=costs&report=${view}&${search}`;
}

function renderCostReportsPanel(
  options: RenderAppOptions & { view?: ReportView } = {},
  currency: string | null = "EUR",
) {
  const { view = "summary", ...rest } = options;
  const app = renderApp(
    <StrictMode>
      <CostReportsPanel currency={currency} />
    </StrictMode>,
    {
      at: reportAt(view),
      ...rest,
      routes: {
        [`GET ${path}?`]: (url) => json(payload(url)),
        ...rest.routes,
      },
    },
  );
  const user = userEvent.setup();
  return {
    ...app,
    user,
    async ready() {
      return screen.findByRole("button", { name: "Download" });
    },
    /** Reads of the report itself, leaving out the lookups its rows make. */
    reads() {
      return app.requests().filter(({ url }) => url.startsWith(`${path}?`));
    },
    /** Sets the currency in the period picker and applies it, keeping the days. */
    async currency(code: string) {
      await user.click(screen.getByRole("button", { expanded: false, name: /–/ }));
      const dialog = within(await screen.findByRole("dialog", { name: "Report period" }));
      const field = dialog.getByLabelText("Currency");
      await user.clear(field);
      await user.type(field, code);
      await user.click(dialog.getByRole("button", { name: "Apply" }));
    },
  };
}

function downloadSink() {
  const names: string[] = [];
  vi.stubGlobal(
    "URL",
    class extends URL {
      static createObjectURL = vi.fn<typeof URL.createObjectURL>().mockReturnValue("blob:report");
      static revokeObjectURL = vi.fn<typeof URL.revokeObjectURL>();
    },
  );
  vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(
    function (this: HTMLAnchorElement) {
      names.push(this.download);
    },
  );
  return names;
}

describe("CostReportsPanel", () => {
  afterEach(() => {
    vi.restoreAllMocks();
    vi.unstubAllGlobals();
  });

  it("reads the report days independently of a later custom Statistics range", async () => {
    const app = renderCostReportsPanel({
      at: reportAt(
        "summary",
        "range=custom&from=2026-04-04&to=2026-04-10&reportFrom=2026-03-07&through=2026-03-15",
      ),
    });
    await app.ready();
    const params = new URL(app.reads()[0].url, "http://localhost").searchParams;
    expect(params.get("start")).toBe(new Date(2026, 2, 7).toISOString());
    expect(params.get("end")).toBe(new Date(2026, 2, 16).toISOString());
  });

  describe("exact window", () => {
    const window = new URLSearchParams({
      reportStart: "2026-12-23T16:40:00.000Z",
      reportEnd: "2026-12-30T16:40:00.000Z",
      reportZone: "Europe/Madrid",
      reportAsOf: "2026-12-30T16:40:01.123456Z",
      reportMetric: "manufacturing",
      currency: "EUR",
    }).toString();

    it("reads the exact period another screen read", async () => {
      const app = renderCostReportsPanel({ at: reportAt("trends", window) }, "USD");
      await app.ready();

      const read = new URL(app.reads()[0].url, "http://localhost").searchParams;
      expect(Object.fromEntries(read)).toEqual({
        currency: "EUR",
        start: "2026-12-23T16:40:00.000Z",
        end: "2026-12-30T16:40:00.000Z",
        timezone: "Europe/Madrid",
        as_of: "2026-12-30T16:40:01.123456Z",
      });
    });

    it("shows the indicator's amount for the whole window", async () => {
      const app = renderCostReportsPanel({ at: reportAt("trends", window) });
      await app.ready();

      expect(screen.getByRole("combobox", { name: "Indicator" })).toHaveValue("manufacturing");
      const series = within(screen.getByRole("region", { name: "Daily trends" }));
      const label = series.getByText("Manufacturing cost", { ignore: "option, caption" });
      expect(series.getAllByText(reading("€8.12"))[0]).toBeVisible();
      expect(label).toBeVisible();
      expect(
        screen.getByRole("button", {
          name: /Dec 23, 2026, 5:40\sPM\s–\sDec 30, 2026, 5:40\sPM/,
        }),
      ).toBeVisible();
    });

    it("reads the same window as it is now when refreshed", async () => {
      const app = renderCostReportsPanel({ at: reportAt("trends", window) });
      await app.ready();

      await app.user.click(screen.getByRole("button", { name: "Refresh report" }));

      await waitFor(() => expect(app.reads()).toHaveLength(2));
      const read = new URL(app.reads()[1].url, "http://localhost").searchParams;
      expect(read.has("as_of")).toBe(false);
      expect(read.get("end")).toBe("2026-12-30T16:40:00.000Z");
    });

    it("gives way to a period picked in the report", async () => {
      const app = renderCostReportsPanel({ at: reportAt("trends", window) });
      await app.ready();

      await app.currency("USD");

      await waitFor(() => expect(app.reads().at(-1)!.url).toContain("currency=USD"));
      const read = new URL(app.reads().at(-1)!.url, "http://localhost").searchParams;
      expect(read.has("as_of")).toBe(false);
      expect(read.get("start")).toBe(new Date(2026, 11, 23).toISOString());
      expect(read.get("currency")).toBe("USD");
    });
  });

  describe("Statistics range", () => {
    it("reports the range Statistics shows", async () => {
      const app = renderCostReportsPanel({
        at: reportAt("summary", "range=custom&from=2026-09-29&to=2026-12-30"),
      });
      await app.ready();

      const read = new URL(app.reads()[0].url, "http://localhost").searchParams;
      expect(read.get("start")).toBe(new Date(2026, 8, 29).toISOString());
      expect(read.get("end")).toBe(new Date(2026, 11, 31).toISOString());
      expect(screen.queryByRole("note")).toBeNull();
    });

    it("explains a range a report cannot cover", async () => {
      const app = renderCostReportsPanel({ at: reportAt("summary", "range=1y") });
      await app.ready();

      const note = within(screen.getByRole("note"));
      expect(note.getByText(/^Last 365 days is longer than the 93 days/)).toBeVisible();
      expect(note.getByRole("link", { name: "Back to Last 365 days" })).toHaveAttribute(
        "href",
        "/statistics?range=1y",
      );
    });
  });

  it.each([
    ["America/Los_Angeles", "2026-09-29", "2026-12-30"],
    ["America/Los_Angeles", "2026-01-01", "2026-04-03"],
    ["UTC", "2026-09-29", "2026-12-30"],
  ])("reads 93 dates in %s from %s", async (zone, start, through) => {
    vi.stubEnv("TZ", zone);
    const app = renderCostReportsPanel({
      at: reportAt("summary", `reportFrom=${start}&through=${through}`),
    });

    expect(await app.ready()).toBeVisible();
    vi.unstubAllEnvs();
  });

  it.each(["material_review", "other_input"])(
    "opens the affected records from a %s setup notice",
    async (code) => {
      const app = renderCostReportsPanel({
        view: "prints",
        routes: {
          [`GET ${path}?`]: (url) =>
            json({
              ...payload(url),
              attempts: [attempt, { ...attempt, attempt_id: 4, missing: [code] }],
            }),
        },
      });
      await app.ready();
      const setup = within(screen.getByRole("region", { name: "Finish setting up cost reports" }));
      await app.user.click(setup.getByRole("button", { name: "Records" }));
      expect(await screen.findByRole("heading", { name: "Records" })).toHaveFocus();
      expect(screen.getByText(/^Attempt #4 ·/)).toBeVisible();
      expect(screen.queryByText(/^Attempt #3 ·/)).toBeNull();
      await app.user.click(screen.getByRole("button", { name: "All prints" }));
      expect(await screen.findByText(/^Attempt #3 ·/)).toBeVisible();
      expect(app.reads()).toHaveLength(1);
    },
  );

  it("keeps local report days on their original calendar dates across DST", async () => {
    const app = renderCostReportsPanel({ view: "trends" });
    await app.ready();
    const table = within(screen.getByRole("table", { name: /^Recorded print energy/ }));
    expect(table.getByRole("rowheader", { name: "Mar 8" })).toBeVisible();
    expect(table.getByRole("rowheader", { name: "Mar 10" })).toBeVisible();
  });

  it("rounds the summary while the trends keep exact daily values", async () => {
    const summary = renderCostReportsPanel();
    await summary.ready();
    const lots = within(screen.getByRole("region", { name: "Closed lots" }));
    expect(lots.getAllByText(reading("€8.12"))[0]).toBeVisible();
    expect(lots.getByText(/Includes €2\.12 from 1 lot/)).toBeVisible();
    summary.unmount();

    const app = renderCostReportsPanel({ view: "trends" });
    await app.ready();
    expect(
      within(screen.getByRole("table", { name: /^Recorded print energy/ })).getAllByTitle(
        "0.000000000137 kWh",
      ),
    ).toHaveLength(2);
    await app.user.selectOptions(screen.getByLabelText("Indicator"), "attemptCost");
    const table = within(screen.getByRole("table", { name: /^Total cost/ }));
    expect(table.getByRole("cell", { name: "€0.00" })).toBeVisible();
    expect(table.getByRole("cell", { name: "—" })).toBeVisible();
    expect(table.getAllByRole("cell", { name: "1 of 2" })).toHaveLength(2);
    expect(table.getAllByRole("row")).toHaveLength(3);
  });

  it("withholds the average when a receipt has only a subtotal", async () => {
    const app = renderCostReportsPanel({ view: "prints" });
    await app.ready();
    expect(screen.getByText("1 of 2 fully priced")).toBeVisible();
    expect(screen.getByText("Available when all prints are priced")).toBeVisible();
    expect(screen.getByRole("link", { name: /Check receipt currency/ })).toHaveAttribute(
      "href",
      "/profiles?tab=printers",
    );
  });

  it("shows a readable energy estimate for the selected outcome", async () => {
    const app = renderCostReportsPanel({
      view: "prints",
      routes: {
        [`GET ${path}?`]: (url) =>
          json({
            ...payload(url),
            totals: {
              ...totals,
              by_outcome: {
                ...totals.by_outcome,
                failed: {
                  ...attempts,
                  energy: {
                    ...energy,
                    known_kwh: "0.000752",
                    estimated_kwh: "0.000752",
                    measured_kwh: null,
                    by_source: { power: "0.000752" },
                  },
                },
              },
            },
          }),
      },
    });
    await app.ready();
    await app.user.selectOptions(screen.getByLabelText("Outcome"), "failed");
    const panel = within(screen.getByRole("region", { name: "Print energy" }));
    // Below a watt-hour rounds to the plug's resolution, never to a written zero.
    expect(panel.getByText("0.001 kWh")).toBeVisible();
    expect(panel.getByText(/28s \/ 1m 0s/)).toBeVisible();
    expect(panel.getByRole("link", { name: /Assign an outlet/ })).toHaveAttribute(
      "href",
      "/printers",
    );
  });

  describe("prints with an unknown outcome", () => {
    async function outcomesWith(count: number) {
      const unknown = {
        ...attempts,
        known_cost: "3.000000",
        cost_coverage: { n: count, eligible: count },
      };
      const app = renderCostReportsPanel({
        view: "prints",
        routes: {
          [`GET ${path}?`]: (url) =>
            json({
              ...payload(url),
              totals: { ...totals, by_outcome: { ...totals.by_outcome, unknown } },
            }),
        },
      });
      await app.ready();
      return within(await screen.findByRole("region", { name: "Print outcomes" }));
    }

    it("lists their cost apart from the failed ones", async () => {
      const outcomes = await outcomesWith(1);
      expect(outcomes.getByRole("row", { name: /^Unknown/ })).toHaveTextContent(/3\.00/);
    });

    it("leaves the row out when there are none", async () => {
      const outcomes = await outcomesWith(0);
      expect(outcomes.queryByRole("row", { name: /^Unknown/ })).toBeNull();
    });
  });

  it("applies the local filter scope", async () => {
    const app = renderCostReportsPanel(
      { at: reportAt("summary", "from=2026-03-07&through=2026-03-08") },
      null,
    );
    expect(screen.getByRole("alert")).toHaveTextContent("currency");
    expect(app.requests()).toEqual([]);
    await app.currency("jpy");
    await app.ready();
    const params = new URL(app.requests()[0].url, "http://localhost").searchParams;
    expect(Object.fromEntries(params)).toEqual({
      currency: "JPY",
      start: new Date(2026, 2, 7).toISOString(),
      end: new Date(2026, 2, 9).toISOString(),
      timezone: Intl.DateTimeFormat().resolvedOptions().timeZone,
    });
  });

  it.each([
    ["2026-03-09", "2026-03-08", /Choose valid dates/],
    ["2026-01-01", "2026-04-04", /start on Jan 2, 2026 or later/],
    ["2026-09-28", "2026-12-30", /start on Sep 29, 2026 or later/],
  ])("explains the unusable range from %s to %s", async (start, end, error) => {
    const app = renderCostReportsPanel({
      at: reportAt("summary", `from=${start}&through=${end}&currency=EUR`),
    });
    expect(screen.getByRole("alert")).toHaveTextContent(error);
    expect(app.requests()).toEqual([]);
  });

  it("exports the displayed cut", async () => {
    const names = downloadSink();
    const app = renderCostReportsPanel({
      routes: {
        [`GET ${path}/export`]: () =>
          new Response("zip", { headers: { "Content-Type": "application/zip" } }),
      },
    });
    await app.user.click(await app.ready());
    await waitFor(() => expect(names).toEqual(["cost-report.zip"]));
    const [read, exported] = app
      .requests()
      .map(({ url }) => new URL(url, "http://localhost"))
      .filter(({ pathname }) => pathname.startsWith(path));
    expect(exported.pathname).toBe(`${path}/export`);
    expect(Object.fromEntries(exported.searchParams)).toEqual({
      ...Object.fromEntries(read.searchParams),
      as_of: cutoff,
    });
  });

  it("aborts a superseded export", async () => {
    const names = downloadSink();
    const delayed = Promise.withResolvers<Response>();
    let signal: AbortSignal | null | undefined;
    const app = renderCostReportsPanel({
      routes: {
        [`GET ${path}/export`]: (_url, init) => {
          signal = init?.signal;
          return delayed.promise;
        },
      },
    });
    await app.user.click(await app.ready());
    await app.currency("JPY");
    await app.ready();
    await act(async () => delayed.resolve(new Response("zip")));
    expect(signal?.aborted).toBe(true);
    expect(names).toEqual([]);
  });

  it("aborts a superseded report read", async () => {
    const delayed = Promise.withResolvers<Response>();
    let signal: AbortSignal | null | undefined;
    const app = renderCostReportsPanel({
      routes: {
        [`GET ${path}?`]: (url, init) => {
          if (url.includes("currency=EUR")) {
            signal = init?.signal;
            return delayed.promise;
          }
          return json(payload(url));
        },
      },
    });
    expect(screen.getByRole("status")).toHaveTextContent("Loading");
    await app.currency("JPY");
    await app.ready();
    await act(async () => delayed.resolve(json(payload(`${path}?currency=EUR`))));
    expect(signal?.aborted).toBe(true);
    expect(
      within(screen.getByRole("region", { name: "Closed lots" })).getAllByText(reading("¥8"))[0],
    ).toBeVisible();
  });

  it.each([
    ["cost_report_source_limit", 1000, "1,000 source records", false],
    ["cost_report_detail_limit", 10000, "10,000 detail records", false],
    ["cost_report_reading_limit", 10000, "10,000 meter readings", true],
    ["cost_report_export_bytes", 8388608, "8,388,608 bytes", true],
  ])("handles capacity limit %s", async (detail, limit, message, exportLimit) => {
    const error = () => json({ detail, capacity: { limit } }, 413);
    const app = renderCostReportsPanel({
      routes: {
        [`GET ${path}${exportLimit ? "/export" : "?"}`]: error,
      },
    });
    if (exportLimit) await app.user.click(await app.ready());
    expect(await screen.findByRole("alert")).toHaveTextContent(message);
    expect(screen.getByRole("alert")).toHaveTextContent("Shorten the date range");
    // The period stays at hand to shorten it.
    expect(screen.getByRole("button", { expanded: false, name: /–/ })).toBeVisible();
    expect(screen.queryAllByRole("region", { name: "Closed lots" })).toHaveLength(
      Number(exportLimit),
    );
  });

  it("withholds the report from members", () => {
    const app = renderCostReportsPanel({
      view: "records",
      auth: memberSession(),
      routes: {
        [`GET ${path}?`]: (url) =>
          json({ ...payload(url), attempts: [{ ...attempt, missing: ["material_review"] }] }),
      },
    });
    expect(screen.getByRole("alert")).toHaveTextContent("Administrator access is required");
    expect(screen.queryByText(/^Attempt #3 · Job #12/)).not.toBeInTheDocument();
    expect(app.requests()).toEqual([]);
  });

  it.each([401, 403])("purges denied reads after HTTP %s", async (status) => {
    const app = renderCostReportsPanel();
    await app.ready();
    app.route({ [`GET ${path}?`]: () => json({ detail: "access_revoked" }, status) });
    await app.user.click(screen.getByRole("button", { name: "Refresh report" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Administrator access is required");
    expect(screen.queryByRole("region", { name: "Closed lots" })).not.toBeInTheDocument();
    expect(app.client.getQueriesData({ queryKey: ["cost-reports"] })).toEqual([]);
  });

  it("purges the report when export is denied", async () => {
    const app = renderCostReportsPanel({
      routes: { [`GET ${path}/export`]: () => json({ detail: "forbidden" }, 403) },
    });
    await app.user.click(await app.ready());
    expect(await screen.findByRole("alert")).toHaveTextContent("Administrator access is required");
    expect(app.client.getQueriesData({ queryKey: ["cost-reports"] })).toEqual([]);
  });

  it("discards late ZIP bytes when the session retires", async () => {
    const names = downloadSink();
    const delayed = Promise.withResolvers<Response>();
    let signal: AbortSignal | null | undefined;
    const app = renderCostReportsPanel({
      routes: {
        [`GET ${path}/export`]: (_url, init) => {
          signal = init?.signal;
          return delayed.promise;
        },
      },
    });
    await app.user.click(await app.ready());
    act(() => retirePrivateSessionScope());
    await act(async () => delayed.resolve(new Response("zip")));
    expect(signal?.aborted).toBe(true);
    expect(names).toEqual([]);
  });

  it.each([
    {
      label: "a linked attempt",
      fields: { missing: ["material_source_changed"] },
      message: "The G-code revision or plate changed. Review the material cost.",
    },
    {
      label: "a purged print job",
      fields: { job_id: null, missing: ["material_source_unavailable"] },
      message: "The G-code revision is unavailable. Review the material cost.",
    },
    {
      label: "an attempt without a linked receipt",
      fields: { receipt_id: null, receipt_version: null, missing: ["material_review"] },
      message:
        "The material cost cannot be calculated automatically. Review the quantity, rate, and currency.",
    },
  ])("explains material review for $label", async ({ fields, message }) => {
    const app = renderCostReportsPanel({
      view: "records",
      routes: {
        [`GET ${path}?`]: (url) => json({ ...payload(url), attempts: [{ ...attempt, ...fields }] }),
      },
    });
    await app.ready();
    await app.user.click(screen.getByText(/^Attempt #3 · Job #12/));

    expect(screen.getByText(message)).toBeVisible();
    expect(screen.queryByText("The receipt has missing cost inputs.")).not.toBeInTheDocument();
    expect(screen.queryByText(fields.missing[0], { exact: false })).not.toBeInTheDocument();
    expect(app.reads()).toHaveLength(1);
    expect(app.requests()).toHaveLength(1);
  });

  it("preserves material review when the linked receipt is unavailable", async () => {
    const app = renderCostReportsPanel({
      view: "records",
      routes: {
        [`GET ${path}?`]: (url) =>
          json({
            ...payload(url),
            attempts: [{ ...attempt, job_id: null, missing: ["material_source_unavailable"] }],
          }),
        "GET /api/v1/cost-receipts/91/history?cursor=92": () =>
          json({ items: [], next_cursor: null }),
      },
    });
    await app.ready();
    await app.user.click(screen.getByText(/^Attempt #3 · Job #12/));
    await app.user.click(screen.getByText(reportText("receiptAtCut")));

    expect(await screen.findByText(reportText("missingRevision"))).toBeVisible();
    expect(
      screen.getByText("The G-code revision is unavailable. Review the material cost."),
    ).toBeVisible();
  });

  it("preserves existing report warnings beside material review", async () => {
    const app = renderCostReportsPanel({
      view: "records",
      routes: {
        [`GET ${path}?`]: (url) =>
          json({
            ...payload(url),
            attempts: [
              {
                ...attempt,
                missing: ["energy_review", "material_review"],
                energy_requires_review: true,
                energy_estimated: true,
                estimated_cost: true,
              },
            ],
          }),
      },
    });
    await app.ready();
    await app.user.click(screen.getByText(/^Attempt #3 · Job #12/));

    expect(screen.getByText("The receipt has missing cost inputs.")).toBeVisible();
    expect(screen.getByText("Energy evidence needs review.")).toBeVisible();
    expect(screen.getByText("Estimated energy", { selector: "p" })).toBeVisible();
    expect(screen.getByText("Includes estimated costs.", { selector: "p" })).toBeVisible();
  });

  it.each([
    { label: "no missing inputs", missing: [] },
    { label: "an existing missing input", missing: ["electricity"] },
  ])("omits material review with $label", async ({ missing }) => {
    const app = renderCostReportsPanel({
      view: "records",
      routes: {
        [`GET ${path}?`]: (url) => json({ ...payload(url), attempts: [{ ...attempt, missing }] }),
      },
    });
    await app.ready();
    await app.user.click(screen.getByText(/^Attempt #3 · Job #12/));

    expect(
      screen.queryByText(/review the material cost|calculated automatically/i),
    ).not.toBeInTheDocument();
  });

  it("opens the referenced historical revision", async () => {
    const historyPath = "/api/v1/cost-receipts/91/history?cursor=92";
    const app = renderCostReportsPanel({
      view: "records",
      routes: {
        [`GET ${historyPath}`]: () =>
          json({
            items: [
              { ...receipt, version: 3, receipt_id: 92, total: "99" },
              { ...receipt, missing: ["material_source_changed"] },
            ],
            next_cursor: null,
          }),
      },
    });
    await app.ready();
    await app.user.click(screen.getByText(/^Attempt #3 · Job #12/));
    await app.user.click(await screen.findByText(reportText("receiptAtCut")));
    expect(await screen.findByTitle("€9.000001")).toHaveTextContent("€9.00");
    expect(
      screen.getByText("The G-code revision or plate changed. Review the material cost."),
    ).toBeVisible();
    expect(screen.queryByText("€99")).not.toBeInTheDocument();
    expect(app.requests().at(-1)?.url).toBe(historyPath);
  });

  it("shows material review from the current lot attempt receipt", async () => {
    const app = renderCostReportsPanel({
      view: "records",
      routes: {
        [`GET ${path}?`]: (url) => {
          const report = payload(url);
          const { attempt_id, job_id, historical_job_id, receipt_id, receipt_version } = attempt;
          return json({
            ...report,
            lots: [
              {
                ...report.lots[0],
                attempts: [{ attempt_id, job_id, historical_job_id, receipt_id, receipt_version }],
              },
            ],
          });
        },
        "GET /api/v1/production-attempts/3/cost": () =>
          json({ ...receipt, missing: ["material_review"] }),
      },
    });
    await app.ready();
    await app.user.selectOptions(screen.getByLabelText("Record type"), "lots");
    await app.user.click(screen.getByText(/^Lot #20 · /));
    await app.user.click(screen.getByText("Frozen attempt references"));
    await app.user.click(screen.getByText(/^Attempt #3 · Job #12/));
    await app.user.click(screen.getByText("Current attempt receipt"));

    expect(
      await screen.findByText(
        "The material cost cannot be calculated automatically. Review the quantity, rate, and currency.",
      ),
    ).toBeVisible();
  });

  it("opens the original shipment revision from an adjustment", async () => {
    const app = renderCostReportsPanel({
      view: "records",
      routes: {
        "GET /api/v1/shipments/4/history?cursor=4": () =>
          json({
            items: [
              {
                id: 4,
                version: 5,
                reference: "Workshop dispatch",
                receipt: null,
                change: { operation: "credit", reason: "Reimbursement" },
              },
            ],
            next_cursor: null,
          }),
      },
    });
    await app.ready();
    await app.user.selectOptions(screen.getByLabelText("Record type"), "adjustments");
    expect(screen.getByRole("link", { name: "Open shipments workspace" })).toHaveAttribute(
      "href",
      "/statistics?tab=costs&view=shipments",
    );
    await app.user.click(screen.getByText(/^Credit · Shipment #4 · /));
    await app.user.click(await screen.findByText(reportText("adjustmentReceipt")));
    expect(await screen.findByText("Reimbursement")).toBeVisible();
  });

  it("opens a frozen lot receipt", async () => {
    const app = renderCostReportsPanel({
      view: "records",
      routes: {
        "GET /api/v1/cost-lots/20": () =>
          json({
            receipt: {
              version: 2,
              reference: "Workshop lot",
              currency: "EUR",
              total: "8.123456",
              posted_minor_units: "812",
              cost_per_unit: "4.061728",
              lot_lines: [],
              piece_lines: [],
            },
          }),
      },
    });
    await app.ready();
    await app.user.selectOptions(screen.getByLabelText("Record type"), "lots");
    expect(screen.getByRole("link", { name: reportText("openLots") })).toHaveAttribute(
      "href",
      "/statistics?tab=costs&view=lots",
    );
    await app.user.click(screen.getByText(/^Lot #20 · /));
    await app.user.click(await screen.findByText("Frozen lot receipt"));
    expect(await screen.findByText("Workshop lot")).toBeVisible();
    expect(screen.getByTitle("€4.061728")).toHaveTextContent("€4.06");
  });

  it("opens an expense period without folding it into deliveries", async () => {
    const app = renderCostReportsPanel({
      view: "records",
      routes: {
        "GET /api/v1/expense-periods/8": () =>
          json({
            reference: "Rent for March",
            currency: "EUR",
            starts_at: finished,
            ends_at: cutoff,
            total: "4.123456",
            lines: [],
          }),
      },
    });
    await app.ready();
    await app.user.selectOptions(screen.getByLabelText("Record type"), "periods");
    await app.user.click(screen.getByText(/^Expense period #8/));
    expect(await screen.findByText("Rent for March")).toBeVisible();
    // The period stays its own reconciliation row instead of joining a delivery.
    const reconcile = within(screen.getByRole("region", { name: "Reconcile costs" }));
    expect(reconcile.getByRole("rowheader", { name: "Period" })).toBeVisible();
    expect(reconcile.queryByRole("rowheader", { name: /Deliver|Shipment/ })).toBeNull();
  });

  it("recovers from an unavailable read to a confirmed empty report", async () => {
    const app = renderCostReportsPanel({
      routes: { [`GET ${path}?`]: () => json({ detail: "unavailable" }, 503) },
    });
    expect(await screen.findByRole("alert")).toHaveTextContent("Could not load the cost report");
    app.route({
      [`GET ${path}?`]: (url) =>
        json({
          ...payload(url),
          days: [],
          attempts: [],
          lots: [],
          shipments: [],
          adjustments: [],
          periods: [],
        }),
    });
    await app.user.click(screen.getByRole("button", { name: "Retry" }));
    expect(
      await screen.findByText("No report records for these dates and currency."),
    ).toBeVisible();
  });

  describe("references", () => {
    const current = "GET /api/v1/production-attempts/3/cost";

    it("pages through more attempts than one list shows", async () => {
      const many = Array.from({ length: 30 }, (_, index) => ({
        ...attempt,
        attempt_id: index + 1,
        job_id: null,
      }));
      const app = renderCostReportsPanel({
        view: "records",
        routes: { [`GET ${path}?`]: (url) => json({ ...payload(url), attempts: many }) },
      });
      await app.ready();
      expect(
        screen.getByText(reportText("referencePage", { first: 1, last: 25, count: 30 })),
      ).toBeVisible();
      await app.user.click(screen.getByRole("button", { name: reportText("next") }));
      expect(
        screen.getByText(reportText("referencePage", { first: 26, last: 30, count: 30 })),
      ).toBeVisible();
      await app.user.click(screen.getByRole("button", { name: reportText("previous") }));
      expect(screen.getByText(/^Attempt #1 · Job #12/)).toBeVisible();
    });

    it("explains an attempt cut without a receipt or resolved inputs", async () => {
      const open = {
        ...attempt,
        receipt_id: null,
        receipt_version: null,
        currency: null,
        energy_source: null,
        energy_estimated: true,
        energy_requires_review: true,
        estimated_cost: true,
        missing: ["outcome"],
      };
      const app = renderCostReportsPanel({
        view: "records",
        routes: { [`GET ${path}?`]: (url) => json({ ...payload(url), attempts: [open] }) },
      });
      await app.ready();
      await app.user.click(screen.getByText(/^Attempt #3 · Job #12/));
      const dialog = await screen.findByRole("dialog");
      for (const key of [
        "noReceiptAtCut",
        "energyNeedsReview",
        "estimatedEnergy",
        "estimatedReceipt",
        "missingInputs",
        "noEnergy",
      ] as const)
        expect(within(dialog).getByText(reportText(key))).toBeVisible();
    });

    it("shows a current receipt whose machine cost includes electricity", async () => {
      const app = renderCostReportsPanel({
        view: "records",
        routes: {
          [current]: json({
            ...receipt,
            currency: null,
            estimated: true,
            reason: "Meter replaced",
            breakdown: {
              combined_machine: true,
              machine: "3",
              lines: [
                { kind: "fixed", category: "labor", label: "Polish", amount: "1", total: "1" },
              ],
            },
            energy: { ...receipt.energy, source: null, energy_mwh: null },
          }),
        },
      });
      await app.ready();
      await app.user.click(screen.getByText(/^Attempt #3 · Job #12/));
      await app.user.click(await screen.findByText(reportText("currentReceipt")));
      expect(await screen.findByText(reportText("combined_machine"))).toBeVisible();
      expect(screen.queryByText(reportText("electricity"))).toBeNull();
      expect(screen.getByText("Polish")).toBeVisible();
      expect(screen.getByText("Meter replaced")).toBeVisible();
      expect(screen.getAllByText(reportText("estimatedReceipt")).length).toBeGreaterThan(0);
    });

    it("reports a historical revision the history no longer holds", async () => {
      const app = renderCostReportsPanel({
        view: "records",
        routes: {
          "GET /api/v1/cost-receipts/91/history?cursor=92": json({ items: [], next_cursor: null }),
        },
      });
      await app.ready();
      await app.user.click(screen.getByText(/^Attempt #3 · Job #12/));
      await app.user.click(await screen.findByText(reportText("receiptAtCut")));
      expect(await screen.findByText(reportText("missingRevision"))).toBeVisible();
    });

    it("explains a deleted print that left no receipt", async () => {
      const gone = { ...attempt, job_id: null, receipt_id: null, receipt_version: null };
      const app = renderCostReportsPanel({
        view: "records",
        routes: { [`GET ${path}?`]: (url) => json({ ...payload(url), attempts: [gone] }) },
      });
      await app.ready();
      await app.user.click(screen.getByText(/^Attempt #3 · Job #12/));
      expect(await screen.findByText(reportText("receiptGone"))).toBeVisible();
      expect(screen.queryByText(reportText("currentReceipt"))).toBeNull();
    });

    it("opens the saved receipt of a deleted print as read-only", async () => {
      const app = renderCostReportsPanel({
        view: "records",
        routes: {
          [`GET ${path}?`]: (url) =>
            json({ ...payload(url), attempts: [{ ...attempt, job_id: null }] }),
          [current]: json(receipt),
        },
      });
      await app.ready();
      await app.user.click(screen.getByText(/^Attempt #3 · Job #12/));
      expect(await screen.findByText(reportText("receiptKept"))).toBeVisible();
      await app.user.click(screen.getByText(reportText("currentReceipt")));
      expect(await screen.findByText("€9.00")).toBeVisible();
    });

    it("does not call a print of a closed lot deleted", async () => {
      const app = renderCostReportsPanel({
        view: "records",
        routes: {
          [`GET ${path}?`]: (url) =>
            json({
              ...payload(url),
              attempts: [],
              lots: payload(url).lots.map((lot) => ({
                ...lot,
                attempts: [
                  {
                    attempt_id: 3,
                    historical_job_id: 12,
                    job_id: null,
                    receipt_id: 91,
                    receipt_version: 2,
                  },
                ],
              })),
            }),
        },
      });
      await app.ready();
      await app.user.selectOptions(screen.getByLabelText("Record type"), "lots");
      await app.user.click(screen.getByText(/^Lot #20 · /));
      await app.user.click(screen.getByText("Frozen attempt references"));
      await app.user.click(await screen.findByText(/^Attempt #3 · Job #12/));
      expect(await screen.findByText(reportText("currentReceipt"))).toBeVisible();
      expect(screen.queryByText(reportText("receiptKept"))).toBeNull();
    });

    it("explains a receipt that is no longer there", async () => {
      const app = renderCostReportsPanel({
        view: "records",
        routes: { [current]: json({ detail: "production_attempt_not_found" }, 404) },
      });
      await app.ready();
      await app.user.click(screen.getByText(/^Attempt #3 · Job #12/));
      await app.user.click(await screen.findByText(reportText("currentReceipt")));
      expect(await screen.findByText(reportText("receiptGone"))).toBeVisible();
      expect(screen.queryByRole("button", { name: "Retry" })).toBeNull();
    });

    it("offers a retry when a receipt cannot be read", async () => {
      const app = renderCostReportsPanel({
        view: "records",
        routes: { [current]: json({ detail: "unavailable" }, 503) },
      });
      await app.ready();
      await app.user.click(screen.getByText(/^Attempt #3 · Job #12/));
      await app.user.click(await screen.findByText(reportText("currentReceipt")));
      expect(await screen.findByRole("button", { name: "Retry" })).toBeVisible();
    });
  });

  describe("summary", () => {
    const empty = { ...ledger, entry_count: 0 };
    const unpriced: AttemptTotals = {
      ...attempts,
      known_cost: null,
      energy: {
        ...energy,
        known_kwh: null,
        measured_kwh: null,
        estimated_kwh: "0.5",
        manual_kwh: "0.25",
        pending_review: 0,
        by_source: {},
      },
      counter_coverage: { observed_seconds: null, possible_seconds: "0", attempts: coverage },
    };
    const quiet: ReportTotals = {
      ...totals,
      attempts: unpriced,
      manufacturing: { ...totals.manufacturing, lot_count: 0 },
      delivered: { ...totals.delivered, shipments: 0 },
      adjustments: empty,
      returned_units: "0",
      restocked_units: "2",
      period_expenses: empty,
    };

    it("offers a way out of a period where no lot closed", async () => {
      const app = renderCostReportsPanel({
        routes: { [`GET ${path}?`]: (url) => json({ ...payload(url), totals: quiet }) },
      });
      await app.ready();
      expect(screen.getByText(reportText("noLotsClosed", { currency: "EUR" }))).toBeVisible();
      expect(screen.getAllByRole("link", { name: reportText("openLots") })[0]).toBeVisible();
      expect(screen.queryByText(reportText("closedCost"))).toBeNull();
    });

    it("keeps the unpriced print cost unknown in the prints view", async () => {
      const app = renderCostReportsPanel({
        view: "prints",
        routes: { [`GET ${path}?`]: (url) => json({ ...payload(url), totals: quiet }) },
      });
      await app.ready();
      // Without a price the headline stays unknown instead of reading zero.
      const [headline] = screen.getAllByText(reportText("attemptCost"));
      expect(headline?.parentElement).toHaveTextContent(/^Total cost—/);
      expect(screen.getByText(reportText("estimatedEnergy"))).toBeVisible();
      expect(screen.getByText(reportText("manualEnergy"))).toBeVisible();
    });

    describe("filament cost", () => {
      const figure = async () =>
        (await screen.findByText("Filament cost")).parentElement ?? document.body;
      function renderCompleted(completed: Partial<AttemptTotals>, search?: string) {
        const app = renderCostReportsPanel({
          at: reportAt("prints", search),
          routes: {
            [`GET ${path}?`]: (url) =>
              json({
                ...payload(url),
                totals: {
                  ...totals,
                  by_outcome: { ...totals.by_outcome, completed: { ...attempts, ...completed } },
                },
              }),
          },
        });
        return app.ready().then(() => app);
      }

      it("shows the filament that the report's own completed prints recorded", async () => {
        const app = await renderCompleted({
          material_cost: "607.163000",
          material_coverage: { n: 3, eligible: 5 },
        });
        expect(await figure()).toHaveTextContent(
          /^Filament cost€607\.163 of 5 completed with a filament cost$/,
        );
        expect(app.requests().some(({ url }) => url.includes("stats/prints"))).toBe(false);
      });

      it("keeps a free roll as zero", async () => {
        await renderCompleted({
          material_cost: "0.000000",
          material_coverage: { n: 1, eligible: 1 },
        });
        expect(await figure()).toHaveTextContent(/^Filament cost€0\.001 of 1/);
      });

      it("leaves an unrecorded cost blank", async () => {
        await renderCompleted({
          material_cost: null,
          material_coverage: { n: 0, eligible: 2 },
        });
        expect(await figure()).toHaveTextContent(/^Filament cost—0 of 2/);
      });

      it("reads in the report's currency", async () => {
        await renderCompleted(
          { material_cost: "120", material_coverage: { n: 1, eligible: 1 } },
          "from=2026-03-07&through=2026-03-15&currency=JPY",
        );
        expect(await figure()).toHaveTextContent(/^Filament cost¥120/);
      });
    });

    describe("results by printer", () => {
      const ran = (id: number, printer: number | null, state: AttemptReport["state"]) => ({
        ...attempt,
        attempt_id: id,
        printer_id: printer,
        state,
      });
      async function renderScopes(printers: PrinterRead[]) {
        const app = renderCostReportsPanel({
          view: "prints",
          routes: {
            [`GET ${path}?`]: (url) =>
              json({
                ...payload(url),
                attempts: [ran(1, 7, "completed"), ran(2, 7, "failed"), ran(3, 8, "completed")],
              }),
            "GET /api/v1/printers": json(printers),
          },
        });
        await app.ready();
      }

      it("separates the prints of removed printers", async () => {
        await renderScopes([aPrinter({ id: 8 })]);
        const table = await screen.findByRole("table", { name: "Results by printer" });
        const rows = within(table)
          .getAllByRole("row")
          .slice(1)
          .map((row) => row.textContent);
        expect(rows).toEqual(["Printers in use100", "Removed printers110"]);
      });

      it("stays out when every printer is still in use", async () => {
        await renderScopes([aPrinter({ id: 7 }), aPrinter({ id: 8 })]);
        await screen.findAllByText("Total cost");
        expect(screen.queryByRole("table", { name: "Results by printer" })).toBeNull();
      });
    });

    it("describes one outcome with its own coverage", async () => {
      const app = renderCostReportsPanel({ view: "prints" });
      await app.ready();
      await app.user.selectOptions(
        screen.getByRole("combobox", { name: reportText("outcome") }),
        "failed",
      );
      expect(screen.getByRole("combobox", { name: reportText("outcome") })).toHaveValue("failed");
      expect(screen.getByRole("link", { name: reportText("powerHelp") })).toBeVisible();
    });
  });

  describe("daily series", () => {
    async function indicator(metric: Parameters<typeof reportText>[0]) {
      const app = renderCostReportsPanel({ view: "trends" });
      await app.ready();
      await app.user.selectOptions(
        screen.getByRole("combobox", { name: reportText("indicator") }),
        metric,
      );
      return screen.getByText(new RegExp(`^${reportText(metric)}`), { selector: "caption" });
    }

    it("shows a unitless count without a coverage column", async () => {
      const caption = await indicator("deliveredUnits");
      expect(caption).toHaveTextContent(
        `${reportText("deliveredUnits")} · ${reportText("dispatchClock")}`,
      );
      const table = within(caption.closest("table") ?? document.body);
      expect(table.queryByRole("columnheader", { name: reportText("coverage") })).toBeNull();
    });

    it("names the report currency for a cost", async () => {
      const caption = await indicator("attemptCost");
      expect(caption).toHaveTextContent(`${reportText("attemptCost")} (EUR)`);
      const table = within(caption.closest("table") ?? document.body);
      expect(table.getByRole("columnheader", { name: reportText("coverage") })).toBeVisible();
    });
  });

  describe("closed lots", () => {
    const lot = (
      id: number,
      over: Partial<ReportTotals["manufacturing"]> = {},
    ): CostReport["lots"][number] => ({
      lot_id: id,
      receipt_version: 1,
      closed_at: finished,
      attempts: [],
      totals: { ...totals.manufacturing, ...over },
    });
    const live = (id: number, reference: string, available: number | null) =>
      json({ id, reference, available_units: available });

    function overview(report: Partial<CostReport>, routes: RenderAppOptions["routes"] = {}) {
      return renderCostReportsPanel({
        routes: { [`GET ${path}?`]: (url) => json({ ...payload(url), ...report }), ...routes },
      });
    }
    const manufacturing = (over: Partial<ReportTotals["manufacturing"]>): Partial<CostReport> => ({
      totals: { ...totals, manufacturing: { ...totals.manufacturing, ...over } },
    });
    const row = (name: RegExp) => screen.findByRole("row", { name });

    it("ranks the lots by cost with their price per accepted piece", async () => {
      overview(
        {
          lots: [
            lot(20, { technical_cost: "3", accepted_units: "2" }),
            lot(21, { technical_cost: "8", accepted_units: "4" }),
            lot(22, { technical_cost: null }),
          ],
        },
        {
          "GET /api/v1/cost-lots/20": live(20, "Hooks", 1),
          "GET /api/v1/cost-lots/21": live(21, "Brackets", 5),
          "GET /api/v1/cost-lots/22": live(22, "Clips", 0),
        },
      );

      expect(await row(/^Brackets €8\.00 €2\.00 5 pieces$/)).toBeVisible();
      expect(screen.getAllByRole("rowheader").map((header) => header.textContent)).toEqual([
        "Brackets",
        "Hooks",
        "Clips",
      ]);
      expect(await row(/^Clips/)).toHaveTextContent("This lot's cost is missing.");
      expect(screen.getByText("Available to ship now").parentElement).toHaveTextContent("6 pieces");
    });

    it("opens a lot without losing the report it came from", async () => {
      overview({ lots: [lot(20)] }, { "GET /api/v1/cost-lots/20": live(20, "Hooks", 1) });

      const link = await screen.findByRole("link", { name: "Hooks" });
      const params = new URL(link.getAttribute("href")!, "http://localhost").searchParams;
      expect(params.get("view")).toBe("lots");
      expect(params.get("lot")).toBe("20");
      expect(params.get("through")).toBe("2026-03-15");
    });

    it("keeps availability unknown until every lot answers", async () => {
      const app = overview(
        { lots: [lot(20), lot(21)] },
        {
          "GET /api/v1/cost-lots/20": live(20, "Hooks", 1),
          "GET /api/v1/cost-lots/21": json({ detail: "unavailable" }, 503),
        },
      );

      expect(
        await screen.findByText("Availability is missing for one or more lots."),
      ).toBeVisible();
      expect(await row(/^Lot name unavailable/)).toHaveTextContent(
        "This lot's availability is missing.",
      );

      app.route({ "GET /api/v1/cost-lots/21": live(21, "Brackets", 4) });
      await app.user.click(screen.getByRole("button", { name: "Retry" }));

      expect(await screen.findByText("From these lots only")).toBeVisible();
      expect(screen.getByText("Available to ship now").parentElement).toHaveTextContent("5 pieces");
    });

    it("prices no piece of a lot that lost them all", async () => {
      overview(
        {
          ...manufacturing({
            accepted_units: "0",
            loss_lot_count: 1,
            loss_lot_cost: "2.5",
          }),
          lots: [lot(20, { accepted_units: "0", technical_cost: "2.5" })],
        },
        { "GET /api/v1/cost-lots/20": live(20, "Failed batch", 0) },
      );

      expect(await row(/^Failed batch/)).toHaveTextContent("Failed batchLoss€2.50None accepted");
      expect(screen.getByText("No pieces were accepted in these lots.")).toBeVisible();
      expect(screen.getByText("Includes €2.50 from 1 lot with no accepted pieces.")).toBeVisible();
    });

    it("states what the period's cost is missing", async () => {
      overview(
        {
          ...manufacturing({ technical_cost: null, loss_lot_count: 2, loss_lot_cost: null }),
          lots: [lot(20, { technical_cost: null })],
        },
        { "GET /api/v1/cost-lots/20": live(20, "Hooks", null) },
      );

      expect(await screen.findByText("The report has no cost for these lots.")).toBeVisible();
      expect(screen.getByText("The total cost is missing.")).toBeVisible();
      expect(screen.getByText("2 lots had no accepted pieces.")).toBeVisible();
    });

    it("breaks the cost down with an unknown category as other costs", async () => {
      overview(
        {
          ...manufacturing({ by_category: { material: "2", future_category: "6" } }),
          lots: [lot(20)],
        },
        { "GET /api/v1/cost-lots/20": live(20, "Hooks", 1) },
      );

      const breakdown = await screen.findByRole("list", { name: "Cost breakdown" });
      expect(
        within(breakdown)
          .getAllByRole("listitem")
          .map((item) => item.textContent),
      ).toEqual([
        expect.stringMatching(/Other costs.*€6\.00/),
        expect.stringMatching(/Material.*€2\.00/),
      ]);
    });
  });

  describe("period picker", () => {
    async function openPicker(search?: string) {
      const app = renderCostReportsPanel({ at: reportAt("summary", search) });
      await app.ready();
      await app.user.click(screen.getByRole("button", { expanded: false, name: /–/ }));
      return { ...app, picker: within(screen.getByRole("dialog", { name: "Report period" })) };
    }
    const lastCut = (app: { reads: () => { url: string }[] }) => {
      const params = new URL(app.reads().at(-1)!.url, "http://localhost").searchParams;
      return [params.get("start"), params.get("end")];
    };

    it("applies a range picked in the calendar in either order", async () => {
      const { picker, user, ...app } = await openPicker("from=2026-03-07&through=2026-03-15");
      const before = app.reads().length;

      await user.click(picker.getByRole("button", { name: "Friday, March 20, 2026" }));
      expect(picker.getByText("Now pick the last day")).toBeVisible();
      expect(picker.getByRole("button", { name: "Apply" })).toBeDisabled();
      await user.click(picker.getByRole("button", { name: "Tuesday, February 10, 2026" }));
      expect(app.reads()).toHaveLength(before);
      await user.click(picker.getByRole("button", { name: "Apply" }));

      await waitFor(() =>
        expect(lastCut(app)).toEqual([
          new Date(2026, 1, 10).toISOString(),
          new Date(2026, 2, 21).toISOString(),
        ]),
      );
    });

    it("applies a ready-made period", async () => {
      const { picker, user, ...app } = await openPicker();
      const today = new Date();

      await user.click(picker.getByRole("button", { name: "Last month" }));
      expect(picker.getByRole("button", { name: "Last month", pressed: true })).toBeVisible();
      await user.click(picker.getByRole("button", { name: "Apply" }));

      await waitFor(() =>
        expect(lastCut(app)).toEqual([
          new Date(today.getFullYear(), today.getMonth() - 1, 1).toISOString(),
          new Date(today.getFullYear(), today.getMonth(), 1).toISOString(),
        ]),
      );
    });

    it("explains a currency it cannot use without reading the report again", async () => {
      const { picker, user, ...app } = await openPicker();
      const before = app.reads().length;

      const currency = picker.getByRole("textbox", { name: "Currency" });
      await user.clear(currency);
      await user.type(currency, "E1");
      await user.click(picker.getByRole("button", { name: "Apply" }));

      expect(currency).toBeInvalid();
      expect(currency).toHaveAccessibleDescription(reportText("invalidCurrency"));
      expect(app.reads()).toHaveLength(before);
    });

    it("forgets an abandoned pick", async () => {
      const { picker, user } = await openPicker("from=2026-03-07&through=2026-03-15");

      await user.click(picker.getByRole("button", { name: "Last month" }));
      await user.click(picker.getByRole("button", { name: "Cancel" }));
      await user.click(screen.getByRole("button", { expanded: false, name: /–/ }));

      const reopened = within(screen.getByRole("dialog", { name: "Report period" }));
      expect(reopened.getByText("Mar 7, 2026 – Mar 15, 2026")).toBeVisible();
      expect(
        reopened
          .getAllByRole("button", { pressed: true })
          .map((day) => day.getAttribute("aria-label"))
          .slice(0, 1),
      ).toEqual(["Saturday, March 7, 2026"]);
    });
  });
});
