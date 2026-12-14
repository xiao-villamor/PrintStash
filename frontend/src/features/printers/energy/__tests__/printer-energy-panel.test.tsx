/**
 * The printer requests only the projection authorized for its current viewer,
 * and an outlet change refreshes the fleet cards that show its draw.
 */
import { act, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";
import { adminSession, json, memberSession, renderApp } from "@/test-support/render";
import { queryKeys } from "@/lib/query-client";
import { PrinterEnergyPanel, PrinterOutletSettings } from "../printer-energy-panel";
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
    await user.selectOptions(screen.getByRole("combobox", { name: "Time range" }), "1");
    expect(app.requestsWithMethod("GET").at(-1)?.url).toBe(`${path}?limit=500&hours=1`);
  });
});

describe("printer outlet settings", () => {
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

  it("refreshes the fleet cards after the outlet is removed", async () => {
    const user = userEvent.setup();
    const app = renderApp(<PrinterOutletSettings printerId={3} />, {
      auth: adminSession(),
      routes: {
        [`GET ${bindingPath}`]: () => json(binding),
        ["GET /api/v1/energy/connections"]: () => json({ items: [], next_cursor: null }),
        [`DELETE ${bindingPath}?`]: () => new Response(null, { status: 204 }),
      },
    });
    app.client.setQueryData(queryKeys.fleetSummary, { printers: [] });

    await user.click(await screen.findByRole("button", { name: "Remove" }));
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

  it("offers to assign an outlet when the printer has none", async () => {
    renderApp(<PrinterOutletSettings printerId={3} />, {
      auth: adminSession(),
      routes: {
        [`GET ${bindingPath}`]: () => json(null),
        ["GET /api/v1/energy/connections"]: () => json({ items: [], next_cursor: null }),
      },
    });

    expect(await screen.findByRole("button", { name: "Assign outlet" })).toBeVisible();
    const field = screen.getByRole("textbox", { name: "Outlet" });
    expect(field).toHaveValue("");
    expect(field).toHaveAttribute("placeholder", "No outlet assigned");
    expect(screen.queryByRole("button", { name: "Remove" })).not.toBeInTheDocument();
  });
});
