/**
 * The printer page shows the material station a Flashforge printer reports.
 *
 * The same provider serves models without one, and their page may not gain an empty list
 * or feeds it did not show before.
 */
import "@testing-library/jest-dom/vitest";
import { act, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { PrinterDetailPage } from "@/components/printer-detail";
import type { PrinterFailureAlerts } from "@/lib/api/failure-alerts";
import { setEventSocketFactory } from "@/lib/events";
import { aFlashforgePrinter, aMaterialSlot, printerAccess } from "@/test-support/factories";
import { json, renderApp } from "@/test-support/render";
import type { MaterialSlotRead, PrinterMaterialStateRead, PrinterRead } from "@/types";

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

const station = [1, 2].map((position) =>
  aMaterialSlot({
    slot_key: `flashforge_station:0:${position}`,
    label: `Slot ${position}`,
    source: "flashforge_station",
    presence_basis: "unknown",
    material_type: "PLA",
  }),
);
const shelf = aMaterialSlot({ slot_key: "shelf", label: "Shelf", source: "manual" });

async function openPage(slots: MaterialSlotRead[], override: Partial<PrinterRead> = {}) {
  const printer = aFlashforgePrinter({ id: 4, ...override });
  const app = renderApp(<PrinterDetailPage printerId={4} initialPrinter={printer} />, {
    routes: {
      "GET /api/v1/printers/4": json(printer),
      "GET /api/v1/printers/4/cameras": json({ detail: "camera_permission_denied" }, 403),
      "GET /api/v1/printers/4/failure-alerts": json({
        enabled: false,
        sensitivity: "normal",
        status: "off",
        checked_at: null,
        alert: null,
      } satisfies PrinterFailureAlerts),
      "GET /api/v1/printers/4/jobs": json([]),
      "GET /api/v1/printers/4/files": json([]),
      "GET /api/v1/printers/4/heater-history": json({
        sample_interval_ms: 1000,
        extruder: [],
        heater_bed: [],
      }),
      "GET /api/v1/printers/4/material-state": json({
        printer_id: 4,
        updated_at: "2026-01-01T00:00:00Z",
        provider_sync_enabled: true,
        tools: [],
        slots,
      } satisfies PrinterMaterialStateRead),
      "GET /api/v1/fleet/printers/4/maintenance-tasks": json([]),
      "GET /api/v1/fleet/printers/4/maintenance-windows": json([]),
      "GET /api/v1/printer-profiles": json([]),
      "POST /api/v1/printers/4/ws-ticket": json({ ticket: "t", expires_in: 60 }),
    },
  });
  await waitFor(() => expect(FakeSocket.latest?.onmessage).not.toBeNull());
  act(() =>
    FakeSocket.latest?.onmessage?.({
      data: JSON.stringify({
        type: "snapshot",
        data: {
          print_stats: { state: "printing", filename: "demo.3mf" },
          material_feed: { slot_key: "flashforge_station:0:2" },
        },
      }),
    }),
  );
  await waitFor(() => expect(app.client.isFetching()).toBe(0));
  return app;
}

const stationTexts = async () =>
  within(await screen.findByRole("region", { name: "Material station" }))
    .getAllByRole("listitem")
    .map((slot) => slot.textContent);

beforeEach(() => {
  window.localStorage.clear();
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

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("PrinterDetailPage with a Flashforge printer", () => {
  it("shows the station with its slot in use on the status tab", async () => {
    await openPage(station);

    expect(await stationTexts()).toEqual(["Slot 1PLA", "Slot 2 · In usePLA"]);
  });

  it("shows the station with its slot in use on the materials tab", async () => {
    await openPage(station);

    await userEvent.click(await screen.findByRole("tab", { name: "Materials & maintenance" }));

    expect(await stationTexts()).toEqual(["Slot 1PLA", "Slot 2 · In usePLA"]);
  });

  it("shows the station to a person who may only view the printer", async () => {
    await openPage(station, {
      access: printerAccess({ role: "view", can_print: false, can_admin: false }),
    });

    expect(await stationTexts()).toHaveLength(2);
  });

  it("adds nothing to the status tab of a printer without a station", async () => {
    await openPage([shelf]);

    const setup = await screen.findByRole("region", { name: "Material setup" });
    expect(setup).toHaveTextContent(/^Materials & toolsOpen materials$/);
  });
});
