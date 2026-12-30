/** Print insights group each subject's findings and act on one finding at a time. */
import "@testing-library/jest-dom/vitest";
import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { PrintInsights } from "@/components/print-insights";
import { careKeys } from "@/features/printers/queries";
import type { Locale } from "@/lib/locale";
import type { ComparisonInsight, DurationInsight, OperationalInsight } from "@/lib/api/insights";
import { queryClient } from "@/lib/query-client";
import { aFleetCare } from "@/test-support/factories";
import { givePlotsRoom } from "@/test-support/plots";
import { json, memberSession, renderApp, type RouteTable } from "@/test-support/render";

const OPENED = "2026-03-01T00:00:00Z";
const OBSERVED = "2026-03-30T00:00:00Z";
const DURATION = "GET /api/v1/analytics/insights/duration";
const CATALOG = "GET /api/v1/analytics/insights?";
const SERIES = "GET /api/v1/analytics/metrics/";
const NO_DAYS = { from: OBSERVED, to: OBSERVED, rows: [] };

function rate(numerator: number, denominator: number, ci95: [number, number] = [0, 1]) {
  return { numerator, denominator, value: numerator / denominator, ci95 };
}

function drift(override: Partial<DurationInsight> = {}): DurationInsight {
  return {
    id: 21,
    printer_id: 3,
    printer_name: "Voron",
    filament_profile_id: 5,
    filament_profile_name: "PLA Basic",
    spool_filament_id: 17,
    slicer_name: "OrcaSlicer",
    direction: "slower",
    opened_at: OPENED,
    observed_from: "2026-02-01T00:00:00Z",
    observed_through: OBSERVED,
    duration_factor: 1.25,
    q_value: 0.001,
    cohort: rate(35, 40),
    reference: rate(5, 40),
    helpful: null,
    applied_factor: null,
    ...override,
  };
}

function comparison(override: Partial<ComparisonInsight> = {}): ComparisonInsight {
  return {
    id: 11,
    printer_id: 3,
    printer_name: "Voron",
    model_id: null,
    model_name: null,
    opened_at: OPENED,
    observed_through: OBSERVED,
    helpful: null,
    action: "open_printer",
    kind: "printer_degradation",
    label: "PLA",
    maintenance_window_id: null,
    observed_from: "2026-02-01T00:00:00Z",
    cohort: rate(6, 20, [0.15, 0.5]),
    reference: rate(2, 40, [0.01, 0.17]),
    q_value: 0.001,
    metric: "success_rate",
    ...override,
  };
}

function operational(
  evidence: OperationalInsight["evidence"],
  override: Partial<OperationalInsight> = {},
): OperationalInsight {
  return {
    id: 12,
    printer_id: 3,
    printer_name: "Voron",
    model_id: null,
    model_name: null,
    opened_at: OPENED,
    observed_through: OBSERVED,
    helpful: null,
    action: null,
    evidence,
    ...override,
  };
}

function insightRequests(requests: () => { url: string }[]) {
  return requests()
    .map(({ url }) => url)
    .filter((url) => url.startsWith("/api/v1/analytics/insights"));
}

function renderCatalog(
  findings: (ComparisonInsight | OperationalInsight)[],
  routes: RouteTable = {},
  at?: string,
  locale?: Locale,
) {
  return renderApp(<PrintInsights standalone />, {
    ...(at && { at }),
    locale,
    auth: memberSession(),
    routes: {
      [CATALOG]: json(findings),
      [SERIES]: json(NO_DAYS),
      ...routes,
    },
  });
}

async function openActions(subject: string) {
  await userEvent.click(await screen.findByRole("button", { name: `Actions for ${subject}` }));
  return screen.findByRole("menu", { name: `Actions for ${subject}` });
}

describe("PrintInsights", () => {
  beforeEach(givePlotsRoom);
  afterEach(() => vi.restoreAllMocks());

  it("stays hidden on a page without findings", async () => {
    const { requests } = renderApp(<PrintInsights printerId={3} />, {
      routes: { [DURATION]: json([]), [CATALOG]: json([]) },
    });

    await waitFor(() => expect(insightRequests(requests)).toHaveLength(2));
    expect(screen.queryByRole("heading", { name: "Print insights" })).toBeNull();
  });

  it("says when a standalone view has no active insights", async () => {
    renderCatalog([]);

    expect(await screen.findByText("No active insights.")).toBeVisible();
  });

  it("asks members only for catalog findings", async () => {
    const { requests } = renderCatalog([]);

    await screen.findByText("No active insights.");
    expect(insightRequests(requests)).toEqual(["/api/v1/analytics/insights?"]);
  });

  it("offers a retry when insights cannot load", async () => {
    const { route } = renderCatalog([], {
      [CATALOG]: json({ detail: "engine_unavailable" }, 503),
    });
    expect(await screen.findByText("Could not load insights.")).toBeVisible();
    route({ [CATALOG]: json([]) });

    await userEvent.click(screen.getByRole("button", { name: "Retry" }));

    expect(await screen.findByText("No active insights.")).toBeVisible();
  });

  it("shows one printer's failing settings as one panel", async () => {
    renderCatalog([
      comparison({
        id: 1,
        kind: "segment_failure",
        label: "Supports · false",
        cohort: rate(27, 120),
      }),
      comparison({ id: 2, kind: "segment_failure", label: "Infill · 15.0", cohort: rate(13, 80) }),
      comparison({
        id: 3,
        kind: "segment_failure",
        label: "Material · PLA",
        cohort: rate(16, 104),
      }),
    ]);

    const panel = within(await screen.findByRole("region", { name: "Voron" }));
    expect(panel.getByText(/It happens with 3 different settings/)).toBeVisible();
    // The broadest setting speaks for the printer against its peers.
    expect(
      panel.getByText("Fails 4.5 times as often as comparable printers (Supports · Off)"),
    ).toBeVisible();
    expect(panel.getAllByRole("button", { pressed: false }).map((row) => row.textContent)).toEqual([
      "At 15% infill",
      "With PLA",
    ]);
    expect(panel.getByRole("button", { pressed: true })).toHaveTextContent("Without supports");
    expect(panel.getByRole("link", { name: "View print history" })).toHaveAttribute(
      "href",
      "/printers/3?tab=jobs",
    );
  });

  it.each([
    { locale: "en", headline: "Fails 6 times as often as the rest of the fleet" },
    {
      locale: "es",
      headline: "La tasa de fallos es 6 veces la de las demás impresoras de la flota",
    },
    {
      locale: "de",
      headline: "Die Fehldruckquote ist 6-mal so hoch wie im Rest der Druckerflotte",
    },
    { locale: "zh-CN", headline: "与打印机群中的其他打印机相比，打印失败率为其 6 倍" },
  ] satisfies { locale: Locale; headline: string }[])(
    "uses the fleet reference in the $locale headline",
    async ({ locale, headline }) => {
      renderCatalog([comparison({ kind: "printer_failure" })], {}, undefined, locale);

      expect(await screen.findByText(headline)).toBeVisible();
    },
  );

  it("uses the German comparison phrase when the reference has zero failures", async () => {
    renderCatalog(
      [comparison({ kind: "model_failure", label: "model", reference: rate(0, 40) })],
      {},
      undefined,
      "de",
    );

    expect(
      await screen.findByText("Die Fehldruckquote ist höher als bei anderen Modellen"),
    ).toBeVisible();
  });

  it("compares each finding with its reference", async () => {
    renderCatalog([comparison()]);

    const row = await screen.findByRole("row", { name: /^Failed prints/ });
    expect(
      within(row)
        .getAllByRole("cell")
        .slice(0, 4)
        .map((cell) => cell.textContent),
    ).toEqual(["30% 6 of 20", "5% 2 of 40", "", "6 times"]);
  });

  it("files every finding under what it is compared with", async () => {
    renderCatalog([
      comparison({ id: 1, kind: "printer_failure" }),
      comparison({ id: 2, kind: "segment_failure", label: "Layer height · 0.2" }),
      comparison({ id: 3 }),
      comparison({ id: 4, kind: "filament_waste", metric: "failed_waste", label: "" }),
      comparison({ id: 5, kind: "maintenance_drift", label: "Belts" }),
      comparison({ id: 6, kind: "temperature_failure", label: "ABS · chamber <30 °C" }),
      comparison({ id: 7, kind: "thermal_instability", metric: "thermal_deviation", label: "" }),
      comparison({
        id: 8,
        kind: "filament_drift",
        metric: "filament_accuracy",
        label: "PLA · above",
      }),
    ]);

    const table = await screen.findByRole("table");
    const sections = within(table)
      .getAllByRole("rowgroup")
      .map((section) => ({
        heads: within(section)
          .getAllByRole("columnheader")
          .map((head) => head.textContent),
        rows: within(section)
          .getAllByRole("button", { name: /^(?!Actions)/ })
          .map((row) => row.textContent),
      }));
    expect(sections).toEqual([
      {
        heads: ["Against other printers", "This printer", "Other printers"],
        rows: ["All prints", "At 0.2 mm layers", "PLA uses more than estimated"],
      },
      {
        heads: ["Against itself", "Last 30 days", "The 30 days before"],
        rows: ["Failed prints", "Prints that waste filament"],
      },
      {
        heads: ["Since its last maintenance", "After 300 print hours", "Before 300 print hours"],
        rows: ["Belts"],
      },
      {
        heads: ["By temperature", "When that happens", "The rest of its prints"],
        rows: ["ABS with the chamber below 30 °C"],
      },
      {
        heads: ["Just before the print ends", "Failed prints", "Completed prints"],
        rows: ["Unsteady nozzle temperature"],
      },
    ]);
  });

  it.each([
    ["printer_degradation", "None before"],
    ["printer_failure", "None elsewhere"],
  ] as const)("says there was nothing to compare with for %s", async (kind, words) => {
    renderCatalog([comparison({ kind, reference: rate(0, 40) })]);

    expect(await screen.findByRole("cell", { name: words })).toBeVisible();
  });

  it("opens the failed prints of the printer from the verdict", async () => {
    renderCatalog([comparison({ kind: "printer_failure" })]);

    expect(await screen.findByRole("link", { name: "See its failed prints" })).toHaveAttribute(
      "href",
      "/statistics?tab=printer-history&printer=3&state=failed",
    );
  });

  it("counts the printers to check beside the findings", async () => {
    renderCatalog([
      comparison({ id: 1 }),
      comparison({ id: 2, kind: "printer_failure" }),
      comparison({ id: 3, printer_id: 4, printer_name: "Ender" }),
    ]);

    expect(
      await screen.findByRole("heading", { name: "2 printers to check · 3 findings" }),
    ).toBeVisible();
  });

  it("links a model's repeated failures to the model", async () => {
    renderCatalog([
      comparison({
        kind: "model_failure",
        model_id: 8,
        model_name: "Benchy",
        label: "printer",
        action: "open_model",
      }),
    ]);

    expect(await screen.findByRole("rowheader", { name: /Model · Benchy/ })).toBeVisible();
    expect(screen.getByRole("link", { name: "View model" })).toHaveAttribute(
      "href",
      "/models/8?tab=history",
    );
  });

  it("describes an idle printer with waiting jobs", async () => {
    renderCatalog([
      operational(
        { kind: "fleet_imbalance", queued: 4, observed_idle_seconds: 30 },
        { action: "open_routing" },
      ),
    ]);

    expect(await screen.findByText("Idle for 30 seconds with 4 jobs waiting.")).toBeVisible();
    expect(screen.getByRole("link", { name: "Review the queue" })).toHaveAttribute(
      "href",
      "/printers?tab=queue",
    );
  });

  it("files a spool short of the grams its queue needs under the fleet", async () => {
    renderCatalog([
      operational(
        {
          kind: "spool_shortage",
          spool_id: 7,
          queued: 2,
          required_grams: 120,
          remaining_grams: 90.5,
        },
        { printer_id: null, printer_name: null, action: "open_spool" },
      ),
    ]);

    const fleet = within(await screen.findByRole("region", { name: "Fleet" }));
    expect(
      fleet.getByText("Spool #7 has 90.5 g left. Its queued prints need 120 g."),
    ).toBeVisible();
    expect(fleet.getByRole("link", { name: "View spool inventory" })).toHaveAttribute(
      "href",
      "/settings?section=spoolman",
    );
  });

  it("draws the days of the finding that heads the printer, then of the one pressed", async () => {
    const day = (numerator: number) =>
      json({
        from: "2026-03-28T00:00:00Z",
        to: "2026-03-30T00:00:00Z",
        rows: [
          {
            keys: { bucket: "2026-03-28" },
            n: 4,
            values: { observation: { numerator, denominator: 4, n: 4 } },
          },
        ],
      });
    const { requests } = renderCatalog(
      [
        comparison({ id: 11, kind: "printer_failure" }),
        comparison({ id: 12, kind: "segment_failure", label: "Material · PLA" }),
      ],
      { [SERIES]: day(1) },
    );
    expect(
      await screen.findByRole("application", { name: "All prints, day by day" }),
    ).toBeVisible();

    await userEvent.click(screen.getByRole("button", { name: "With PLA" }));

    expect(await screen.findByRole("application", { name: "With PLA, day by day" })).toBeVisible();
    expect(requests().map(({ url }) => url)).toEqual(
      expect.arrayContaining(
        [11, 12].map(
          (id) =>
            `/api/v1/analytics/metrics/success_rate/series?insight_id=${id}&observed_through=${encodeURIComponent(OBSERVED)}`,
        ),
      ),
    );
  });

  it("states how sure each side of the pressed finding is", async () => {
    renderCatalog([comparison()]);

    const days = within(await screen.findByRole("figure", { name: "Failed prints, day by day" }));
    expect(days.getByText("Last 30 days: 30%, 95% CI 15%–50%")).toBeVisible();
    expect(days.getByText("The 30 days before: 5%, 95% CI 1%–17%")).toBeVisible();
  });

  it("says so when a finding has no daily record", async () => {
    renderCatalog([comparison()]);

    expect(await screen.findByText("This finding has no daily record.")).toBeVisible();
  });

  it("offers a retry when the days cannot load", async () => {
    const { route } = renderCatalog([comparison()], { [SERIES]: json({ detail: "busy" }, 503) });
    expect(await screen.findByText("Could not load its days.")).toBeVisible();
    route({ [SERIES]: json(NO_DAYS) });

    await userEvent.click(screen.getByRole("button", { name: "Retry" }));

    expect(await screen.findByText("This finding has no daily record.")).toBeVisible();
  });

  it("records feedback for the open episode", async () => {
    const { requestsWithMethod } = renderCatalog([comparison()], {
      "PUT /api/v1/analytics/insights/11/feedback": json(null, 204),
    });

    const menu = await openActions("Failed prints");
    await userEvent.click(within(menu).getByRole("menuitemcheckbox", { name: "Not helpful" }));

    await waitFor(() =>
      expect(requestsWithMethod("PUT").map(({ body }) => JSON.parse(body))).toEqual([
        { opened_at: OPENED, action: "rate", helpful: false },
      ]),
    );
  });

  it("shows why feedback was not saved", async () => {
    renderCatalog([comparison()], {
      "PUT /api/v1/analytics/insights/11/feedback": json({ detail: "insight_changed" }, 409),
    });

    const menu = await openActions("Failed prints");
    await userEvent.click(within(menu).getByRole("menuitem", { name: "Dismiss" }));

    expect(await screen.findByRole("alert")).toBeVisible();
  });

  it("schedules maintenance for the observed episode", async () => {
    const { requestsWithMethod } = renderCatalog(
      [comparison({ kind: "maintenance_drift", label: "Belts", action: "create_maintenance" })],
      { "PUT /api/v1/analytics/insights/11/maintenance": json({ id: 4, printer_id: 3 }) },
    );

    queryClient.setQueryData(careKeys.overview, aFleetCare());

    const menu = await openActions("Belts");
    await userEvent.click(within(menu).getByRole("menuitem", { name: "Schedule maintenance" }));
    await userEvent.click(await screen.findByRole("button", { name: "Schedule window" }));

    await waitFor(() => expect(requestsWithMethod("PUT")).toHaveLength(1));
    const [{ body }] = requestsWithMethod("PUT");
    const sent = JSON.parse(body);
    expect(sent).toMatchObject({ observed_through: OBSERVED, confirmed: true });
    expect(Date.parse(sent.ends_at)).toBeGreaterThan(Date.parse(sent.starts_at));
    await waitFor(() =>
      expect(screen.queryByRole("button", { name: "Schedule window" })).toBeNull(),
    );
    expect(queryClient.getQueryState(careKeys.overview)?.isInvalidated).toBe(true);
  });

  it("keeps the schedule action off once a window exists", async () => {
    renderCatalog([
      comparison({
        kind: "maintenance_drift",
        label: "Belts",
        action: "create_maintenance",
        maintenance_window_id: 4,
      }),
    ]);

    const menu = await openActions("Belts");
    expect(within(menu).getByRole("menuitem", { name: "Maintenance scheduled" })).toBeDisabled();
    await userEvent.keyboard("{Escape}");
    expect(screen.queryByRole("button", { name: "Schedule maintenance" })).toBeNull();
  });

  it("schedules maintenance from the verdict", async () => {
    const { requestsWithMethod } = renderCatalog(
      [
        comparison({ id: 10, kind: "printer_failure" }),
        comparison({ kind: "maintenance_drift", label: "Belts", action: "create_maintenance" }),
      ],
      { "PUT /api/v1/analytics/insights/11/maintenance": json({ id: 4, printer_id: 3 }) },
    );

    await userEvent.click(await screen.findByRole("button", { name: "Schedule maintenance" }));
    await userEvent.click(await screen.findByRole("button", { name: "Schedule window" }));

    await waitFor(() => expect(requestsWithMethod("PUT")).toHaveLength(1));
  });

  it("explains a slower printer cohort", async () => {
    renderApp(<PrintInsights printerId={3} />, {
      routes: { [DURATION]: json([drift()]), [CATALOG]: json([]), [SERIES]: json(NO_DAYS) },
    });

    const row = await screen.findByRole("row", { name: /PLA Basic takes longer/ });
    expect(row).toHaveTextContent("Median duration: 1.25× the slicer estimate · OrcaSlicer");
  });

  it("names a faster cohort", async () => {
    renderApp(<PrintInsights printerId={3} />, {
      routes: {
        [DURATION]: json([drift({ direction: "faster", duration_factor: 0.8 })]),
        [CATALOG]: json([]),
        [SERIES]: json(NO_DAYS),
      },
    });

    expect(await screen.findByText("PLA Basic finishes sooner than estimated")).toBeVisible();
  });

  it("applies the confirmed correction for the observed window", async () => {
    const { requestsWithMethod } = renderApp(<PrintInsights printerId={3} />, {
      routes: {
        [DURATION]: json([drift()]),
        [CATALOG]: json([]),
        [SERIES]: json(NO_DAYS),
        "PUT /api/v1/analytics/insights/duration/21/correction": json({
          factor: 1.25,
          observed_through: OBSERVED,
          finding_id: 21,
        }),
      },
    });

    const menu = await openActions("PLA Basic takes longer than estimated");
    await userEvent.click(
      within(menu).getByRole("menuitem", { name: "Apply estimate correction" }),
    );
    await userEvent.click(await screen.findByRole("button", { name: "Apply correction" }));

    await waitFor(() =>
      expect(requestsWithMethod("PUT").map(({ body }) => JSON.parse(body))).toEqual([
        { observed_through: OBSERVED, confirmed: true },
      ]),
    );
  });

  it("shows why a correction was refused", async () => {
    renderApp(<PrintInsights printerId={3} />, {
      routes: {
        [DURATION]: json([drift()]),
        [CATALOG]: json([]),
        [SERIES]: json(NO_DAYS),
        "PUT /api/v1/analytics/insights/duration/21/correction": json(
          { detail: "insight_changed" },
          409,
        ),
      },
    });

    const menu = await openActions("PLA Basic takes longer than estimated");
    await userEvent.click(
      within(menu).getByRole("menuitem", { name: "Apply estimate correction" }),
    );
    await userEvent.click(await screen.findByRole("button", { name: "Apply correction" }));

    expect(await screen.findByRole("alert")).toBeVisible();
  });

  it("marks a correction that is already applied", async () => {
    renderApp(<PrintInsights printerId={3} />, {
      routes: {
        [DURATION]: json([drift({ applied_factor: 1.25 })]),
        [CATALOG]: json([]),
        [SERIES]: json(NO_DAYS),
      },
    });

    const menu = await openActions("PLA Basic takes longer than estimated");
    expect(within(menu).getByRole("menuitem", { name: "Correction applied" })).toBeDisabled();
  });

  it("lists the printer standing out most first", async () => {
    renderCatalog([
      comparison({ id: 1, printer_id: 3, printer_name: "Voron", cohort: rate(6, 40) }),
      comparison({ id: 2, printer_id: 4, printer_name: "Ender", cohort: rate(18, 40) }),
    ]);

    const list = within(await screen.findByRole("list", { name: "Needs attention" }));
    expect(list.getAllByRole("button").map((button) => button.textContent)).toEqual([
      expect.stringContaining("Ender"),
      expect.stringContaining("Voron"),
    ]);
    expect(await screen.findByRole("region", { name: "Ender" })).toBeVisible();
  });

  it("shows the findings of the printer chosen from the list", async () => {
    const user = userEvent.setup();
    renderCatalog([
      comparison({ id: 1, printer_id: 3, printer_name: "Voron", cohort: rate(6, 40) }),
      comparison({ id: 2, printer_id: 4, printer_name: "Ender", cohort: rate(18, 40) }),
    ]);

    await user.click(await screen.findByRole("button", { name: /Voron/ }));

    expect(await screen.findByRole("region", { name: "Voron" })).toBeVisible();
    expect(screen.queryByRole("region", { name: "Ender" })).toBeNull();
    expect(screen.getByRole("button", { name: /Voron/ })).toHaveAttribute("aria-current", "true");
  });

  it("opens the printer named in the address", async () => {
    renderCatalog(
      [
        comparison({ id: 1, printer_id: 3, printer_name: "Voron", cohort: rate(6, 40) }),
        comparison({ id: 2, printer_id: 4, printer_name: "Ender", cohort: rate(18, 40) }),
      ],
      {},
      "/statistics?tab=insights&insight=printer:3",
    );

    expect(await screen.findByRole("region", { name: "Voron" })).toBeVisible();
  });

  it("searches a long list by name", async () => {
    const user = userEvent.setup();
    renderCatalog(
      Array.from({ length: 8 }, (_, index) =>
        comparison({ id: index + 1, printer_id: index + 1, printer_name: `Printer ${index + 1}` }),
      ),
    );

    await user.type(
      await screen.findByRole("searchbox", { name: "Search printers and Models" }),
      "Printer 7",
    );

    const list = within(screen.getByRole("list", { name: "Needs attention" }));
    expect(list.getAllByRole("button").map((button) => button.textContent)).toEqual([
      expect.stringContaining("Printer 7"),
    ]);
  });
});
