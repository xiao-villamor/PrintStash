/** The page tells one print from the next, and never presents an old report as the present. */
import { act, fireEvent, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { PrinterDetailPage } from "@/components/printer-detail";
import { setEventSocketFactory } from "@/lib/events";
import { aPrinter, aPrinterFile, aPrintJob } from "@/test-support/factories";
import { json, renderApp } from "@/test-support/render";
import type { PrinterFileRead, PrinterRead, PrinterSnapshot, PrintJobRead } from "@/types";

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

const finished = aPrintJob({
  id: 431,
  printer_id: 4,
  display_name: "Extrusion Test",
  state: "completed",
  started_at: "2026-12-30T07:00:00Z",
  finished_at: "2026-12-30T07:30:00Z",
  can_review: true,
});
const printing = aPrintJob({
  id: 432,
  printer_id: 4,
  display_name: "Boat",
  state: "printing",
  progress: 0.42,
  started_at: "2026-12-30T07:34:00Z",
});
const reported = (stats: PrinterSnapshot["print_stats"]): PrinterSnapshot => ({
  webhooks: { state: "ready" },
  print_stats: stats,
});
const FIRST = reported({ state: "printing", filename: "boat.gcode", print_duration: 60 });

function frame(message: {
  type: "snapshot" | "update" | "alive" | "offline";
  data?: PrinterSnapshot;
  age_s?: number;
}) {
  act(() => FakeSocket.latest?.onmessage?.({ data: JSON.stringify(message) }));
}

function renderPrinter(
  override: Partial<PrinterRead> = {},
  jobs: PrintJobRead[] = [],
  files: PrinterFileRead[] = [],
) {
  const printer = aPrinter({ id: 4, name: "Voron", ...override });
  return renderApp(<PrinterDetailPage printerId={4} initialPrinter={printer} />, {
    routes: {
      "GET /api/v1/printers/4": json(printer),
      "GET /api/v1/printers/4/cameras": json({ detail: "camera_permission_denied" }, 403),
      "GET /api/v1/printers/4/failure-alerts": json({
        enabled: false,
        sensitivity: "normal",
        status: "off",
        checked_at: null,
        alert: null,
      }),
      "GET /api/v1/printers/4/jobs": json(jobs),
      "GET /api/v1/printers/4/files": json(files),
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
      "POST /api/v1/printers/4/cancel": json({ ok: true }),
      "POST /api/v1/printers/4/pause": json({ ok: true }),
    },
  });
}

const heading = () => within(screen.getByRole("heading", { level: 1 }).parentElement!);
const currentJob = () => within(screen.getByRole("region", { name: "Current job" }));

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

describe("a command given to one print", () => {
  async function connected(first: PrinterSnapshot = FIRST) {
    const app = renderPrinter();
    await waitFor(() => expect(FakeSocket.latest?.onmessage).toBeTruthy());
    frame({ type: "snapshot", data: first });
    return app;
  }

  async function cancelled(first: PrinterSnapshot = FIRST) {
    const app = await connected(first);
    await userEvent.click(currentJob().getByRole("button", { name: "Cancel print…" }));
    const dialog = within(await screen.findByRole("dialog", { name: "Cancel this print?" }));
    await userEvent.click(dialog.getByRole("button", { name: "Cancel print" }));
    expect(await currentJob().findByText("Cancel command sent")).toBeVisible();
    return app;
  }

  it("keeps its receipt once that print has stopped", async () => {
    await cancelled();

    frame({ type: "update", data: reported({ state: "cancelled" }) });

    expect(currentJob().getByText("Cancel command sent")).toBeVisible();
  });

  it("leaves when another print starts", async () => {
    await cancelled();
    frame({ type: "update", data: reported({ state: "cancelled" }) });

    frame({ type: "update", data: reported({ state: "printing", filename: "boat.gcode" }) });

    expect(currentJob().queryByText("Cancel command sent")).not.toBeInTheDocument();
  });

  it.each([
    { change: "another file", next: { state: "printing", filename: "vase.gcode" } },
    { change: "a clock that starts again", next: { state: "printing", print_duration: 2 } },
  ])("leaves for $change without an idle report between them", async ({ next }) => {
    await cancelled();

    frame({ type: "update", data: { print_stats: next } });

    expect(currentJob().queryByText("Cancel command sent")).not.toBeInTheDocument();
  });

  it("leaves when the next print started behind a lost report", async () => {
    await cancelled();
    frame({ type: "offline" });

    frame({
      type: "snapshot",
      data: reported({ state: "printing", filename: "vase.gcode", print_duration: 5 }),
    });

    expect(currentJob().queryByText("Cancel command sent")).not.toBeInTheDocument();
  });

  it("keeps its receipt when the same print is heard again after an outage", async () => {
    await cancelled();
    frame({ type: "offline" });

    frame({
      type: "snapshot",
      data: reported({ state: "printing", filename: "boat.gcode", print_duration: 90 }),
    });

    expect(currentJob().getByText("Cancel command sent")).toBeVisible();
  });

  it("keeps a pause receipt while the print moves to paused", async () => {
    await connected();
    await userEvent.click(currentJob().getByRole("button", { name: "Pause" }));
    expect(await currentJob().findByText("Pause command sent")).toBeVisible();

    frame({ type: "update", data: { print_stats: { state: "busy" } } });
    frame({ type: "update", data: { print_stats: { state: "paused" } } });

    expect(currentJob().getByText("Pause command sent")).toBeVisible();
  });

  it("never asks about the next print with a question opened for this one", async () => {
    const app = await connected();
    await userEvent.click(currentJob().getByRole("button", { name: "Cancel print…" }));
    await screen.findByRole("dialog", { name: "Cancel this print?" });

    frame({ type: "update", data: { print_stats: { state: "printing", filename: "vase.gcode" } } });

    await waitFor(() =>
      expect(screen.queryByRole("dialog", { name: "Cancel this print?" })).not.toBeInTheDocument(),
    );
    expect(app.requestsWithMethod("POST").filter(({ url }) => url.endsWith("/cancel"))).toEqual([]);
  });
});

describe("a report that is not current", () => {
  beforeEach(() => vi.useFakeTimers({ now: new Date("2026-12-30T08:00:00Z") }));
  afterEach(() => {
    vi.clearAllTimers();
    vi.useRealTimers();
  });

  async function settle() {
    await act(async () => vi.advanceTimersByTimeAsync(0));
  }

  async function stayAlive(seconds: number) {
    for (let beat = 0; beat < seconds / 5; beat += 1) {
      frame({ type: "alive" });
      await act(async () => vi.advanceTimersByTimeAsync(5_000));
    }
  }

  it("says it waits when the server is there but the printer has said nothing", async () => {
    const page = renderPrinter({ status: "ready" });
    await settle();

    frame({ type: "alive" });

    expect(heading().getByText("unknown")).toBeVisible();
    expect(heading().queryByText("ready")).not.toBeInTheDocument();
    expect(currentJob().getByText("Waiting for live printer status.")).toBeVisible();
    expect(screen.queryByText("Connecting…")).not.toBeInTheDocument();
    page.unmount();
  });

  it("dates a replayed report of a quiet printer", async () => {
    const page = renderPrinter({ status: "ready" });
    await settle();

    frame({ type: "snapshot", data: reported({ state: "standby" }), age_s: 1_800 });

    expect(heading().getByText("ready")).toBeVisible();
    expect(heading().getByText(/Last reading 30m ago/)).toBeVisible();
    expect(heading().queryByText(/Live/)).not.toBeInTheDocument();
    page.unmount();
  });

  it("stops calling a running print live once its reports stop", async () => {
    const page = renderPrinter({}, [printing]);
    await settle();
    frame({ type: "snapshot", data: FIRST });
    await stayAlive(10);
    expect(heading().getByText(/Live/)).toBeVisible();

    await stayAlive(15);

    expect(heading().queryByText(/Live/)).not.toBeInTheDocument();
    expect(heading().getByText(/Last reading 25s ago/)).toBeVisible();
    page.unmount();
  });

  it("keeps an idle printer live between its sparse reports", async () => {
    const page = renderPrinter();
    await settle();
    frame({ type: "snapshot", data: reported({ state: "standby" }) });

    await stayAlive(60);

    expect(heading().getByText(/Live/)).toBeVisible();
    page.unmount();
  });

  it("shows the print it can no longer confirm instead of the one before", async () => {
    const page = renderPrinter({}, [printing, finished]);
    await settle();
    frame({ type: "snapshot", data: FIRST });

    frame({ type: "offline" });

    const job = currentJob();
    expect(job.getByText("Boat")).toBeVisible();
    expect(job.getByText(/Run #432/)).toBeVisible();
    expect(job.getByText(/Last confirmed: printing/i)).toBeVisible();
    expect(job.getByText(/42%/)).toBeVisible();
    expect(job.queryByText(/Extrusion Test/)).not.toBeInTheDocument();
    expect(job.queryByRole("group", { name: "Did it come out well?" })).not.toBeInTheDocument();
    page.unmount();
  });

  it("numbers the last print it asks about", async () => {
    const page = renderPrinter({}, [finished]);
    await settle();

    frame({ type: "snapshot", data: reported({ state: "standby" }) });

    expect(
      currentJob().getByText(/Last job · Extrusion Test · Completed · Run #431/),
    ).toBeVisible();
    page.unmount();
  });

  describe("after the connection to the server was lost", () => {
    const STANDBY = reported({ state: "standby" });

    async function hearOnlyTheServer(heartbeats: number) {
      act(() => FakeSocket.latest?.onclose?.());
      await act(async () => vi.advanceTimersByTimeAsync(3_000));
      act(() => FakeSocket.latest?.onopen?.());
      await stayAlive(heartbeats * 5);
    }

    async function openFiles() {
      const page = renderPrinter({ status: "ready" }, [], [aPrinterFile()]);
      await settle();
      fireEvent.click(screen.getByRole("tab", { name: "Files" }));
      await settle();
      return page;
    }

    const start = () => screen.getByRole("button", { name: "Start" });
    const remove = () => screen.getByRole("button", { name: "Delete" });

    it.each([1, 3])("holds the file controls through %i heartbeats", async (heartbeats) => {
      const page = await openFiles();
      frame({ type: "snapshot", data: STANDBY });
      expect(start()).toBeEnabled();
      const lost = FakeSocket.latest;

      await hearOnlyTheServer(heartbeats);

      expect(FakeSocket.latest).not.toBe(lost);
      expect(start()).toBeDisabled();
      expect(start()).toHaveAccessibleDescription("Waiting for live printer status.");
      expect(remove()).toBeDisabled();
      page.unmount();
    });

    it("offers the file controls again once the printer reports", async () => {
      const page = await openFiles();
      frame({ type: "snapshot", data: STANDBY });
      await hearOnlyTheServer(1);

      frame({ type: "snapshot", data: STANDBY });

      expect(start()).toBeEnabled();
      expect(remove()).toBeEnabled();
      page.unmount();
    });

    it.each([1, 3])("holds an open cancellation through %i heartbeats", async (heartbeats) => {
      const page = renderPrinter({ status: "printing" });
      await settle();
      frame({ type: "snapshot", data: FIRST });
      fireEvent.click(currentJob().getByRole("button", { name: "Cancel print…" }));
      const dialog = within(screen.getByRole("dialog", { name: "Cancel this print?" }));

      await hearOnlyTheServer(heartbeats);

      const confirm = dialog.getByRole("button", { name: "Cancel print" });
      expect(confirm).toBeDisabled();
      expect(dialog.getByText("Waiting for live printer status.")).toBeVisible();
      frame({ type: "snapshot", data: FIRST });
      expect(confirm).toBeEnabled();
      page.unmount();
    });

    it("holds the file controls of a printer that was offline before", async () => {
      const page = await openFiles();
      frame({ type: "snapshot", data: STANDBY });
      frame({ type: "offline" });

      await hearOnlyTheServer(1);

      expect(start()).toBeDisabled();
      expect(remove()).toBeDisabled();
      page.unmount();
    });

    it("keeps the file controls of a printer that has not reported yet", async () => {
      const page = await openFiles();
      frame({ type: "alive" });
      expect(start()).toBeEnabled();

      await hearOnlyTheServer(1);

      expect(start()).toBeEnabled();
      expect(remove()).toBeEnabled();
      page.unmount();
    });
  });

  it("keeps an offline printer offline while only the server is heard", async () => {
    const page = renderPrinter({ status: "ready" }, [], [aPrinterFile()]);
    await settle();
    fireEvent.click(screen.getByRole("tab", { name: "Files" }));
    await settle();
    frame({ type: "offline" });

    await stayAlive(15);

    expect(heading().getByText("offline")).toBeVisible();
    expect(screen.getByRole("button", { name: "Start" })).toHaveAccessibleDescription(
      "Printer is offline. Check its address and connection before sending commands.",
    );
    page.unmount();
  });
});
