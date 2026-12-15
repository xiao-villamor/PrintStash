/** Drives the administrative report through its form, receipt dialogs and authenticated ZIP read. */
import { act, fireEvent, screen, waitFor, within } from "@testing-library/react";
import { StrictMode } from "react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { AttemptReceipt } from "@/lib/api/attempt-receipts";
import type {
  AttemptReport,
  AttemptTotals,
  CostReport,
  EnergyTotal,
  ReportTotals,
} from "@/lib/api/cost-reports";
import { retirePrivateSessionScope } from "@/lib/auth-store";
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

function renderCostReportsPanel(options: RenderAppOptions = {}, currency: string | null = "EUR") {
  const app = renderApp(
    <StrictMode>
      <CostReportsPanel currency={currency} />
    </StrictMode>,
    {
      ...options,
      routes: { [`GET ${path}?`]: (url) => json(payload(url)), ...options.routes },
    },
  );
  const user = userEvent.setup();
  return {
    ...app,
    user,
    async ready() {
      return screen.findByRole("button", { name: "Download CSV ZIP" });
    },
    async filter(start: string, through: string, code: string) {
      fireEvent.change(screen.getByLabelText("From"), { target: { value: start } });
      fireEvent.change(screen.getByLabelText("Through (inclusive)"), {
        target: { value: through },
      });
      const field = screen.getByLabelText("Currency code");
      await user.clear(field);
      await user.type(field, code);
      await user.click(screen.getByRole("button", { name: "Apply filters" }));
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

  it("keeps local report days on their original calendar dates across DST", async () => {
    const app = renderCostReportsPanel();
    await app.ready();
    const table = within(screen.getByRole("table", { name: /^Recorded print energy/ }));
    expect(table.getByRole("rowheader", { name: "Mar 8" })).toBeVisible();
    expect(table.getByRole("rowheader", { name: "Mar 10" })).toBeVisible();
  });

  it("rounds summaries while preserving exact daily values", async () => {
    const app = renderCostReportsPanel();
    await app.ready();
    expect(
      within(screen.getByRole("region", { name: "Manufacturing cost" })).getAllByText(
        "8.12 EUR",
      )[0],
    ).toBeVisible();
    expect(
      within(screen.getByRole("region", { name: "Manufacturing cost" })).getAllByText("2.12 EUR"),
    ).toHaveLength(2);
    expect(
      within(screen.getByRole("region", { name: "Deliveries" })).getByText("12.01 EUR"),
    ).toBeVisible();
    expect(
      within(screen.getByRole("region", { name: "Adjustments" })).getByText("-1.01 EUR"),
    ).toBeVisible();
    expect(
      within(screen.getByRole("region", { name: "Period expenses" })).getByText("4.12 EUR"),
    ).toBeVisible();
    expect(
      within(screen.getByRole("table", { name: /^Recorded print energy/ })).getAllByTitle(
        "0.000000000137 kWh",
      ),
    ).toHaveLength(2);
    await app.user.selectOptions(screen.getByLabelText("Indicator"), "attemptCost");
    const table = within(screen.getByRole("table", { name: /^Recorded print cost/ }));
    expect(table.getByRole("cell", { name: "0.00 EUR" })).toBeVisible();
    expect(table.getByRole("cell", { name: "—" })).toBeVisible();
    expect(table.getAllByRole("cell", { name: "1 of 2" })).toHaveLength(2);
    expect(table.getAllByRole("row")).toHaveLength(3);
  });

  it("withholds the average when a receipt has only a subtotal", async () => {
    const app = renderCostReportsPanel();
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

  it("applies the local filter scope", async () => {
    const app = renderCostReportsPanel({}, null);
    expect(app.requests()).toEqual([]);
    await app.filter("2026-03-07", "2026-03-08", "jpy");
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
    ["2026-01-01", "2026-04-04", /93 elapsed days/],
  ])("validates elapsed range from %s to %s", async (start, end, error) => {
    const app = renderCostReportsPanel({}, null);
    await app.filter(start, end, "EUR");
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
    const [read, exported] = app.requests().map(({ url }) => new URL(url, "http://localhost"));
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
    await app.filter("2026-03-07", "2026-03-08", "JPY");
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
    await app.filter("2026-03-07", "2026-03-08", "JPY");
    await app.ready();
    await act(async () => delayed.resolve(json(payload(`${path}?currency=EUR`))));
    expect(signal?.aborted).toBe(true);
    expect(
      within(screen.getByRole("region", { name: "Deliveries" })).getByText("12 JPY"),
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
    expect(screen.queryAllByRole("region", { name: "Deliveries" })).toHaveLength(
      Number(exportLimit),
    );
  });

  it("withholds the report from members", () => {
    const app = renderCostReportsPanel({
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
    expect(screen.queryByRole("region", { name: "Deliveries" })).not.toBeInTheDocument();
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
      routes: {
        [`GET ${path}?`]: (url) => json({ ...payload(url), attempts: [{ ...attempt, ...fields }] }),
      },
    });
    await app.ready();
    await app.user.click(screen.getByText(/^Attempt #3 · Job #12/));

    expect(screen.getByText(message)).toBeVisible();
    expect(screen.queryByText("The receipt has missing cost inputs.")).not.toBeInTheDocument();
    expect(screen.queryByText(fields.missing[0], { exact: false })).not.toBeInTheDocument();
    expect(app.requests()).toHaveLength(1);
  });

  it("preserves material review when the linked receipt is unavailable", async () => {
    const app = renderCostReportsPanel({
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
    await app.user.click(screen.getByText("Receipt #91 at cutoff · Revision 2"));

    expect(
      await screen.findByText("The referenced record or revision is unavailable."),
    ).toBeVisible();
    expect(
      screen.getByText("The G-code revision is unavailable. Review the material cost."),
    ).toBeVisible();
  });

  it("preserves existing report warnings beside material review", async () => {
    const app = renderCostReportsPanel({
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
    await app.user.click(await screen.findByText("Receipt #91 at cutoff · Revision 2"));
    expect(await screen.findByText("9.000001 EUR")).toBeVisible();
    expect(
      screen.getByText("The G-code revision or plate changed. Review the material cost."),
    ).toBeVisible();
    expect(screen.queryByText("99 EUR")).not.toBeInTheDocument();
    expect(app.requests().at(-1)?.url).toBe(historyPath);
  });

  it("shows material review from the current lot attempt receipt", async () => {
    const app = renderCostReportsPanel({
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
    await app.user.click(screen.getByText(/^Lot #20 · Revision 3/));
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
    await app.user.click(screen.getByText(/^Credit · Shipment #4 · Revision 5/));
    await app.user.click(await screen.findByText("Original adjustment revision"));
    expect(await screen.findByText("Reimbursement")).toBeVisible();
  });

  it("opens a frozen lot receipt", async () => {
    const app = renderCostReportsPanel({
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
    expect(screen.getByRole("link", { name: "Open lots workspace" })).toHaveAttribute(
      "href",
      "/statistics?tab=costs&view=lots",
    );
    await app.user.click(screen.getByText(/^Lot #20 · Revision 3/));
    await app.user.click(await screen.findByText("Frozen lot receipt"));
    expect(await screen.findByText("Workshop lot")).toBeVisible();
    expect(screen.getByText("4.061728 EUR")).toBeVisible();
  });

  it("opens an expense period without folding it into deliveries", async () => {
    const app = renderCostReportsPanel({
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
    expect(
      within(screen.getByRole("region", { name: "Deliveries" })).getByText("12.01 EUR"),
    ).toBeVisible();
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
        routes: {
          "GET /api/v1/cost-receipts/91/history?cursor=92": json({ items: [], next_cursor: null }),
        },
      });
      await app.ready();
      await app.user.click(screen.getByText(/^Attempt #3 · Job #12/));
      await app.user.click(await screen.findByText("Receipt #91 at cutoff · Revision 2"));
      expect(await screen.findByText(reportText("missingRevision"))).toBeVisible();
    });

    it("offers a retry when a receipt cannot be read", async () => {
      const app = renderCostReportsPanel({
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

    it("points to each workspace that has nothing to report yet", async () => {
      const app = renderCostReportsPanel({
        routes: { [`GET ${path}?`]: (url) => json({ ...payload(url), totals: quiet }) },
      });
      await app.ready();
      for (const key of ["noLots", "noDelivery", "noExpenses"] as const)
        expect(screen.getByRole("link", { name: reportText(key) })).toBeVisible();
      // Without a price the headline stays unknown instead of reading zero.
      const [headline] = screen.getAllByText(reportText("attemptCost"));
      expect(headline?.parentElement).toHaveTextContent(/^Recorded print cost—/);
      expect(screen.getByText(reportText("restockedUnits"))).toBeVisible();
      expect(screen.getByText(reportText("estimatedEnergy"))).toBeVisible();
      expect(screen.getByText(reportText("manualEnergy"))).toBeVisible();
    });

    it("folds the seller workspaces into one optional row while none is used", async () => {
      const app = renderCostReportsPanel({
        routes: {
          [`GET ${path}?`]: (url) =>
            json({ ...payload(url), totals: { ...quiet, restocked_units: "0" } }),
        },
      });
      await app.ready();
      const row = await screen.findByRole("region", { name: reportText("sellers.title") });
      for (const key of ["noLots", "noDelivery", "noExpenses"] as const)
        expect(within(row).getByRole("link", { name: reportText(key) })).toBeVisible();
      expect(screen.queryByRole("region", { name: reportText("manufacturing") })).toBeNull();
    });

    it("describes one outcome with its own coverage", async () => {
      const app = renderCostReportsPanel();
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
      const app = renderCostReportsPanel();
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
});
