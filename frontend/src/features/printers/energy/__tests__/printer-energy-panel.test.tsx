/**
 * The printer requests only the projection authorized for its current viewer,
 * and an outlet change refreshes the fleet cards that show its draw.
 */
import { act, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";
import { adminSession, json, memberSession, renderApp } from "@/test-support/render";
import { queryKeys } from "@/lib/query-client";
import { PrinterEnergyPanel } from "../printer-energy-panel";
import type { BindingRead, MeterRead } from "@/lib/api/energy";

const path = "/api/v1/printers/3/energy";
const meter: MeterRead = {
  health: "delayed",
  last_success: null,
  next_due: null,
  error_code: null,
  truncated: false,
  points: [],
};

describe("printer energy", () => {
  it("does not query energy without printer view access", () => {
    const app = renderApp(<PrinterEnergyPanel printerId={3} canView={false} />, {
      auth: memberSession(),
    });
    expect(app.requests()).toEqual([]);
  });

  it("limits viewers to the printer meter projection", async () => {
    const app = renderApp(<PrinterEnergyPanel printerId={3} canView />, {
      auth: memberSession(),
      routes: { [`GET ${path}?`]: () => json(meter) },
    });
    expect(await screen.findByText("Delayed")).toBeVisible();
    expect(screen.queryByRole("button", { name: "Assign outlet" })).not.toBeInTheDocument();
    expect(app.requestsWithMethod("GET")).toEqual([
      { method: "GET", url: `${path}?limit=500&hours=24`, body: "" },
    ]);
  });

  it("hides previous meter data on a permission refusal", async () => {
    const app = renderApp(<PrinterEnergyPanel printerId={3} canView />, {
      auth: memberSession(),
      routes: { [`GET ${path}?`]: () => json(meter) },
    });
    expect(await screen.findByText("Delayed")).toBeVisible();
    app.route({ [`GET ${path}?`]: () => json({ detail: "forbidden" }, 403) });
    await act(() => app.client.invalidateQueries({ queryKey: ["energy"] }));
    expect(await screen.findByRole("alert")).toHaveTextContent("You don’t have access");
    expect(screen.queryByText("Delayed")).not.toBeInTheDocument();
  });

  it("requests a separate meter window after a range change", async () => {
    const user = userEvent.setup();
    const app = renderApp(<PrinterEnergyPanel printerId={3} canView />, {
      auth: memberSession(),
      routes: { [`GET ${path}?`]: () => json(meter) },
    });
    await screen.findByText("Delayed");
    const range = screen.getByRole("radiogroup", { name: "Range" });
    expect(within(range).getByRole("radio", { name: "24h" })).toBeChecked();
    await user.click(within(range).getByRole("radio", { name: "1h" }));
    expect(within(range).getByRole("radio", { name: "1h" })).toBeChecked();
    expect(app.requestsWithMethod("GET").at(-1)?.url).toBe(`${path}?limit=500&hours=1`);
  });

  it("refreshes the fleet cards after the outlet is removed", async () => {
    const user = userEvent.setup();
    const bindingPath = "/api/v1/printers/3/energy-binding";
    const binding: BindingRead = {
      id: 7,
      connection_id: 4,
      physical_id: "shelly-voron",
      energy_entity: null,
      power_entity: "switch:0",
      cadence_s: 30,
      publication_s: 30,
      max_power_w: 3600,
      derived: true,
      started_at: "2026-12-01T10:00:00Z",
      health: "connected",
      last_success: null,
      error_code: null,
    };
    const app = renderApp(<PrinterEnergyPanel printerId={3} canView />, {
      auth: adminSession(),
      routes: {
        [`GET ${path}?`]: () => json(meter),
        [`GET ${bindingPath}`]: () => json(binding),
        ["GET /api/v1/printers/3/energy-tariffs"]: () => json({ detail: "missing" }, 404),
        ["GET /api/v1/printers/3/energy-alerts"]: () => json({ detail: "missing" }, 404),
        [`DELETE ${bindingPath}?`]: () => new Response(null, { status: 204 }),
      },
    });
    app.client.setQueryData(queryKeys.fleetSummary, { printers: [] });

    await user.click(await screen.findByRole("button", { name: "Remove assignment" }));
    await user.click(
      within(screen.getByRole("dialog", { name: "Remove assignment" })).getByRole("button", {
        name: "Remove assignment",
      }),
    );

    await waitFor(() =>
      expect(app.client.getQueryState(queryKeys.fleetSummary)?.isInvalidated).toBe(true),
    );
    expect(app.requestsWithMethod("DELETE")).toEqual([
      { method: "DELETE", url: `${bindingPath}?previous_id=7`, body: "" },
    ]);
  });

  it("shows the outlet with its state in the printer section language", async () => {
    const bindingPath = "/api/v1/printers/3/energy-binding";
    renderApp(<PrinterEnergyPanel printerId={3} canView />, {
      auth: adminSession(),
      routes: {
        [`GET ${path}?`]: () => json({ ...meter, health: "connected" }),
        [`GET ${bindingPath}`]: () =>
          json({
            id: 7,
            connection_id: 4,
            physical_id: "pr616-plug-voron",
            energy_entity: "shelly:plug:0",
            power_entity: "shelly:plug:0",
            cadence_s: 30,
            publication_s: 30,
            max_power_w: 3600,
            derived: false,
            started_at: "2026-12-01T10:00:00Z",
            health: "connected",
            last_success: null,
            error_code: null,
          } satisfies BindingRead),
        ["GET /api/v1/printers/3/energy-tariffs"]: () => json({ detail: "missing" }, 404),
        ["GET /api/v1/printers/3/energy-alerts"]: () => json({ detail: "missing" }, 404),
      },
    });
    const energy = await screen.findByRole("region", { name: "Energy" });
    // A state beside a section title is a dot and a word, never a filled badge.
    const state = await within(energy).findByText("Connected");
    expect(state.closest('[data-slot="badge"]')).toBeNull();

    const outlet = await screen.findByRole("region", { name: "Outlet" });
    expect(within(outlet).getByText("pr616-plug-voron")).toBeVisible();
    expect(within(outlet).getByText("Metered counter")).toBeVisible();
    // The same entity serving power and energy is listed once.
    expect(within(outlet).getByText("shelly:plug:0")).toBeVisible();
    // Removal sits beside ordinary actions, so it is the danger variant.
    expect(within(outlet).getByRole("button", { name: "Remove assignment" })).toHaveClass(
      "text-destructive",
    );
    expect(screen.getByRole("complementary", { name: "Energy setup" })).toContainElement(outlet);
  });
});
