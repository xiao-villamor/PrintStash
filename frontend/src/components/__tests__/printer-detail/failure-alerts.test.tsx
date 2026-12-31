/** An alert is only useful beside what may be done about it: look, pause or cancel. */
import { act, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, expect, it, vi, describe } from "vitest";

import { PrinterDetailPage } from "@/components/printer-detail";
import type { PrinterFailureAlerts } from "@/lib/api/failure-alerts";
import type { CameraCatalog } from "@/lib/api/printer-cameras";
import { setEventSocketFactory } from "@/lib/events";
import { aPrinter } from "@/test-support/factories";
import { json, renderApp } from "@/test-support/render";

const alerting: PrinterFailureAlerts = {
  enabled: true,
  sensitivity: "normal",
  status: "watching",
  checked_at: "2026-03-11T12:23:00Z",
  alert: { id: 7, job_id: 12, raised_at: "2026-03-11T12:23:00Z", photo_id: null },
};
const cameras: CameraCatalog = {
  printer_name: "Voron",
  role: "view",
  can_configure_source: false,
  gateway_configured: false,
  sources_enabled: true,
  chamber_available: false,
  photo_on_finish: true,
  cameras: [
    {
      id: "side",
      name: "Side",
      kind: "http_snapshot",
      enabled: true,
      is_primary: true,
      has_credential: false,
      can_live: false,
      transcode: "none",
      hardware: "none",
      updated_at: "2026-03-11T12:23:00Z",
    },
  ],
};

class FakeSocket {
  static latest: FakeSocket | null = null;
  onopen: (() => void) | null = null;
  onclose: (() => void) | null = null;
  onerror: (() => void) | null = null;
  onmessage: ((event: { data: string }) => void) | null = null;
  constructor() {
    FakeSocket.latest = this;
  }
  close() {}
}

beforeEach(() => {
  FakeSocket.latest = null;
  vi.stubGlobal("WebSocket", FakeSocket);
  setEventSocketFactory(async () => ({
    onopen: null,
    onclose: null,
    onmessage: null,
    send() {},
    close() {},
  }));
});

afterEach(() => vi.unstubAllGlobals());

describe("a printer whose print may be failing", () => {
  it("opens the camera from the alert in its current job", async () => {
    const printer = aPrinter({ id: 4, name: "Voron" });
    renderApp(<PrinterDetailPage printerId={4} initialPrinter={printer} />, {
      routes: {
        "GET /api/v1/printers/4": json(printer),
        "GET /api/v1/printers/4/cameras": json(cameras),
        "GET /api/v1/printers/4/failure-alerts": json(alerting),
        "GET /api/v1/printers/4/jobs": json([]),
        "GET /api/v1/printers/4/files": json([]),
        "GET /api/v1/printers/4/material-state": json({ slots: [], tools: [] }),
        "GET /api/v1/printers/4/console": json([]),
        "GET /api/v1/printers/4/macros": json([]),
        "GET /api/v1/printers/4/heater-history": json({
          sample_interval_ms: 1000,
          extruder: [],
          heater_bed: [],
        }),
        "GET /api/v1/printers/4/bed-mesh": json({ state: "unconfigured" }),
        "GET /api/v1/printers/4/bed-mesh/measurement": json({ supported: false }),
        "POST /api/v1/printers/4/ws-ticket": json({ ticket: "t", expires_in: 60 }),
      },
    });
    await waitFor(() => expect(FakeSocket.latest?.onmessage).toBeTruthy());
    const data = { print_stats: { state: "printing", filename: "vase.gcode" } };
    act(() => FakeSocket.latest?.onmessage?.({ data: JSON.stringify({ type: "snapshot", data }) }));

    const work = within(await screen.findByRole("region", { name: "Current job" }));
    expect(await work.findByText("This print may be failing")).toBeVisible();
    expect(work.getByRole("button", { name: "Pause" })).toBeVisible();
    expect(work.getByRole("button", { name: "Cancel print…" })).toBeVisible();
    await userEvent.click(await work.findByRole("button", { name: "Open camera" }));

    expect(await screen.findByRole("tab", { name: "Cameras", selected: true })).toBeVisible();
  });
});
