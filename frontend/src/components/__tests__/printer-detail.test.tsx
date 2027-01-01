/*
 * One printer's console: what it is doing now, and the controls that change it.
 *
 * Everything here is gated twice — by what the *provider* can do and by what the
 * *user* may do — and the two are independent. A Bambu printer cannot be sent
 * raw G-code at all; a viewer may not pause a print on a printer that is
 * perfectly capable of pausing. Rendering a control that fails either check
 * gives the user a button that answers 409 or 403, which reads as the printer
 * being broken rather than as the action being unavailable.
 *
 * The live status arrives over a websocket. A page that cannot open one still
 * has to render the printer it already knows about, because "the socket is
 * down" and "the printer is gone" are different situations and only one of them
 * is worth alarming somebody about.
 *
 * The temperature form is the one place a typo has physical consequences, so it
 * is asserted on the request it produces rather than on the field's value.
 */

import { setLocale, translate } from "@/lib/locale";
import "@testing-library/jest-dom/vitest";
import { act, fireEvent, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from "vitest";

import { clearLogin, isLoggedIn, retirePrivateSessionScope, storeLogin } from "@/lib/auth-store";
import { PrinterDetailPage } from "@/components/printer-detail";
import {
  aMaterialSlot,
  aDuetPrinter,
  aFlashforgePrinter,
  aPrinter,
  aPrintJob,
  aPrinterFile,
  aPrinterDiagnostics,
  printerAccess,
  printerCapabilities,
} from "@/test-support/factories";
import {
  adminSession,
  json,
  memberSession,
  renderApp,
  type RenderAppOptions,
  type RouteAnswer,
} from "@/test-support/render";
import { printerKeys } from "@/features/printers/queries";
import { queryClient } from "@/lib/query-client";
import { printerArtwork } from "@/lib/orca-printer-images";
import { writePrinterCardImagePreference } from "@/lib/printer-card-display";
import { setEventSocketFactory, type EventSocket } from "@/lib/events";
import type { CameraCatalog } from "@/lib/api/printer-cameras";
import type { MeterRead } from "@/lib/api/energy";
import type { EnergyAlertsRead } from "@/lib/api/energy-alerts";
import type { TariffSchedule } from "@/lib/api/energy-tariffs";
import type { PrinterFailureAlerts } from "@/lib/api/failure-alerts";
import type { MoonrakerConfigRead, PrinterRead, PrinterSnapshot } from "@/types";

/**
 * jsdom has no WebSocket, and the live snapshot is the *only* source of the
 * print state the controls key off — so a socket that merely exists is not
 * enough. This one records itself so a test can push the snapshot the printer
 * would have sent.
 */
class FakeSocket {
  static latest: FakeSocket | null = null;
  static instances: FakeSocket[] = [];
  onopen: (() => void) | null = null;
  onclose: (() => void) | null = null;
  onerror: (() => void) | null = null;
  onmessage: ((event: { data: string }) => void) | null = null;
  readyState = 1;

  constructor() {
    FakeSocket.latest = this;
    FakeSocket.instances.push(this);
  }

  close = vi.fn<() => void>(() => this.onclose?.());
  send() {}
}

/** Push the snapshot the printer would have sent over the live socket. */
async function pushSnapshot(data: PrinterSnapshot) {
  await waitFor(() => expect(FakeSocket.latest?.onmessage).not.toBeNull());
  act(() => {
    FakeSocket.latest?.onmessage?.({ data: JSON.stringify({ type: "snapshot", data }) });
  });
}

/**
 * The body of the last temperature request. Several POSTs go out per gesture, so
 * matching the prefix alone reads whichever one happened to be last.
 */
function temperatureBody(
  requestsWithMethod: (method: string) => { url: string; body: string }[],
): string {
  return (
    requestsWithMethod("POST")
      .filter((call) => call.url.includes("temperature"))
      .at(-1)?.body ?? "{}"
  );
}

/** A printer mid-print, as the live socket reports it. */
const PRINTING = { print_stats: { state: "printing", print_duration: 60, total_duration: 600 } };

const EMPTY_HEATER_HISTORY = { sample_interval_ms: 1000, extruder: [], heater_bed: [] };

const NOT_WATCHED = {
  enabled: false,
  sensitivity: "normal",
  status: "off",
  checked_at: null,
  alert: null,
} satisfies PrinterFailureAlerts;

const cameraAccessDenied = () => json({ detail: "camera_permission_denied" }, 403);

const REPORTED_CONFIG = {
  printer_id: 4,
  klipper_config: {
    configfile: {
      config: {
        extruder: { nozzle_diameter: "0.4" },
        "gcode_macro START_PRINT": { gcode: "G28\n  G1 Z10", defaults: { offsets: [0, false] } },
      },
      settings: { extruder: { nozzle_diameter: 0.4 } },
      save_config_pending: false,
    },
  },
  moonraker_config: { config: { server: { port: "7125" } } },
  server_info: { klippy_connected: true },
  printer_info: { hostname: "voron" },
} satisfies MoonrakerConfigRead;

const READY = {
  webhooks: { state: "ready" },
  print_stats: { state: "standby" },
  toolhead: { position: [20, 30, 2], homed_axes: "xyz", extruder: "extruder" },
  extruder: { temperature: 23, can_extrude: false },
  fan: { speed: 0 },
  gcode_move: {
    absolute_coordinates: true,
    absolute_extrude: true,
    speed_factor: 1,
    extrude_factor: 1,
  },
} satisfies PrinterSnapshot;

function renderPrinter(options: RenderAppOptions & { printer?: PrinterRead } = {}) {
  const { printer = aPrinter({ id: 4, name: "Voron" }), routes = {}, ...rest } = options;
  return renderApp(<PrinterDetailPage printerId={4} initialPrinter={printer} />, {
    routes: {
      "GET /api/v1/printers/4": json(printer),
      "GET /api/v1/printers/4/cameras": cameraAccessDenied,
      "GET /api/v1/printers/4/failure-alerts": json(NOT_WATCHED),
      "GET /api/v1/printers/4/jobs": json([]),
      "GET /api/v1/printers/4/files": json([]),
      "GET /api/v1/printers/4/status": json({ state: "ready" }),
      "GET /api/v1/printers/4/diagnostics": json(aPrinterDiagnostics()),
      "GET /api/v1/printers/4/config": json(REPORTED_CONFIG),
      // The live socket is opened against a short-lived ticket, so the page
      // cannot reach a snapshot at all without this one.
      "POST /api/v1/printers/4/ws-ticket": json({ ticket: "t", expires_in: 60 }),
      "GET /api/v1/printers/4/console": json([]),
      "GET /api/v1/printers/4/macros": json([]),
      "GET /api/v1/printers/4/heater-history": json(EMPTY_HEATER_HISTORY),
      "GET /api/v1/printers/4/bed-mesh": json({ state: "unconfigured" }),
      "GET /api/v1/printers/4/bed-mesh/measurement": json({ supported: false }),
      "GET /api/v1/printers/4/material-state": json({ slots: [], tools: [] }),
      ...routes,
    },
    ...rest,
  });
}

let eventSocket: EventSocket;

beforeEach(() => {
  window.localStorage.clear();
  FakeSocket.latest = null;
  FakeSocket.instances = [];
  vi.stubGlobal("WebSocket", FakeSocket);
  eventSocket = { onopen: null, onclose: null, onmessage: null, send() {}, close() {} };
  setEventSocketFactory(async () => eventSocket);
});

afterEach(() => {
  setLocale("en");
  vi.unstubAllGlobals();
});

describe("PrinterDetailPage", () => {
  beforeAll(async () => {
    await import("@/components/printer-page/printer-diagnostics-tab");
  });

  describe("what it shows", () => {
    it("keeps the printer status usable when the camera response is invalid", async () => {
      const app = renderPrinter({
        routes: { "GET /api/v1/printers/4/cameras": json({ detail: "invalid camera response" }) },
      });
      await waitFor(() =>
        expect(app.requestsWithMethod("GET").some((call) => call.url.endsWith("/cameras"))).toBe(
          true,
        ),
      );
      expect(await screen.findByRole("heading", { name: /^Voron$/ })).toBeVisible();
      expect(screen.queryByRole("tab", { name: "Cameras" })).toBeNull();
    });

    it("stages a loaded macro for an explicit console submission", async () => {
      const user = userEvent.setup();
      const app = renderPrinter({
        routes: {
          "GET /api/v1/printers/4/macros": json(["PARK"]),
          "POST /api/v1/printers/4/console": json({}),
        },
      });
      await pushSnapshot(READY);
      await user.click(await screen.findByRole("button", { name: "PARK" }));
      const field = screen.getByRole("textbox", { name: "G-code command" });
      expect(field).toHaveFocus();
      expect(field).toHaveValue("PARK");
      const writes = () =>
        app.requestsWithMethod("POST").filter((call) => call.url.endsWith("/console"));
      expect(writes()).toHaveLength(0);
      await user.type(field, " X=12{Enter}");
      await waitFor(() =>
        expect(writes().map((call) => JSON.parse(call.body))).toEqual([{ command: "PARK X=12" }]),
      );
      expect(await screen.findByText("Command acknowledged")).toBeVisible();
    });

    it.each([
      {
        macros: ["END_PRINT", "M600"],
        hint: "While it prints, only M600 (filament change) can be chosen.",
      },
      { macros: ["END_PRINT"], hint: "Macros can be chosen when the print pauses or ends." },
    ])("holds $macros during a print, except a filament change", async ({ macros, hint }) => {
      renderPrinter({ routes: { "GET /api/v1/printers/4/macros": json(macros) } });
      await pushSnapshot({ ...READY, ...PRINTING });
      const panel = within(screen.getByRole("region", { name: "Macros" }));

      expect(await panel.findByText(hint)).toBeVisible();
      const open = panel
        .getAllByRole("button")
        .filter((button) => !button.hasAttribute("disabled"))
        .map((button) => button.textContent);
      expect(open).toEqual(["Refresh macros", ...macros.filter((name) => name === "M600")]);
    });

    it("offers every macro while the print is paused", async () => {
      renderPrinter({ routes: { "GET /api/v1/printers/4/macros": json(["LOAD_FILAMENT"]) } });
      await pushSnapshot({ ...READY, print_stats: { state: "paused" } });

      expect(await screen.findByRole("button", { name: "LOAD_FILAMENT" })).toBeEnabled();
    });

    it("copies the address of a Klipper printer from its machine panel", async () => {
      const user = userEvent.setup();
      const copied = vi.spyOn(navigator.clipboard, "writeText");
      const printer = aPrinter({ id: 4, moonraker_url: "http://voron.example:7125" });
      renderPrinter({ printer });
      const machine = within(await screen.findByRole("region", { name: "Machine" }));

      expect(await machine.findByText("voron.example:7125")).toBeVisible();
      await user.click(machine.getByRole("button", { name: "Copy Address" }));

      expect(copied).toHaveBeenCalledWith("http://voron.example:7125");
    });

    it("respects the operator’s local artwork preference", async () => {
      writePrinterCardImagePreference(true);
      renderPrinter({ printer: aPrinter({ id: 4, model_name: "Unknown custom printer" }) });
      const machine = await screen.findByRole("region", { name: "Machine" });
      expect(machine.querySelector("img")).toHaveAttribute("src", printerArtwork(null).imageUrl);

      act(() => writePrinterCardImagePreference(false));
      expect(machine.querySelector("img")).toBeNull();
    });

    it("explains the offline command requirement", async () => {
      renderPrinter({ printer: aPrinter({ id: 4, status: "offline" }) });
      expect(await screen.findByRole("spinbutton", { name: "Hotend target" })).toBeDisabled();
      expect(
        await screen.findByText(
          "Printer is offline. Check its address and connection before sending commands.",
        ),
      ).toBeVisible();
    });

    it.each(["bambu_lan", "octoprint"] as const)(
      "lists the limits of %s in diagnostics only",
      async (provider) => {
        const user = userEvent.setup();
        const note = "Raw G-code controls and measured filament consumption are unavailable.";
        renderPrinter({
          printer: aPrinter({
            id: 4,
            provider,
            capabilities: printerCapabilities({
              support_notes: [note],
              can_send_gcode: false,
            }),
          }),
        });

        for (const tab of ["Settings", "Files"]) {
          await user.click(await screen.findByRole("tab", { name: tab }));
          expect(screen.queryByText(note)).not.toBeInTheDocument();
        }
        await user.click(screen.getByRole("tab", { name: "Diagnostics" }));
        expect(
          within(await screen.findByRole("region", { name: "Provider support" })).getByText(note),
        ).toBeVisible();
      },
    );

    it("replaces raw file transport text with recovery guidance", async () => {
      const user = userEvent.setup();
      renderPrinter({
        printer: aPrinter({
          id: 4,
          status: "offline",
          last_error: "transport error: All connection attempts failed",
        }),
      });

      await user.click(await screen.findByRole("tab", { name: "Files" }));

      expect(
        await screen.findByText(
          "Could not connect to the printer. Check its address and network connection, then retry.",
        ),
      ).toBeVisible();
      expect(
        screen.queryByText("transport error: All connection attempts failed"),
      ).not.toBeInTheDocument();
    });

    it("keeps transport detail in Diagnostics", async () => {
      const user = userEvent.setup();
      renderPrinter({
        printer: aPrinter({
          id: 4,
          status: "offline",
          last_error: "transport error: All connection attempts failed",
        }),
      });

      await user.click(await screen.findByRole("tab", { name: "Diagnostics" }));

      expect(
        await screen.findByText("transport error: All connection attempts failed"),
      ).toBeVisible();
    });

    it("names the printer", async () => {
      renderPrinter();

      expect(await screen.findByText("Voron")).toBeInTheDocument();
    });

    it.each(["standby", "complete"])("hides stale job data in state %s", async (state) => {
      renderPrinter();
      await pushSnapshot({
        print_stats: { state, filename: "previous.gcode" },
        virtual_sdcard: { progress: 1 },
      });

      expect(await screen.findByText("No active print")).toBeInTheDocument();
      expect(screen.queryByText("previous.gcode")).not.toBeInTheDocument();
      expect(screen.queryByRole("button", { name: "Pause" })).not.toBeInTheDocument();
    });

    it("does not infer idle before receiving a status", async () => {
      renderPrinter();

      expect(await screen.findByText("Waiting for printer status")).toBeInTheDocument();
    });

    it("gates targeted queueing by print access", async () => {
      renderPrinter({
        printer: aPrinter({
          id: 4,
          access: printerAccess({
            role: "view",
            can_print: false,
            can_control: false,
            can_admin: false,
          }),
        }),
      });
      await screen.findByText("Voron");

      expect(screen.queryByRole("button", { name: "Add to queue" })).not.toBeInTheDocument();
    });

    it("gates targeted queueing by provider capability", async () => {
      renderPrinter({
        printer: aPrinter({ id: 4, capabilities: printerCapabilities({ can_upload: false }) }),
      });
      await screen.findByText("Voron");

      expect(screen.queryByRole("button", { name: "Add to queue" })).not.toBeInTheDocument();
    });

    it("opens on the status tab", async () => {
      renderPrinter();

      expect(await screen.findByRole("tab", { name: "Status" })).toHaveAttribute(
        "aria-selected",
        "true",
      );
    });

    it("stays rendered when the live socket never opens", async () => {
      // "The socket is down" and "the printer is gone" are different situations,
      // and only one of them is worth alarming somebody about.
      renderPrinter();

      expect(await screen.findByText("Voron")).toBeInTheDocument();
    });
  });

  describe("the tabs", () => {
    it.each([
      { name: "Virtual Klipper", provider: "moonraker", variant: null, inventory: true },
      { name: "Bambu P1S", provider: "bambu_lan", variant: null, inventory: true },
      { name: "OctoPrint Virtual Marlin", provider: "octoprint", variant: null, inventory: true },
      { name: "Original MK4", provider: "prusalink", variant: null, inventory: true },
      { name: "MINI+", provider: "prusalink", variant: null, inventory: true },
      { name: "MK4S", provider: "prusalink", variant: null, inventory: true },
      { name: "CORE One", provider: "prusalink", variant: null, inventory: true },
      { name: "Neptune 4", provider: "moonraker", variant: "elegoo_neptune4", inventory: true },
      {
        name: "Neptune 4 Plus",
        provider: "moonraker",
        variant: "elegoo_neptune4",
        inventory: true,
      },
      {
        name: "Centauri Carbon",
        provider: "elegoo_centauri",
        variant: "elegoo_centauri_carbon",
        inventory: false,
      },
      {
        name: "Centauri Carbon 2",
        provider: "elegoo_centauri",
        variant: "elegoo_centauri_carbon_2",
        inventory: false,
      },
    ] as const)(
      "offers the supported file workflow on $name",
      async ({ name, provider, variant, inventory }) => {
        renderPrinter({
          printer: aPrinter({
            id: 4,
            name,
            provider,
            provider_variant: variant,
            capabilities: printerCapabilities({ can_upload: true, can_list_files: inventory }),
          }),
        });
        expect(await screen.findByRole("heading", { name })).toBeVisible();
        expect(screen.queryByRole("tab", { name: "Config" }) !== null).toBe(
          provider === "moonraker",
        );
        await userEvent.click(screen.getByRole("tab", { name: "Files" }));
        expect(await screen.findByRole("button", { name: "Upload from library" })).toBeEnabled();
        expect(screen.queryByRole("button", { name: "Sync printer files" }) !== null).toBe(
          inventory,
        );
      },
    );

    it("shows the printer's files", async () => {
      const user = userEvent.setup();
      renderPrinter();
      await screen.findByText("Voron");

      await user.click(screen.getByRole("tab", { name: "Files" }));

      expect(await screen.findByText("No printer files synced yet.")).toBeInTheDocument();
    });

    it("shows the print history", async () => {
      const user = userEvent.setup();
      renderPrinter();
      await screen.findByText("Voron");

      await user.click(screen.getByRole("tab", { name: "Jobs" }));

      expect(await screen.findByText("No print jobs yet.")).toBeInTheDocument();
    });

    it("opens the selected job evidence on demand", async () => {
      renderPrinter({
        routes: {
          "GET /api/v1/printers/4/jobs": json([
            aPrintJob({ printer_id: 4, remote_filename: "mount.gcode" }),
          ]),
        },
      });
      await userEvent.click(await screen.findByRole("tab", { name: "Jobs" }));
      expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
      await userEvent.click(await screen.findByRole("button", { name: "Evidence" }));
      expect(screen.getByRole("dialog", { name: "mount.gcode" })).toHaveTextContent(
        "Exactly reproducible",
      );
    });

    it("offers the settings tab to an admin", async () => {
      renderPrinter();

      expect(await screen.findByRole("tab", { name: "Settings" })).toBeInTheDocument();
    });

    it("keeps the settings tab from someone who may only view", async () => {
      // The tab is where the credentials live, so hiding it is the boundary
      // rather than a convenience.
      renderPrinter({
        printer: aPrinter({ id: 4, name: "Voron", access: printerAccess({ can_admin: false }) }),
      });

      await screen.findByText("Voron");
      expect(screen.queryByRole("tab", { name: "Settings" })).toBeNull();
    });
  });

  describe("printer workspace sections", () => {
    it("gives the vault administrator an on-demand ownership check", async () => {
      const path = "/api/v1/spoolman/printers/4/ownership";
      const app = renderPrinter({
        at: "/?tab=materials",
        routes: {
          [`GET ${path}`]: json({
            printer_id: 4,
            owner: "native",
            reason: "native_active",
            observed_at: new Date().toISOString(),
            fresh_until: new Date(Date.now() + 30_000).toISOString(),
            active_spool_id: 45,
          }),
        },
      });
      const check = await screen.findByRole("button", { name: "Check ownership" });
      const ownershipReads = () =>
        app.requestsWithMethod("GET").filter(({ url }) => url.endsWith(path));

      expect(ownershipReads()).toHaveLength(0);
      await userEvent.click(check);

      await waitFor(() => expect(ownershipReads()).toHaveLength(1));
    });

    it("keeps ownership inspection out of shared printer-admin grants", async () => {
      const app = renderPrinter({
        at: "/?tab=materials",
        auth: memberSession(),
        printer: aPrinter({ id: 4, access: printerAccess({ role: "admin", can_admin: true }) }),
      });

      expect(await screen.findByRole("region", { name: "Materials & tools" })).toBeVisible();
      expect(screen.queryByRole("button", { name: "Check ownership" })).toBeNull();
      expect(app.requestsWithMethod("GET").some(({ url }) => url.endsWith("/ownership"))).toBe(
        false,
      );
    });

    it("opens the unified workspace from a maintenance bookmark", async () => {
      renderPrinter({
        at: "/?tab=maintenance",
        routes: {
          "GET /api/v1/fleet/printers/4/maintenance-windows": json([]),
          "GET /api/v1/fleet/printers/4/maintenance-log": json([]),
        },
      });
      expect(
        await screen.findByRole("tab", { name: "Materials & maintenance", selected: true }),
      ).toBeVisible();
      expect(
        await within(screen.getByRole("region", { name: "Maintenance" })).findByRole("button", {
          name: "Plan maintenance",
        }),
      ).toBeVisible();
      expect(screen.getByRole("region", { name: "Materials & tools" })).toBeVisible();
    });

    it("keeps maintenance actions out of a print-role material workspace", async () => {
      const app = renderPrinter({
        at: "/?tab=materials",
        printer: aPrinter({
          id: 4,
          access: printerAccess({
            role: "print",
            can_print: true,
            can_control: false,
            can_admin: false,
          }),
        }),
      });
      expect(await screen.findByRole("button", { name: "Add feed" })).toBeEnabled();
      expect(screen.queryByRole("region", { name: "Maintenance" })).not.toBeInTheDocument();
      expect(app.requestsWithMethod("GET").some((call) => call.url.includes("maintenance-"))).toBe(
        false,
      );
    });

    it("omits the empty detail column from healthy diagnostics", async () => {
      renderPrinter({
        at: "/?tab=diagnostics",
        locale: "es",
        routes: {
          "GET /api/v1/printers/4/diagnostics": json(
            aPrinterDiagnostics({
              checks: ["configuration", "provider_info", "live_status"].map((name) => ({
                name,
                ok: true,
                detail: " ",
              })),
            }),
          ),
        },
      });
      const table = within(await screen.findByRole("table"));
      expect(table.getAllByRole("columnheader")).toHaveLength(2);
      expect(table.getByRole("rowheader", { name: "Configuración de la conexión" })).toBeVisible();
      expect(table.getByRole("rowheader", { name: "Información de la impresora" })).toBeVisible();
      expect(table.getByRole("rowheader", { name: "Estado en directo" })).toBeVisible();
    });

    it("keeps the detail column for a code-only check", async () => {
      renderPrinter({
        at: "/?tab=diagnostics",
        routes: {
          "GET /api/v1/printers/4/diagnostics": json(
            aPrinterDiagnostics({
              ok: false,
              checks: [
                { name: "custom_provider_check", ok: false, code: "provider_transport_error" },
              ],
            }),
          ),
        },
      });
      const table = within(await screen.findByRole("table", { name: "Connection check results" }));
      expect(table.getByRole("columnheader", { name: "Detail" })).toBeVisible();
      expect(table.getByRole("rowheader", { name: "custom_provider_check" })).toBeVisible();
      expect(table.getByText("provider_transport_error")).toBeVisible();
    });

    it("shows the failed diagnostic check with its service detail", async () => {
      renderPrinter({
        at: "/?tab=diagnostics",
        routes: {
          "GET /api/v1/printers/4/diagnostics": json(
            aPrinterDiagnostics({
              ok: false,
              checks: [
                {
                  name: "Provider connection",
                  ok: false,
                  detail: "Connection timed out",
                  code: "provider_transport_error",
                },
              ],
            }),
          ),
        },
      });
      const table = await screen.findByRole("table", { name: "Connection check results" });
      const failed = within(table).getByRole("row", { name: /Provider connection/ });
      expect(failed).toHaveTextContent("Failed");
      expect(failed).toHaveTextContent("Connection timed out");
      expect(failed).toHaveTextContent("provider_transport_error");
    });

    it("tells the operator to use an IP when a .local address does not resolve", async () => {
      renderPrinter({
        at: "/?tab=diagnostics",
        routes: {
          "GET /api/v1/printers/4/diagnostics": json(
            aPrinterDiagnostics({
              ok: false,
              checks: [
                { name: "configuration", ok: true },
                {
                  name: "address",
                  ok: false,
                  detail: "mk4.local",
                  code: "printer_mdns_host_unresolved",
                },
              ],
            }),
          ),
        },
      });
      const table = await screen.findByRole("table", { name: "Connection check results" });
      const failed = within(table).getByRole("row", { name: /Printer address/ });
      expect(failed).toHaveTextContent("Failed");
      expect(
        await within(failed).findByText(
          "PrintStash can't find this .local name. It works only when PrintStash runs directly on your network and the printer is on. Enter the printer's IP address instead.",
        ),
      ).toBeVisible();
      expect(failed).toHaveTextContent("mk4.local");
    });

    it("suggests checking the spelling when another name does not resolve", async () => {
      renderPrinter({
        at: "/?tab=diagnostics",
        routes: {
          "GET /api/v1/printers/4/diagnostics": json(
            aPrinterDiagnostics({
              ok: false,
              checks: [
                {
                  name: "address",
                  ok: false,
                  detail: "voron.lan",
                  code: "printer_host_unresolved",
                },
              ],
            }),
          ),
        },
      });
      const table = await screen.findByRole("table", { name: "Connection check results" });
      const failed = within(table).getByRole("row", { name: /Printer address/ });
      expect(
        await within(failed).findByText(
          "PrintStash can't resolve this name. Check the spelling, or enter the printer's IP address instead.",
        ),
      ).toBeVisible();
    });

    it("says nothing that its table already says", async () => {
      renderPrinter({
        at: "/?tab=diagnostics",
        routes: {
          "GET /api/v1/printers/4/diagnostics": json(
            aPrinterDiagnostics({
              ok: false,
              unsupported_actions: ["send_gcode", "emergency_stop"],
              checks: [
                {
                  name: "developer_mode",
                  ok: false,
                  detail: "bambu_developer_mode_off",
                  code: "bambu_developer_mode_off",
                },
              ],
            }),
          ),
        },
      });

      expect(await screen.findAllByText("bambu_developer_mode_off")).toHaveLength(1);
      const support = within(await screen.findByRole("region", { name: "Provider support" }));
      expect(support.getByText("Unavailable · emergency stop")).toBeVisible();
    });

    it("retries diagnostics after a failed request", async () => {
      const user = userEvent.setup();
      const app = renderPrinter({
        at: "/?tab=diagnostics",
        routes: {
          "GET /api/v1/printers/4/diagnostics": json({ detail: "provider_transport_error" }, 503),
        },
      });
      const diagnostics = within(await screen.findByRole("region", { name: "Connection checks" }));
      const retry = await diagnostics.findByRole("button", { name: "Retry" });
      app.route({ "GET /api/v1/printers/4/diagnostics": json(aPrinterDiagnostics()) });
      await user.click(retry);
      expect(await diagnostics.findByText("Provider reachable")).toBeVisible();
      expect(diagnostics.getByText(/Last checked/)).toBeVisible();
    });
  });

  describe("what the user may do", () => {
    it("offers pause to someone who may control the printer", async () => {
      renderPrinter();
      await screen.findByText("Voron");

      await pushSnapshot(PRINTING);

      expect(await screen.findByRole("button", { name: /Pause/ })).toBeEnabled();
    });

    it("withholds pause from someone who may only view", async () => {
      // The control stays visible and says why. A missing button reads as a
      // broken page; a disabled one reads as "not yours".
      renderPrinter({
        printer: aPrinter({
          id: 4,
          name: "Voron",
          access: printerAccess({ can_print: false, can_control: false, can_admin: false }),
        }),
      });
      await screen.findByText("Voron");

      await pushSnapshot(PRINTING);

      expect(await screen.findByRole("button", { name: "Pause" })).toBeDisabled();
      expect(screen.getByRole("button", { name: "Cancel print…" })).toBeDisabled();
    });

    it("withholds a control the provider cannot perform", async () => {
      // A button that answers 409 reads as the printer being broken rather than
      // as the action being unsupported.
      renderPrinter({
        printer: aPrinter({
          id: 4,
          name: "Voron",
          capabilities: printerCapabilities({ can_pause: false }),
        }),
      });
      await screen.findByText("Voron");

      await pushSnapshot(PRINTING);

      expect(screen.queryByRole("button", { name: "Pause" })).not.toBeInTheDocument();
    });

    it("withholds pause from a printer that is not printing", async () => {
      renderPrinter();
      await screen.findByText("Voron");

      await pushSnapshot({ print_stats: { state: "paused" } });

      expect(screen.queryByRole("button", { name: /Pause/ })).not.toBeInTheDocument();
    });

    it("offers resume to a paused printer", async () => {
      renderPrinter();
      await screen.findByText("Voron");

      await pushSnapshot({ print_stats: { state: "paused" } });

      expect(await screen.findByRole("button", { name: /Resume/ })).toBeEnabled();
    });
  });

  describe("controlling a print", () => {
    it("asks the printer to pause", async () => {
      const user = userEvent.setup();
      const { requestsWithMethod } = renderPrinter({
        routes: { "POST /api/v1/printers/4/pause": json({ ok: true }) },
      });
      await screen.findByText("Voron");
      await pushSnapshot(PRINTING);

      await user.click(await screen.findByRole("button", { name: /Pause/ }));

      await waitFor(() =>
        expect(requestsWithMethod("POST").some((call) => call.url.includes("/pause"))).toBe(true),
      );
    });

    it("relocalizes a rejected pause beside the measured print state", async () => {
      const user = userEvent.setup();
      const pending = Promise.withResolvers<Response>();
      renderPrinter({ routes: { "POST /api/v1/printers/4/pause": () => pending.promise } });
      await pushSnapshot({ print_stats: { state: "printing", filename: "bracket.gcode" } });
      const job = within(screen.getByRole("region", { name: "Current job" }));

      await user.click(job.getByRole("button", { name: "Pause" }));
      expect(job.getByText("Sending command…")).toBeVisible();
      expect(job.getByText("bracket.gcode")).toBeVisible();
      expect(job.getByRole("button", { name: "Cancel print…" })).toBeDisabled();

      await act(async () => pending.resolve(json({ detail: "printer_not_ready" }, 409)));
      expect(job.getByRole("alert")).toHaveTextContent("The printer is not ready.");
      expect(job.getByText("printing")).toBeVisible();
      expect(job.getByRole("button", { name: "Pause" })).toBeEnabled();
      act(() => setLocale("zh-CN"));

      expect(job.getByRole("alert")).toHaveTextContent(
        translate("zh-CN", "The printer is not ready. Check its live status."),
      );
    });

    it("asks the printer to cancel only after the person confirms", async () => {
      const user = userEvent.setup();
      const { requestsWithMethod } = renderPrinter({
        routes: { "POST /api/v1/printers/4/cancel": json({ ok: true }) },
      });
      await screen.findByText("Voron");
      await pushSnapshot(PRINTING);

      await user.click(await screen.findByRole("button", { name: /Cancel/ }));
      const dialog = await screen.findByRole("dialog", { name: "Cancel this print?" });
      expect(requestsWithMethod("POST").some((call) => call.url.includes("/cancel"))).toBe(false);
      await user.click(within(dialog).getByRole("button", { name: "Cancel print" }));

      await waitFor(() =>
        expect(requestsWithMethod("POST").some((call) => call.url.includes("/cancel"))).toBe(true),
      );
    });

    it("shows how far along the print is", async () => {
      renderPrinter();
      await screen.findByText("Voron");

      await pushSnapshot({ ...PRINTING, virtual_sdcard: { progress: 0.1 } });
      expect(await screen.findByText("10%")).toBeVisible();
    });
  });

  describe("setting a temperature", () => {
    it("sends the hotend target the user typed", async () => {
      const user = userEvent.setup();
      const { requestsWithMethod } = renderPrinter({
        routes: { "POST /api/v1/printers/4/temperature": json({ ok: true }) },
      });
      await screen.findByText("Voron");

      await pushSnapshot(READY);
      const inputs = screen.getAllByPlaceholderText("°C");
      await user.type(inputs[0], "215");
      await user.click(
        screen.getByRole("button", {
          name: "Set Hotend target",
        }),
      );

      await waitFor(() =>
        expect(
          JSON.parse(
            requestsWithMethod("POST").find((call) => call.url.includes("temperature"))?.body ??
              "{}",
          ),
        ).toMatchObject({ target: 215 }),
      );
    });

    it("sends the bed target separately from the hotend", async () => {
      // One request per heater; sending both under one name is how a bed ends
      // up at an extruder temperature.
      const user = userEvent.setup();
      const { requestsWithMethod } = renderPrinter({
        routes: { "POST /api/v1/printers/4/temperature": json({ ok: true }) },
      });
      await screen.findByText("Voron");

      await pushSnapshot(READY);
      await user.type(screen.getAllByPlaceholderText("°C")[1], "60");
      await user.click(
        screen.getByRole("button", {
          name: "Set Bed target",
        }),
      );

      await waitFor(() =>
        expect(JSON.parse(temperatureBody(requestsWithMethod))).toMatchObject({
          heater: "bed",
          target: 60,
        }),
      );
    });

    it.each(["printing", "paused"])("sets an individual target during a %s job", async (state) => {
      const user = userEvent.setup();
      const app = renderPrinter({
        routes: { "POST /api/v1/printers/4/temperature": json({ ok: true }) },
      });
      await pushSnapshot({ ...READY, print_stats: { state } });

      const thermal = within(screen.getByRole("region", { name: "Temperatures" }));
      await user.type(thermal.getByRole("spinbutton", { name: "Bed target" }), "55{Enter}");

      expect(await thermal.findByText("Target command sent for 55 °C")).toBeVisible();
      expect(JSON.parse(temperatureBody(app.requestsWithMethod))).toEqual({
        heater: "bed",
        target: 55,
      });
    });

    it("relocalizes a heater receipt with its original target", async () => {
      const user = userEvent.setup();
      renderPrinter({ routes: { "POST /api/v1/printers/4/temperature": json({ ok: true }) } });
      await pushSnapshot(READY);
      const thermal = within(screen.getByRole("region", { name: "Temperatures" }));
      await user.type(thermal.getByRole("spinbutton", { name: "Bed target" }), "55.5{Enter}");
      expect(await thermal.findByText("Target command sent for 55.5 °C")).toBeVisible();

      act(() => setLocale("de"));

      expect(
        thermal.getByText(
          translate("de", "Target command sent for {value1} °C", {
            value1: "55,5",
          }),
        ),
      ).toBeVisible();
    });

    it("keeps paired heater actions unavailable during a paused print", async () => {
      renderPrinter();
      await pushSnapshot({ ...READY, print_stats: { state: "paused" } });
      const thermal = within(screen.getByRole("region", { name: "Temperatures" }));

      expect(thermal.getByRole("button", { name: "Preheat" })).toBeDisabled();
      expect(thermal.getByRole("button", { name: "Cooldown" })).toBeDisabled();
    });

    it("announces a pending target without allowing another write", async () => {
      const user = userEvent.setup();
      const pending = Promise.withResolvers<Response>();
      const app = renderPrinter({
        routes: { "POST /api/v1/printers/4/temperature": () => pending.promise },
      });
      await pushSnapshot({ ...READY, ...PRINTING });
      const thermal = within(screen.getByRole("region", { name: "Temperatures" }));
      await user.type(thermal.getByRole("spinbutton", { name: "Hotend target" }), "210{Enter}");

      expect(thermal.getByText("Sending command…")).toBeVisible();
      expect(thermal.getByRole("spinbutton", { name: "Bed target" })).toHaveAttribute("readonly");
      expect(thermal.getByRole("button", { name: "Set Hotend target" })).toBeDisabled();
      expect(
        app.requestsWithMethod("POST").filter((call) => call.url.endsWith("/temperature")),
      ).toHaveLength(1);
      await act(async () => pending.resolve(json({ ok: true })));
      expect(thermal.getByText("Target command sent for 210 °C")).toBeVisible();
    });

    it("keeps a keyboard draft through a newer measured target", async () => {
      const user = userEvent.setup();
      renderPrinter();
      await pushSnapshot({ ...READY, heater_bed: { temperature: 32, target: 60 } });
      const target = screen.getByRole("spinbutton", { name: "Bed target" });
      await user.type(target, "65");
      await pushSnapshot({ heater_bed: { temperature: 33, target: 62 } });
      expect(target).toHaveFocus();
      expect(target).toHaveValue(65);
      expect(screen.getByText("Target 62 °C")).toBeVisible();
    });

    it("keeps a rejected target editable with accessible feedback", async () => {
      const user = userEvent.setup();
      renderPrinter({
        routes: {
          "POST /api/v1/printers/4/temperature": json({ detail: "printer_not_ready" }, 409),
        },
      });
      await pushSnapshot({ ...READY, print_stats: { state: "paused" } });
      const thermal = within(screen.getByRole("region", { name: "Temperatures" }));
      const target = thermal.getByRole("spinbutton", { name: "Hotend target" });
      await user.type(target, "210{Enter}");

      expect(await thermal.findByRole("alert")).toHaveTextContent("The printer is not ready.");
      expect(target).toHaveValue(210);
      expect(target).toBeEnabled();
    });
  });

  describe("preheating", () => {
    it.each([
      { hotend: 195, bed: 50, marked: [], now: "Now 195 / 50 °C" },
      { hotend: 240, bed: 80, marked: ["PETG 240 / 80 °C"], now: "Now 240 / 80 °C" },
    ])(
      "marks the preset a print really uses at $hotend / $bed",
      async ({ hotend, bed, marked, now }) => {
        renderPrinter();
        await pushSnapshot({
          ...READY,
          ...PRINTING,
          extruder: { temperature: hotend, target: hotend },
          heater_bed: { temperature: bed, target: bed },
        });

        const presets = within(screen.getByRole("group", { name: "Material preset" }));
        expect(presets.getByText(now)).toBeVisible();
        expect(presets.queryAllByRole("radio", { checked: true })).toEqual(
          marked.map((name) => presets.getByRole("radio", { name })),
        );
      },
    );

    it("asks for a material before it preheats", async () => {
      renderPrinter();
      await pushSnapshot(READY);

      expect(screen.queryByRole("radio", { checked: true })).toBeNull();
      expect(screen.getByRole("button", { name: "Preheat" })).toBeDisabled();
      expect(screen.queryByText(/^Now /)).toBeNull();
    });

    it("sets both heaters for the chosen material", async () => {
      // A preset is one gesture standing for two heaters; setting only the
      // hotend leaves the bed cold and the first layer will not stick.
      const user = userEvent.setup();
      const { requestsWithMethod } = renderPrinter({
        routes: { "POST /api/v1/printers/4/temperature": json({ ok: true }) },
      });
      await screen.findByText("Voron");

      await pushSnapshot(READY);
      await user.click(screen.getByRole("radio", { name: "PLA 200 / 60 °C" }));
      await user.keyboard("{ArrowRight}");
      expect(screen.getByRole("radio", { name: "PETG 240 / 80 °C" })).toBeChecked();
      expect(screen.getByRole("radio", { name: "PLA 200 / 60 °C" })).not.toBeChecked();
      expect(
        requestsWithMethod("POST").filter((call) => call.url.endsWith("/temperature")),
      ).toEqual([]);
      await user.click(screen.getByRole("button", { name: "Preheat" }));

      await waitFor(() =>
        expect(
          requestsWithMethod("POST")
            .filter((call) => call.url.includes("temperature"))
            .map((call) => JSON.parse(call.body)),
        ).toEqual([
          { heater: "extruder", target: 240 },
          { heater: "bed", target: 80 },
        ]),
      );
    });

    it("cools both heaters down together", async () => {
      const user = userEvent.setup();
      const { requestsWithMethod } = renderPrinter({
        routes: { "POST /api/v1/printers/4/temperature": json({ ok: true }) },
      });
      await screen.findByText("Voron");

      await pushSnapshot(READY);
      await user.click(screen.getByRole("button", { name: "Cooldown" }));

      await waitFor(() =>
        expect(
          requestsWithMethod("POST")
            .filter((call) => call.url.includes("temperature"))
            .map((call) => JSON.parse(call.body)),
        ).toEqual([
          { heater: "extruder", target: 0 },
          { heater: "bed", target: 0 },
        ]),
      );
    });

    it("localizes the cooldown confirmation", async () => {
      const user = userEvent.setup();
      renderPrinter({
        locale: "es",
        routes: { "POST /api/v1/printers/4/temperature": json({ ok: true }) },
      });
      await screen.findByText("Voron");

      await pushSnapshot(READY);
      await user.click(screen.getByRole("button", { name: "Enfriar" }));

      expect(await screen.findByText("Comando de enfriamiento enviado")).toBeInTheDocument();
    });

    it("offers no presets on a printer that takes no G-code", async () => {
      // Bambu in LAN mode accepts jobs but not raw commands, so a preheat
      // button there is a button that answers 409.
      renderPrinter({
        printer: aPrinter({
          id: 4,
          name: "Voron",
          capabilities: printerCapabilities({ can_send_gcode: false }),
        }),
      });

      await screen.findByText("Voron");
      expect(screen.queryByRole("spinbutton", { name: "Hotend target" })).not.toBeInTheDocument();
    });

    it("keeps preheating from someone who may not control the printer", async () => {
      renderPrinter({
        printer: aPrinter({
          id: 4,
          name: "Voron",
          access: printerAccess({ can_control: false }),
        }),
      });

      await screen.findByText("Voron");
      expect(screen.queryByRole("spinbutton", { name: "Hotend target" })).not.toBeInTheDocument();
    });
  });

  it("distinguishes coincident heater curves when both series are selected", async () => {
    const user = userEvent.setup();
    const samples = [
      { age_ms: 4000, temperature: 22, target: 0 },
      { age_ms: 5000, temperature: 22, target: 0 },
    ];
    renderPrinter({
      routes: {
        "GET /api/v1/printers/4/heater-history": json({
          sample_interval_ms: 1000,
          extruder: samples,
          heater_bed: samples,
        }),
      },
    });

    const chart = await screen.findByRole("figure", { name: "Heater history" });
    await waitFor(() => {
      const hotend = within(chart).getByRole("group", { name: "Hotend" });
      const bed = within(chart).getByRole("group", { name: "Bed" });
      const hotendLine = hotend.querySelector("polyline");
      const bedLine = bed.querySelector("polyline");
      expect(hotendLine).toBeInTheDocument();
      expect(bedLine).toBeInTheDocument();
      expect(hotendLine).not.toHaveAttribute("stroke-dasharray");
      expect(bedLine).not.toHaveAttribute("stroke-dasharray");
      expect(hotendLine).toHaveAttribute("points", bedLine?.getAttribute("points"));
    });

    const bed = screen.getByRole("button", { name: "Plot Bed" });
    await user.click(bed);
    expect(bed).toHaveAttribute("aria-pressed", "false");
    expect(chart.querySelectorAll("polyline")).toHaveLength(1);
    expect(chart).toHaveTextContent("Hotend observed range");
    expect(chart).not.toHaveTextContent("Bed observed range");
  });

  it("loads the meter only when the Energy tab opens", async () => {
    const { requests } = renderPrinter({
      routes: {
        "GET /api/v1/printers/4/energy": json({ detail: "missing" }, 404),
        "GET /api/v1/printers/4/energy-alerts": json({ detail: "missing" }, 404),
      },
    });
    await userEvent.click(await screen.findByRole("tab", { name: "Telemetry" }));
    expect(screen.queryByRole("region", { name: "Energy" })).toBeNull();
    expect(requests().some((r) => r.url.includes("/4/energy"))).toBe(false);
    await userEvent.click(screen.getByRole("tab", { name: "Energy" }));
    expect(await screen.findByRole("region", { name: "Energy" })).toBeVisible();
    await waitFor(() => expect(requests().some((r) => r.url.includes("/4/energy"))).toBe(true));
  });

  it("labels recorded temperatures separately from observed live telemetry", async () => {
    renderPrinter({
      routes: {
        "GET /api/v1/printers/4/heater-history": json({
          sample_interval_ms: 1000,
          extruder: [{ age_ms: 3000, temperature: 123, target: 200 }],
          heater_bed: [],
        }),
      },
    });

    await pushSnapshot(READY);

    const history = screen.getByRole("figure", { name: "Heater history" });
    expect(
      await within(history).findByText(
        "Moonraker history and live readings · historical times approximate",
      ),
    ).toBeVisible();
    expect(history).toHaveTextContent("23 °C to 123 °C");
  });

  it("presents a single recorded reading as a number before there is a line", async () => {
    renderPrinter({
      routes: {
        "GET /api/v1/printers/4/heater-history": json({
          sample_interval_ms: 1000,
          extruder: [{ age_ms: 3000, temperature: 123, target: 200 }],
          heater_bed: [],
        }),
      },
    });

    const history = await screen.findByRole("figure", { name: "Heater history" });
    expect(await within(history).findByText("Last observed 123 °C")).toBeVisible();
    expect(history.querySelector("circle, polyline")).not.toBeInTheDocument();
  });

  describe("reported configuration", () => {
    const fileRoutes = { "GET /api/v1/printers/4/config/files": json([]) };

    it("does not fetch configuration for a Moonraker viewer", async () => {
      const { requestsWithMethod } = renderPrinter({
        at: "/?tab=config",
        printer: aPrinter({ id: 4, access: printerAccess({ can_admin: false }) }),
      });
      expect(await screen.findByRole("figure", { name: "Heater history" })).toBeVisible();
      expect(screen.queryByRole("tab", { name: "Config" })).not.toBeInTheDocument();
      expect(requestsWithMethod("GET").some((call) => call.url.includes("/4/config"))).toBe(false);
    });

    it("searches real Klipper sections inside the configfile wrapper", async () => {
      const user = userEvent.setup();
      renderPrinter({ at: "/?tab=config", routes: fileRoutes });

      await user.click(await screen.findByRole("tab", { name: "Reported configuration" }));
      const reported = screen.getByRole("tabpanel", { name: "Reported configuration" });
      const search = await within(reported).findByRole("searchbox");
      await user.type(search, "does not exist");
      expect(within(reported).getByText("No matching sections.")).toBeVisible();
      await user.clear(search);
      await user.type(search, "start_print");
      const macro = within(reported).getByRole("button", { name: "gcode_macro START_PRINT" });
      await user.click(macro);
      expect(macro).toHaveAttribute("aria-current", "true");
      const values = within(reported).getByRole("region", { name: "gcode_macro START_PRINT" });
      expect(within(values).getByText("gcode", { exact: true })).toBeVisible();
      expect(within(values).getByText(/G28/).textContent).toBe("G28\n  G1 Z10");
      expect(within(values).getByText("offsets", { exact: true })).toBeVisible();
      expect(within(values).getByText("0", { exact: true })).toBeVisible();
      expect(within(values).getByText("false", { exact: true })).toBeVisible();
    });

    it("copies the complete source payload when the selected source changes", async () => {
      const user = userEvent.setup();
      renderPrinter({ at: "/?tab=config", routes: fileRoutes });
      await user.click(await screen.findByRole("tab", { name: "Reported configuration" }));
      await user.click(screen.getByRole("tab", { name: "Moonraker config" }));
      expect(await screen.findByRole("region", { name: "server" })).toHaveTextContent("7125");
      await user.click(screen.getByRole("button", { name: "Copy JSON" }));
      expect(JSON.parse(await navigator.clipboard.readText())).toEqual(
        REPORTED_CONFIG.moonraker_config,
      );
      await user.click(screen.getByRole("tab", { name: "Printer info" }));
      expect(screen.getByRole("region", { name: "Reported values" })).toHaveTextContent("voron");
    });

    it("retries a failed provider request from the reported configuration view", async () => {
      const user = userEvent.setup();
      const gate = Promise.withResolvers<Response>();
      const read = vi
        .fn<() => Response | Promise<Response>>()
        .mockReturnValueOnce(gate.promise)
        .mockImplementation(() => json(REPORTED_CONFIG));
      renderPrinter({
        at: "/?tab=config",
        routes: { ...fileRoutes, "GET /api/v1/printers/4/config": read },
      });
      await user.click(await screen.findByRole("tab", { name: "Reported configuration" }));
      const reported = screen.getByRole("tabpanel", { name: "Reported configuration" });
      expect(within(reported).getByRole("status")).toHaveTextContent("Loading config…");
      expect(within(reported).getByRole("button", { name: "Copy JSON" })).toBeDisabled();
      gate.resolve(json({ detail: "printer_unreachable" }, 502));
      expect(await within(reported).findByRole("alert")).toBeVisible();
      await user.click(within(reported).getByRole("button", { name: "Retry" }));
      expect(await within(reported).findByRole("region", { name: "extruder" })).toBeVisible();
    });
  });

  describe("operator controls", () => {
    it("jogs a homed axis by the selected signed distance", async () => {
      const user = userEvent.setup();
      const app = renderPrinter({
        routes: { "POST /api/v1/printers/4/jog": json({ ok: true }) },
      });
      await pushSnapshot(READY);

      await user.click(screen.getByRole("button", { name: "0.1 mm" }));
      await user.click(screen.getByRole("button", { name: "Y−" }));

      await waitFor(() =>
        expect(
          JSON.parse(
            app.requestsWithMethod("POST").find((call) => call.url.endsWith("/jog"))?.body ?? "{}",
          ),
        ).toEqual({ axis: "y", distance: -0.1 }),
      );
    });

    it("offers bed inspection to a printer viewer", async () => {
      renderPrinter({
        printer: aPrinter({
          id: 4,
          access: printerAccess({
            role: "view",
            can_control: false,
            can_print: false,
            can_admin: false,
          }),
        }),
      });

      expect(await screen.findByText("Klipper bed mesh is not configured.")).toBeVisible();
    });

    it("clears the homing instruction after all axes are reported homed", async () => {
      renderPrinter();
      await pushSnapshot({ ...READY, toolhead: { homed_axes: "x" } });
      const toolhead = within(screen.getByRole("region", { name: "Toolhead" }));
      expect(toolhead.getByText("Home an axis before moving it.")).toBeVisible();
      await pushSnapshot(READY);
      expect(toolhead.queryByText("Home an axis before moving it.")).not.toBeInTheDocument();
    });

    it("keeps unhomed axes disabled", async () => {
      renderPrinter();
      await pushSnapshot({ ...READY, toolhead: { homed_axes: "x" } });

      expect(screen.getByRole("button", { name: "X+" })).toBeEnabled();
      expect(screen.getByRole("button", { name: "Z+" })).toBeDisabled();
    });

    it.each([
      ["Home Z", "z"],
      ["Home all", null],
    ])("sends a %s command", async (label, axes) => {
      const user = userEvent.setup();
      const app = renderPrinter({
        routes: { "POST /api/v1/printers/4/home": json({ ok: true }) },
      });
      await pushSnapshot(READY);

      await user.click(screen.getByRole("button", { name: label }));

      await waitFor(() =>
        expect(
          JSON.parse(
            app.requestsWithMethod("POST").find((call) => call.url.endsWith("/home"))?.body ?? "{}",
          ),
        ).toEqual({ axes }),
      );
    });

    it.each([
      ["Feed", 5],
      ["Retract", -5],
    ])("sends signed filament movement for %s", async (label, distance) => {
      const user = userEvent.setup();
      const app = renderPrinter({
        routes: { "POST /api/v1/printers/4/extrude": json({ ok: true }) },
      });
      await pushSnapshot({ ...READY, extruder: { temperature: 205, can_extrude: true } });

      await user.click(screen.getByRole("button", { name: `${label} 5 mm` }));

      await waitFor(() =>
        expect(
          JSON.parse(
            app.requestsWithMethod("POST").find((call) => call.url.endsWith("/extrude"))?.body ??
              "{}",
          ),
        ).toEqual({ distance }),
      );
    });

    it("withholds filament movement while the hotend is cold", async () => {
      renderPrinter();
      await pushSnapshot(READY);

      expect(screen.getByRole("button", { name: "Feed 5 mm" })).toBeDisabled();
    });

    it.each([
      ["Part cooling fan", "fan", 0],
      ["Print speed", "speed", 125],
      ["Extrusion flow", "flow", 90],
    ])("tunes %s during a paused print", async (label, control, percent) => {
      const user = userEvent.setup();
      const app = renderPrinter({
        routes: { "POST /api/v1/printers/4/tune": json({ ok: true }) },
      });
      await pushSnapshot({ ...READY, print_stats: { state: "paused" } });

      await user.type(
        screen.getByRole("spinbutton", { name: `${label} target (%)` }),
        String(percent),
      );
      await user.click(screen.getByRole("button", { name: `Set ${label}` }));

      await waitFor(() =>
        expect(
          JSON.parse(
            app.requestsWithMethod("POST").find((call) => call.url.endsWith("/tune"))?.body ?? "{}",
          ),
        ).toEqual({ control, percent }),
      );
    });

    it("rejects target speeds outside the machine-control range", async () => {
      const user = userEvent.setup();
      renderPrinter();
      await pushSnapshot(READY);

      await user.type(screen.getByRole("spinbutton", { name: "Print speed target (%)" }), "151");

      expect(screen.getByRole("button", { name: "Set Print speed" })).toBeDisabled();
    });

    it("keeps preheat disabled during an active print", async () => {
      renderPrinter();
      await pushSnapshot({ ...READY, ...PRINTING });

      expect(screen.getByRole("button", { name: "Preheat" })).toBeDisabled();
      expect(screen.getByRole("button", { name: "X+" })).toBeDisabled();
    });

    it("turns a structured travel rejection into operator feedback", async () => {
      const user = userEvent.setup();
      renderPrinter({
        routes: {
          "POST /api/v1/printers/4/jog": json({ detail: "move_out_of_bounds" }, 409),
        },
      });
      await pushSnapshot(READY);

      await user.click(screen.getByRole("button", { name: "X+" }));

      const toolhead = within(screen.getByRole("region", { name: "Toolhead" }));
      expect(await toolhead.findByRole("alert")).toHaveTextContent(
        "The move would go outside the printer's travel limits.",
      );
    });
  });

  describe("the emergency stop", () => {
    it("asks before halting the printer", async () => {
      // It requires a firmware restart afterwards, so a misclick costs a print
      // and a trip to the machine.
      const user = userEvent.setup();
      const { requestsWithMethod } = renderPrinter();
      await screen.findByText("Voron");

      await pushSnapshot(READY);
      await user.click(screen.getByRole("button", { name: /Emergency stop|E-Stop/i }));

      expect(requestsWithMethod("POST").some((call) => call.url.includes("emergency_stop"))).toBe(
        false,
      );
    });

    it("sends one confirmed emergency stop while bed measurement is pending", async () => {
      const user = userEvent.setup();
      const measurement = Promise.withResolvers<Response>();
      const stop = Promise.withResolvers<Response>();
      const endpoint = "/api/v1/printers/4/bed-mesh/measurement";
      const app = renderPrinter({
        routes: {
          "GET /api/v1/printers/4/bed-mesh": json({ state: "inactive" }),
          [`GET ${endpoint}`]: json({ supported: true }),
          [`POST ${endpoint}`]: () => measurement.promise,
          "POST /api/v1/printers/4/emergency_stop": () => stop.promise,
        },
      });
      const stopped = () =>
        app.requestsWithMethod("POST").filter((call) => call.url.endsWith("/emergency_stop"));
      await pushSnapshot(READY);

      await user.click(await screen.findByRole("button", { name: "Measure bed" }));
      const measureDialog = screen.getByRole("dialog", { name: "Measure bed" });
      await user.click(within(measureDialog).getByRole("button", { name: "Measure bed" }));
      expect(await screen.findByText("Measuring bed…")).toBeVisible();
      await waitFor(() => expect(measureDialog).not.toBeInTheDocument());
      expect(screen.getByRole("button", { name: "X+" })).toBeDisabled();

      await user.click(screen.getByRole("button", { name: "Emergency stop" }));
      const dialog = screen.getByRole("dialog", { name: "Emergency stop printer?" });
      expect(stopped()).toHaveLength(0);
      const confirm = within(dialog).getByRole("button", { name: "Emergency stop" });
      await user.click(confirm);
      await waitFor(() => expect(stopped()).toHaveLength(1));
      expect(confirm).toBeDisabled();
      await user.click(confirm);
      expect(stopped()).toHaveLength(1);

      await act(async () => stop.resolve(json({ ok: true })));
      await waitFor(() => expect(dialog).not.toBeInTheDocument());
      expect(screen.getByText("Measuring bed…")).toBeVisible();
      await act(async () => measurement.resolve(json({ detail: "bed_measurement_unknown" }, 502)));
    });

    const ENDPOINT = "/api/v1/printers/4/emergency_stop";
    const NOT_CONFIRMED = "Emergency stop not confirmed. The printer may still be running.";

    function stops(app: ReturnType<typeof renderPrinter>) {
      return app.requestsWithMethod("POST").filter((call) => call.url === ENDPOINT);
    }

    async function ask(user: ReturnType<typeof userEvent.setup>) {
      await user.click(screen.getByRole("button", { name: "Emergency stop" }));
      return screen.findByRole("dialog", { name: "Emergency stop printer?" });
    }

    async function confirm(user: ReturnType<typeof userEvent.setup>) {
      const dialog = await ask(user);
      await user.click(within(dialog).getByRole("button", { name: "Emergency stop" }));
      return dialog;
    }

    async function dropConnection() {
      await waitFor(() => expect(FakeSocket.latest?.onclose).not.toBeNull());
      act(() => FakeSocket.latest?.onclose?.());
    }

    it("sends a stop confirmed after the live connection is lost", async () => {
      const user = userEvent.setup();
      const app = renderPrinter({ routes: { [`POST ${ENDPOINT}`]: json({ ok: true }) } });
      await pushSnapshot(READY);
      const dialog = await ask(user);
      await dropConnection();

      await user.click(within(dialog).getByRole("button", { name: "Emergency stop" }));

      expect(await screen.findByText("Emergency stop command sent")).toBeVisible();
      expect(stops(app)).toHaveLength(1);
    });

    it.each([
      "Telemetry",
      "Energy",
      "Files",
      "Jobs",
      "Materials & maintenance",
      "Config",
      "Diagnostics",
      "Settings",
    ])("is offered on the %s tab", async (tab) => {
      const user = userEvent.setup();
      const app = renderPrinter({
        routes: {
          [`POST ${ENDPOINT}`]: json({ ok: true }),
          "GET /api/v1/printers/4/energy": json({ detail: "missing" }, 404),
          "GET /api/v1/printers/4/energy-alerts": json({ detail: "missing" }, 404),
        },
      });
      await user.click(await screen.findByRole("tab", { name: tab }));

      await confirm(user);

      expect(await screen.findByText("Emergency stop command sent")).toBeVisible();
      expect(stops(app)).toHaveLength(1);
    });

    const ALERTS = "GET /api/v1/printers/4/energy-alerts";
    const UNCONFIGURED = {
      "GET /api/v1/printers/4/energy?": json({
        health: null,
        last_success: null,
        next_due: null,
        error_code: null,
        points: [],
        truncated: false,
      } satisfies MeterRead),
      "GET /api/v1/printers/4/energy-binding": json(null),
      "GET /api/v1/printers/4/energy-tariffs": json({
        latest_version: null,
        current: null,
        future: [],
        has_more: false,
      } satisfies TariffSchedule),
      [ALERTS]: json({
        rules: [
          {
            version: null,
            settings: { kind: "missing_data", enabled: false, window_minutes: 15 },
          },
        ],
        episodes: [],
      } satisfies EnergyAlertsRead),
      "GET /api/v1/printers/4/config/files": json([]),
      "GET /api/v1/printers/4/bed-label": json(null),
    };
    const VIEWER_TABS = [
      { name: "Status", heading: "Current job" },
      { name: "Telemetry", heading: "Temperature history" },
      { name: "Energy", heading: "Energy" },
      { name: "Files", heading: "Printer files" },
      { name: "Jobs", heading: "Print history" },
    ];

    it.each([
      {
        who: "someone who may only look",
        auth: memberSession(),
        access: printerAccess({
          role: "view",
          can_print: false,
          can_control: false,
          can_admin: false,
        }),
        tabs: VIEWER_TABS,
      },
      {
        who: "an account that lacks only control",
        auth: adminSession(),
        access: printerAccess({ can_control: false }),
        tabs: [
          ...VIEWER_TABS,
          { name: "Materials & maintenance", heading: "Materials & tools" },
          { name: "Config", heading: "Configuration files" },
          { name: "Diagnostics", heading: "Connection checks" },
          { name: "Settings", heading: "Identity & routing" },
        ],
      },
    ])("is withheld on every tab from $who", async ({ auth, access, tabs }) => {
      const user = userEvent.setup();
      const app = renderPrinter({
        auth,
        printer: aPrinter({ id: 4, access }),
        routes: UNCONFIGURED,
      });
      const offered = await screen.findAllByRole("tab");
      expect(offered.map((tab) => tab.textContent)).toEqual(tabs.map(({ name }) => name));

      for (const { name, heading } of [...tabs, tabs[0]]) {
        await user.click(screen.getByRole("tab", { name }));
        expect(await screen.findByRole("heading", { name: heading })).toBeVisible();
        await waitFor(() => expect(app.client.isFetching()).toBe(0));

        expect(screen.getByRole("heading", { name: heading })).toBeVisible();
        expect(screen.getByRole("tab", { name, selected: true })).toBeVisible();
        expect(screen.queryByRole("button", { name: "Emergency stop" })).not.toBeInTheDocument();
      }
    });

    it("stays withheld once the energy alerts arrive", async () => {
      const user = userEvent.setup();
      const alerts = Promise.withResolvers<Response>();
      renderPrinter({
        printer: aPrinter({ id: 4, access: printerAccess({ can_control: false }) }),
        routes: { ...UNCONFIGURED, [ALERTS]: () => alerts.promise },
      });
      await user.click(await screen.findByRole("tab", { name: "Energy" }));
      const panel = await screen.findByRole("region", { name: "Energy alerts" });
      expect(within(panel).getByRole("status")).toBeVisible();

      await act(async () => alerts.resolve(UNCONFIGURED[ALERTS].clone()));

      expect(await within(panel).findByText("Missing energy data")).toBeVisible();
      expect(screen.getByRole("tab", { name: "Energy", selected: true })).toBeVisible();
      expect(screen.queryByRole("button", { name: "Emergency stop" })).not.toBeInTheDocument();
    });

    it("sends a stop before the printer has reported anything", async () => {
      const user = userEvent.setup();
      const app = renderPrinter({ routes: { [`POST ${ENDPOINT}`]: json({ ok: true }) } });

      await confirm(user);

      expect(await screen.findByText("Emergency stop command sent")).toBeVisible();
      expect(stops(app)).toHaveLength(1);
    });

    it("says that the stop is on its way", async () => {
      const user = userEvent.setup();
      const answer = Promise.withResolvers<Response>();
      renderPrinter({ routes: { [`POST ${ENDPOINT}`]: () => answer.promise } });

      const dialog = await confirm(user);

      expect(await within(dialog).findByRole("status")).toHaveTextContent("Sending command…");
      await act(async () => answer.resolve(json({ ok: true })));
    });

    it.each([
      ["the printer does not answer", () => json({ detail: "provider_error" }, 502)],
      ["the server cannot be reached", () => Promise.reject(new TypeError("Failed to fetch"))],
      ["the session has expired", () => json({ detail: "not_authenticated" }, 401)],
    ])("keeps the failed stop on screen when %s", async (_case, answer) => {
      const user = userEvent.setup();
      renderPrinter({ routes: { [`POST ${ENDPOINT}`]: answer } });
      await pushSnapshot(READY);

      const dialog = await confirm(user);
      expect(await within(dialog).findByRole("alert")).toHaveTextContent(NOT_CONFIRMED);
      await pushSnapshot(PRINTING);

      expect(within(dialog).getByRole("alert")).toHaveTextContent(NOT_CONFIRMED);
    });

    it("never repeats a failed stop by itself", async () => {
      const user = userEvent.setup();
      const app = renderPrinter({
        routes: { [`POST ${ENDPOINT}`]: json({ detail: "provider_error" }, 502) },
      });
      const dialog = await confirm(user);
      await within(dialog).findByRole("alert");

      await dropConnection();
      await user.click(within(dialog).getAllByRole("button", { name: "Close" })[0]!);

      await waitFor(() => expect(dialog).not.toBeInTheDocument());
      expect(screen.queryByText(NOT_CONFIRMED)).not.toBeInTheDocument();
      expect(stops(app)).toHaveLength(1);
    });

    it("sends the stop again when the operator retries", async () => {
      const user = userEvent.setup();
      const app = renderPrinter({
        routes: { [`POST ${ENDPOINT}`]: json({ detail: "provider_error" }, 502) },
      });
      const dialog = await confirm(user);
      await within(dialog).findByRole("alert");
      app.route({ [`POST ${ENDPOINT}`]: json({ ok: true }) });

      await user.click(within(dialog).getByRole("button", { name: "Retry" }));

      expect(await screen.findByText("Emergency stop command sent")).toBeVisible();
      await waitFor(() => expect(dialog).not.toBeInTheDocument());
      expect(stops(app)).toHaveLength(2);
    });

    it("signs the operator out only after an expired session's failure is closed", async () => {
      const user = userEvent.setup();
      renderPrinter({ routes: { [`POST ${ENDPOINT}`]: json({ detail: "x" }, 401) } });
      const dialog = await confirm(user);
      await within(dialog).findByRole("alert");
      expect(isLoggedIn()).toBe(true);

      await user.click(within(dialog).getAllByRole("button", { name: "Close" })[0]!);

      expect(isLoggedIn()).toBe(false);
    });

    it("keeps the failed stop on screen when the printer is taken away meanwhile", async () => {
      const user = userEvent.setup();
      const answer = Promise.withResolvers<Response>();
      const app = renderPrinter({ routes: { [`POST ${ENDPOINT}`]: () => answer.promise } });
      const dialog = await confirm(user);
      app.route({ "GET /api/v1/printers/4": json({ detail: "forbidden" }, 403) });
      await act(async () => queryClient.invalidateQueries({ queryKey: ["printers", 4] }));
      await waitFor(() =>
        expect(screen.queryByRole("heading", { name: "Voron" })).not.toBeInTheDocument(),
      );

      await act(async () => answer.resolve(json({ detail: "forbidden" }, 403)));

      expect(await within(dialog).findByText(NOT_CONFIRMED)).toBeVisible();
    });

    it("reports a failed stop to an operator who left the page", async () => {
      const user = userEvent.setup();
      const answer = Promise.withResolvers<Response>();
      const app = renderPrinter({ routes: { [`POST ${ENDPOINT}`]: () => answer.promise } });
      await confirm(user);
      await waitFor(() => expect(stops(app)).toHaveLength(1));

      app.rerender(<p>Another page</p>);
      await act(async () => answer.resolve(json({ detail: "provider_error" }, 502)));

      expect(await screen.findByText(NOT_CONFIRMED)).toBeVisible();
      expect(screen.getByRole("button", { name: "Close" })).toBeVisible();
    });

    it("halts the printer once confirmed", async () => {
      const user = userEvent.setup();
      const { requestsWithMethod } = renderPrinter({
        routes: { "POST /api/v1/printers/4/emergency_stop": json(null, 204) },
      });
      await screen.findByText("Voron");
      await pushSnapshot(READY);
      await user.click(screen.getByRole("button", { name: /Emergency stop|E-Stop/i }));

      await user.click(
        within(await screen.findByRole("dialog")).getByRole("button", {
          name: "Emergency stop",
        }),
      );

      await waitFor(() =>
        expect(requestsWithMethod("POST").some((call) => call.url.includes("emergency_stop"))).toBe(
          true,
        ),
      );
    });
  });

  describe("the files on the printer", () => {
    /** Open the Files tab, which is where every file action lives. */
    async function openFiles(user: ReturnType<typeof userEvent.setup>) {
      await screen.findByText("Voron");
      await user.click(screen.getByRole("tab", { name: "Files" }));
      await screen.findByRole("button", { name: "Sync printer files" });
    }

    it("lists what is on the machine", async () => {
      const user = userEvent.setup();
      renderPrinter({ routes: { "GET /api/v1/printers/4/files": json([aPrinterFile()]) } });

      await openFiles(user);

      expect(
        await within(await screen.findByRole("table", { name: "Printer files" })).findByText(
          "bracket.gcode",
        ),
      ).toBeInTheDocument();
    });

    it("re-reads the machine when asked", async () => {
      const user = userEvent.setup();
      const { requestsWithMethod } = renderPrinter({
        routes: { "POST /api/v1/printers/4/files/sync": json([aPrinterFile()]) },
      });
      await openFiles(user);

      await user.click(screen.getByRole("button", { name: /Sync/ }));

      await waitFor(() =>
        expect(requestsWithMethod("POST").some((call) => call.url.includes("/files/sync"))).toBe(
          true,
        ),
      );
    });

    it("starts the file the user picked", async () => {
      const user = userEvent.setup();
      const { requestsWithMethod } = renderPrinter({
        routes: {
          "GET /api/v1/printers/4/files": json([aPrinterFile()]),
          "POST /api/v1/printers/4/start": json({ id: 30 }),
        },
      });
      await openFiles(user);

      await user.click(await screen.findByRole("button", { name: /Start/ }));

      await waitFor(() =>
        expect(
          JSON.parse(
            requestsWithMethod("POST").find((call) => call.url.endsWith("/start"))?.body ?? "{}",
          ),
        ).toMatchObject({ remote_filename: "bracket.gcode" }),
      );
    });

    it.each([
      ["paused", "A print is paused on this printer. Finish or cancel it before starting another."],
      ["printing", "This printer is printing. Wait for it to finish before starting another."],
    ] as const)("says why it offers no start while a print is %s", async (status, reason) => {
      const user = userEvent.setup();
      renderPrinter({
        printer: aPrinter({ id: 4, name: "Voron", status }),
        routes: {
          "GET /api/v1/printers/4/files": json([aPrinterFile()]),
        },
      });
      await openFiles(user);

      const start = await screen.findByRole("button", { name: "Start" });
      expect(start).toBeDisabled();
      expect(start).toHaveAccessibleDescription(reason);
      expect(screen.getByText(reason)).toBeVisible();
    });

    it("follows the live state of the printer over its stored status", async () => {
      const user = userEvent.setup();
      renderPrinter({
        printer: aPrinter({ id: 4, name: "Voron", status: "ready" }),
        routes: { "GET /api/v1/printers/4/files": json([aPrinterFile()]) },
      });
      await openFiles(user);
      const start = await screen.findByRole("button", { name: "Start" });

      await pushSnapshot({ print_stats: { state: "paused" } });
      expect(start).toBeDisabled();
      await pushSnapshot({ print_stats: { state: "complete" } });
      expect(start).toBeEnabled();
    });

    it.each(["attention", "busy", "cancelling"])(
      "offers no start while the printer reports %s",
      async (state) => {
        const user = userEvent.setup();
        renderPrinter({
          printer: aPrinter({ id: 4, name: "Voron", status: "ready" }),
          routes: { "GET /api/v1/printers/4/files": json([aPrinterFile()]) },
        });
        await openFiles(user);

        await pushSnapshot({ print_stats: { state } });

        const start = await screen.findByRole("button", { name: "Start" });
        expect(start).toBeDisabled();
        expect(start).toHaveAccessibleDescription(
          "This printer is busy or needs attention. Check it before starting a print.",
        );
      },
    );

    it("tells that the printer is occupied when it refuses a start", async () => {
      const user = userEvent.setup();
      renderPrinter({
        routes: {
          "GET /api/v1/printers/4/files": json([aPrinterFile()]),
          "POST /api/v1/printers/4/start": json({ detail: "printer_busy" }, 409),
        },
      });
      await openFiles(user);

      await user.click(await screen.findByRole("button", { name: "Start" }));

      expect(
        await screen.findByText(
          "This printer is busy with a print or needs attention. Finish or clear that before starting another.",
        ),
      ).toBeVisible();
    });

    it("offers no start until the finished part is off the bed", async () => {
      const user = userEvent.setup();
      renderPrinter({
        routes: {
          "GET /api/v1/printers/4/files": json([aPrinterFile()]),
          "GET /api/v1/printers/4/jobs": json([
            aPrintJob({
              id: 5,
              printer_id: 4,
              state: "completed",
              operator_gate_state: "pending",
              finished_at: "2026-01-01T00:01:00Z",
            }),
          ]),
        },
      });
      await openFiles(user);
      const reason =
        "Take the finished part off the bed, then release the bed in the queue's Recent view before you start another print.";

      const start = await screen.findByRole("button", { name: "Start" });

      await waitFor(() => expect(start).toBeDisabled());
      expect(start).toHaveAccessibleDescription(reason);
      expect(screen.getByText(reason)).toBeVisible();
    });

    it("tells how to release the bed when the printer refuses a start", async () => {
      const user = userEvent.setup();
      renderPrinter({
        routes: {
          "GET /api/v1/printers/4/files": json([aPrinterFile()]),
          "POST /api/v1/printers/4/start": json({ detail: "bed_release_required" }, 409),
        },
      });
      await openFiles(user);

      await user.click(await screen.findByRole("button", { name: "Start" }));

      expect(
        await screen.findByText(
          "Take the finished part off the bed, then release the bed in the queue's Recent view before you start another print.",
        ),
      ).toBeVisible();
    });

    it("will not let a viewer start anything", async () => {
      const user = userEvent.setup();
      renderPrinter({
        printer: aPrinter({
          id: 4,
          name: "Voron",
          access: printerAccess({ can_print: false }),
        }),
        routes: { "GET /api/v1/printers/4/files": json([aPrinterFile()]) },
      });
      await openFiles(user);

      expect(await screen.findByRole("button", { name: /Start/ })).toBeDisabled();
    });

    it("refuses to delete the file currently printing", async () => {
      // Deleting it mid-print is how a running job loses the file underneath
      // it, and the printer stops somewhere in the middle.
      const user = userEvent.setup();
      renderPrinter({ routes: { "GET /api/v1/printers/4/files": json([aPrinterFile()]) } });
      await openFiles(user);
      await pushSnapshot({ print_stats: { state: "printing", filename: "bracket.gcode" } });

      await waitFor(() => expect(screen.getByRole("button", { name: /Delete/ })).toBeDisabled());
    });

    it("asks before deleting a file off the machine", async () => {
      const user = userEvent.setup();
      const { requestsWithMethod } = renderPrinter({
        routes: { "GET /api/v1/printers/4/files": json([aPrinterFile()]) },
      });
      await openFiles(user);

      await user.click(await screen.findByRole("button", { name: /Delete/ }));

      expect(requestsWithMethod("DELETE")).toHaveLength(0);
    });

    it("keeps the original delete tag when inventory reuses the file ID", async () => {
      const user = userEvent.setup();
      const original = aPrinterFile({ delete_etag: '"original"' });
      const replacement = aPrinterFile({
        remote_filename: "replacement.gcode",
        delete_etag: '"new"',
      });
      const tags: (string | null)[] = [];
      const app = renderPrinter({
        routes: {
          "GET /api/v1/printers/4/files": json([original]),
          "DELETE /api/v1/printers/4/files/50": (_, init) => {
            const tag = new Headers(init?.headers).get("If-Match");
            tags.push(tag);
            return tag === original.delete_etag ? json({ detail: "file_changed" }, 412) : json([]);
          },
        },
      });
      await openFiles(user);
      const table = await screen.findByRole("table", { name: "Printer files" });
      await user.click(await screen.findByRole("button", { name: "Delete" }));
      const dialog = await screen.findByRole("dialog", { name: "Delete printer file?" });

      act(() => {
        app.client.setQueryData(printerKeys.files(4), [replacement]);
      });
      await within(table).findByText("replacement.gcode");
      expect(dialog).toHaveTextContent("bracket.gcode");
      await user.click(within(dialog).getByRole("button", { name: "Delete" }));

      await waitFor(() => expect(dialog).not.toBeInTheDocument());
      expect(tags).toEqual(['"original"']);
      expect(within(table).getByText("replacement.gcode")).toBeVisible();
    });

    it("deletes the file once confirmed", async () => {
      const user = userEvent.setup();
      const { requestsWithMethod } = renderPrinter({
        routes: {
          "GET /api/v1/printers/4/files": json([aPrinterFile()]),
          "DELETE /api/v1/printers/4/files/50": json([]),
        },
      });
      await openFiles(user);
      await user.click(await screen.findByRole("button", { name: /Delete/ }));

      await user.click(
        within(await screen.findByRole("dialog")).getByRole("button", { name: /Delete/ }),
      );

      await waitFor(() =>
        expect(requestsWithMethod("DELETE").some((call) => call.url.endsWith("/files/50"))).toBe(
          true,
        ),
      );
    });

    it("offers no start on a printer that cannot begin a job", async () => {
      const user = userEvent.setup();
      renderPrinter({
        printer: aPrinter({
          id: 4,
          name: "Voron",
          capabilities: printerCapabilities({ can_start: false }),
        }),
        routes: { "GET /api/v1/printers/4/files": json([aPrinterFile()]) },
      });
      await openFiles(user);

      expect(await screen.findByRole("button", { name: /Start/ })).toBeDisabled();
    });

    it("offers no deletion on a provider that cannot do it", async () => {
      // Only Moonraker exposes a delete; elsewhere the button would 501.
      const user = userEvent.setup();
      renderPrinter({
        printer: aPrinter({ id: 4, name: "Voron", provider: "octoprint" }),
        routes: { "GET /api/v1/printers/4/files": json([aPrinterFile()]) },
      });
      await openFiles(user);

      expect(await screen.findByRole("button", { name: /Delete/ })).toBeDisabled();
    });
  });

  it("shows the printer's status beside its name", async () => {
    renderPrinter({ printer: aPrinter({ id: 4, name: "Voron", status: "printing" }) });

    const heading = await screen.findByRole("heading", { name: "Voron", level: 1 });
    expect(within(heading.parentElement!).getByText(/^printing$/i)).toBeVisible();
  });

  describe("the printer's settings", () => {
    it("links to the printer catalog when no presets exist", async () => {
      const user = userEvent.setup();
      renderPrinter({ routes: { "GET /api/v1/printer-profiles": json([]) } });
      await user.click(await screen.findByRole("tab", { name: "Settings" }));

      expect(await screen.findByText("Create a printer profile to assign it here.")).toBeVisible();
      expect(screen.getByRole("link", { name: "Manage profiles" })).toHaveAttribute(
        "href",
        "/profiles?tab=printers",
      );
    });

    /** Open the Settings tab, which only an admin is shown. */
    async function openSettings(user: ReturnType<typeof userEvent.setup>) {
      await screen.findByText("Voron");
      await user.click(screen.getByRole("tab", { name: "Settings" }));
      await screen.findByLabelText("Name");
    }

    it.each([
      ["Read the loaded filament from the printer", "provider_material_sync_enabled"],
      ["Wait until the bed is released", "operator_release_required"],
    ])("saves %s only when the operator submits settings", async (label, key) => {
      const user = userEvent.setup();
      const before = aPrinter({
        id: 4,
        provider_material_sync_enabled: false,
        operator_release_required: false,
      });
      const { requestsWithMethod } = renderPrinter({
        printer: before,
        routes: { "PATCH /api/v1/printers/4": json({ ...before, [key]: true }) },
      });
      await openSettings(user);
      const toggle = screen.getByRole("switch", { name: label });

      await user.click(toggle);
      expect(toggle).toBeChecked();
      expect(requestsWithMethod("PATCH")).toHaveLength(0);

      await user.click(screen.getByRole("button", { name: "Save changes" }));
      await waitFor(() =>
        expect(JSON.parse(requestsWithMethod("PATCH").at(-1)?.body ?? "{}")).toMatchObject({
          [key]: true,
        }),
      );
    });

    it("marks unsaved settings in both navigation surfaces", async () => {
      const user = userEvent.setup();
      renderPrinter();
      await openSettings(user);
      const nav = within(screen.getByRole("navigation", { name: "Settings sections" }));
      expect(nav.queryByRole("img", { name: "Unsaved changes" })).not.toBeInTheDocument();

      await user.click(screen.getByRole("switch", { name: "Wait until the bed is released" }));

      expect(
        within(nav.getByRole("button", { name: /Scheduling & release/ })).getByRole("img", {
          name: "Unsaved changes",
        }),
      ).toBeVisible();
      expect(screen.getAllByRole("status").some((el) => el.textContent === "Unsaved changes")).toBe(
        true,
      );
    });

    it("uses the local 3D printer artwork in the Machine panel before model artwork is enabled", async () => {
      renderPrinter({
        printer: aPrinter({ id: 4, provider: "bambu_lan", model_name: "Bambu Lab P1S" }),
      });
      const machine = await screen.findByRole("region", { name: "Machine" });
      expect(machine.querySelector("img")).toHaveAttribute("src", printerArtwork(null).imageUrl);
    });

    it("hides the Machine portrait when artwork is turned off", async () => {
      renderPrinter();
      const machine = await screen.findByRole("region", { name: "Machine" });
      act(() => writePrinterCardImagePreference(false));
      expect(machine.querySelector("img")).not.toBeInTheDocument();
    });

    it("falls back to local artwork when the opt-in Machine portrait fails", async () => {
      writePrinterCardImagePreference(true);
      renderPrinter({
        printer: aPrinter({ id: 4, provider: "bambu_lan", model_name: "Bambu Lab P1S" }),
      });
      const machine = await screen.findByRole("region", { name: "Machine" });
      const image = machine.querySelector("img");
      expect(image).toHaveAttribute("src", expect.stringContaining("Bambu%20Lab%20P1S_cover.png"));
      if (!image) throw new Error("No Machine portrait");
      fireEvent.error(image);
      expect(image).toHaveAttribute("src", printerArtwork(null).imageUrl);
    });

    it("saves the details the operator changed", async () => {
      const user = userEvent.setup();
      const { requestsWithMethod } = renderPrinter({
        routes: { "PATCH /api/v1/printers/4": json(aPrinter({ id: 4, name: "Voron 2.4" })) },
      });
      await openSettings(user);
      const name = screen.getByLabelText("Name");
      await user.clear(name);
      await user.type(name, "Voron 2.4");

      await user.click(screen.getAllByRole("button", { name: /Save changes/ })[0]);

      await waitFor(() =>
        expect(JSON.parse(requestsWithMethod("PATCH").at(-1)?.body ?? "{}")).toMatchObject({
          name: "Voron 2.4",
        }),
      );
    });

    it("leaves the stored secret alone when the field is untouched", async () => {
      // The credential is never read back, so sending an empty string would
      // replace a working access code with nothing and take the printer
      // offline.
      const user = userEvent.setup();
      const { requestsWithMethod } = renderPrinter({
        routes: { "PATCH /api/v1/printers/4": json(aPrinter({ id: 4, name: "Voron" })) },
      });
      await openSettings(user);
      await user.type(screen.getByRole("textbox", { name: "Notes" }), "Service note");

      await user.click(screen.getAllByRole("button", { name: /Save changes/ })[0]);

      await waitFor(() =>
        expect(JSON.parse(requestsWithMethod("PATCH").at(-1)?.body ?? "{}")).not.toHaveProperty(
          "api_key",
        ),
      );
    });

    it("sends a new secret when one is typed", async () => {
      const user = userEvent.setup();
      const { requestsWithMethod } = renderPrinter({
        routes: { "PATCH /api/v1/printers/4": json(aPrinter({ id: 4, name: "Voron" })) },
      });
      await openSettings(user);
      await user.type(screen.getByPlaceholderText("Unchanged"), "not-a-real-key");

      await user.click(screen.getAllByRole("button", { name: /Save changes/ })[0]);

      await waitFor(() =>
        expect(JSON.parse(requestsWithMethod("PATCH").at(-1)?.body ?? "{}")).toMatchObject({
          api_key: "not-a-real-key",
        }),
      );
    });

    it("preserves a conflicted printer draft for an explicit revised save", async () => {
      const user = userEvent.setup();
      const base = {
        ...aPrinter({ id: 4, name: "Voron" }),
        edit_epoch: "a".repeat(32),
        edit_version: 1,
      };
      const latest = {
        ...base,
        name: "Other operator",
        notes: "Keep these notes",
        edit_version: 2,
      };
      const app = renderPrinter({
        printer: base,
        routes: {
          "PATCH /api/v1/printers/4": json({ detail: "edit_conflict" }, 412),
        },
      });
      await openSettings(user);
      await user.clear(screen.getByLabelText("Name"));
      await user.type(screen.getByLabelText("Name"), "My draft");
      await user.click(screen.getAllByRole("button", { name: "Save changes" })[0]);
      const review = await screen.findByRole("button", { name: "Review current settings" });
      expect(screen.getByLabelText("Name")).toHaveValue("My draft");
      expect(app.requestsWithMethod("PATCH")).toHaveLength(1);
      app.route({ "GET /api/v1/printers/4": json(latest) });
      await user.click(review);
      expect(
        await within(screen.getByRole("status", { name: "Current printer settings" })).findByText(
          "Other operator",
        ),
      ).toBeVisible();
      expect(screen.getByLabelText("Name")).toHaveValue("My draft");
      app.route({
        "PATCH /api/v1/printers/4": json({ ...latest, name: "My draft", edit_version: 3 }),
      });
      await user.click(screen.getByRole("button", { name: "Save revised changes" }));
      await waitFor(() => expect(app.requestsWithMethod("PATCH")).toHaveLength(2));
      expect(JSON.parse(app.requestsWithMethod("PATCH")[1].body)).toEqual({ name: "My draft" });
      expect(await screen.findByRole("heading", { name: "My draft" })).toBeVisible();
    });

    it("requires review after an uncertain printer save", async () => {
      const user = userEvent.setup();
      const base = {
        ...aPrinter({ id: 4, name: "Voron" }),
        edit_epoch: "a".repeat(32),
        edit_version: 1,
      };
      const app = renderPrinter({
        printer: base,
        routes: {
          "PATCH /api/v1/printers/4": () => Promise.reject(new TypeError("Connection lost")),
        },
      });
      await openSettings(user);
      await user.clear(screen.getByLabelText("Name"));
      await user.type(screen.getByLabelText("Name"), "Possibly saved");
      await user.click(screen.getAllByRole("button", { name: "Save changes" })[0]);
      expect(await screen.findByRole("button", { name: "Review current settings" })).toBeVisible();
      expect(screen.getAllByRole("button", { name: "Save changes" })[0]).toBeDisabled();
      expect(screen.getByLabelText("Name")).toHaveValue("Possibly saved");
      expect(app.requestsWithMethod("PATCH")).toHaveLength(1);
      app.route({
        "GET /api/v1/printers/4": json(
          aPrinter({ id: 4, name: "Possibly saved", edit_version: 2 }),
        ),
      });
      await user.click(screen.getByRole("button", { name: "Review current settings" }));
      await user.click(await screen.findByRole("button", { name: "Use current values" }));
      expect(screen.getByLabelText("Name")).toHaveValue("Possibly saved");
      expect(app.requestsWithMethod("PATCH")).toHaveLength(1);
    });

    it("sends the original settings base after a background refetch", async () => {
      const user = userEvent.setup();
      const base = aPrinter({ id: 4, name: "Voron" });
      const sent: Headers[] = [];
      const app = renderPrinter({
        printer: base,
        routes: {
          "PATCH /api/v1/printers/4": (_url, init) => {
            sent.push(new Headers(init?.headers));
            return json({ detail: "edit_conflict" }, 412);
          },
        },
      });
      await openSettings(user);
      await user.type(screen.getByLabelText("Name"), " draft");
      app.route({
        "GET /api/v1/printers/4": json({ ...base, edit_version: 7, name: "Other editor" }),
      });
      await act(async () => queryClient.invalidateQueries({ queryKey: ["printers", 4] }));
      await user.click(screen.getAllByRole("button", { name: "Save changes" })[0]);
      await screen.findByRole("button", { name: "Review current settings" });
      expect(sent[0]?.get("If-Match")).toBe(`"printer-4-e${base.edit_epoch}-v1"`);
      expect(sent[0]?.get("X-PrintStash-Edit-Contract")).toBe("conditional-v1");
      expect(screen.getByLabelText("Name")).toHaveValue("Voron draft");
    });

    it("adopts reviewed values without publishing the credential draft", async () => {
      const user = userEvent.setup();
      const app = renderPrinter({
        routes: { "PATCH /api/v1/printers/4": json({ detail: "edit_conflict" }, 412) },
      });
      await openSettings(user);
      await user.type(screen.getByPlaceholderText("Unchanged"), "draft-only-credential");
      await user.click(screen.getAllByRole("button", { name: "Save changes" })[0]);
      await screen.findByRole("button", { name: "Review current settings" });
      expect(
        JSON.stringify(
          queryClient
            .getQueryCache()
            .getAll()
            .map((query) => query.state.data),
        ),
      ).not.toContain("draft-only-credential");
      expect(
        JSON.stringify(
          queryClient
            .getMutationCache()
            .getAll()
            .map((mutation) => mutation.state.variables),
        ),
      ).not.toContain("draft-only-credential");
      app.route({
        "GET /api/v1/printers/4": json(
          aPrinter({ id: 4, name: "Reviewed printer", edit_version: 2 }),
        ),
      });
      await user.click(screen.getByRole("button", { name: "Review current settings" }));
      await user.click(await screen.findByRole("button", { name: "Use current values" }));
      expect(screen.getByLabelText("Name")).toHaveValue("Reviewed printer");
      expect(screen.getByPlaceholderText("Unchanged")).toHaveValue("");
      expect(app.requestsWithMethod("PATCH")).toHaveLength(1);
    });

    it("requires adoption when the reviewed connection uses another provider", async () => {
      const user = userEvent.setup();
      const app = renderPrinter({
        routes: { "PATCH /api/v1/printers/4": json({ detail: "edit_conflict" }, 412) },
      });
      await openSettings(user);
      await user.type(screen.getByPlaceholderText("Unchanged"), "draft-only-credential");
      await user.click(screen.getAllByRole("button", { name: "Save changes" })[0]);
      app.route({
        "GET /api/v1/printers/4": json(
          aPrinter({
            id: 4,
            provider: "octoprint",
            edit_version: 2,
            octoprint_url: "http://other.invalid",
          }),
        ),
      });
      await user.click(await screen.findByRole("button", { name: "Review current settings" }));
      await waitFor(() =>
        expect(screen.getByRole("button", { name: "Save revised changes" })).toBeDisabled(),
      );
      expect(screen.getByPlaceholderText("Unchanged")).toHaveValue("draft-only-credential");
      expect(app.requestsWithMethod("PATCH")).toHaveLength(1);
      await user.click(screen.getByRole("button", { name: "Use current values" }));
      expect(screen.getByPlaceholderText("Unchanged")).toHaveValue("");
      expect(screen.getByDisplayValue("http://other.invalid")).toBeVisible();
    });

    it("retires the inaccessible printer editor after review is denied", async () => {
      const user = userEvent.setup();
      const app = renderPrinter({
        routes: { "PATCH /api/v1/printers/4": json({ detail: "edit_conflict" }, 412) },
      });
      await openSettings(user);
      await user.type(screen.getByRole("textbox", { name: "Notes" }), "Service note");
      await user.click(screen.getAllByRole("button", { name: "Save changes" })[0]);
      app.route({ "GET /api/v1/printers/4": json({ detail: "printer_permission_denied" }, 403) });
      await user.click(await screen.findByRole("button", { name: "Review current settings" }));
      await waitFor(() => expect(screen.queryByLabelText("Name")).not.toBeInTheDocument());
      expect(screen.getByRole("button", { name: "Retry" })).toBeVisible();
      expect(
        screen.queryByRole("button", { name: "Save revised changes" }),
      ).not.toBeInTheDocument();
      expect(app.requestsWithMethod("PATCH")).toHaveLength(1);
    });

    it("rejects a second conflict after reviewing current printer settings", async () => {
      const user = userEvent.setup();
      const app = renderPrinter({
        routes: { "PATCH /api/v1/printers/4": json({ detail: "edit_conflict" }, 412) },
      });
      await openSettings(user);
      await user.type(screen.getByLabelText("Name"), " draft");
      await user.click(screen.getAllByRole("button", { name: "Save changes" })[0]);
      app.route({ "GET /api/v1/printers/4": json(aPrinter({ id: 4, edit_version: 2 })) });
      await user.click(await screen.findByRole("button", { name: "Review current settings" }));
      await user.click(await screen.findByRole("button", { name: "Save revised changes" }));
      await waitFor(() => expect(app.requestsWithMethod("PATCH")).toHaveLength(2));
      expect(screen.getByLabelText("Name")).toHaveValue("Voron draft");
      expect(
        screen.queryByRole("button", { name: "Save revised changes" }),
      ).not.toBeInTheDocument();
      expect(screen.getAllByRole("button", { name: "Save changes" })[0]).toBeDisabled();
    });

    it("validates the revised settings draft before sending it", async () => {
      const user = userEvent.setup();
      const app = renderPrinter({
        routes: { "PATCH /api/v1/printers/4": json({ detail: "edit_conflict" }, 412) },
      });
      await openSettings(user);
      await user.type(screen.getByRole("textbox", { name: "Notes" }), "Service note");
      await user.click(screen.getAllByRole("button", { name: "Save changes" })[0]);
      app.route({ "GET /api/v1/printers/4": json(aPrinter({ id: 4, edit_version: 2 })) });
      await user.click(await screen.findByRole("button", { name: "Review current settings" }));
      await user.clear(screen.getByLabelText("Name"));
      await user.click(await screen.findByRole("button", { name: "Save revised changes" }));
      expect(screen.getByLabelText("Name")).toBeInvalid();
      expect(app.requestsWithMethod("PATCH")).toHaveLength(1);
    });

    it("ignores a settings acknowledgement from a retired session", async () => {
      const user = userEvent.setup();
      const pending = Promise.withResolvers<Response>();
      const app = renderPrinter({ routes: { "PATCH /api/v1/printers/4": () => pending.promise } });
      await openSettings(user);
      await user.type(screen.getByRole("textbox", { name: "Notes" }), "Service note");
      await user.click(screen.getAllByRole("button", { name: "Save changes" })[0]);
      await waitFor(() => expect(app.requestsWithMethod("PATCH")).toHaveLength(1));
      act(() => retirePrivateSessionScope());
      await act(async () =>
        pending.resolve(json(aPrinter({ id: 4, name: "Old session receipt", edit_version: 2 }))),
      );
      expect(
        screen.queryByRole("heading", { name: "Old session receipt" }),
      ).not.toBeInTheDocument();
      expect(
        JSON.stringify(
          queryClient
            .getQueryCache()
            .getAll()
            .map((query) => query.state.data),
        ),
      ).not.toContain("Old session receipt");
    });

    it("retires an in-flight printer settings review with its session", async () => {
      const user = userEvent.setup();
      const pending = Promise.withResolvers<Response>();
      const app = renderPrinter({
        routes: { "PATCH /api/v1/printers/4": json({ detail: "edit_conflict" }, 412) },
      });
      await openSettings(user);
      await user.type(screen.getByRole("textbox", { name: "Notes" }), "Service note");
      await user.click(screen.getAllByRole("button", { name: "Save changes" })[0]);
      let reads = 0;
      app.route({
        "GET /api/v1/printers/4": () => {
          reads += 1;
          return reads === 1 ? pending.promise : json({ detail: "printer_permission_denied" }, 403);
        },
      });
      await user.click(await screen.findByRole("button", { name: "Review current settings" }));
      await waitFor(() => expect(reads).toBe(1));
      act(() => retirePrivateSessionScope());
      await act(async () =>
        pending.resolve(json(aPrinter({ id: 4, name: "Retired review", edit_version: 2 }))),
      );
      expect(screen.queryByText("Retired review")).not.toBeInTheDocument();
      expect(
        JSON.stringify(
          queryClient
            .getQueryCache()
            .getAll()
            .map((query) => query.state.data),
        ),
      ).not.toContain("Retired review");
      expect(app.requestsWithMethod("PATCH")).toHaveLength(1);
    });

    it("preserves a newer printer already observed while a save was pending", async () => {
      const user = userEvent.setup();
      const pending = Promise.withResolvers<Response>();
      const app = renderPrinter({ routes: { "PATCH /api/v1/printers/4": () => pending.promise } });
      await openSettings(user);
      await user.type(screen.getByRole("textbox", { name: "Notes" }), "Service note");
      await user.click(screen.getAllByRole("button", { name: "Save changes" })[0]);
      await waitFor(() => expect(app.requestsWithMethod("PATCH")).toHaveLength(1));
      act(() =>
        queryClient.setQueryData(
          ["printers", 4],
          aPrinter({ id: 4, name: "Newest printer", edit_version: 3 }),
        ),
      );
      await act(async () =>
        pending.resolve(json(aPrinter({ id: 4, name: "Older receipt", edit_version: 2 }))),
      );
      expect(screen.getByRole("heading", { name: "Newest printer" })).toBeVisible();
      expect(queryClient.getQueryData(["printers", 4])).toMatchObject({
        name: "Newest printer",
        edit_version: 3,
      });
    });

    it("names the credential the provider actually uses", async () => {
      // "API key" on a Bambu printer is the wrong thing to go looking for; it
      // wants the LAN access code printed on the machine.
      const user = userEvent.setup();
      renderPrinter({
        printer: aPrinter({ id: 4, name: "Voron", provider: "bambu_lan" }),
      });

      await openSettings(user);

      expect(screen.getByText("LAN access code")).toBeInTheDocument();
    });

    it("asks a Bambu printer for the serial it is addressed by", async () => {
      const user = userEvent.setup();
      renderPrinter({
        printer: aPrinter({ id: 4, name: "Voron", provider: "bambu_lan" }),
      });

      await openSettings(user);

      expect(screen.getByText("Printer serial")).toBeInTheDocument();
    });

    it("surfaces settings the server refused", async () => {
      const user = userEvent.setup();
      renderPrinter({
        routes: { "PATCH /api/v1/printers/4": json({ detail: "printer_unreachable" }, 502) },
      });
      await openSettings(user);
      await user.type(screen.getByRole("textbox", { name: "Notes" }), "Service note");

      await user.click(screen.getAllByRole("button", { name: /Save changes/ })[0]);

      // The form's own message is the localized one, not the raw "[502] code".
      expect(
        await screen.findByText(
          "The server had a problem. Try again in a moment. Error: printer_unreachable",
          { selector: "p[role='alert']" },
        ),
      ).toBeInTheDocument();
    });
  });
  describe("the live snapshot", () => {
    beforeAll(async () => {
      await import("@/features/printers/bed/label-dialog");
    });

    /** Push a Moonraker `update` patch, which carries only what changed. */
    async function pushUpdate(data: PrinterSnapshot) {
      await waitFor(() => expect(FakeSocket.latest?.onmessage).not.toBeNull());
      act(() => {
        FakeSocket.latest?.onmessage?.({ data: JSON.stringify({ type: "update", data }) });
      });
    }

    function printerHeading() {
      return within(screen.getByRole("heading", { level: 1 }).parentElement!);
    }

    it.each([
      aDuetPrinter({ id: 4, status: "printing" }),
      aFlashforgePrinter({ id: 4, status: "printing" }),
    ])("follows a live pause in the $provider heading", async (printer) => {
      renderPrinter({ printer });
      await pushSnapshot(PRINTING);

      await pushUpdate({ print_stats: { state: "paused" } });

      const job = within(screen.getByRole("region", { name: "Current job" }));
      expect(job.getByText("paused")).toBeVisible();
      expect(printerHeading().getByText("paused")).toBeVisible();
      expect(printerHeading().queryByText("printing")).toBeNull();
      expect(job.queryByRole("button", { name: "Resume" })).toBeNull();
    });

    it.each([
      { state: "printing", badge: "printing" },
      { state: "running", badge: "printing" },
      { state: "busy", badge: "busy" },
      { state: "cancelling", badge: "busy" },
      { state: "standby", badge: "ready" },
      { state: "idle", badge: "ready" },
      { state: "ready", badge: "ready" },
      { state: "prepare", badge: "ready" },
      { state: "complete", badge: "ready" },
      { state: "cancelled", badge: "ready" },
      { state: "attention", badge: "error" },
      { state: "failed", badge: "error" },
      { state: "error", badge: "error" },
      { state: "shutdown", badge: "offline" },
      { state: "warming_up", badge: "unknown" },
    ])("shows $state in the heading as $badge", async ({ state, badge }) => {
      renderPrinter({ printer: aPrinter({ id: 4, status: "paused" }) });

      await pushSnapshot({ webhooks: { state: "ready" }, print_stats: { state } });

      expect(printerHeading().getByText(badge)).toBeVisible();
    });

    it.each([
      { provider: "bambu_lan", active: [], badge: "ready" },
      {
        provider: "bambu_lan",
        active: [{ code: "0700_8011", severity: null, part: "ams", cause: null }],
        badge: "error",
      },
      { provider: "moonraker", active: [], badge: "error" },
    ] as const)(
      "shows a $provider error with the faults $active as $badge",
      async ({ provider, active, badge }) => {
        renderPrinter({ printer: aPrinter({ id: 4, provider }) });

        await pushSnapshot({
          print_stats: { state: "error" },
          faults: { active, maintenance: [] },
        });

        expect(printerHeading().getByText(badge)).toBeVisible();
      },
    );

    it.each([
      { state: "ready", badge: "ready" },
      { state: "error", badge: "error" },
      { state: "shutdown", badge: "offline" },
      { state: "startup", badge: "unknown" },
    ])("uses controller $state in the heading without a print state", async ({ state, badge }) => {
      renderPrinter({ printer: aPrinter({ id: 4, status: "printing" }) });

      await pushSnapshot({ webhooks: { state } });

      expect(printerHeading().getByText(badge)).toBeVisible();
    });

    it.each([
      { status: "paused", badge: "paused" },
      { status: "offline", badge: "unknown" },
    ] as const)(
      "shows $badge in the heading for a temperature-only report after $status",
      async ({ status, badge }) => {
        renderPrinter({ printer: aPrinter({ id: 4, status }) });

        await pushSnapshot({ extruder: { temperature: 24 } });

        expect(printerHeading().getByText(badge)).toBeVisible();
        expect(printerHeading().getByText(/Live/)).toBeVisible();
      },
    );

    it("says it is connecting until the printer has answered once", async () => {
      renderPrinter();
      await screen.findByRole("tab", { name: "Status" });

      const job = within(screen.getByRole("region", { name: "Current job" }));
      expect(job.getByText("Connecting…")).toBeVisible();
      expect(screen.queryByText(/Reconnecting…/)).not.toBeInTheDocument();
    });

    it.each(["printing", "offline"] as const)(
      "clears the heading on socket loss despite a saved %s status",
      async (status) => {
        renderPrinter({ printer: aPrinter({ id: 4, status }) });
        await pushSnapshot({ print_stats: { state: "paused" } });

        act(() => FakeSocket.latest?.onclose?.());

        expect(printerHeading().getByText("unknown")).toBeVisible();
        expect(printerHeading().getByText(/Last reading now/)).toBeVisible();
        expect(printerHeading().queryByText(/Reconnecting…|Live/)).toBeNull();
      },
    );

    it("dates the saved state in the heading until the printer reports", async () => {
      const twoHoursAgo = new Date(Date.now() - 2 * 3_600_000).toISOString();
      renderPrinter({
        printer: aPrinter({ id: 4, status: "ready", last_seen_at: twoHoursAgo }),
      });
      await screen.findByRole("heading", { level: 1 });

      expect(printerHeading().getByText("ready")).toBeVisible();
      expect(printerHeading().getByText(/Moonraker · Last reading 2h ago/)).toBeVisible();

      await pushSnapshot(PRINTING);

      expect(printerHeading().getByText("Moonraker · Live")).toBeVisible();
    });

    it.each([{ status: "offline" }, { status: "error" }, { status: "unknown" }] as const)(
      "dates the last contact of a saved $status printer",
      async ({ status }) => {
        const twoHoursAgo = new Date(Date.now() - 2 * 3_600_000).toISOString();
        renderPrinter({ printer: aPrinter({ id: 4, status, last_seen_at: twoHoursAgo }) });
        await screen.findByRole("heading", { level: 1 });

        expect(printerHeading().getByText(status)).toBeVisible();
        expect(printerHeading().getByText(/Moonraker · Last reading 2h ago/)).toBeVisible();
      },
    );

    it("claims no reading from a printer that never answered", async () => {
      renderPrinter({ printer: aPrinter({ id: 4, status: "ready", last_seen_at: null }) });
      await screen.findByRole("heading", { level: 1 });

      expect(printerHeading().getByText("Moonraker")).toBeVisible();
    });

    it("shows a reported outage in the heading until recovery", async () => {
      renderPrinter();
      await pushSnapshot(PRINTING);

      act(() => FakeSocket.latest?.onmessage?.({ data: JSON.stringify({ type: "offline" }) }));

      expect(printerHeading().getByText("offline")).toBeVisible();
      await pushSnapshot({ print_stats: { state: "paused" } });
      expect(printerHeading().getByText("paused")).toBeVisible();
    });

    it("reuses fresh history on repeated idle reports", async () => {
      const app = renderPrinter();
      await pushSnapshot(READY);
      await waitFor(() => expect(app.client.isFetching()).toBe(0));
      const reads = () => app.requests().filter((r) => r.url.includes("/4/jobs"));
      const initial = reads().length;
      await pushUpdate({ print_stats: { state: "standby" } });
      await pushSnapshot(READY);
      expect(reads()).toHaveLength(initial);
    });

    it.each([
      { state: "paused" },
      { filename: "other.gcode" },
      { print_duration: 0 },
      { state: "printing", run_id: "next" },
    ])("refreshes history on a print change %j", async (print_stats) => {
      const app = renderPrinter();
      await pushSnapshot({ print_stats: { ...PRINTING.print_stats, filename: "part.gcode" } });
      await waitFor(() => expect(app.client.isFetching()).toBe(0));
      const reads = () => app.requests().filter((r) => r.url.includes("/4/jobs"));
      const initial = reads().length;
      await pushUpdate({ print_stats });
      await waitFor(() => expect(reads()).toHaveLength(initial + 1));
    });

    it("bounds history refreshes while printing continues", async () => {
      const app = renderPrinter();
      const clock = vi.spyOn(performance, "now").mockReturnValue(100000);
      try {
        await pushSnapshot(PRINTING);
        await waitFor(() => expect(app.client.isFetching()).toBe(0));
        const reads = () => app.requests().filter((r) => r.url.includes("/4/jobs"));
        const initial = reads().length;
        clock.mockReturnValue(101999);
        await pushUpdate(PRINTING);
        expect(reads()).toHaveLength(initial);
        clock.mockReturnValue(102000);
        await pushUpdate(PRINTING);
        await waitFor(() => expect(reads()).toHaveLength(initial + 1));
      } finally {
        clock.mockRestore();
      }
    });

    it("keeps refreshing history after the clock is set back", async () => {
      const app = renderPrinter();
      const wall = vi.spyOn(Date, "now").mockReturnValue(7_200_000);
      const elapsed = vi.spyOn(performance, "now").mockReturnValue(100_000);
      try {
        await pushSnapshot(PRINTING);
        await waitFor(() => expect(app.client.isFetching()).toBe(0));
        const reads = () => app.requests().filter((r) => r.url.includes("/4/jobs"));
        const initial = reads().length;
        wall.mockReturnValue(2_000);
        elapsed.mockReturnValue(102_000);
        await pushUpdate(PRINTING);
        await waitFor(() => expect(reads()).toHaveLength(initial + 1));
      } finally {
        wall.mockRestore();
        elapsed.mockRestore();
      }
    });

    it.each([
      ["settings", "Name"],
      ["jobs", "Search runs"],
      ["status", "Hotend target"],
      ["status", "G-code command"],
      ["status", "Print speed target (%)"],
      ["status", "PLA 200 / 60 °C"],
    ])("leaves %s input %s untouched by temperature ticks", async (tab, name) => {
      const app = renderPrinter({ at: "/printers/4?tab=" + tab });
      await pushSnapshot(READY);
      const input = await screen.findByLabelText(name);
      await waitFor(() => expect(app.client.isFetching()).toBe(0));
      const changes: MutationRecord[] = [];
      const watcher = new MutationObserver((records) => changes.push(...records));
      watcher.observe(input, { attributes: true });
      await pushUpdate({ extruder: { temperature: 25 } });
      watcher.disconnect();
      expect(changes).toHaveLength(0);
    });

    it("keeps the fields an update did not mention", async () => {
      // A patch carries only what changed. Replacing the snapshot with it would
      // blank the filename and the duration on every temperature tick, which
      // arrives about once a second.
      renderPrinter();
      await screen.findByText("Voron");
      await pushSnapshot({
        print_stats: { state: "printing", filename: "bracket.gcode", print_duration: 60 },
      });

      await pushUpdate({ print_stats: { print_duration: 120 } });

      expect(await screen.findAllByText(/bracket\.gcode/)).not.toHaveLength(0);
    });

    it("clears an unavailable percentage without losing a real zero", async () => {
      renderPrinter();
      const job = within(await screen.findByRole("region", { name: "Current job" }));
      await pushSnapshot({
        print_stats: { state: "printing", filename: "bracket.gcode" },
        virtual_sdcard: { progress: 0.8 },
      });
      const progress = job.getByText("Progress").parentElement;
      expect(progress).toHaveTextContent("80%");
      await pushUpdate({ print_stats: { print_duration: 20 } });
      expect(progress).toHaveTextContent("80%");
      await pushUpdate({ virtual_sdcard: { progress: null } });
      expect(progress).toHaveTextContent("—");
      expect(job.queryByText("80%")).not.toBeInTheDocument();
      await pushUpdate({ virtual_sdcard: { progress: 0 } });
      expect(progress).toHaveTextContent("0%");
    });

    it("distinguishes elapsed time from print time across sparse Klipper reports", async () => {
      renderPrinter();
      const job = within(await screen.findByRole("region", { name: "Current job" }));
      await pushSnapshot({
        print_stats: { state: "printing", filename: "bracket.gcode", total_duration: 12 },
        virtual_sdcard: { progress: 0.22 },
      });
      expect(job.getByText("Elapsed").parentElement).toHaveTextContent("12s");
      expect(job.queryByText("Print time")).not.toBeInTheDocument();

      await pushUpdate({ print_stats: { print_duration: 0 } });
      expect(job.getByText("Elapsed").parentElement).toHaveTextContent("12s");
      expect(job.getByText("Print time").parentElement).toHaveTextContent("0s");

      await pushUpdate({ print_stats: { print_duration: 2, total_duration: 17 } });
      expect(job.getByText("Elapsed").parentElement).toHaveTextContent("17s");
      expect(job.getByText("Print time").parentElement).toHaveTextContent("2s");

      await pushUpdate({ print_stats: { state: "paused", total_duration: 23 } });
      expect(job.getByText("Elapsed").parentElement).toHaveTextContent("23s");
      expect(job.getByText("Print time").parentElement).toHaveTextContent("2s");
      expect(job.queryByText("Total")).not.toBeInTheDocument();

      await pushSnapshot({ print_stats: { state: "printing", print_duration: 0 } });
      expect(job.queryByText("Elapsed")).not.toBeInTheDocument();
      expect(job.getByText("Print time").parentElement).toHaveTextContent("0s");
    });

    it("says why the last print failed", async () => {
      renderPrinter({
        routes: {
          "GET /api/v1/printers/4/jobs": json([
            aPrintJob({
              id: 5,
              printer_id: 4,
              state: "failed",
              error: "provider_error",
              finished_at: "2026-01-01T00:01:00Z",
            }),
          ]),
        },
      });
      const current = within(await screen.findByRole("region", { name: "Current job" }));
      await pushSnapshot(READY);
      expect(await current.findByText("The printer integration reported an error.")).toBeVisible();
    });

    it("names the exact repeated Revision after a filename-less Moonraker transition", async () => {
      const remote = aPrinterFile({ model_name: "Calibration coupon" });
      const first = aPrintJob({
        id: 5,
        printer_id: 4,
        file_id: 20,
        model_id: 1,
        remote_filename: remote.remote_filename,
        state: "completed",
        finished_at: "2026-01-01T00:01:00Z",
      });
      const repeat = aPrintJob({
        ...first,
        id: 6,
        state: "started",
        finished_at: null,
      });
      let jobs = [first];
      renderPrinter({
        routes: {
          "GET /api/v1/printers/4/files": json([remote]),
          "GET /api/v1/printers/4/jobs": () => json(jobs),
        },
      });
      const current = within(await screen.findByRole("region", { name: "Current job" }));
      await pushSnapshot({
        print_stats: { state: "complete", filename: remote.remote_filename },
        virtual_sdcard: { progress: 1 },
      });
      expect(await current.findByText(/Last job · Calibration coupon/)).toBeVisible();

      jobs = [repeat, first];
      await pushUpdate({ print_stats: { state: "printing" }, virtual_sdcard: { progress: 0.15 } });

      expect(await current.findByText("Calibration coupon", { exact: true })).toBeVisible();
      expect(current.getByText(remote.remote_filename, { exact: true })).toBeVisible();
      expect(current.getByText("15%", { exact: true })).toBeVisible();
    });

    it("asks how the last print came out until the next one starts", async () => {
      const last = aPrintJob({
        id: 5,
        printer_id: 4,
        remote_filename: "bracket.gcode",
        state: "completed",
        finished_at: "2026-01-01T00:01:00Z",
        finish_photo_id: 12,
        can_review: true,
      });
      renderPrinter({ routes: { "GET /api/v1/printers/4/jobs": json([last]) } });
      const current = within(await screen.findByRole("region", { name: "Current job" }));

      await pushSnapshot({ print_stats: { state: "standby" } });
      expect(await current.findByRole("group", { name: "Did it come out well?" })).toBeVisible();
      expect(current.getByRole("button", { name: /^Open the photo of/ })).toBeVisible();

      await pushUpdate({ print_stats: { state: "printing", filename: "next.gcode" } });
      expect(current.queryByRole("group", { name: "Did it come out well?" })).toBeNull();
    });

    it.each([
      { given: { external_subtask_id: "812" }, title: "Benchy, 0.2 mm" },
      { given: { external_task_id: "440" }, title: "Benchy, 0.2 mm" },
      { given: { external_subtask_id: "999" }, title: "plate_1.gcode" },
      { given: { external_subtask_id: "0" }, title: "plate_1.gcode" },
    ])("titles a print reported as plate_1.gcode with $given", async ({ given, title }) => {
      renderPrinter({
        routes: {
          "GET /api/v1/printers/4/jobs": json([
            aPrintJob({
              printer_id: 4,
              state: "printing",
              remote_filename: "benchy-0a1b2c3d.gcode.3mf",
              display_name: "Benchy, 0.2 mm",
              external_task_id: "440",
              external_subtask_id: given.external_subtask_id === "0" ? "0" : "812",
            }),
          ]),
        },
      });
      await pushSnapshot({
        print_stats: { state: "printing", filename: "plate_1.gcode", ...given },
      });

      const current = within(await screen.findByRole("region", { name: "Current job" }));
      expect(await current.findByText(title)).toBeVisible();
    });

    it("uses a different file reported by the printer instead of the managed filename", async () => {
      const managed = aPrinterFile({ model_name: "Calibration coupon" });
      renderPrinter({
        routes: {
          "GET /api/v1/printers/4/files": json([managed]),
          "GET /api/v1/printers/4/jobs": json([
            aPrintJob({
              printer_id: 4,
              file_id: 20,
              model_id: 1,
              remote_filename: managed.remote_filename,
              state: "printing",
            }),
          ]),
        },
      });
      await pushSnapshot({
        print_stats: { state: "printing", filename: "Calibration/bed-square.gcode" },
      });
      const current = within(await screen.findByRole("region", { name: "Current job" }));
      expect(current.getByText("Calibration/bed-square.gcode")).toBeVisible();
      expect(current.queryByText("Calibration coupon")).not.toBeInTheDocument();
    });

    it("leaves a new run unnamed when only other or nonrunning jobs have names", async () => {
      renderPrinter({
        routes: {
          "GET /api/v1/printers/4/jobs": json([
            aPrintJob({ id: 8, printer_id: 3, state: "printing", remote_filename: "other.gcode" }),
            aPrintJob({
              id: 7,
              printer_id: 4,
              state: "uploading",
              remote_filename: "upload.gcode",
            }),
            aPrintJob({ id: 6, printer_id: 4, state: "queued", remote_filename: "next.gcode" }),
            aPrintJob({
              id: 5,
              printer_id: 4,
              state: "completed",
              remote_filename: "old.gcode",
              finished_at: "2026-01-01T00:01:00Z",
            }),
          ]),
        },
      });
      await pushSnapshot({
        print_stats: { state: "complete", filename: "old.gcode" },
        virtual_sdcard: { progress: 1 },
      });
      await pushUpdate({ print_stats: { state: "printing" } });

      const current = within(await screen.findByRole("region", { name: "Current job" }));
      expect(current.getByText("Print name not reported")).toBeVisible();
      expect(await current.findByText("Up next: next.gcode")).toBeVisible();
      expect(current.queryByText(/old\.gcode|other\.gcode|upload\.gcode/)).not.toBeInTheDocument();
    });

    it("retains a zero target across a sparse heater patch", async () => {
      renderPrinter();
      await pushSnapshot({ extruder: { temperature: 22, target: 0 } });
      await pushUpdate({ extruder: { temperature: 31 } });

      expect(screen.getByText("31 °C", { exact: true })).toBeVisible();
      expect(screen.getByText("Target 0 °C", { exact: true })).toBeVisible();
    });

    it("distinguishes an unavailable fan from a reported stop", async () => {
      renderPrinter();
      await pushSnapshot({ fan: { speed: 0 } });
      expect(screen.getByText("0%", { exact: true })).toBeVisible();

      await pushUpdate({ fan: { speed: null } });
      expect(screen.queryByText("0%", { exact: true })).not.toBeInTheDocument();
    });

    it("leaves out the cards of what the printer does not report", async () => {
      renderPrinter({ printer: aPrinter({ id: 4, provider: "octoprint" }) });
      await pushSnapshot({ print_stats: { state: "standby" }, fan: undefined });

      expect(await screen.findByRole("region", { name: "Machine" })).toBeVisible();
      expect(screen.queryByRole("region", { name: "Material setup" })).toBeNull();
      expect(screen.queryByRole("region", { name: "Part cooling fan" })).toBeNull();
    });

    it("retargets the fan rotor from reported output", async () => {
      renderPrinter();
      await pushSnapshot({ fan: { speed: 0 } });
      const fan = screen.getByRole("region", { name: "Part cooling fan" });
      const rotor = fan.querySelector("svg");
      expect(rotor).toHaveStyle({ transform: "rotate(0deg)" });

      await pushUpdate({ fan: { speed: 0.6 } });

      expect(rotor).toHaveStyle({ transform: "rotate(162deg)" });
      expect(within(fan).getByText("60%")).toBeVisible();
    });

    it("shows an absent Bambu SD card on the machine panel", async () => {
      renderPrinter({ printer: aPrinter({ id: 4, provider: "bambu_lan" }) });
      await pushSnapshot({ bambu_storage: { card_present: false } });
      const machine = within(screen.getByRole("region", { name: "Machine" }));
      expect(machine.getByText("Not inserted")).toBeVisible();
      expect(machine.queryByText("Chamber")).not.toBeInTheDocument();
    });

    it("prefers the chamber sensor across sparse heater updates", async () => {
      renderPrinter();
      await pushSnapshot({ "heater_generic chamber": { temperature: 34 } });
      const machine = within(screen.getByRole("region", { name: "Machine" }));
      expect(machine.getByText("34 °C")).toBeVisible();
      await pushUpdate({ "temperature_sensor chamber": { temperature: 0 } });
      await pushUpdate({ "heater_generic chamber": { temperature: 36 } });
      expect(machine.getByText("0 °C")).toBeVisible();
      await pushUpdate({ "temperature_sensor chamber": { temperature: null } });
      expect(machine.getByText("36 °C")).toBeVisible();
      await pushUpdate({ "heater_generic chamber": { temperature: null } });
      expect(machine.queryByText("Chamber")).not.toBeInTheDocument();
    });

    it("displays Bambu chamber temperature from a standalone reading", async () => {
      renderPrinter({ printer: aPrinter({ id: 4, provider: "bambu_lan" }) });
      await pushSnapshot({ "temperature_sensor chamber": { temperature: 30 } });
      const machine = within(screen.getByRole("region", { name: "Machine" }));
      expect(machine.getByText("30 °C")).toBeVisible();
      expect(machine.queryByText("SD card")).not.toBeInTheDocument();
    });

    it("shows what the printer does inside the active print", async () => {
      renderPrinter({ printer: aPrinter({ id: 4, provider: "bambu_lan" }) });
      await pushSnapshot({ print_stats: { state: "printing", stage: "bed_leveling" } });
      const job = within(screen.getByRole("region", { name: "Current job" }));
      expect(await job.findByText("Leveling the bed")).toBeVisible();
      await pushUpdate({ print_stats: { stage: null } });
      expect(job.queryByText("Leveling the bed")).not.toBeInTheDocument();
    });

    it("offers to skip an object once the print has several", async () => {
      const printer = aPrinter({ id: 4, provider: "moonraker" });
      renderPrinter({
        printer: {
          ...printer,
          capabilities: { ...printer.capabilities, controls: ["skip_object"] },
        },
      });
      await pushSnapshot({
        print_stats: { state: "printing" },
        print_objects: { count: 3, skipped: 0 },
      });
      const job = within(screen.getByRole("region", { name: "Current job" }));
      expect(await job.findByRole("button", { name: "Skip object" })).toBeEnabled();
      await pushUpdate({ print_objects: { count: 3, skipped: 1 } });
      expect(job.getByText("1 of 3 objects skipped")).toBeVisible();
    });

    it.each([
      [
        "a light",
        "Light switched",
        "light",
        async (user: ReturnType<typeof userEvent.setup>) =>
          user.click(await screen.findByRole("switch", { name: "Chamber light" })),
      ],
      [
        "a speed",
        "Print speed changed",
        "speed-profile",
        async (user: ReturnType<typeof userEvent.setup>) =>
          user.selectOptions(await screen.findByRole("combobox", { name: "Print speed" }), "Sport"),
      ],
    ])("says that %s changed once the printer confirmed it", async (_name, said, path, change) => {
      const user = userEvent.setup();
      const printer = aPrinter({ id: 4, provider: "bambu_lan" });
      const answer = Promise.withResolvers<Response>();
      renderPrinter({
        printer: {
          ...printer,
          capabilities: { ...printer.capabilities, controls: ["light", "speed_profile"] },
        },
        routes: { [`POST /api/v1/printers/4/${path}`]: () => answer.promise },
      });
      await pushSnapshot({
        print_stats: { state: "printing" },
        device: {
          developer_mode: "on",
          lights: [{ light: "chamber", on: false }],
          speed_profile: "standard",
        },
      });
      await change(user);
      expect(await screen.findByText("Sending command…")).toBeVisible();
      expect(screen.queryByText(said)).not.toBeInTheDocument();
      await act(async () => answer.resolve(json({ ok: true })));
      expect(await screen.findByText(said)).toBeVisible();
    });

    it("holds the print controls while Developer Mode is off", async () => {
      renderPrinter({ printer: aPrinter({ id: 4, provider: "bambu_lan" }) });
      await pushSnapshot({ print_stats: { state: "printing" }, device: { developer_mode: "off" } });
      const job = within(screen.getByRole("region", { name: "Current job" }));
      expect(job.getByRole("button", { name: "Pause" })).toBeDisabled();
      expect(job.getByRole("button", { name: "Cancel print…" })).toBeDisabled();
      expect(
        job.getByText(
          "Developer Mode is off on the printer, so PrintStash cannot control its prints or delete its files.",
        ),
      ).toBeVisible();
    });

    it("deletes no Bambu file while Developer Mode is off", async () => {
      renderPrinter({
        printer: aPrinter({ id: 4, provider: "bambu_lan" }),
        routes: { "GET /api/v1/printers/4/files": json([aPrinterFile()]) },
      });
      await userEvent.click(await screen.findByRole("tab", { name: "Files" }));
      const inspector = within(await screen.findByRole("complementary", { name: "Selected file" }));
      await pushSnapshot({ print_stats: { state: "standby" }, device: { developer_mode: "off" } });
      expect(await inspector.findByRole("button", { name: "Delete" })).toBeDisabled();
      expect(inspector.getByRole("button", { name: "Download" })).toBeEnabled();
      expect(
        inspector.getByText(
          "Developer Mode is off on the printer, so PrintStash cannot control its prints or delete its files.",
        ),
      ).toBeVisible();
    });

    it("promises no end while the print is paused", async () => {
      renderPrinter({ printer: aPrinter({ id: 4, provider: "bambu_lan" }) });
      await pushSnapshot({ print_stats: { state: "printing", remaining_minutes: 37 } });
      const job = within(screen.getByRole("region", { name: "Current job" }));
      expect(await job.findByText("Finishes")).toBeVisible();
      await pushUpdate({ print_stats: { state: "paused" } });
      expect(job.queryByText("Finishes")).not.toBeInTheDocument();
    });

    it("leads from a printer that never connected to its connection checks", async () => {
      renderPrinter({
        printer: aPrinter({ id: 4, provider: "bambu_lan", status: "offline", last_seen_at: null }),
      });
      await userEvent.click(
        await screen.findByRole("button", { name: "Why does it not connect?" }),
      );
      expect(await screen.findByRole("region", { name: "Connection checks" })).toBeVisible();
    });

    it("shows the Bambu time estimate only during the active job", async () => {
      renderPrinter({ printer: aPrinter({ id: 4, provider: "bambu_lan" }) });
      await pushSnapshot({ print_stats: { state: "printing", remaining_minutes: 37 } });
      const job = within(screen.getByRole("region", { name: "Current job" }));
      expect(job.getByText("37m")).toBeVisible();
      await pushUpdate({ print_stats: { remaining_minutes: 0 } });
      expect(job.getByText("0m")).toBeVisible();
      await pushUpdate({ print_stats: { state: "complete" } });
      expect(job.queryByText("Time remaining")).not.toBeInTheDocument();
    });

    it("keeps the Bambu layer total across a sparse layer update", async () => {
      renderPrinter({ printer: aPrinter({ id: 4, provider: "bambu_lan" }) });
      await pushSnapshot({
        print_stats: { state: "printing", external_current_layer: 0, external_total_layers: 120 },
      });
      const job = screen.getByRole("region", { name: "Current job" });
      expect(within(job).getByText("0 / 120")).toBeVisible();

      await pushUpdate({ print_stats: { external_current_layer: 8 } });

      expect(within(job).getByText("8 / 120")).toBeVisible();

      await pushUpdate({ print_stats: { external_current_layer: 0, external_total_layers: null } });

      expect(within(job).queryByText("8 / 120")).not.toBeInTheDocument();
      expect(within(job).queryByText("0 / 120")).not.toBeInTheDocument();
    });

    it("drops the previous Bambu job metrics when a new print starts", async () => {
      renderPrinter({ printer: aPrinter({ id: 4, provider: "bambu_lan" }) });
      await pushSnapshot({
        print_stats: {
          state: "complete",
          filename: "old.gcode",
          external_current_layer: 120,
          external_total_layers: 120,
        },
        virtual_sdcard: { progress: 1 },
      });

      await pushUpdate({ print_stats: { state: "printing" } });

      const job = screen.getByRole("region", { name: "Current job" });
      expect(within(job).getByRole("button", { name: "Pause" })).toBeEnabled();
      expect(within(job).queryByText("old.gcode")).not.toBeInTheDocument();
      expect(within(job).queryByText("120 / 120")).not.toBeInTheDocument();
      expect(within(job).queryByText("100%")).not.toBeInTheDocument();
    });

    it("shows Ready only when the live Klipper controller reports it is idle", async () => {
      renderPrinter();
      const job = within(await screen.findByRole("region", { name: "Current job" }));
      expect(job.queryByText("Ready")).not.toBeInTheDocument();
      await pushSnapshot({ ...READY, webhooks: { state: "error" } });
      expect(job.queryByText("Ready")).not.toBeInTheDocument();
      await pushSnapshot({ ...READY, idle_timeout: { state: "Printing" } });
      expect(job.queryByText("Ready")).not.toBeInTheDocument();
      await pushSnapshot(READY);
      expect(job.getByText("Ready")).toBeVisible();
    });

    it.each([false, true])(
      "shows the dated Moonraker reference beside the manual feed (stale: %s)",
      async (stale) => {
        renderPrinter({
          at: "/printers/4?tab=controls",
          routes: {
            "GET /api/v1/printers/4/material-state": json({
              tools: [],
              slots: [
                {
                  slot_key: "tool0",
                  label: "Manual feed 1",
                  source: "manual",
                  state: "loaded",
                  material_type: "PLA",
                  stale: false,
                },
                {
                  slot_key: "tool0",
                  label: "Tracked feed",
                  source: "moonraker_spoolman",
                  state: "unknown",
                  external_spool_id: 7,
                  observed_at: "2026-01-01T04:30:00",
                  stale,
                },
                {
                  slot_key: "manual:2",
                  label: "Manual feed 2",
                  source: "manual",
                  state: "empty",
                  material_type: "ABS",
                  stale: false,
                },
              ],
            }),
          },
        });
        await pushSnapshot(READY);
        const filament = within(screen.getByRole("region", { name: "Filament" }));
        expect(await filament.findByText("PLA")).toBeVisible();
        const report = filament.getByText("Moonraker reported Spoolman #7 (unverified)");
        expect(report).toBeVisible();
        const observedAt = "2026-01-01T04:30:00.000Z";
        expect(filament.getByText(new Date(observedAt).toLocaleString("en"))).toHaveAttribute(
          "datetime",
          observedAt,
        );
        expect(filament.getByText(/Manual feed 1.*Loaded/)).toBeVisible();
        expect(report.parentElement?.textContent?.includes("Stale")).toBe(stale);
        expect(filament.getByText("empty")).toBeVisible();
        expect(filament.queryByText("ABS")).not.toBeInTheDocument();
        expect(filament.getByRole("button", { name: "Feed 5 mm" })).toBeDisabled();
        expect(filament.getByRole("link", { name: "Materials & maintenance" })).toHaveAttribute(
          "href",
          "/printers/4?tab=materials",
        );
        expect(screen.queryByRole("region", { name: "Material setup" })).not.toBeInTheDocument();
      },
    );

    it("lists what a Klipper printer's own station holds, without its empty places", async () => {
      renderPrinter({
        routes: {
          "GET /api/v1/printers/4/material-state": json({
            tools: [],
            slots: [
              aMaterialSlot({
                slot_key: "snapmaker_u1:0:1",
                source: "snapmaker_u1",
                material_type: "TPU",
                state: "loaded",
              }),
              aMaterialSlot({
                slot_key: "snapmaker_u1:0:2",
                source: "snapmaker_u1",
                material_type: null,
                state: "empty",
              }),
            ],
          }),
        },
      });
      await pushSnapshot(READY);
      const filament = within(screen.getByRole("region", { name: "Filament" }));
      expect(await filament.findByText("TPU")).toBeVisible();
      expect(filament.getAllByRole("listitem")).toHaveLength(1);
      expect(filament.getByText("Toolhead 1 · Loaded")).toBeVisible();
      expect(filament.queryByText("No filament reported")).not.toBeInTheDocument();
    });

    it("keeps the Klipper feed summary read-only for viewers without reported slots", async () => {
      renderPrinter({
        printer: aPrinter({
          id: 4,
          access: printerAccess({ can_print: false, can_admin: false, can_control: false }),
        }),
      });
      await pushSnapshot(READY);
      const filament = within(screen.getByRole("region", { name: "Filament" }));
      expect(await filament.findByText("No filament reported")).toBeVisible();
      expect(filament.getByRole("button", { name: "Retract 5 mm" })).toBeDisabled();
      expect(filament.queryByRole("link")).not.toBeInTheDocument();
    });

    it("uses the Bambu machine facts when no motion data is available", async () => {
      renderPrinter({
        printer: aPrinter({
          id: 4,
          provider: "bambu_lan",
          model_name: "Bambu Lab P1S",
          capabilities: printerCapabilities({ can_send_gcode: false }),
        }),
        routes: {
          "GET /api/v1/printers/4/material-state": json({
            tools: [{ stale: false, nozzle_diameter_mm: 0.4 }],
            slots: [
              {
                slot_key: "ams-0",
                label: "AMS A1",
                state: "loaded",
                material_type: "PLA",
                color_hex: "#4269E1",
                stale: false,
              },
            ],
          }),
        },
      });

      expect(await screen.findByRole("heading", { name: "Machine" })).toBeVisible();
      expect(await screen.findByText("Bambu Lab P1S")).toBeVisible();
      expect(await screen.findByText("0.4 mm")).toBeVisible();
      expect(await screen.findByText("PLA", { exact: true })).toBeVisible();
      expect(screen.getByLabelText("#4269E1")).toHaveStyle({ backgroundColor: "#4269E1" });
      expect(screen.queryByText("X", { exact: true })).not.toBeInTheDocument();
    });

    it("shows only the four latest finished runs for the Bambu printer", async () => {
      const runs = [1, 5, 3, 2, 4].map((id) =>
        aPrintJob({
          id,
          printer_id: 4,
          remote_filename: `part-${id}.gcode`,
          state: id === 5 ? "failed" : "completed",
          finished_at: `2026-01-0${id}T01:00:00Z`,
        }),
      );
      renderPrinter({
        printer: aPrinter({ id: 4, provider: "bambu_lan" }),
        routes: {
          "GET /api/v1/printers/4/jobs": json([
            ...runs,
            aPrintJob({
              id: 6,
              printer_id: 5,
              remote_filename: "other.gcode",
              state: "completed",
              finished_at: "2026-01-06T01:00:00Z",
            }),
            aPrintJob({
              id: 7,
              printer_id: 4,
              remote_filename: "queued.gcode",
            }),
          ]),
        },
      });

      const history = within(await screen.findByRole("region", { name: "Print history" }));
      const rows = await history.findAllByRole("listitem");
      expect(rows).toHaveLength(4);
      for (const [index, id] of [5, 4, 3, 2].entries()) {
        expect(rows[index]).toHaveTextContent(`part-${id}.gcode`);
      }
      expect(rows[0]).toHaveTextContent("Failed");
    });

    it("omits the Bambu history summary when the only run is active", async () => {
      renderPrinter({
        printer: aPrinter({ id: 4, provider: "bambu_lan" }),
        routes: {
          "GET /api/v1/printers/4/jobs": json([aPrintJob({ printer_id: 4, state: "printing" })]),
        },
      });
      await pushSnapshot({ print_stats: { state: "printing", filename: "bracket.gcode" } });

      const current = screen.getByRole("region", { name: "Current job" });
      expect(within(current).getByText("bracket.gcode")).toBeVisible();
      await waitFor(() =>
        expect(screen.queryByRole("region", { name: "Print history" })).toBeNull(),
      );
      expect(screen.getByRole("tab", { name: "Jobs" })).toBeVisible();
    });

    it("says why a Bambu printer cannot start prints", async () => {
      renderPrinter({
        printer: aPrinter({
          id: 4,
          provider: "bambu_lan",
          start_block: "bambu_several_nozzles_unsupported",
        }),
      });
      await pushSnapshot({ print_stats: { state: "standby" } });

      const current = within(screen.getByRole("region", { name: "Current job" }));
      expect(
        current.getByText(
          "PrintStash cannot start prints on Bambu Lab printers with several nozzles yet.",
        ),
      ).toBeVisible();
    });

    it("opens the queue on this printer", async () => {
      renderPrinter();
      await pushSnapshot({ print_stats: { state: "standby" } });

      const current = within(screen.getByRole("region", { name: "Current job" }));
      expect(current.getByRole("link", { name: "View queue" })).toHaveAttribute(
        "href",
        "/printers?tab=queue&printer=4",
      );
    });

    it("asks for the finished part before the next print", async () => {
      renderPrinter({
        routes: {
          "GET /api/v1/printers/4/jobs": json([
            aPrintJob({
              id: 5,
              printer_id: 4,
              state: "completed",
              operator_gate_state: "pending",
              finished_at: "2026-01-01T00:01:00Z",
            }),
          ]),
        },
      });
      await pushSnapshot(READY);

      const current = within(screen.getByRole("region", { name: "Current job" }));
      expect(await current.findByText("Remove the part.")).toBeVisible();
      expect(current.queryByText("Ready")).not.toBeInTheDocument();
      expect(current.getByRole("link", { name: "Release the bed" })).toHaveAttribute(
        "href",
        "/printers?tab=queue&queue=recent",
      );
    });

    describe("the bed label", () => {
      const LABEL_READ = { method: "GET", url: "/api/v1/printers/4/bed-label", body: "" };

      async function openBedLabel(snapshot: PrinterSnapshot, answer: RouteAnswer = json(null)) {
        const { requests } = renderPrinter({
          printer: aPrinter({ id: 4, name: "Voron", operator_release_required: true }),
          routes: { "GET /api/v1/printers/4/bed-label": answer },
        });
        const reads = () => requests().filter(({ url }) => url.endsWith("/bed-label"));
        await pushSnapshot(snapshot);
        const current = within(screen.getByRole("region", { name: "Current job" }));
        expect(reads()).toEqual([]);

        await act(async () => userEvent.click(current.getByRole("button", { name: "Bed label" })));
        await waitFor(() => expect(reads()).toEqual([LABEL_READ]));
        await act(async () => vi.dynamicImportSettled());
        return { reads, dialog: within(screen.getByRole("dialog", { name: "Bed label" })) };
      }

      it.each([
        { moment: "a free bed", state: "standby" },
        { moment: "a print", state: "printing" },
      ])("is offered during $moment", async ({ state }) => {
        const { reads, dialog } = await openBedLabel({
          print_stats: { state, filename: "bracket.gcode" },
        });

        expect(await dialog.findByRole("button", { name: "Create label" })).toBeEnabled();
        expect(reads()).toEqual([LABEL_READ]);
      });

      it("offers to create one only after a slow answer says there is none", async () => {
        const answer = Promise.withResolvers<Response>();
        const { reads, dialog } = await openBedLabel(READY, () => answer.promise);
        expect(dialog.queryByRole("button", { name: "Create label" })).not.toBeInTheDocument();
        expect(dialog.getByRole("button", { name: "Print" })).toBeDisabled();

        await act(async () => answer.resolve(json(null)));

        expect(await dialog.findByRole("button", { name: "Create label" })).toBeEnabled();
        expect(dialog.getByRole("radio", { name: /^Anyone with the label/ })).toBeChecked();
        expect(reads()).toEqual([LABEL_READ]);
      });

      it("stays open when a print starts", async () => {
        const { dialog } = await openBedLabel(READY);
        await dialog.findByRole("button", { name: "Create label" });

        await pushSnapshot({ print_stats: { state: "printing", filename: "bracket.gcode" } });

        expect(screen.getByRole("dialog", { name: "Bed label" })).toBeVisible();
      });
    });

    it.each([
      { who: "a printer that does not wait for its bed", asks: false, admin: true },
      { who: "somebody who cannot manage the printer", asks: true, admin: false },
    ])("leaves out the bed label for $who", async ({ asks, admin }) => {
      renderPrinter({
        printer: aPrinter({
          id: 4,
          operator_release_required: asks,
          access: printerAccess({ role: admin ? "admin" : "control", can_admin: admin }),
        }),
      });
      await pushSnapshot(READY);

      const current = within(screen.getByRole("region", { name: "Current job" }));
      expect(current.getByRole("button", { name: "Print history" })).toBeVisible();
      expect(current.queryByRole("button", { name: "Bed label" })).not.toBeInTheDocument();
    });

    it("says why the queue sends nothing to a stopped printer", async () => {
      renderPrinter({
        printer: aPrinter({
          id: 4,
          drain_mode: true,
          drain_reason: "bambu_commands_unauthorized",
        }),
      });
      await pushSnapshot(READY);

      const current = within(screen.getByRole("region", { name: "Current job" }));
      expect(current.getByText(/Turn on LAN Only and Developer Mode/)).toBeVisible();
    });

    it("keeps Bambu job history readable for viewers", async () => {
      renderPrinter({
        printer: aPrinter({
          id: 4,
          provider: "bambu_lan",
          access: printerAccess({
            role: "view",
            can_print: false,
            can_control: false,
            can_admin: false,
          }),
        }),
      });
      await pushSnapshot({ print_stats: { state: "standby" } });

      const current = within(screen.getByRole("region", { name: "Current job" }));
      expect(current.getByText("No active print")).toBeVisible();
      expect(current.queryByRole("button", { name: "Add to queue" })).not.toBeInTheDocument();
      expect(screen.queryByRole("button", { name: "Printer settings" })).not.toBeInTheDocument();
      expect(screen.queryByRole("region", { name: "Part cooling fan" })).not.toBeInTheDocument();

      const history = within(screen.getByRole("region", { name: "Print history" }));
      expect(history.getByRole("link", { name: "Jobs" })).toBeVisible();
      expect(await history.findByText("No print jobs yet.")).toBeVisible();
    });

    it("lays out reported AMS trays by unit with the external spool apart", async () => {
      const slots = [
        {
          slot_key: "ams:0:0",
          label: "AMS 0 tray 0",
          state: "loaded",
          material_type: "PLA",
          color_hex: "#4169E1",
        },
        {
          slot_key: "ams:0:1",
          label: "AMS 0 tray 1",
          state: "loaded",
          material_type: "PETG",
          color_hex: "#FFFFFF",
        },
        { slot_key: "ams:0:2", label: "AMS 0 tray 2", state: "empty" },
        { slot_key: "ams:0:3", label: "AMS 0 tray 3", state: "unknown" },
        { slot_key: "ams:2:0", label: "AMS 2 tray 0", state: "empty" },
        { slot_key: "external", label: "External spool", state: "empty" },
      ].map((slot) => ({ ...slot, source: "bambu_ams", stale: false }));
      renderPrinter({
        printer: aPrinter({ id: 4, provider: "bambu_lan" }),
        routes: { "GET /api/v1/printers/4/material-state": json({ tools: [], slots }) },
      });

      const bank = await screen.findByRole("region", { name: "AMS A" });
      expect(within(bank).getAllByRole("listitem")).toHaveLength(4);
      expect(within(bank).getByText("PLA")).toBeVisible();
      expect(within(bank).getByLabelText("#4169E1")).toHaveStyle({ backgroundColor: "#4169E1" });
      expect(within(bank).getByText("unknown")).toBeVisible();
      expect(within(bank).queryByText("External spool")).not.toBeInTheDocument();
      expect(screen.getByRole("region", { name: "AMS C" })).toBeVisible();
      expect(screen.getByText("External spool")).toBeVisible();
    });

    it("identifies both reported external Bambu inputs", async () => {
      const slots = ["external", "external:254"].map((slot_key) => ({
        slot_key,
        label: "External spool",
        state: "loaded",
        material_type: "PLA",
        source: "bambu_ams",
        stale: false,
      }));
      renderPrinter({
        printer: aPrinter({ id: 4, provider: "bambu_lan" }),
        routes: { "GET /api/v1/printers/4/material-state": json({ tools: [], slots }) },
      });
      expect(await screen.findByText("External spool 254")).toBeVisible();
      expect(screen.getByText("External spool 255")).toBeVisible();
    });

    it("clears live readings when the provider goes offline", async () => {
      renderPrinter();
      await pushSnapshot({ extruder: { temperature: 24.5 } });
      act(() => {
        FakeSocket.latest?.onmessage?.({ data: JSON.stringify({ type: "offline" }) });
      });

      expect(screen.queryByText("24.5 °C", { exact: true })).not.toBeInTheDocument();
      expect(screen.getByText("Telemetry disconnected")).toBeVisible();
    });

    it("takes the new value the update carried", async () => {
      renderPrinter();
      await screen.findByText("Voron");
      await pushSnapshot({ print_stats: { state: "paused", filename: "bracket.gcode" } });

      await pushUpdate({ print_stats: { state: "printing" } });

      await waitFor(() =>
        expect(screen.getByRole("button", { name: /Pause/ })).toBeInTheDocument(),
      );
    });
  });

  describe("controlling a print that will not obey", () => {
    it.each([
      {
        name: "another command still runs",
        reply: () => json({ detail: "printer_command_in_progress" }, 409),
        shown: /still working on another command/,
      },
      {
        name: "the printer never answers",
        reply: () => json({ detail: "printer_command_unconfirmed" }, 502),
        shown: /Look at the printer before you send it again/,
      },
      {
        name: "a reverse proxy stops waiting",
        reply: () => new Response("<html>Gateway Time-out</html>", { status: 504 }),
        shown: /Look at the printer before you send it again/,
      },
    ])("explains a resume when $name", async ({ reply, shown }) => {
      const user = userEvent.setup();
      renderPrinter({ routes: { "POST /api/v1/printers/4/resume": reply } });
      await screen.findByText("Voron");
      await pushSnapshot({ print_stats: { state: "paused", filename: "bracket.gcode" } });

      await user.click(await screen.findByRole("button", { name: /Resume/ }));

      expect(await screen.findByText(shown)).toBeVisible();
    });

    it("says so when the printer refuses a pause", async () => {
      // The button going quiet reads as the click not registering, and the user
      // presses it again.
      const user = userEvent.setup();
      renderPrinter({
        routes: {
          "POST /api/v1/printers/4/pause": json(
            { detail: "operation_not_supported_for_provider" },
            409,
          ),
        },
      });
      await screen.findByText("Voron");
      await pushSnapshot(PRINTING);

      await user.click(await screen.findByRole("button", { name: /Pause/ }));

      expect(
        await screen.findByText("This action is unavailable for the printer integration."),
      ).toBeInTheDocument();
    });
  });
});

/** Connection cleanup takes effect before close events or deferred tickets can reconnect. */
describe("printer page connection lifetimes", () => {
  beforeEach(() => vi.useFakeTimers());
  afterEach(() => {
    vi.clearAllTimers();
    vi.useRealTimers();
  });

  async function settle() {
    await act(async () => vi.advanceTimersByTimeAsync(0));
  }

  it("does not reconnect a disposed printer page", async () => {
    const page = renderPrinter();
    await settle();
    expect(FakeSocket.instances).toHaveLength(1);
    page.unmount();
    await act(async () => vi.advanceTimersByTimeAsync(10_000));
    expect(
      page.requestsWithMethod("POST").filter(({ url }) => url.includes("ws-ticket")),
    ).toHaveLength(1);
  });

  it("rejects an abandoned printer page ticket", async () => {
    const ticket = Promise.withResolvers<Response>();
    const page = renderPrinter({
      routes: { "POST /api/v1/printers/4/ws-ticket": () => ticket.promise },
    });
    await settle();
    page.unmount();
    ticket.resolve(json({ ticket: "obsolete", expires_in: 60 }));
    await settle();
    expect(FakeSocket.instances).toHaveLength(0);
  });

  it("ignores old printer snapshot callbacks after a switch", async () => {
    const page = renderPrinter();
    await settle();
    const oldMessage = FakeSocket.latest?.onmessage;
    page.route({
      "GET /api/v1/printers/8/jobs": json([]),
      "GET /api/v1/printers/8/files": json([]),
      "GET /api/v1/printers/8/diagnostics": json({ provider: "moonraker", checks: [] }),
      "GET /api/v1/printers/8/config": json({ config: "" }),
      "POST /api/v1/printers/8/ws-ticket": json({ ticket: "fresh", expires_in: 60 }),
    });
    page.rerender(
      <PrinterDetailPage printerId={8} initialPrinter={aPrinter({ id: 8, name: "Prusa" })} />,
    );
    await settle();
    act(() =>
      oldMessage?.({
        data: JSON.stringify({
          type: "snapshot",
          data: { print_stats: { state: "printing", filename: "obsolete.gcode" } },
        }),
      }),
    );
    expect(screen.queryAllByText("obsolete.gcode")).toHaveLength(0);
    page.unmount();
  });

  it("reauthorizes the printer socket on a new login", async () => {
    const page = renderPrinter();
    await settle();
    const first = FakeSocket.instances[0];
    act(() => {
      clearLogin();
      storeLogin("", { id: 9, username: "next", email: null, is_superuser: false });
    });
    await settle();
    expect(first?.close).toHaveBeenCalledOnce();
    expect(FakeSocket.instances).toHaveLength(2);
    const current = FakeSocket.instances[1];
    act(() =>
      current?.onmessage?.({
        data: JSON.stringify({
          type: "snapshot",
          data: { print_stats: { state: "printing", filename: "current.gcode" } },
        }),
      }),
    );
    expect(screen.getAllByText("current.gcode")).not.toHaveLength(0);
    page.unmount();
  });

  it("keeps reconnecting while the server is unreachable", async () => {
    const page = renderPrinter();
    await settle();
    const tickets = () =>
      page.requestsWithMethod("POST").filter(({ url }) => url.includes("ws-ticket"));
    // The server restarts: the socket drops and the next ticket request fails.
    page.route({
      "POST /api/v1/printers/4/ws-ticket": () =>
        Promise.reject(new TypeError("NetworkError when attempting to fetch resource.")),
    });
    act(() => FakeSocket.latest?.onclose?.());
    await act(async () => vi.advanceTimersByTimeAsync(3_000));
    expect(tickets()).toHaveLength(2);
    expect(screen.queryByText(/WS error/)).not.toBeInTheDocument();

    // Back online: the backed-off retry opens a fresh socket.
    page.route({ "POST /api/v1/printers/4/ws-ticket": json({ ticket: "t2", expires_in: 60 }) });
    await act(async () => vi.advanceTimersByTimeAsync(6_000));
    expect(tickets()).toHaveLength(3);
    expect(FakeSocket.instances).toHaveLength(2);
    page.unmount();
  });

  it("stops reconnecting when the server refuses the printer socket", async () => {
    const page = renderPrinter({
      routes: { "POST /api/v1/printers/4/ws-ticket": json({ detail: "forbidden" }, 403) },
    });
    await settle();
    expect(screen.getByText(/WS error/)).toBeInTheDocument();
    await act(async () => vi.advanceTimersByTimeAsync(60_000));
    expect(
      page.requestsWithMethod("POST").filter(({ url }) => url.includes("ws-ticket")),
    ).toHaveLength(1);
    page.unmount();
  });

  function frame(message: { type: string; data?: PrinterSnapshot; age_s?: number }) {
    act(() => FakeSocket.latest?.onmessage?.({ data: JSON.stringify(message) }));
  }

  it("takes a silent connection for a lost one", async () => {
    const page = renderPrinter();
    await settle();
    frame({ type: "snapshot", data: PRINTING });
    frame({ type: "alive" });
    await act(async () => vi.advanceTimersByTimeAsync(14_000));
    expect(screen.getByRole("button", { name: "Pause" })).toBeEnabled();

    await act(async () => vi.advanceTimersByTimeAsync(1_000));

    expect(screen.queryByRole("button", { name: "Pause" })).not.toBeInTheDocument();
    expect(screen.getAllByText(/Reconnecting…/)).not.toHaveLength(0);
    await act(async () => vi.advanceTimersByTimeAsync(3_000));
    expect(FakeSocket.instances).toHaveLength(2);
    page.unmount();
  });

  it("ages the last reading while the connection stays lost", async () => {
    const page = renderPrinter({
      routes: { "POST /api/v1/printers/4/ws-ticket": json({ ticket: "t" }) },
    });
    await settle();
    frame({ type: "snapshot", data: PRINTING });
    act(() => FakeSocket.latest?.onclose?.());
    expect(screen.getByText(/Last reading now/)).toBeVisible();

    await act(async () => vi.advanceTimersByTimeAsync(150_000));

    expect(screen.getByText(/Last reading 2m ago/)).toBeVisible();
    page.unmount();
  });

  it("keeps a quiet printer live while the server says it is there", async () => {
    const page = renderPrinter();
    await settle();
    frame({ type: "snapshot", data: PRINTING });
    for (let beat = 0; beat < 12; beat += 1) {
      frame({ type: "alive" });
      await act(async () => vi.advanceTimersByTimeAsync(5_000));
    }

    expect(screen.getByRole("button", { name: "Pause" })).toBeEnabled();
    expect(FakeSocket.instances).toHaveLength(1);
    page.unmount();
  });

  describe("a printer that went quiet behind a working connection", () => {
    const READY: PrinterSnapshot = {
      webhooks: { state: "ready" },
      print_stats: { state: "standby" },
    };
    const printerHeading = () => within(screen.getByRole("heading", { level: 1 }).parentElement!);
    const job = () => within(screen.getByRole("region", { name: "Current job" }));
    const machine = () => within(screen.getByRole("region", { name: "Machine" }));
    async function stayAlive(seconds: number) {
      for (let beat = 0; beat < seconds / 5; beat += 1) {
        frame({ type: "alive" });
        await act(async () => vi.advanceTimersByTimeAsync(5_000));
      }
    }

    it("dates its state instead of calling it live", async () => {
      const page = renderPrinter();
      await settle();
      frame({ type: "snapshot", data: READY });
      expect(printerHeading().getByText(/Live/)).toBeVisible();
      expect(job().getByText("Ready")).toBeVisible();

      await stayAlive(180);

      expect(printerHeading().queryByText(/Live/)).not.toBeInTheDocument();
      expect(printerHeading().getByText(/Last reading 3m ago/)).toBeVisible();
      expect(machine().queryAllByText("Live")).toHaveLength(0);
      expect(machine().getAllByText(/Last reading 3m ago/)[0]).toBeVisible();
      expect(job().queryByText("Ready")).not.toBeInTheDocument();
      expect(FakeSocket.instances).toHaveLength(1);
      page.unmount();
    });

    it("is live again with its next report", async () => {
      const page = renderPrinter();
      await settle();
      frame({ type: "snapshot", data: READY });
      await stayAlive(180);

      frame({ type: "update", data: { extruder: { temperature: 25 } } });

      expect(printerHeading().getByText(/Live/)).toBeVisible();
      expect(job().getByText("Ready")).toBeVisible();
      page.unmount();
    });

    it("counts the age a saved snapshot already had on arrival", async () => {
      const page = renderPrinter();
      await settle();

      frame({ type: "snapshot", data: READY, age_s: 130 });

      expect(printerHeading().getByText(/Last reading 2m ago/)).toBeVisible();
      expect(job().queryByText("Ready")).not.toBeInTheDocument();
      page.unmount();
    });
  });

  it("reads the saved printer again when a print ends", async () => {
    const page = renderPrinter();
    await settle();
    frame({ type: "snapshot", data: PRINTING });
    await settle();
    const reads = () =>
      page.requests().filter(({ url }) => url.endsWith("/api/v1/printers/4")).length;
    const before = reads();

    frame({ type: "update", data: { print_stats: { state: "complete" } } });
    await settle();

    expect(reads()).toBeGreaterThan(before);
    page.unmount();
  });

  it("drops the last state when the browser goes offline", async () => {
    const page = renderPrinter();
    await settle();
    frame({ type: "snapshot", data: PRINTING });

    act(() => void window.dispatchEvent(new Event("offline")));

    expect(screen.queryByRole("button", { name: "Pause" })).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Emergency stop" })).toBeEnabled();
    act(() => void window.dispatchEvent(new Event("online")));
    page.unmount();
  });

  it("gives up waiting for an emergency stop that nobody answers", async () => {
    const page = renderPrinter({
      routes: {
        "POST /api/v1/printers/4/emergency_stop": (_url, init) =>
          new Promise((_resolve, reject) => {
            init?.signal?.addEventListener("abort", () => reject(init.signal?.reason));
          }),
      },
    });
    await settle();
    fireEvent.click(screen.getByRole("button", { name: "Emergency stop" }));
    const dialog = screen.getByRole("dialog", { name: "Emergency stop printer?" });
    fireEvent.click(within(dialog).getByRole("button", { name: "Emergency stop" }));

    await act(async () => vi.advanceTimersByTimeAsync(9_000));
    expect(within(dialog).queryByRole("alert")).not.toBeInTheDocument();
    await act(async () => vi.advanceTimersByTimeAsync(1_000));

    expect(within(dialog).getByRole("alert")).toHaveTextContent("No answer arrived in time.");
    page.unmount();
  });

  it("stops printer callbacks on logout", async () => {
    const page = renderPrinter();
    await settle();
    const socket = FakeSocket.latest;
    act(() =>
      socket?.onmessage?.({
        data: JSON.stringify({
          type: "snapshot",
          data: { print_stats: { state: "printing", filename: "private.gcode" } },
        }),
      }),
    );
    expect(screen.getAllByText(/private.gcode/)).not.toHaveLength(0);
    act(() => clearLogin());
    expect(socket?.close).toHaveBeenCalledOnce();
    expect(screen.queryAllByText("private.gcode")).toHaveLength(0);
    await act(async () => vi.advanceTimersByTimeAsync(10_000));
    expect(
      page.requestsWithMethod("POST").filter(({ url }) => url.includes("ws-ticket")),
    ).toHaveLength(1);
    page.unmount();
  });
});

describe("PrinterDetailPage HTTP ownership", () => {
  it("revalidates an initially supplied printer", async () => {
    renderPrinter({
      routes: { "GET /api/v1/printers/4": json(aPrinter({ id: 4, name: "Fresh printer" })) },
    });
    expect(await screen.findByText("Fresh printer")).toBeInTheDocument();
  });

  it("aborts reads for a previous printer", async () => {
    const pending = Promise.withResolvers<Response>();
    let signal: AbortSignal | null | undefined;
    const app = renderPrinter({
      routes: {
        "GET /api/v1/printers/4/files": (_url, init) => {
          signal ??= init?.signal;
          return pending.promise;
        },
        "GET /api/v1/printers/5": json(aPrinter({ id: 5, name: "New machine" })),
        "GET /api/v1/printers/5/jobs": json([]),
        "GET /api/v1/printers/5/material-state": json({ slots: [], tools: [] }),
        "GET /api/v1/printers/5/files": json([
          aPrinterFile({ id: 51, printer_id: 5, remote_filename: "current.gcode" }),
        ]),
        "GET /api/v1/printers/5/diagnostics": json({ provider: "moonraker", checks: [] }),
        "GET /api/v1/printers/5/config": json({ config: "" }),
        "GET /api/v1/printers/5/console": json([]),
        "GET /api/v1/printers/5/macros": json([]),
        "GET /api/v1/printers/5/heater-history": json(EMPTY_HEATER_HISTORY),
        "POST /api/v1/printers/5/ws-ticket": json({ ticket: "new", expires_in: 60 }),
      },
    });
    await waitFor(() =>
      expect(app.requestsWithMethod("GET").some((call) => call.url.includes("/4/files"))).toBe(
        true,
      ),
    );
    app.rerender(
      <PrinterDetailPage printerId={5} initialPrinter={aPrinter({ id: 5, name: "New machine" })} />,
    );
    expect(signal?.aborted).toBe(true);
    await userEvent.setup().click(await screen.findByRole("tab", { name: "Files" }));
    expect(
      await within(await screen.findByRole("table", { name: "Printer files" })).findByText(
        "current.gcode",
      ),
    ).toBeInTheDocument();
    await act(async () =>
      pending.resolve(json([aPrinterFile({ remote_filename: "obsolete.gcode" })])),
    );
    expect(screen.queryByText("obsolete.gcode")).not.toBeInTheDocument();
  });

  it.each([
    ["Config", "config"],
    ["Diagnostics", "diagnostics"],
  ])("waits for the %s tab before inspecting the printer", async (label, path) => {
    const app = renderPrinter();
    const tab = await screen.findByRole("tab", { name: label });
    const reads = () =>
      app
        .requestsWithMethod("GET")
        .filter((r) => r.url.endsWith("/4/config") || r.url.endsWith("/4/diagnostics"));
    expect(reads()).toHaveLength(0);
    await userEvent.click(tab);
    await waitFor(() => expect(reads().map((r) => r.url)).toEqual([`/api/v1/printers/4/${path}`]));
  });

  it("shares printer resources between mounted views", async () => {
    const printer = aPrinter({ id: 4, name: "Voron" });
    const app = renderApp(
      <>
        <PrinterDetailPage printerId={4} initialPrinter={printer} />
        <PrinterDetailPage printerId={4} initialPrinter={printer} />
      </>,
      {
        routes: {
          "GET /api/v1/printers/4": json(printer),
          "GET /api/v1/printers/4/cameras": cameraAccessDenied,
          "GET /api/v1/printers/4/failure-alerts": json(NOT_WATCHED),
          "GET /api/v1/printers/4/jobs": json([]),
          "GET /api/v1/printers/4/files": json([]),
          "GET /api/v1/printers/4/diagnostics": json(aPrinterDiagnostics()),
          "GET /api/v1/printers/4/config": json({ config: "" }),
          "GET /api/v1/printers/4/material-state": json({ tools: [], slots: [] }),
          "GET /api/v1/printers/4/bed-mesh": json({ state: "unconfigured" }),
          "GET /api/v1/printers/4/console": json([]),
          "GET /api/v1/printers/4/macros": json([]),
          "GET /api/v1/printers/4/heater-history": json(EMPTY_HEATER_HISTORY),
          "POST /api/v1/printers/4/ws-ticket": json({ ticket: "t", expires_in: 60 }),
        },
      },
    );
    await waitFor(() => expect(app.requestsWithMethod("GET")).toHaveLength(7));
    for (const path of [
      "/4/cameras",
      "/4/jobs",
      "/4/files",
      "/4/heater-history",
      "/4/bed-mesh",
      "/4/material-state",
    ])
      expect(app.requestsWithMethod("GET").filter((call) => call.url.includes(path))).toHaveLength(
        1,
      );
  });

  it.each([403, 404])("retires a loaded printer view after a %s denial", async (status) => {
    const app = renderPrinter();
    await screen.findByRole("heading", { name: "Voron" });
    await waitFor(() => expect(FakeSocket.latest?.onmessage).not.toBeNull());
    const socket = FakeSocket.latest;
    app.route({ "GET /api/v1/printers/4": json({ detail: "printer_permission_denied" }, status) });
    await act(async () => queryClient.invalidateQueries({ queryKey: ["printers", 4] }));
    await waitFor(() =>
      expect(screen.queryByRole("heading", { name: "Voron" })).not.toBeInTheDocument(),
    );
    expect(screen.queryByRole("tab", { name: "Settings" })).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Retry" })).toBeVisible();
    expect(socket?.close).toHaveBeenCalled();
    expect(socket?.onmessage).toBeNull();
  });

  async function replaceStream(app: ReturnType<typeof renderPrinter>) {
    const previous = FakeSocket.latest;
    app.route({ "GET /api/v1/printers/4": json({ detail: "printer_permission_denied" }, 403) });
    await act(async () => queryClient.invalidateQueries({ queryKey: ["printers", 4] }));
    const retry = await screen.findByRole("button", { name: "Retry" });
    expect(previous?.onmessage).toBeNull();

    app.route({ "GET /api/v1/printers/4": json(aPrinter({ id: 4, name: "Voron" })) });
    await userEvent.click(retry);
    await waitFor(() => expect(FakeSocket.latest).not.toBe(previous));
    await waitFor(() => expect(FakeSocket.latest?.onmessage).not.toBeNull());
  }

  it("releases print controls when a pause settles after stream retirement", async () => {
    const user = userEvent.setup();
    const pending = Promise.withResolvers<Response>();
    const app = renderPrinter({
      routes: { "POST /api/v1/printers/4/pause": () => pending.promise },
    });
    await pushSnapshot(PRINTING);
    await user.click(screen.getByRole("button", { name: "Pause" }));
    await waitFor(() =>
      expect(app.requestsWithMethod("POST").some((call) => call.url.endsWith("/pause"))).toBe(true),
    );

    await replaceStream(app);
    await pushSnapshot({ ...READY, print_stats: { state: "paused" } });
    expect(screen.getByRole("button", { name: "Resume" })).toBeDisabled();
    await act(async () => pending.resolve(json({ ok: true })));

    await waitFor(() => expect(screen.getByRole("button", { name: "Resume" })).toBeEnabled());
    expect(screen.getByRole("button", { name: "Cancel print…" })).toBeEnabled();
  });

  it("releases machine controls without announcing a retired command receipt", async () => {
    const user = userEvent.setup();
    const pending = Promise.withResolvers<Response>();
    const app = renderPrinter({ routes: { "POST /api/v1/printers/4/jog": () => pending.promise } });
    await pushSnapshot(READY);
    await user.click(screen.getByRole("button", { name: "X+" }));
    await waitFor(() =>
      expect(app.requestsWithMethod("POST").some((call) => call.url.endsWith("/jog"))).toBe(true),
    );

    await replaceStream(app);
    await pushSnapshot(READY);
    await act(async () => pending.resolve(json({ ok: true })));

    await waitFor(() => expect(screen.getByRole("button", { name: "X+" })).toBeEnabled());
    expect(screen.queryByText("Move sent")).not.toBeInTheDocument();
  });

  it("recovers a denied printer after explicit retry", async () => {
    const app = renderPrinter({
      routes: {
        "GET /api/v1/printers/4": json({ detail: "printer_permission_denied" }, 403),
      },
    });
    const retry = await screen.findByRole("button", { name: "Retry" });
    app.route({ "GET /api/v1/printers/4": json(aPrinter({ id: 4, name: "Authorized again" })) });
    const ticketsBeforeRetry = app.requestsWithMethod("POST").length;
    await userEvent.setup().click(retry);
    expect(await screen.findByRole("heading", { name: "Authorized again" })).toBeVisible();
    await waitFor(() =>
      expect(app.requestsWithMethod("POST")).toHaveLength(ticketsBeforeRetry + 1),
    );
    await waitFor(() => expect(FakeSocket.latest?.onmessage).not.toBeNull());
  });

  it("preserves settings drafts during revalidation", async () => {
    const user = userEvent.setup();
    renderPrinter();
    await user.click(await screen.findByRole("tab", { name: "Settings" }));
    const name = screen.getByRole("textbox", { name: "Name" });
    await user.clear(name);
    await user.type(name, "Unsaved machine");
    await act(async () => queryClient.invalidateQueries({ queryKey: ["printers", 4] }));
    expect(name).toHaveValue("Unsaved machine");
  });

  it("refreshes printer resources after reconnect", async () => {
    const app = renderPrinter();
    await waitFor(() => expect(app.requestsWithMethod("GET")).toHaveLength(7));
    const first = FakeSocket.latest;
    await waitFor(() => expect(first?.onopen).not.toBeNull());
    act(() => first?.onopen?.());
    vi.useFakeTimers();
    try {
      act(() => first?.onclose?.());
      await act(async () => vi.advanceTimersByTimeAsync(3000));
      expect(FakeSocket.latest).not.toBe(first);
      await act(async () => FakeSocket.latest?.onopen?.());
      await act(async () => vi.advanceTimersByTimeAsync(0));
      for (const path of ["/4/jobs", "/4/files"])
        expect(
          app.requestsWithMethod("GET").filter((call) => call.url.includes(path)),
        ).toHaveLength(2);
      expect(
        app.requestsWithMethod("GET").filter((call) => call.url.endsWith("/printers/4")),
      ).toHaveLength(2);
    } finally {
      vi.useRealTimers();
    }
  });

  it("rejects a file acknowledgement after a printer switch", async () => {
    const pending = Promise.withResolvers<Response>();
    let signal: AbortSignal | null | undefined;
    const app = renderPrinter({
      routes: {
        "POST /api/v1/printers/4/files/sync": (_url, init) => {
          signal = init?.signal;
          return pending.promise;
        },
        "GET /api/v1/printers/5": json(aPrinter({ id: 5, name: "Current machine" })),
        "GET /api/v1/printers/5/failure-alerts": json(NOT_WATCHED),
        "GET /api/v1/printers/5/jobs": json([]),
        "GET /api/v1/printers/5/files": json([
          aPrinterFile({ printer_id: 5, remote_filename: "current.gcode" }),
        ]),
        "GET /api/v1/printers/5/diagnostics": json({ provider: "moonraker", checks: [] }),
        "GET /api/v1/printers/5/config": json({ config: "" }),
        "GET /api/v1/printers/5/console": json([]),
        "GET /api/v1/printers/5/macros": json([]),
        "GET /api/v1/printers/5/heater-history": json(EMPTY_HEATER_HISTORY),
        "POST /api/v1/printers/5/ws-ticket": json({ ticket: "t", expires_in: 60 }),
      },
    });
    const user = userEvent.setup();
    await user.click(await screen.findByRole("tab", { name: "Files" }));
    await user.click(screen.getByRole("button", { name: "Sync printer files" }));
    await waitFor(() =>
      expect(app.requestsWithMethod("POST").some((call) => call.url.includes("files/sync"))).toBe(
        true,
      ),
    );
    app.rerender(
      <PrinterDetailPage
        printerId={5}
        initialPrinter={aPrinter({ id: 5, name: "Current machine" })}
      />,
    );
    expect(signal?.aborted).toBe(true);
    await user.click(await screen.findByRole("tab", { name: "Files" }));
    expect(
      await within(await screen.findByRole("table", { name: "Printer files" })).findByText(
        "current.gcode",
      ),
    ).toBeInTheDocument();
    await act(async () =>
      pending.resolve(json([aPrinterFile({ remote_filename: "obsolete.gcode" })])),
    );
    expect(screen.queryByText("obsolete.gcode")).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Sync printer files" })).not.toBeDisabled();
  });

  it("surfaces printer lookup failure for retry", async () => {
    let reads = 0;
    renderApp(<PrinterDetailPage printerId={4} />, {
      routes: {
        "GET /api/v1/printers/4/cameras": cameraAccessDenied,
        "GET /api/v1/printers/4/failure-alerts": json(NOT_WATCHED),
        "GET /api/v1/printers/4": () =>
          ++reads === 1
            ? json({ detail: "temporarily_unavailable" }, 503)
            : json(aPrinter({ id: 4, name: "Recovered machine" })),
        "GET /api/v1/printers/4/jobs": json([]),
        "GET /api/v1/printers/4/files": json([]),
        "GET /api/v1/printers/4/diagnostics": json(aPrinterDiagnostics()),
        "GET /api/v1/printers/4/config": json({ config: "" }),
        "GET /api/v1/printers/4/material-state": json({ tools: [], slots: [] }),
        "GET /api/v1/printers/4/bed-mesh": json({ state: "unconfigured" }),
        "GET /api/v1/printers/4/console": json([]),
        "GET /api/v1/printers/4/macros": json([]),
        "GET /api/v1/printers/4/heater-history": json(EMPTY_HEATER_HISTORY),
        "POST /api/v1/printers/4/ws-ticket": json({ ticket: "t", expires_in: 60 }),
      },
    });
    expect(await screen.findByRole("alert")).toBeInTheDocument();
    await userEvent.setup().click(screen.getByRole("button", { name: "Retry" }));
    expect(await screen.findByText("Recovered machine")).toBeInTheDocument();
    expect(reads).toBe(2);
  });

  it("refreshes printer resources after shared event resync", async () => {
    const app = renderPrinter();
    await waitFor(() => expect(app.requestsWithMethod("GET")).toHaveLength(7));
    await waitFor(() => expect(eventSocket.onmessage).not.toBeNull());
    await act(async () => eventSocket.onmessage?.({ data: JSON.stringify({ type: "resync" }) }));
    await waitFor(() => expect(app.requestsWithMethod("GET")).toHaveLength(10));
    expect(
      app.requestsWithMethod("GET").filter((call) => call.url.endsWith("/printers/4")),
    ).toHaveLength(2);
  });

  it("coalesces print state job revalidation", async () => {
    const pending = Promise.withResolvers<Response>();
    const app = renderPrinter({ routes: { "GET /api/v1/printers/4/jobs": () => pending.promise } });
    await pushSnapshot({ print_stats: { state: "printing" } });
    await pushSnapshot({ print_stats: { state: "paused" } });
    expect(
      app.requestsWithMethod("GET").filter((call) => call.url.includes("/4/jobs")),
    ).toHaveLength(1);
    await act(async () => pending.resolve(json([])));
  });

  it("publishes confirmed files over obsolete reads", async () => {
    const pending = Promise.withResolvers<Response>();
    let signal: AbortSignal | null | undefined;
    const app = renderPrinter({
      routes: {
        "GET /api/v1/printers/4/files": (_url, init) => {
          signal ??= init?.signal;
          return pending.promise;
        },
        "POST /api/v1/printers/4/files/sync": json([
          aPrinterFile({ remote_filename: "confirmed.gcode" }),
        ]),
      },
    });
    const user = userEvent.setup();
    await user.click(await screen.findByRole("tab", { name: "Files" }));
    await user.click(screen.getByRole("button", { name: "Sync printer files" }));
    expect(
      await within(await screen.findByRole("table", { name: "Printer files" })).findByText(
        "confirmed.gcode",
      ),
    ).toBeInTheDocument();
    expect(signal?.aborted).toBe(true);
    await act(async () =>
      pending.resolve(json([aPrinterFile({ remote_filename: "obsolete.gcode" })])),
    );
    expect(screen.queryByText("obsolete.gcode")).not.toBeInTheDocument();
    expect(
      app.requestsWithMethod("GET").filter((call) => call.url.includes("/4/files")),
    ).toHaveLength(1);
  });

  it("retains files after a denied sync", async () => {
    const app = renderPrinter({
      routes: {
        "GET /api/v1/printers/4/files": json([aPrinterFile()]),
        "POST /api/v1/printers/4/files/sync": json({ detail: "forbidden" }, 403),
      },
    });
    const user = userEvent.setup();
    await user.click(await screen.findByRole("tab", { name: "Files" }));
    expect(
      await within(await screen.findByRole("table", { name: "Printer files" })).findByText(
        "bracket.gcode",
      ),
    ).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Sync printer files" }));
    await waitFor(() =>
      expect(screen.getByRole("button", { name: "Sync printer files" })).not.toBeDisabled(),
    );
    expect(
      within(screen.getByRole("table", { name: "Printer files" })).getByText("bracket.gcode"),
    ).toBeInTheDocument();
    expect(
      app.requestsWithMethod("GET").filter((call) => call.url.endsWith("/printers/4")),
    ).toHaveLength(1);
  });

  it("retires printer HTTP data on scope changes", async () => {
    const pending = Promise.withResolvers<Response>();
    let signal: AbortSignal | null | undefined;
    const app = renderPrinter({
      routes: {
        "GET /api/v1/printers/4/files": (_url, init) => {
          signal ??= init?.signal;
          return pending.promise;
        },
      },
    });
    await waitFor(() =>
      expect(app.requestsWithMethod("GET").some((call) => call.url.includes("/4/files"))).toBe(
        true,
      ),
    );
    act(() => retirePrivateSessionScope());
    expect(signal?.aborted).toBe(true);
    await waitFor(() =>
      expect(
        app.requestsWithMethod("GET").filter((call) => call.url.endsWith("/printers/4")),
      ).toHaveLength(2),
    );
    await act(async () => pending.resolve(json([])));
  });
});

describe("PrinterDetailPage state lifetimes", () => {
  const NEXT_PRINTER = aPrinter({ id: 8, name: "Prusa" });

  async function openNextPrinter(app: ReturnType<typeof renderPrinter>) {
    const previous = FakeSocket.latest;
    app.route({
      "GET /api/v1/printers/8": json(NEXT_PRINTER),
      "GET /api/v1/printers/8/failure-alerts": json(NOT_WATCHED),
      "GET /api/v1/printers/8/cameras": cameraAccessDenied,
      "GET /api/v1/printers/8/jobs": json([]),
      "GET /api/v1/printers/8/files": json([aPrinterFile({ id: 81, printer_id: 8 })]),
      "GET /api/v1/printers/8/console": json([]),
      "GET /api/v1/printers/8/macros": json([]),
      "GET /api/v1/printers/8/heater-history": json(EMPTY_HEATER_HISTORY),
      "GET /api/v1/printers/8/bed-mesh": json({ state: "unconfigured" }),
      "GET /api/v1/printers/8/material-state": json({ slots: [], tools: [] }),
      "POST /api/v1/printers/8/ws-ticket": json({ ticket: "next", expires_in: 60 }),
    });
    app.rerender(<PrinterDetailPage printerId={8} initialPrinter={NEXT_PRINTER} />);
    await screen.findByRole("heading", { name: "Prusa" });
    await waitFor(() => expect(FakeSocket.latest).not.toBe(previous));
  }

  function commands(app: ReturnType<typeof renderPrinter>) {
    return app
      .requestsWithMethod("POST")
      .map((call) => call.url)
      .filter((url) => !url.endsWith("/ws-ticket"));
  }

  async function goOffline() {
    await waitFor(() => expect(FakeSocket.latest?.onmessage).not.toBeNull());
    act(() => FakeSocket.latest?.onmessage?.({ data: JSON.stringify({ type: "offline" }) }));
  }

  async function draftName(user: ReturnType<typeof userEvent.setup>) {
    await user.click(await screen.findByRole("tab", { name: "Settings" }));
    const name = await screen.findByRole("textbox", { name: "Name" });
    await user.clear(name);
    await user.type(name, "Unsaved machine");
    return name;
  }

  it("opens with one ordered set of reads", async () => {
    const app = renderPrinter();
    await waitFor(() => expect(app.requests()).toHaveLength(8));
    await pushSnapshot({ extruder: { temperature: 22 } });
    expect(app.requests().map((call) => `${call.method} ${call.url}`)).toEqual([
      "GET /api/v1/printers/4/bed-mesh",
      "GET /api/v1/printers/4",
      "GET /api/v1/printers/4/jobs?limit=50",
      "GET /api/v1/printers/4/files",
      "GET /api/v1/printers/4/heater-history",
      "GET /api/v1/printers/4/cameras",
      "GET /api/v1/printers/4/material-state",
      "POST /api/v1/printers/4/ws-ticket",
      "GET /api/v1/printers/4/console",
      "GET /api/v1/printers/4/macros",
      "GET /api/v1/printers/4/bed-mesh/measurement",
    ]);
  });

  it("reads only the bed again on returning to the status tab", async () => {
    const user = userEvent.setup();
    const app = renderPrinter();
    await waitFor(() => expect(app.requests()).toHaveLength(8));
    await user.click(screen.getByRole("tab", { name: "Files" }));
    await screen.findByRole("button", { name: "Sync printer files" });
    expect(app.requests()).toHaveLength(8);

    await user.click(screen.getByRole("tab", { name: "Status" }));

    await waitFor(() => expect(app.requests()).toHaveLength(9));
    expect(app.requests().at(-1)?.url).toBe("/api/v1/printers/4/bed-mesh");
    expect(FakeSocket.instances).toHaveLength(1);
  });

  it("sends one pause for a double press", async () => {
    const user = userEvent.setup();
    const pending = Promise.withResolvers<Response>();
    const app = renderPrinter({
      routes: { "POST /api/v1/printers/4/pause": () => pending.promise },
    });
    await pushSnapshot(PRINTING);

    await user.dblClick(screen.getByRole("button", { name: "Pause" }));

    await waitFor(() => expect(commands(app)).toEqual(["/api/v1/printers/4/pause"]));
    await act(async () => pending.resolve(json({ ok: true })));
    expect(commands(app)).toHaveLength(1);
  });

  it("sends one pause for two presses within one frame", async () => {
    const pending = Promise.withResolvers<Response>();
    const app = renderPrinter({
      routes: { "POST /api/v1/printers/4/pause": () => pending.promise },
    });
    await pushSnapshot(PRINTING);
    const pause = screen.getByRole("button", { name: "Pause" });

    act(() => {
      fireEvent.click(pause);
      fireEvent.click(pause);
    });

    await waitFor(() => expect(commands(app)).toEqual(["/api/v1/printers/4/pause"]));
    await act(async () => pending.resolve(json({ ok: true })));
    expect(commands(app)).toHaveLength(1);
  });

  it("holds the lock on commands while another tab is open", async () => {
    const user = userEvent.setup();
    const pending = Promise.withResolvers<Response>();
    renderPrinter({ routes: { "POST /api/v1/printers/4/pause": () => pending.promise } });
    await pushSnapshot(PRINTING);
    await user.click(screen.getByRole("button", { name: "Pause" }));

    await user.click(screen.getByRole("tab", { name: "Files" }));
    await user.click(screen.getByRole("tab", { name: "Status" }));

    expect(screen.getByRole("button", { name: "Pause" })).toBeDisabled();
    await act(async () => pending.resolve(json({ ok: true })));
    expect(await screen.findByText("Pause command sent")).toBeInTheDocument();
  });

  it("keeps a command receipt while another tab is open", async () => {
    const user = userEvent.setup();
    renderPrinter({ routes: { "POST /api/v1/printers/4/pause": json({ ok: true }) } });
    await pushSnapshot(PRINTING);
    await user.click(screen.getByRole("button", { name: "Pause" }));
    await screen.findByText("Pause command sent");

    await user.click(screen.getByRole("tab", { name: "Files" }));
    await user.click(screen.getByRole("tab", { name: "Status" }));

    expect(screen.getByText("Pause command sent")).toBeInTheDocument();
  });

  it("leaves an unanswered command behind when the printer changes", async () => {
    const user = userEvent.setup();
    const pending = Promise.withResolvers<Response>();
    const app = renderPrinter({
      routes: { "POST /api/v1/printers/4/pause": () => pending.promise },
    });
    await pushSnapshot(PRINTING);
    await user.click(screen.getByRole("button", { name: "Pause" }));
    await waitFor(() => expect(commands(app)).toHaveLength(1));

    await openNextPrinter(app);
    await pushSnapshot(PRINTING);
    expect(screen.getByRole("button", { name: "Pause" })).toBeEnabled();
    await act(async () => pending.resolve(json({ detail: "printer_busy" }, 409)));

    expect(screen.queryByText("Printer busy.")).not.toBeInTheDocument();
    expect(commands(app)).toEqual(["/api/v1/printers/4/pause"]);
  });

  it("addresses the next command to the printer now on screen", async () => {
    const user = userEvent.setup();
    const app = renderPrinter({
      routes: { "POST /api/v1/printers/8/pause": json({ ok: true }) },
    });
    await pushSnapshot(PRINTING);
    await openNextPrinter(app);
    await pushSnapshot(PRINTING);

    await user.click(screen.getByRole("button", { name: "Pause" }));

    await screen.findByText("Pause command sent");
    expect(commands(app)).toEqual(["/api/v1/printers/8/pause"]);
  });

  it("stops a preheat halfway when the printer changes", async () => {
    const user = userEvent.setup();
    const hotend = Promise.withResolvers<Response>();
    const app = renderPrinter({
      routes: { "POST /api/v1/printers/4/temperature": () => hotend.promise },
    });
    await pushSnapshot(READY);
    await user.click(screen.getByRole("radio", { name: "PLA 200 / 60 °C" }));
    await user.click(screen.getByRole("button", { name: "Preheat" }));
    await waitFor(() => expect(commands(app)).toHaveLength(1));

    await openNextPrinter(app);
    await act(async () => hotend.resolve(json({ ok: true })));

    expect(commands(app)).toEqual(["/api/v1/printers/4/temperature"]);
  });

  it("drops an open cancel confirmation when the printer changes", async () => {
    const user = userEvent.setup();
    const app = renderPrinter();
    await pushSnapshot(PRINTING);
    await user.click(screen.getByRole("button", { name: "Cancel print…" }));
    await screen.findByRole("dialog", { name: "Cancel this print?" });

    await openNextPrinter(app);

    expect(screen.queryByRole("dialog", { name: "Cancel this print?" })).not.toBeInTheDocument();
    expect(commands(app)).toEqual([]);
  });

  it("drops an open delete confirmation when the printer changes", async () => {
    const user = userEvent.setup();
    const app = renderPrinter({
      routes: { "GET /api/v1/printers/4/files": json([aPrinterFile()]) },
    });
    await user.click(await screen.findByRole("tab", { name: "Files" }));
    await user.click(await screen.findByRole("button", { name: /Delete/ }));
    await screen.findByRole("dialog", { name: "Delete printer file?" });

    await openNextPrinter(app);

    expect(screen.queryByRole("dialog", { name: "Delete printer file?" })).not.toBeInTheDocument();
    expect(app.requestsWithMethod("DELETE")).toHaveLength(0);
  });

  it("sends a confirmed emergency stop once the printer has gone offline", async () => {
    const user = userEvent.setup();
    const app = renderPrinter({
      routes: { "POST /api/v1/printers/4/emergency_stop": json({ ok: true }) },
    });
    await pushSnapshot(READY);
    await user.click(screen.getByRole("button", { name: "Emergency stop" }));
    const dialog = await screen.findByRole("dialog", { name: "Emergency stop printer?" });
    await goOffline();

    await user.click(within(dialog).getByRole("button", { name: "Emergency stop" }));

    expect(await screen.findByText("Emergency stop command sent")).toBeVisible();
    expect(commands(app)).toEqual(["/api/v1/printers/4/emergency_stop"]);
  });

  it("shows the server's refusal of a stop by a user who lost control", async () => {
    const user = userEvent.setup();
    const app = renderPrinter({
      routes: {
        "POST /api/v1/printers/4/emergency_stop": json({ detail: "printer_forbidden" }, 403),
      },
    });
    await pushSnapshot(READY);
    await user.click(screen.getByRole("button", { name: "Emergency stop" }));
    const dialog = await screen.findByRole("dialog", { name: "Emergency stop printer?" });
    await act(async () =>
      queryClient.setQueryData(["printers", 4], (printer: PrinterRead | undefined) =>
        printer ? { ...printer, access: printerAccess({ can_control: false }) } : printer,
      ),
    );

    await user.click(within(dialog).getByRole("button", { name: "Emergency stop" }));

    expect(await within(dialog).findByRole("alert")).toHaveTextContent(
      "Emergency stop not confirmed.",
    );
    expect(commands(app)).toEqual(["/api/v1/printers/4/emergency_stop"]);
  });

  it("disables print controls once the printer has gone offline", async () => {
    renderPrinter({ printer: aPrinter({ id: 4, name: "Voron" }) });
    await pushSnapshot(PRINTING);
    expect(screen.getByRole("button", { name: "Pause" })).toBeEnabled();

    await goOffline();

    expect(screen.queryByRole("button", { name: "Pause" })).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Emergency stop" })).toBeEnabled();
  });

  describe("once the live connection is lost", () => {
    const FILE_ROUTES = { "GET /api/v1/printers/4/files": json([aPrinterFile()]) };
    const LOSSES = [
      ["drops", "Waiting for live printer status.", () => FakeSocket.latest?.onclose?.()],
      [
        "reports the printer offline",
        "Printer is offline. Check its address and connection before sending commands.",
        () => FakeSocket.latest?.onmessage?.({ data: JSON.stringify({ type: "offline" }) }),
      ],
    ] as const;

    it.each(LOSSES)("offers no start when it %s", async (_case, reason, lose) => {
      const user = userEvent.setup();
      renderPrinter({ routes: FILE_ROUTES });
      await pushSnapshot(READY);
      await user.click(screen.getByRole("tab", { name: "Files" }));
      const start = await screen.findByRole("button", { name: "Start" });
      expect(start).toBeEnabled();

      act(() => lose());

      expect(start).toBeDisabled();
      expect(start).toHaveAccessibleDescription(reason);
    });

    it.each(LOSSES)("offers no file deletion when it %s", async (_case, _reason, lose) => {
      const user = userEvent.setup();
      renderPrinter({ routes: FILE_ROUTES });
      await pushSnapshot(READY);
      await user.click(screen.getByRole("tab", { name: "Files" }));
      const remove = await screen.findByRole("button", { name: "Delete" });
      expect(remove).toBeEnabled();

      act(() => lose());

      expect(remove).toBeDisabled();
    });

    it("holds an open file deletion", async () => {
      const user = userEvent.setup();
      renderPrinter({ routes: FILE_ROUTES });
      await pushSnapshot(READY);
      await user.click(screen.getByRole("tab", { name: "Files" }));
      await user.click(await screen.findByRole("button", { name: "Delete" }));
      const dialog = await screen.findByRole("dialog", { name: "Delete printer file?" });

      act(() => FakeSocket.latest?.onclose?.());

      expect(within(dialog).getByRole("button", { name: "Delete" })).toBeDisabled();
      expect(within(dialog).getByText("Waiting for live printer status.")).toBeVisible();
    });

    it("holds an open print cancellation", async () => {
      const user = userEvent.setup();
      renderPrinter();
      await pushSnapshot(PRINTING);
      await user.click(screen.getByRole("button", { name: "Cancel print…" }));
      const dialog = await screen.findByRole("dialog", { name: "Cancel this print?" });

      act(() => FakeSocket.latest?.onclose?.());

      expect(within(dialog).getByRole("button", { name: "Cancel print" })).toBeDisabled();
      expect(within(dialog).getByText("Waiting for live printer status.")).toBeVisible();
    });

    it("offers the file controls again on the next report", async () => {
      const user = userEvent.setup();
      renderPrinter({ routes: FILE_ROUTES });
      await pushSnapshot(READY);
      await user.click(screen.getByRole("tab", { name: "Files" }));
      const start = await screen.findByRole("button", { name: "Start" });
      act(() => FakeSocket.latest?.onmessage?.({ data: JSON.stringify({ type: "offline" }) }));
      expect(start).toBeDisabled();

      await pushSnapshot(READY);

      expect(start).toBeEnabled();
    });

    it("forgets the last state while access to the printer is withdrawn", async () => {
      const app = renderPrinter();
      await pushSnapshot(PRINTING);
      app.route({ "GET /api/v1/printers/4": json({ detail: "forbidden" }, 403) });
      await act(async () => queryClient.invalidateQueries({ queryKey: ["printers", 4] }));
      const retry = await screen.findByRole("button", { name: "Retry" });
      app.route({
        "GET /api/v1/printers/4": json(aPrinter({ id: 4, name: "Voron" })),
        "POST /api/v1/printers/4/ws-ticket": json({ detail: "forbidden" }, 403),
      });

      await userEvent.click(retry);

      expect(await screen.findByText(/WS error/)).toBeVisible();
      expect(screen.queryByRole("button", { name: "Pause" })).not.toBeInTheDocument();
    });
  });

  it("keeps a settings draft through live frames", async () => {
    const user = userEvent.setup();
    renderPrinter();
    const name = await draftName(user);

    await pushSnapshot(PRINTING);
    await goOffline();

    expect(name).toHaveValue("Unsaved machine");
  });

  it("keeps a settings draft while another tab is open", async () => {
    const user = userEvent.setup();
    renderPrinter();
    const name = await draftName(user);

    await user.click(screen.getByRole("tab", { name: "Status" }));
    expect(name).not.toBeVisible();
    await user.click(screen.getByRole("tab", { name: "Settings" }));

    expect(screen.getByRole("textbox", { name: "Name" })).toBe(name);
    expect(name).toHaveValue("Unsaved machine");
  });

  it("drops a settings draft when the printer changes", async () => {
    const user = userEvent.setup();
    const app = renderPrinter();
    await draftName(user);

    await openNextPrinter(app);

    expect(await screen.findByRole("textbox", { name: "Name" })).toHaveValue("Prusa");
    expect(app.requestsWithMethod("PATCH")).toHaveLength(0);
  });

  it("drops a settings draft when the account changes", async () => {
    const user = userEvent.setup();
    renderPrinter();
    await draftName(user);

    act(() => {
      clearLogin();
      storeLogin("", { id: 9, username: "next", email: null, is_superuser: true });
    });

    await waitFor(() => expect(screen.getByRole("textbox", { name: "Name" })).toHaveValue("Voron"));
  });

  it("drops a command receipt when the account changes", async () => {
    const user = userEvent.setup();
    const pending = Promise.withResolvers<Response>();
    renderPrinter({ routes: { "POST /api/v1/printers/4/pause": () => pending.promise } });
    await pushSnapshot(PRINTING);
    await user.click(screen.getByRole("button", { name: "Pause" }));
    const previous = FakeSocket.latest;

    act(() => {
      clearLogin();
      storeLogin("", { id: 9, username: "next", email: null, is_superuser: true });
    });
    await waitFor(() => expect(FakeSocket.latest).not.toBe(previous));
    await pushSnapshot(PRINTING);
    await act(async () => pending.resolve(json({ ok: true })));

    expect(screen.getByRole("button", { name: "Pause" })).toBeEnabled();
    expect(screen.queryByText("Pause command sent")).not.toBeInTheDocument();
  });

  it("drops an open cancel confirmation when the account changes", async () => {
    const user = userEvent.setup();
    renderPrinter();
    await pushSnapshot(PRINTING);
    await user.click(screen.getByRole("button", { name: "Cancel print…" }));
    await screen.findByRole("dialog");
    const previous = FakeSocket.latest;

    act(() => {
      clearLogin();
      storeLogin("", { id: 9, username: "next", email: null, is_superuser: true });
    });
    await waitFor(() => expect(FakeSocket.latest).not.toBe(previous));
    await pushSnapshot(PRINTING);

    expect(screen.getByRole("button", { name: "Pause" })).toBeEnabled();
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
  });

  it("clears a refused live connection notice when the files are synced", async () => {
    const user = userEvent.setup();
    renderPrinter({
      routes: {
        "POST /api/v1/printers/4/ws-ticket": json({ detail: "forbidden" }, 403),
        "POST /api/v1/printers/4/files/sync": json([]),
      },
    });
    await screen.findByText(/WS error/);
    await user.click(screen.getByRole("tab", { name: "Files" }));

    await user.click(screen.getByRole("button", { name: "Sync printer files" }));

    await waitFor(() => expect(screen.queryByText(/WS error/)).not.toBeInTheDocument());
  });

  describe("camera access", () => {
    function cameras(override: Partial<CameraCatalog> = {}): CameraCatalog {
      return {
        printer_name: "Voron",
        role: "view",
        can_configure_source: false,
        gateway_configured: false,
        chamber_available: false,
        sources_enabled: true,
        photo_on_finish: true,
        cameras: [
          {
            id: "bed",
            name: "Bed camera",
            kind: "http_snapshot",
            enabled: true,
            is_primary: true,
            has_credential: false,
            can_live: false,
            transcode: "none",
            hardware: "none",
            updated_at: "2026-12-10T00:00:00Z",
          },
        ],
        ...override,
      };
    }
    const unansweredSnapshot = {
      "GET /api/v1/printers/4/cameras/bed/snapshot": () => new Promise<never>(() => {}),
    };
    const withoutPrinter = {
      ...unansweredSnapshot,
      "GET /api/v1/printers/4": json({ detail: "printer_permission_denied" }, 403),
    };

    it("offers the cameras tab once a camera is enabled", async () => {
      renderPrinter({
        routes: { ...unansweredSnapshot, "GET /api/v1/printers/4/cameras": json(cameras()) },
      });
      expect(await screen.findByRole("tab", { name: "Cameras" })).toBeVisible();
    });

    it("opens the status tab for a cameras bookmark without an enabled camera", async () => {
      renderPrinter({
        at: "/?tab=cameras",
        routes: {
          "GET /api/v1/printers/4/cameras": json(
            cameras({
              cameras: cameras().cameras.map((camera) => ({ ...camera, enabled: false })),
            }),
          ),
        },
      });
      await waitFor(() => expect(queryClient.isFetching()).toBe(0));
      expect(await screen.findByRole("tab", { name: "Status" })).toHaveAttribute(
        "aria-selected",
        "true",
      );
      expect(screen.queryByRole("tab", { name: "Cameras" })).not.toBeInTheDocument();
    });

    it("shows only the cameras to someone without the printer", async () => {
      renderPrinter({
        routes: { ...withoutPrinter, "GET /api/v1/printers/4/cameras": json(cameras()) },
      });
      await waitFor(() =>
        expect(screen.queryByRole("tab", { name: "Status" })).not.toBeInTheDocument(),
      );
      expect(screen.getByRole("heading", { name: "Voron" })).toBeVisible();
      expect(screen.getByText("Bed camera")).toBeVisible();
      expect(screen.queryByRole("tab", { name: "Camera settings" })).not.toBeInTheDocument();
    });

    it("opens camera settings from its bookmark for a manager without the printer", async () => {
      renderPrinter({
        at: "/?settings=cameras",
        routes: {
          ...withoutPrinter,
          "GET /api/v1/printers/4/cameras": json(cameras({ role: "manage" })),
        },
      });
      expect(await screen.findByRole("tab", { name: "Camera settings" })).toHaveAttribute(
        "aria-selected",
        "true",
      );
    });

    it("keeps the printer's own settings from someone who only manages its cameras", async () => {
      renderPrinter({
        at: "/?tab=settings",
        printer: aPrinter({ id: 4, name: "Voron", access: printerAccess({ can_admin: false }) }),
        routes: {
          ...unansweredSnapshot,
          "GET /api/v1/printers/4/cameras": json(cameras({ role: "manage" })),
        },
      });
      expect(await screen.findByRole("tab", { name: "Settings" })).toHaveAttribute(
        "aria-selected",
        "true",
      );
      expect(screen.queryByRole("textbox", { name: "Name" })).not.toBeInTheDocument();
    });
  });

  describe("choosing feeds for a Bambu project", () => {
    const BAMBU = aPrinter({
      id: 4,
      name: "Voron",
      provider: "bambu_lan",
      start_options: ["bed_levelling", "timelapse"],
    });

    async function openStartDialog(user: ReturnType<typeof userEvent.setup>) {
      const app = renderPrinter({
        printer: BAMBU,
        routes: {
          "GET /api/v1/printers/4/files": json([
            aPrinterFile({
              original_filename: "plate.gcode.3mf",
              remote_filename: "plate.gcode.3mf",
              matched_by: "upload_history",
              plate_index: 1,
            }),
          ]),
          "GET /api/v1/files/20/gcode-plates": json({
            plates: [1],
            identities: [],
            plate_metadata: [],
          }),
          "POST /api/v1/printers/4/start": json({ id: 30 }),
        },
      });
      await user.click(await screen.findByRole("tab", { name: "Files" }));
      await user.click(await screen.findByRole("button", { name: "Start" }));
      return {
        app,
        dialog: await screen.findByRole("dialog", { name: "Start printer file" }),
      };
    }

    it("asks before starting a sliced project", async () => {
      const { app, dialog } = await openStartDialog(userEvent.setup());
      expect(within(dialog).getByText("plate.gcode.3mf")).toBeVisible();
      expect(commands(app)).toEqual([]);
    });

    it("keeps the question open through live frames", async () => {
      const { dialog } = await openStartDialog(userEvent.setup());
      await pushSnapshot({ print_stats: { state: "standby" } });
      expect(dialog).toBeInTheDocument();
    });

    it("starts the confirmed project on this printer", async () => {
      const user = userEvent.setup();
      const { app, dialog } = await openStartDialog(user);
      const start = within(dialog).getByRole("button", { name: "Start" });
      await waitFor(() => expect(start).toBeEnabled());

      await user.click(start);

      await waitFor(() => expect(dialog).not.toBeInTheDocument());
      expect(commands(app)).toEqual(["/api/v1/printers/4/start"]);
      expect(screen.getByRole("tab", { name: "Status" })).toHaveAttribute("aria-selected", "true");
    });

    it("starts with the options someone chose", async () => {
      const user = userEvent.setup();
      const { app, dialog } = await openStartDialog(user);
      await user.selectOptions(await within(dialog).findByLabelText("Timelapse video"), "On");
      const start = within(dialog).getByRole("button", { name: "Start" });
      await waitFor(() => expect(start).toBeEnabled());

      await user.click(start);

      await waitFor(() => expect(dialog).not.toBeInTheDocument());
      const [request] = app
        .requestsWithMethod("POST")
        .filter(({ url }) => url === "/api/v1/printers/4/start");
      expect(JSON.parse(request.body)).toMatchObject({ start_options: { timelapse: true } });
    });

    it("stops offering the start when a print begins behind the question", async () => {
      const { app, dialog } = await openStartDialog(userEvent.setup());
      const start = within(dialog).getByRole("button", { name: "Start" });
      await waitFor(() => expect(start).toBeEnabled());

      await pushSnapshot({ print_stats: { state: "printing" } });

      expect(start).toBeDisabled();
      expect(start).toHaveAccessibleDescription(
        "This printer is printing. Wait for it to finish before starting another.",
      );
      expect(commands(app)).toEqual([]);
    });

    it("starts nothing once the question is dismissed", async () => {
      const user = userEvent.setup();
      const { app, dialog } = await openStartDialog(user);
      await user.click(within(dialog).getByRole("button", { name: "Cancel" }));
      await waitFor(() => expect(dialog).not.toBeInTheDocument());
      expect(commands(app)).toEqual([]);
    });
  });
});
