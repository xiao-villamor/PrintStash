/** Settings writes each choice at once and always sends the whole set. */
import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";

import { toast } from "@/lib/toast";
import type { DiscoverySettings, PrinterDiscovery } from "@/lib/api/printer-discovery";
import { aPrinterDiscovery } from "@/test-support/factories";
import { json, renderApp, type RouteTable } from "@/test-support/render";

import { PrinterDiscoverySettings } from "..";

const PATH = "/api/v1/printer-discovery";
const DEFAULTS = aPrinterDiscovery().settings;

function renderSettings(initial: PrinterDiscovery = aPrinterDiscovery(), routes: RouteTable = {}) {
  let discovery = initial;
  const app = renderApp(<PrinterDiscoverySettings />, {
    routes: {
      [`GET ${PATH}`]: () => json(discovery),
      [`PUT ${PATH}/settings`]: (_url, init) => {
        const settings: DiscoverySettings = JSON.parse(String(init?.body));
        discovery = { ...discovery, settings };
        return json(settings);
      },
      ...routes,
    },
  });
  const saved = () => app.requestsWithMethod("PUT").map(({ body }) => JSON.parse(body));
  return { ...app, saved };
}

describe("PrinterDiscoverySettings", () => {
  it("stops the background search", async () => {
    const { saved } = renderSettings();

    await userEvent.click(await screen.findByRole("switch", { name: "Search in the background" }));

    await waitFor(() => expect(saved()).toEqual([{ ...DEFAULTS, background_enabled: false }]));
    expect(screen.getByRole("radio", { name: "Hourly" })).toBeDisabled();
  });

  it.each([
    ["Daily", { cadence: "daily" }],
    ["Also in the background", { probe_mode: "background" }],
  ])("saves %s", async (name, change) => {
    const { saved } = renderSettings();

    await userEvent.click(await screen.findByRole("radio", { name }));

    await waitFor(() => expect(saved()).toEqual([{ ...DEFAULTS, ...change }]));
  });

  it("adds a range", async () => {
    const confirmed = vi.spyOn(toast, "success").mockImplementation(() => {});
    const { saved } = renderSettings();

    await userEvent.type(await screen.findByLabelText("Network range"), "10.0.0.0/24{Enter}");

    expect(await screen.findByText("10.0.0.0/24")).toBeVisible();
    expect(screen.getByLabelText("Network range")).toHaveValue("");
    expect(saved()).toEqual([{ ...DEFAULTS, ranges: ["10.0.0.0/24"] }]);
    expect(confirmed).toHaveBeenCalledWith("Saved.");
  });

  it("removes a range", async () => {
    const settings = { ...DEFAULTS, ranges: ["10.0.0.0/24", "10.0.1.0/24"] };
    const { saved } = renderSettings(aPrinterDiscovery({ settings }));

    await userEvent.click(await screen.findByRole("button", { name: "Remove 10.0.0.0/24" }));

    await waitFor(() => expect(saved()).toEqual([{ ...DEFAULTS, ranges: ["10.0.1.0/24"] }]));
  });

  it("keeps a refused range for correction", async () => {
    renderSettings(aPrinterDiscovery(), {
      [`PUT ${PATH}/settings`]: () => json({ detail: "discovery_range_too_large" }, 422),
    });

    await userEvent.type(await screen.findByLabelText("Network range"), "10.0.0.0/8{Enter}");

    expect(await screen.findByRole("alert")).toHaveTextContent("Use /24 or smaller.");
    expect(screen.getByLabelText("Network range")).toHaveValue("10.0.0.0/8");
  });

  it("says which ways of finding printers work here", async () => {
    renderSettings(
      aPrinterDiscovery({
        network_mode: "bridge",
        detectors: [
          { method: "network_probe", outcome: "ran", reason: null, finished_at: "2026-12-01" },
          {
            method: "mdns",
            outcome: "unavailable",
            reason: "bridge_network",
            finished_at: "2026-12-01",
          },
        ],
      }),
    );

    const card = within(await screen.findByRole("group", { name: "Ways to find printers" }));
    expect(card.getByText("Address search").closest("div")).toHaveTextContent("Working");
    expect(
      card.getByText("OctoPrint, Klipper and Prusa announcements").closest("div"),
    ).toHaveTextContent("Not available on Docker’s default network");
    expect(card.getByText("Elegoo broadcast (beta)").closest("div")).toHaveTextContent(
      "Not tried yet",
    );
    expect(card.getByRole("link", { name: "About host networking" })).toHaveAttribute(
      "href",
      expect.stringMatching(/docs\/deployment\.md#printer-discovery-and-host-networking$/),
    );
  });

  it("has nothing to search behind a bridge without a range", async () => {
    renderSettings(aPrinterDiscovery({ network_mode: "bridge", own_range: null }));

    expect(await screen.findByRole("button", { name: "Search now" })).toBeDisabled();
  });

  it("names the variable that turned discovery off", async () => {
    renderSettings(aPrinterDiscovery({ network_mode: "off" }));

    expect(await screen.findByText(/VAULT_PRINTER_DISCOVERY_NETWORK/)).toBeVisible();
    expect(screen.queryByRole("switch")).toBeNull();
  });
});
