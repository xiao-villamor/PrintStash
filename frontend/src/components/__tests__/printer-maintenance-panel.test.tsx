/**
 * Upkeep of one printer: where new jobs go, what is planned and what was done.
 *
 * The routing block is asserted in both directions, because a resume that does not send
 * `false` leaves a printer out of rotation while the page shows it as available. The
 * reads belong to one shared owner, so deferred HTTP answers check who may publish them.
 */
import "@testing-library/jest-dom/vitest";
import { act, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { PrinterMaintenancePanel } from "@/components/printer-maintenance-panel";
import { clearLogin, retirePrivateSessionScope } from "@/lib/auth-store";
import { setEventSocketFactory, type EventSocket } from "@/lib/events";
import {
  aFlashforgePrinter,
  aMaintenanceLog,
  aMaintenanceWindow,
  aPrinter,
} from "@/test-support/factories";
import { json, renderApp, type RenderAppOptions } from "@/test-support/render";
import type { PrinterRead } from "@/types";

const WINDOWS = "GET /api/v1/fleet/printers/1/maintenance-windows";
const LOG = "GET /api/v1/fleet/printers/1/maintenance-log";
const ROUTING = "PATCH /api/v1/fleet/printers/1/routing";

class Socket implements EventSocket {
  onopen: (() => void) | null = null;
  onclose: (() => void) | null = null;
  onmessage: ((event: { data: string }) => void) | null = null;
  send() {}
  close() {}
}
let socket: Socket;

beforeEach(() => {
  actionsHost = document.body.appendChild(document.createElement("div"));
  socket = new Socket();
  setEventSocketFactory(async () => socket);
});
afterEach(() => {
  actionsHost.remove();
  vi.unstubAllGlobals();
});

let actionsHost: HTMLDivElement;

function panel(printer: PrinterRead, onPrinterChanged: () => void = () => {}) {
  return (
    <PrinterMaintenancePanel
      printer={printer}
      onPrinterChanged={onPrinterChanged}
      actionsHost={actionsHost}
    />
  );
}

function renderPanel(
  printer: PrinterRead = aPrinter(),
  { routes, ...options }: RenderAppOptions = {},
) {
  return renderApp(panel(printer), {
    ...options,
    routes: { [WINDOWS]: json([]), [LOG]: json([]), ...routes },
  });
}

async function confirmDeletion(name: string) {
  await userEvent.click(screen.getByRole("button", { name }));
  const dialog = screen.getByRole("dialog", { name: "Delete maintenance record?" });
  await userEvent.click(within(dialog).getByRole("button", { name: "Delete" }));
}

describe("routing", () => {
  it("offers a monitor no routing", async () => {
    renderPanel(aFlashforgePrinter({ id: 1 }));

    expect(await screen.findByText("Read-only")).toBeVisible();
    expect(screen.queryByRole("button", { name: "Set default" })).toBeNull();
    expect(screen.queryByRole("button", { name: "Stop new jobs" })).toBeNull();
    expect(screen.queryByText("Takes prints from the queue")).toBeNull();
  });

  it("lets a legacy monitor default be unset", async () => {
    renderPanel(aFlashforgePrinter({ id: 1, is_default: true }));

    expect(await screen.findByRole("button", { name: "Unset default" })).toBeEnabled();
    expect(screen.queryByRole("button", { name: "Stop new jobs" })).toBeNull();
  });

  it.each([
    {
      action: "Stop new jobs",
      printer: aPrinter(),
      sent: { drain_mode: true, drain_reason: "Manual soft drain" },
    },
    {
      action: "Take new jobs",
      printer: aPrinter({ drain_mode: true, drain_reason: "Nozzle swap" }),
      sent: { drain_mode: false, drain_reason: null },
    },
    { action: "Set default", printer: aPrinter({ is_default: false }), sent: { is_default: true } },
  ])("sends the routing change of $action", async ({ action, printer, sent }) => {
    const changed = vi.fn<() => void>();
    const app = renderApp(panel(printer, changed), {
      routes: { [WINDOWS]: json([]), [LOG]: json([]), [ROUTING]: json(printer) },
    });

    await userEvent.click(await screen.findByRole("button", { name: action }));

    await waitFor(() => expect(changed).toHaveBeenCalledOnce());
    const change = app.requests().find((request) => request.method === "PATCH");
    expect(JSON.parse(change?.body ?? "")).toEqual(sent);
  });

  it.each([
    ["Manual soft drain", "Neue Aufträge wurden hier von Hand gesperrt"],
    ["Operator hold after job 1042", "Durch Bedienperson nach Druckauftrag 1042 pausiert"],
    [
      "bambu_commands_unauthorized",
      "Der Drucker hat den Befehl abgelehnt. Aktiviere LAN Only und Developer Mode am Drucker und versuche es erneut. Um ohne sie zu drucken, sende die Datei und starte sie am Bildschirm des Druckers.",
    ],
  ])("localizes the generated drain reason %s", async (reason, label) => {
    renderPanel(aPrinter({ drain_mode: true, drain_reason: reason }), { locale: "de" });

    expect(await screen.findByText(label)).toBeVisible();
  });

  it.each(["Open", "Operator hold after job 1042 for service", "Operator hold after job 1042\n"])(
    "preserves the operator-written drain reason %j",
    async (reason) => {
      renderPanel(aPrinter({ drain_mode: true, drain_reason: reason }), { locale: "de" });

      expect((await screen.findByText(reason.trim())).textContent).toBe(reason);
    },
  );
});

describe("records", () => {
  it("says when nothing is planned or recorded", async () => {
    renderPanel();

    expect(await screen.findByText("No maintenance windows scheduled.")).toBeVisible();
    expect(await screen.findByText("No service entries recorded.")).toBeVisible();
  });

  it("logs a service on a monitor", async () => {
    const app = renderPanel(aFlashforgePrinter({ id: 1 }), {
      routes: { "POST /api/v1/fleet/printers/1/services": json([aMaintenanceLog()], 201) },
    });

    await userEvent.click(await screen.findByRole("button", { name: "Log service" }));
    const dialog = screen.getByRole("dialog", { name: "Log service" });
    expect(within(dialog).queryByRole("combobox", { name: "Printer" })).toBeNull();
    await userEvent.click(within(dialog).getByRole("checkbox", { name: "Belts" }));
    await userEvent.click(within(dialog).getByRole("button", { name: "Save" }));

    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    const saved = app.requests().find((request) => request.method === "POST");
    expect(JSON.parse(saved?.body ?? "")).toEqual({ done: ["belts"], note: null });
  });

  it("reuses the reads when the printer is renamed", async () => {
    const app = renderPanel(aPrinter(), {
      routes: { [WINDOWS]: json([aMaintenanceWindow()]), [LOG]: json([aMaintenanceLog()]) },
    });
    await screen.findByText(/Tensioned X belt/);

    app.rerender(panel(aPrinter({ name: "Renamed", group: "Rack B" })));

    expect(screen.getByText(/Rack B/)).toBeVisible();
    expect(app.requests()).toHaveLength(2);
  });

  it("aborts the reads of a printer it no longer shows", async () => {
    const pending = Promise.withResolvers<Response>();
    const signals: (AbortSignal | null | undefined)[] = [];
    const app = renderApp(panel(aPrinter()), {
      routes: {
        "GET /api/v1/fleet/printers/1": (_url, init) => {
          signals.push(init?.signal);
          return pending.promise;
        },
        "GET /api/v1/fleet/printers/2": json([]),
      },
    });
    await waitFor(() => expect(signals).toHaveLength(2));

    app.rerender(panel(aPrinter({ id: 2 })));

    await waitFor(() => expect(signals.every((signal) => signal?.aborted)).toBe(true));
    await act(async () => pending.resolve(json([aMaintenanceLog({ note: "Obsolete" })])));
    expect(screen.queryByText(/Obsolete/)).toBeNull();
  });

  it("keeps what was read beside a failed resource", async () => {
    renderPanel(aPrinter(), {
      routes: { [WINDOWS]: json([aMaintenanceWindow()]), [LOG]: json({ detail: "down" }, 503) },
    });

    expect(await screen.findByText(/Nozzle swap/)).toBeVisible();
    expect(await screen.findByRole("alert")).toBeVisible();
  });

  it("keeps a draft while the records are read again", async () => {
    const app = renderPanel();
    await userEvent.click(await screen.findByRole("button", { name: "Log service" }));
    await userEvent.type(screen.getByLabelText(/Service notes/), "Unsaved service details");

    await act(async () => app.client.invalidateQueries({ queryKey: ["printers"] }));

    expect(screen.getByLabelText(/Service notes/)).toHaveValue("Unsaved service details");
  });

  it.each([
    {
      deletes: "Delete maintenance window",
      route: "DELETE /api/v1/fleet/printers/1/maintenance-windows/1",
      gone: /Nozzle swap/,
      reads: { windows: 2, log: 1 },
    },
    {
      deletes: "Delete maintenance log",
      route: "DELETE /api/v1/fleet/printers/1/maintenance-log/1",
      gone: /Tensioned X belt/,
      reads: { windows: 1, log: 2 },
    },
  ])("reads only the changed list again: $deletes", async ({ deletes, route, gone, reads }) => {
    const seen = { windows: 0, log: 0 };
    renderPanel(aPrinter(), {
      routes: {
        [WINDOWS]: () => json(++seen.windows === 1 ? [aMaintenanceWindow()] : []),
        [LOG]: () => json(++seen.log === 1 ? [aMaintenanceLog()] : []),
        [route]: json(null, 204),
      },
    });
    await screen.findByText(gone);

    await confirmDeletion(deletes);

    await waitFor(() => expect(screen.queryByText(gone)).toBeNull());
    expect(seen).toEqual(reads);
  });

  it("keeps a record whose deletion was refused", async () => {
    const app = renderPanel(aPrinter(), {
      routes: {
        [LOG]: json([aMaintenanceLog()]),
        "DELETE /api/v1/fleet/printers/1/maintenance-log/1": json({ detail: "forbidden" }, 403),
      },
    });
    await screen.findByText(/Tensioned X belt/);

    await confirmDeletion("Delete maintenance log");

    await waitFor(() => expect(app.requests()).toHaveLength(3));
    expect(screen.getByText(/Tensioned X belt/)).toBeVisible();
  });

  it("publishes nothing from a save that outlived the session", async () => {
    const pending = Promise.withResolvers<Response>();
    const app = renderPanel(aPrinter(), {
      routes: { "POST /api/v1/fleet/printers/1/services": () => pending.promise },
    });
    const logReads = () =>
      app
        .requests()
        .filter(({ method, url }) => method === "GET" && url.endsWith("/maintenance-log")).length;
    await userEvent.click(await screen.findByRole("button", { name: "Log service" }));
    await userEvent.click(screen.getByRole("checkbox", { name: "Nozzle" }));
    await userEvent.type(screen.getByLabelText(/Service notes/), "Retained draft");
    await userEvent.click(screen.getByRole("button", { name: "Save" }));

    act(() => retirePrivateSessionScope());
    await act(async () => {});
    const readsAfterRetirement = logReads();
    await act(async () => pending.resolve(json([aMaintenanceLog()], 201)));

    expect(screen.getByLabelText(/Service notes/)).toHaveValue("Retained draft");
    expect(logReads()).toBe(readsAfterRetirement);
    act(() => clearLogin());
  });

  it("reads again after the event stream lost its place", async () => {
    const app = renderPanel(aPrinter(), { routes: { [LOG]: json([aMaintenanceLog()]) } });
    await screen.findByText(/Tensioned X belt/);

    socket.onopen?.();
    act(() => socket.onmessage?.({ data: '{"type":"resync"}' }));

    await waitFor(() => expect(app.requests()).toHaveLength(4));
  });
});
