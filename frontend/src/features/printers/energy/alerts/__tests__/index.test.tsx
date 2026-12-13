/** Only administrators can read or configure an alert episode. */
import { screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";
import type { AlertRule, EnergyAlertsRead } from "@/lib/api/energy-alerts";
import { adminSession, json, memberSession, renderApp } from "@/test-support/render";
import { EnergyAlerts } from "../index";

const path = "/api/v1/printers/3/energy-alerts";
const missing: AlertRule = {
  version: null,
  settings: { kind: "missing_data", enabled: false, window_minutes: 15 },
};
const cost: AlertRule = {
  version: null,
  settings: {
    kind: "cost_deviation",
    enabled: false,
    window_minutes: 60,
    threshold: 25,
    min_coverage_percent: 80,
    references: [],
  },
};

describe("energy alerts", () => {
  it("saves settings from the collapsed panel", async () => {
    const user = userEvent.setup();
    let page: EnergyAlertsRead = { rules: [missing], episodes: [] };
    const saved: AlertRule = {
      ...missing,
      version: 1,
      settings: { ...missing.settings, enabled: true },
    };
    const app = renderApp(<EnergyAlerts printerId={3} />, {
      auth: adminSession(),
      routes: {
        [`GET ${path}`]: () => json(page),
        [`PUT ${path}`]: () => {
          page = {
            rules: [saved],
            episodes: [
              {
                kind: "missing_data",
                opened_at: "2026-01-15T12:15:00Z",
                recovered_at: null,
              },
            ],
          };
          return json(saved);
        },
      },
    });
    expect(app.requests()).toEqual([]);
    await user.click(screen.getByText("Energy alerts"));
    await user.click(await screen.findByRole("button", { name: "Edit Missing energy data" }));
    await user.click(screen.getByRole("switch", { name: "Enable alert" }));
    await user.click(screen.getByRole("button", { name: "Save alert" }));
    expect(await screen.findByText("Alert settings saved.")).toBeVisible();
    expect(await screen.findByText(/Active since/)).toBeVisible();
    expect(JSON.parse(app.requestsWithMethod("PUT")[0].body)).toEqual({
      previous_version: null,
      settings: saved.settings,
    });
  });

  it("preserves the draft after a write conflict", async () => {
    const user = userEvent.setup();
    const app = renderApp(<EnergyAlerts printerId={3} />, {
      auth: adminSession(),
      routes: {
        [`GET ${path}`]: () => json({ rules: [missing], episodes: [] }),
        [`PUT ${path}`]: () => json({ detail: "energy_alert_rule_changed" }, 409),
      },
    });
    await user.click(screen.getByText("Energy alerts"));
    await user.click(await screen.findByRole("button", { name: "Edit Missing energy data" }));
    const window = screen.getByRole("spinbutton", {
      name: "Time without a valid report (minutes)",
    });
    await user.clear(window);
    await user.type(window, "20");
    await user.click(screen.getByRole("button", { name: "Save alert" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("These settings changed");
    expect(window).toHaveValue(20);
    const latest: AlertRule = {
      ...missing,
      version: 2,
      settings: { ...missing.settings, window_minutes: 25 },
    };
    app.route({ [`GET ${path}`]: () => json({ rules: [latest], episodes: [] }) });
    await user.click(screen.getByRole("button", { name: "Reload" }));
    await user.click(await screen.findByRole("button", { name: "Edit Missing energy data" }));
    expect(
      screen.getByRole("spinbutton", { name: "Time without a valid report (minutes)" }),
    ).toHaveValue(25);
  });

  it("saves a decimal cost reference for the selected currency", async () => {
    const user = userEvent.setup();
    const app = renderApp(<EnergyAlerts printerId={3} />, {
      auth: adminSession(),
      routes: {
        [`GET ${path}`]: () => json({ rules: [cost], episodes: [] }),
        [`PUT ${path}`]: () => json({ ...cost, version: 1 }),
      },
    });
    await user.click(screen.getByText("Energy alerts"));
    await user.click(
      await screen.findByRole("button", { name: "Edit Electricity cost deviation" }),
    );
    await user.click(screen.getByRole("switch", { name: "Enable alert" }));
    await user.click(screen.getByRole("button", { name: "Save alert" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Add a reference currency");
    expect(app.requestsWithMethod("PUT")).toEqual([]);
    await user.click(screen.getByRole("button", { name: "Add currency" }));
    await user.type(screen.getByRole("textbox", { name: "Currency code" }), "eur");
    await user.type(screen.getByRole("spinbutton", { name: "Expected cost per hour" }), "0.125");
    await user.click(screen.getByRole("button", { name: "Save alert" }));
    expect(await screen.findByText("Alert settings saved.")).toBeVisible();
    expect(JSON.parse(app.requestsWithMethod("PUT")[0].body).settings.references).toEqual([
      { currency: "EUR", amount_per_hour: "0.125" },
    ]);
  });

  it("omits the panel for non-admins", () => {
    const app = renderApp(<EnergyAlerts printerId={3} />, { auth: memberSession() });
    expect(screen.queryByText("Energy alerts")).not.toBeInTheDocument();
    expect(app.requests()).toEqual([]);
  });

  it("hides private episodes when the server refuses access", async () => {
    const user = userEvent.setup();
    renderApp(<EnergyAlerts printerId={3} />, {
      auth: adminSession(),
      routes: { [`GET ${path}`]: () => json({ detail: "admin_required" }, 403) },
    });
    await user.click(screen.getByText("Energy alerts"));
    expect(await screen.findByRole("alert")).toHaveTextContent("no longer accessible");
    expect(screen.queryByText("No alert episodes")).not.toBeInTheDocument();
  });
});
