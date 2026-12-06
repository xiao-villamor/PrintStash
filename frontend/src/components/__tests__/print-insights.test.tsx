/** Print insights list each audience's findings and confirm duration corrections. */
import "@testing-library/jest-dom/vitest";
import { screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";

import { PrintInsights } from "@/components/print-insights";
import type { DurationInsight } from "@/lib/api/insights";
import { json, memberSession, renderApp } from "@/test-support/render";

const OBSERVED = "2026-03-30T00:00:00Z";
const DURATION = "GET /api/v1/analytics/insights/duration";
const CATALOG = "GET /api/v1/analytics/insights?";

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
    opened_at: "2026-03-01T00:00:00Z",
    observed_from: "2026-02-01T00:00:00Z",
    observed_through: OBSERVED,
    duration_factor: 1.25,
    q_value: 0.001,
    cohort: { numerator: 35, denominator: 40, value: 0.875, ci95: [0.74, 0.95] },
    reference: { numerator: 5, denominator: 40, value: 0.125, ci95: [0.05, 0.26] },
    helpful: null,
    applied_factor: null,
    ...override,
  };
}

function insightRequests(requests: () => { url: string }[]) {
  return requests()
    .map(({ url }) => url)
    .filter((url) => url.startsWith("/api/v1/analytics/insights"));
}

describe("PrintInsights", () => {
  it("stays hidden on a page without findings", async () => {
    const { requests } = renderApp(<PrintInsights printerId={3} />, {
      routes: { [DURATION]: json([]), [CATALOG]: json([]) },
    });

    await waitFor(() => expect(insightRequests(requests)).toHaveLength(2));
    expect(screen.queryByRole("heading", { name: "Print insights" })).toBeNull();
  });

  it("says when a standalone view has no active insights", async () => {
    renderApp(<PrintInsights standalone />, {
      auth: memberSession(),
      routes: { [CATALOG]: json([]) },
    });

    expect(await screen.findByText("No active insights.")).toBeVisible();
  });

  it("asks members only for catalog findings", async () => {
    const { requests } = renderApp(<PrintInsights standalone />, {
      auth: memberSession(),
      routes: { [CATALOG]: json([]) },
    });

    await screen.findByText("No active insights.");
    expect(insightRequests(requests)).toEqual(["/api/v1/analytics/insights?"]);
  });

  it("offers a retry when insights cannot load", async () => {
    const { route } = renderApp(<PrintInsights standalone />, {
      auth: memberSession(),
      routes: { [CATALOG]: json({ detail: "engine_unavailable" }, 503) },
    });
    expect(await screen.findByText("Could not load insights.")).toBeVisible();
    route({ [CATALOG]: json([]) });

    await userEvent.click(screen.getByRole("button", { name: "Retry" }));

    expect(await screen.findByText("No active insights.")).toBeVisible();
  });

  it("explains a slower printer cohort", async () => {
    renderApp(<PrintInsights printerId={3} />, {
      routes: { [DURATION]: json([drift()]), [CATALOG]: json([]) },
    });

    expect(await screen.findByText("Prints take longer than estimated")).toBeVisible();
    expect(screen.getByText("Voron · PLA Basic · OrcaSlicer")).toBeVisible();
    expect(screen.getByText("Median duration: 1.25× the slicer estimate")).toBeVisible();
  });

  it("names a faster cohort", async () => {
    renderApp(<PrintInsights printerId={3} />, {
      routes: {
        [DURATION]: json([drift({ direction: "faster", duration_factor: 0.8 })]),
        [CATALOG]: json([]),
      },
    });

    expect(await screen.findByText("Prints finish sooner than estimated")).toBeVisible();
  });

  it("applies the confirmed correction for the observed window", async () => {
    const { requestsWithMethod } = renderApp(<PrintInsights printerId={3} />, {
      routes: {
        [DURATION]: json([drift()]),
        [CATALOG]: json([]),
        "PUT /api/v1/analytics/insights/duration/21/correction": json({
          factor: 1.25,
          observed_through: OBSERVED,
          finding_id: 21,
        }),
      },
    });

    await userEvent.click(await screen.findByRole("button", { name: "Apply estimate correction" }));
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
        "PUT /api/v1/analytics/insights/duration/21/correction": json(
          { detail: "insight_changed" },
          409,
        ),
      },
    });

    await userEvent.click(await screen.findByRole("button", { name: "Apply estimate correction" }));
    await userEvent.click(await screen.findByRole("button", { name: "Apply correction" }));

    expect(await screen.findByRole("alert")).toBeVisible();
  });

  it("marks a correction that is already applied", async () => {
    renderApp(<PrintInsights printerId={3} />, {
      routes: { [DURATION]: json([drift({ applied_factor: 1.25 })]), [CATALOG]: json([]) },
    });

    expect(await screen.findByRole("button", { name: "Correction applied" })).toBeDisabled();
  });
});
