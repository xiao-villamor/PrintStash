/** Catalog insight cards explain their evidence and send feedback for one episode. */
import "@testing-library/jest-dom/vitest";
import { screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";

import { CatalogInsightCard } from "@/components/catalog-insight-card";
import type { ComparisonInsight, OperationalInsight } from "@/lib/api/insights";
import { json, renderApp } from "@/test-support/render";

const OPENED = "2026-03-01T00:00:00Z";
const OBSERVED = "2026-03-30T00:00:00Z";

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
    cohort: { numerator: 6, denominator: 20, value: 0.3, ci95: [0.15, 0.5] },
    reference: { numerator: 2, denominator: 40, value: 0.05, ci95: [0.01, 0.17] },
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

const SERIES = "GET /api/v1/analytics/metrics/";

describe("CatalogInsightCard", () => {
  it("compares the cohort with its reference", () => {
    renderApp(<CatalogInsightCard finding={comparison()} />);

    expect(screen.getByText("Voron · PLA")).toBeVisible();
    expect(screen.getByText("Last 30 days")).toBeVisible();
    expect(screen.getByText("Previous 30 days")).toBeVisible();
    expect(screen.getByText("30% (6/20)")).toBeVisible();
    expect(screen.getByRole("link", { name: "View print history" })).toHaveAttribute(
      "href",
      "/printers/3?tab=jobs",
    );
  });

  it("omits the label of a model failure from its context", () => {
    renderApp(
      <CatalogInsightCard
        finding={comparison({
          kind: "model_failure",
          model_id: 8,
          model_name: "Benchy",
          label: "model-8",
          action: "open_model",
        })}
      />,
    );

    expect(screen.getByText("Voron · Benchy")).toBeVisible();
    expect(screen.getByRole("link", { name: "View model" })).toHaveAttribute(
      "href",
      "/models/8?tab=history",
    );
  });

  it("describes an idle printer with waiting jobs", () => {
    renderApp(
      <CatalogInsightCard
        finding={operational(
          { kind: "fleet_imbalance", queued: 4, observed_idle_seconds: 30 },
          { action: "open_routing" },
        )}
      />,
    );

    expect(screen.getByText("Idle for 30 seconds with 4 jobs waiting.")).toBeVisible();
    expect(screen.getByRole("link", { name: "Review the queue" })).toHaveAttribute(
      "href",
      "/printers?tab=queue",
    );
  });

  it("describes a spool short of the grams its queue needs", () => {
    renderApp(
      <CatalogInsightCard
        finding={operational(
          {
            kind: "spool_shortage",
            spool_id: 7,
            queued: 2,
            required_grams: 120,
            remaining_grams: 90.5,
          },
          { printer_id: null, printer_name: null, action: "open_spool" },
        )}
      />,
    );

    expect(
      screen.getByText("Spool #7 has 90.5 g left. Its queued prints need 120 g."),
    ).toBeVisible();
    expect(screen.getByRole("link", { name: "View spool inventory" })).toHaveAttribute(
      "href",
      "/settings?section=spoolman",
    );
  });

  it("opens the evidence series on request", async () => {
    const { requests } = renderApp(<CatalogInsightCard finding={comparison()} />, {
      routes: {
        [SERIES]: json({
          from: "2026-03-28T00:00:00Z",
          to: "2026-03-30T00:00:00Z",
          rows: [
            {
              keys: { bucket: "2026-03-28" },
              n: 4,
              values: { observation: { numerator: 1, denominator: 4, n: 4 } },
            },
          ],
        }),
      },
    });
    expect(requests()).toEqual([]);

    await userEvent.click(screen.getByRole("button", { name: "Related time series" }));

    expect(
      await screen.findByRole("figure", { name: "Share of matching prints by day (UTC)" }),
    ).toBeVisible();
    expect(requests().map(({ url }) => url)).toEqual([
      `/api/v1/analytics/metrics/success_rate/series?insight_id=11&observed_through=${encodeURIComponent(OBSERVED)}`,
    ]);
  });

  it.each([
    ["fleet_imbalance", "printer_utilization"],
    ["spool_shortage", "spool_consumption"],
  ] as const)("reads the %s evidence from %s", async (kind, metric) => {
    const evidence =
      kind === "fleet_imbalance"
        ? ({ kind, queued: 1, observed_idle_seconds: 30 } as const)
        : ({ kind, spool_id: 7, queued: 1, required_grams: 2, remaining_grams: 1 } as const);
    const { requests } = renderApp(<CatalogInsightCard finding={operational(evidence)} />, {
      routes: { [SERIES]: json({ from: OBSERVED, to: OBSERVED, rows: [] }) },
    });

    await userEvent.click(screen.getByRole("button", { name: "Observed at evaluation" }));

    expect(await screen.findByText("No series is available.")).toBeVisible();
    expect(requests()[0]?.url).toContain(`/metrics/${metric}/series`);
  });

  it("records feedback for the open episode", async () => {
    const { requestsWithMethod } = renderApp(<CatalogInsightCard finding={comparison()} />, {
      routes: { "PUT /api/v1/analytics/insights/11/feedback": json(null, 204) },
    });

    await userEvent.click(screen.getByRole("button", { name: "Not helpful" }));

    await waitFor(() =>
      expect(requestsWithMethod("PUT").map(({ body }) => JSON.parse(body))).toEqual([
        { opened_at: OPENED, action: "rate", helpful: false },
      ]),
    );
  });

  it("shows why feedback was not saved", async () => {
    renderApp(<CatalogInsightCard finding={comparison()} />, {
      routes: {
        "PUT /api/v1/analytics/insights/11/feedback": json({ detail: "insight_changed" }, 409),
      },
    });

    await userEvent.click(screen.getByRole("button", { name: "Dismiss" }));

    expect(await screen.findByRole("alert")).toBeVisible();
  });

  it("schedules maintenance for the observed episode", async () => {
    const { requestsWithMethod } = renderApp(
      <CatalogInsightCard
        finding={comparison({ kind: "maintenance_drift", action: "create_maintenance" })}
      />,
      {
        routes: { "PUT /api/v1/analytics/insights/11/maintenance": json({ id: 4, printer_id: 3 }) },
      },
    );

    await userEvent.click(screen.getByRole("button", { name: "Schedule maintenance" }));
    await userEvent.click(await screen.findByRole("button", { name: "Schedule window" }));

    await waitFor(() => expect(requestsWithMethod("PUT")).toHaveLength(1));
    const [{ body }] = requestsWithMethod("PUT");
    const sent = JSON.parse(body);
    expect(sent).toMatchObject({ observed_through: OBSERVED, confirmed: true });
    expect(Date.parse(sent.ends_at)).toBeGreaterThan(Date.parse(sent.starts_at));
    await waitFor(() =>
      expect(screen.queryByRole("button", { name: "Schedule window" })).toBeNull(),
    );
  });

  it("keeps the schedule action off once a window exists", () => {
    renderApp(
      <CatalogInsightCard
        finding={comparison({
          kind: "maintenance_drift",
          action: "create_maintenance",
          maintenance_window_id: 4,
        })}
      />,
    );

    expect(screen.getByRole("button", { name: "Maintenance scheduled" })).toBeDisabled();
  });
});
