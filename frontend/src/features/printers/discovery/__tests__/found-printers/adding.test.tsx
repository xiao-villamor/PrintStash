/**
 * From a found printer to an added one: the form keeps what was announced, asks for the
 * secret alone, and tries the connection before it saves.
 */
import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";

import { PrintersPage } from "@/components/printers-list";
import type { DiscoveredPrinter } from "@/lib/api/printer-discovery";
import { aDiscoveredPrinter, aPrinter, aPrinterDiscovery } from "@/test-support/factories";
import { json, renderApp, type RouteTable } from "@/test-support/render";

const BAMBU = aDiscoveredPrinter({
  provider: "bambu_lan",
  method: "bambu_announcements",
  address: "192.168.1.60",
  name: "Garage P1S",
  model: "Bambu Lab P1S",
  serial: "01P00A000000001",
});

async function choose(printer: DiscoveredPrinter, routes: RouteTable = {}) {
  const app = renderApp(<PrintersPage />, {
    at: "/printers",
    routes: {
      "GET /api/v1/printers": () => json([]),
      "GET /api/v1/printer-discovery": () =>
        json(aPrinterDiscovery({ active_job_id: "job-1", printers: [printer] })),
      "POST /api/v1/printers/connection-test": () => json({ ok: true, code: null }),
      "POST /api/v1/printers": () => json(aPrinter({ id: 9 }), 201),
      ...routes,
    },
  });
  await userEvent.click(await screen.findByRole("button", { name: "1 printer found nearby" }));
  const dialog = within(screen.getByRole("dialog", { name: "Add printer" }));
  await userEvent.click(dialog.getByRole("button", { name: `Add ${printer.name}` }));
  const posts = () =>
    app
      .requestsWithMethod("POST")
      .filter(({ url }) => url.startsWith("/api/v1/printers"))
      .map(({ url, body }) => ({ url, body: JSON.parse(body) }));
  return { dialog, posts };
}

describe("adding a found printer", () => {
  it("asks for the access code alone", async () => {
    const { dialog } = await choose(BAMBU);

    expect(dialog.getByLabelText("Printer name")).toHaveValue("Garage P1S");
    expect(dialog.getByLabelText("Printer name")).toHaveFocus();
    expect(dialog.getAllByRole("textbox")).toHaveLength(1);
    expect(dialog.getByLabelText("LAN access code")).toHaveValue("");
    expect(dialog.getByText("Bambu Lab P1S · 192.168.1.60")).toBeVisible();
  });

  it("tries the connection before it saves", async () => {
    const { dialog, posts } = await choose(BAMBU);
    await userEvent.type(dialog.getByLabelText("LAN access code"), "12345678");

    await userEvent.click(dialog.getByRole("button", { name: "Add printer" }));

    const body = {
      name: "Garage P1S",
      model_name: "Bambu Lab P1S",
      provider: "bambu_lan",
      bambu_host: "192.168.1.60",
      bambu_serial: "01P00A000000001",
      bambu_access_code: "12345678",
      operator_release_required: true,
    };
    await waitFor(() =>
      expect(posts()).toEqual([
        { url: "/api/v1/printers/connection-test", body },
        { url: "/api/v1/printers", body },
      ]),
    );
  });

  it("saves nothing when the printer refuses the secret", async () => {
    const { dialog, posts } = await choose(BAMBU, {
      "POST /api/v1/printers/connection-test": () =>
        json({ ok: false, code: "provider_authentication_failed" }),
    });
    await userEvent.type(dialog.getByLabelText("LAN access code"), "wrong");

    await userEvent.click(dialog.getByRole("button", { name: "Add printer" }));

    expect(await dialog.findByRole("alert")).toHaveTextContent(
      "The printer refused this password or key.",
    );
    expect(dialog.getByLabelText("LAN access code")).toHaveValue("wrong");
    expect(posts()).toHaveLength(1);
  });

  it("adds a printer that does not answer when told to", async () => {
    const { dialog, posts } = await choose(aDiscoveredPrinter(), {
      "POST /api/v1/printers/connection-test": () => json({ ok: false, code: "provider_timeout" }),
    });
    await userEvent.click(dialog.getByRole("button", { name: "Add printer" }));

    await userEvent.click(await dialog.findByRole("button", { name: "Add anyway" }));

    await waitFor(() => expect(posts().at(-1)?.url).toBe("/api/v1/printers"));
    expect(posts()).toHaveLength(2);
  });

  it("opens every field to correct what was announced", async () => {
    const { dialog } = await choose(BAMBU);

    await userEvent.click(dialog.getByRole("button", { name: "Edit details" }));

    expect(dialog.getByLabelText("Integration")).toHaveValue("bambu_lan");
    expect(dialog.getByLabelText("Printer host or IP")).toHaveValue("192.168.1.60");
    expect(dialog.getByLabelText("Printer serial")).toHaveValue("01P00A000000001");
  });

  it("forgets the printer when another is wanted", async () => {
    const { dialog } = await choose(BAMBU);
    await userEvent.type(dialog.getByLabelText("LAN access code"), "12345678");

    await userEvent.click(dialog.getByRole("button", { name: "Choose another" }));

    expect(dialog.getByRole("region", { name: "Found on your network" })).toBeVisible();
    expect(dialog.getByLabelText("Printer name")).toHaveValue("");
    await userEvent.click(dialog.getByRole("button", { name: "Add Garage P1S" }));
    expect(dialog.getByLabelText("LAN access code")).toHaveValue("");
  });
});
