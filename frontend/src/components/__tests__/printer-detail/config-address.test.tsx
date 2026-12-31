/** The open configuration file is part of the Config tab's address and of no other tab's. */
import { screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { PrinterDetailPage } from "@/components/printer-detail";
import type { PrinterFailureAlerts } from "@/lib/api/failure-alerts";
import { setEventSocketFactory } from "@/lib/events";
import { usePathname, useRouter, useSearchParams } from "@/lib/navigation";
import { aPrinter, aPrinterDiagnostics } from "@/test-support/factories";
import { json, renderApp } from "@/test-support/render";

class SilentSocket {
  onopen = null;
  onclose = null;
  onerror = null;
  onmessage = null;
  close() {}
}

function Address() {
  const router = useRouter();
  return (
    <>
      <output aria-label="Address">{`${usePathname()}?${useSearchParams()}`}</output>
      <button type="button" onClick={() => router.back()}>
        Browser back
      </button>
    </>
  );
}

const EMPTY_HEATER_HISTORY = { sample_interval_ms: 1000, extruder: [], heater_bed: [] };

const NOT_WATCHED = {
  enabled: false,
  sensitivity: "normal",
  status: "off",
  checked_at: null,
  alert: null,
} satisfies PrinterFailureAlerts;

const files = ["macros.cfg", "printer.cfg"].map((path) => ({
  path,
  size: 4,
  modified: 1,
  writable: true,
}));

function openPrinter(at: string) {
  const printer = aPrinter({ id: 4, name: "Voron" });
  renderApp(
    <>
      <PrinterDetailPage printerId={4} initialPrinter={printer} />
      <Address />
    </>,
    {
      at,
      routes: {
        "GET /api/v1/printers/4": json(printer),
        "GET /api/v1/printers/4/jobs": json([]),
        "GET /api/v1/printers/4/files": json([]),
        "GET /api/v1/printers/4/config": json({
          printer_id: 4,
          klipper_config: { configfile: { config: {}, settings: {}, save_config_pending: false } },
        }),
        "GET /api/v1/printers/4/config/files": json({ files }),
        "GET /api/v1/printers/4/cameras": json({ detail: "camera_permission_denied" }, 403),
        "GET /api/v1/printers/4/failure-alerts": json(NOT_WATCHED),
        "GET /api/v1/printers/4/status": json({ state: "ready" }),
        "GET /api/v1/printers/4/diagnostics": json(aPrinterDiagnostics()),
        "GET /api/v1/printers/4/heater-history": json(EMPTY_HEATER_HISTORY),
        "GET /api/v1/printers/4/bed-mesh": json({ state: "unconfigured" }),
        "GET /api/v1/printers/4/bed-mesh/measurement": json({ supported: false }),
        "GET /api/v1/printers/4/material-state": json({ slots: [], tools: [] }),
        "GET /api/v1/printers/4/console": json([]),
        "GET /api/v1/printers/4/macros": json([]),
        "POST /api/v1/printers/4/ws-ticket": json({ ticket: "t", expires_in: 60 }),
      },
    },
  );
  return userEvent.setup();
}

const address = () => screen.getByLabelText("Address").textContent;

beforeEach(() => {
  vi.stubGlobal("WebSocket", SilentSocket);
  setEventSocketFactory(async () => ({
    onopen: null,
    onclose: null,
    onmessage: null,
    send() {},
    close() {},
  }));
});

afterEach(() => vi.unstubAllGlobals());

describe("the configuration file in the address", () => {
  it("keeps the file a link names", async () => {
    openPrinter("/printers/4?tab=config&file=macros.cfg");

    expect(await screen.findByRole("button", { name: "macros.cfg" })).toHaveAttribute(
      "aria-current",
      "true",
    );
    expect(address()).toBe("/printers/4?tab=config&file=macros.cfg");
  });

  it("leaves the file behind when another tab opens", async () => {
    const user = openPrinter("/printers/4?tab=config&file=macros.cfg");
    await screen.findByRole("button", { name: "macros.cfg" });
    await user.click(screen.getByRole("tab", { name: "Files" }));

    await waitFor(() => expect(address()).toBe("/printers/4?tab=files"));
  });

  it("returns to the file on Back", async () => {
    const user = openPrinter("/printers/4?tab=config&file=macros.cfg");
    await screen.findByRole("button", { name: "macros.cfg" });
    await user.click(screen.getByRole("tab", { name: "Files" }));
    await waitFor(() => expect(address()).toContain("tab=files"));
    await user.click(screen.getByRole("button", { name: "Browser back" }));

    await waitFor(() => expect(address()).toBe("/printers/4?tab=config&file=macros.cfg"));
    expect(await screen.findByRole("button", { name: "macros.cfg" })).toHaveAttribute(
      "aria-current",
      "true",
    );
  });
});
