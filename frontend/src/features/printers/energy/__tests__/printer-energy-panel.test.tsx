/** The printer requests only the projection authorized for its current viewer. */
import { act, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";
import { json, memberSession, renderApp } from "@/test-support/render";
import { PrinterEnergyPanel } from "../printer-energy-panel";
import type { MeterRead } from "@/lib/api/energy";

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
