/**
 * One printer's switch and sensitivity. They save as they change, and the card says
 * when the switch alone is not enough because the vault has no detector.
 */
import { screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";

import type { PrinterFailureAlerts } from "@/lib/api/failure-alerts";
import { json, memberSession, renderApp, type RenderAppOptions } from "@/test-support/render";
import { PrinterFailureAlertSettings } from "..";

const PATH = "/api/v1/printers/4/failure-alerts";
const off: PrinterFailureAlerts = {
  enabled: false,
  sensitivity: "normal",
  status: "off",
  checked_at: null,
  alert: null,
};

function show(alerts: PrinterFailureAlerts, options: RenderAppOptions = {}) {
  return renderApp(<PrinterFailureAlertSettings printer={4} />, {
    ...options,
    routes: { [`GET ${PATH}`]: () => json(alerts), ...options.routes },
  });
}

describe("PrinterFailureAlertSettings", () => {
  it("offers a sensitivity once alerts are on", async () => {
    const app = show(off, {
      routes: { [`PUT ${PATH}`]: json({ ...off, enabled: true, status: "idle" }) },
    });

    const watch = await screen.findByRole("switch", { name: "Watch prints for failures" });
    expect(screen.queryByRole("radiogroup", { name: "Sensitivity" })).not.toBeInTheDocument();
    await userEvent.click(watch);

    expect(await screen.findByRole("radio", { name: "Normal" })).toBeChecked();
    expect(JSON.parse(app.requestsWithMethod("PUT")[0]!.body)).toEqual({
      enabled: true,
      sensitivity: "normal",
    });
  });

  it("saves another sensitivity with the switch still on", async () => {
    const on: PrinterFailureAlerts = { ...off, enabled: true, status: "idle" };
    const app = show(on, { routes: { [`PUT ${PATH}`]: json({ ...on, sensitivity: "high" }) } });

    await userEvent.click(await screen.findByRole("radio", { name: "High" }));

    await waitFor(() => expect(screen.getByRole("radio", { name: "High" })).toBeChecked());
    expect(JSON.parse(app.requestsWithMethod("PUT")[0]!.body)).toEqual({
      enabled: true,
      sensitivity: "high",
    });
  });

  it("returns to the saved choice when it could not be saved", async () => {
    show(off, { routes: { [`PUT ${PATH}`]: json({ detail: "boom" }, 500) } });

    const watch = await screen.findByRole("switch", { name: "Watch prints for failures" });
    await userEvent.click(watch);

    expect(await screen.findByRole("alert")).toBeVisible();
    expect(watch).not.toBeChecked();
  });

  it("says once alerts are on that nobody hears them outside PrintStash", async () => {
    show(
      { ...off, enabled: true, status: "idle" },
      {
        auth: memberSession(),
        routes: {
          "GET /api/v1/notifications/reach?event=print_failure_suspected&printer_id=4": json({
            reach: "not_chosen",
          }),
        },
      },
    );

    expect(await screen.findByText("You will only see this alert in PrintStash.")).toBeVisible();
    expect(screen.queryByRole("button", { name: /Send it to/ })).not.toBeInTheDocument();
  });

  it("takes an administrator to the missing detector", async () => {
    show({ ...off, status: "not_configured" });

    expect(await screen.findByRole("link", { name: "Set up the detector" })).toHaveAttribute(
      "href",
      "/settings?section=failure-alerts",
    );
  });

  it("tells a printer's administrator whom to ask", async () => {
    show({ ...off, status: "not_configured" }, { auth: memberSession() });

    expect(
      await screen.findByText("An administrator has to set up a detector first."),
    ).toBeVisible();
    expect(screen.queryByRole("link")).not.toBeInTheDocument();
  });

  it("offers a retry when the settings cannot be read", async () => {
    let fails = true;
    renderApp(<PrinterFailureAlertSettings printer={4} />, {
      routes: { [`GET ${PATH}`]: () => (fails ? json({ detail: "boom" }, 400) : json(off)) },
    });

    const retry = await screen.findByRole("button", { name: "Retry" });
    fails = false;
    await userEvent.click(retry);

    expect(await screen.findByRole("switch")).toBeVisible();
  });
});
