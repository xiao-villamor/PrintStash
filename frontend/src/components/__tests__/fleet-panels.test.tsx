/*
 * The two panels an operator actually drives a print farm from.
 *
 * Everything here is about the *call* the UI makes, because the state lives on the
 * server. Reordering is the sharp case: the queue is ordered by an integer
 * position, so moving a job up has to send the new position rather than a
 * direction — a UI that sent "up" and let the server guess would reorder
 * differently than the list it just animated. Both directions are asserted,
 * since an off-by-one is symmetric and looks right from one end.
 *
 * Deleting confirms first; nothing else does. That asymmetry is deliberate and it
 * is the only irreversible action in the panel.
 *
 * Drain is asserted in both directions too. Toggling it on is what an operator
 * does before servicing a machine; failing to send `false` on resume leaves a
 * printer permanently out of rotation with the UI showing it as available.
 */

import { anEditingBase } from "@/test-support/factories";
import "@testing-library/jest-dom/vitest";
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import {
  FleetMaintenancePanel,
  FleetQueuePanel,
  type FleetMaintenanceDeps,
  type FleetQueueDeps,
} from "@/components/fleet-panels";
import { localMinute, startTime } from "@/features/printers/start-schedule";
import { defaultQueryApi, QueryApiProvider, type QueryApi } from "@/lib/queries";
import { setEventSocketFactory, type EventSocket } from "@/lib/events";
import { clearLogin, retirePrivateSessionScope } from "@/lib/auth-store";
import {
  aFlashforgePrinter,
  aMaintenanceLog,
  aMaintenanceWindow,
  aPrinter,
  aSpoolmanStatus,
  printerAccess,
} from "@/test-support/factories";
import { adminSession, memberSession, json, renderApp } from "@/test-support/render";
import { queryKeys } from "@/lib/query-client";
import type { FleetSummary, PrinterRead, PrintJobRead } from "@/types";

class MaintenanceSocket implements EventSocket {
  onopen: (() => void) | null = null;
  onclose: (() => void) | null = null;
  onmessage: ((event: { data: string }) => void) | null = null;
  send() {}
  close() {}
}
let maintenanceSocket: MaintenanceSocket;

// Both panels take their fleet mutations through an optional `deps` prop, so
// those are stubbed by passing them in. The queue panel's reads are the real
// `useFleetQueue`/`useFleetSummary` hooks, driven by the pre-seeded
// `QueryClient` cache `renderQueuePanel` renders them under.
// Toasts are left as the real thing — sonner is happy without a mounted
// `<Toaster />` and nothing here asserts on them.
const deleteJob = vi.fn<FleetQueueDeps["deleteJob"]>();
const updateJob = vi.fn<FleetQueueDeps["updateJob"]>();
const retryJob = vi.fn<FleetQueueDeps["retryJob"]>();
const resolveJob = vi.fn<FleetQueueDeps["resolveJob"]>();
const decideOperatorGate = vi.fn<FleetQueueDeps["decideOperatorGate"]>();
const reviewJob = vi.fn<FleetQueueDeps["reviewJob"]>();

const queueDeps: FleetQueueDeps = {
  deleteJob,
  updateJob,
  retryJob,
  resolveJob,
  decideOperatorGate,
  reviewJob,
};

const listWindows = vi.fn<FleetMaintenanceDeps["listWindows"]>();
const listLog = vi.fn<FleetMaintenanceDeps["listLog"]>();
const createWindow = vi.fn<FleetMaintenanceDeps["createWindow"]>();
const createLog = vi.fn<FleetMaintenanceDeps["createLog"]>();
const deleteWindow = vi.fn<FleetMaintenanceDeps["deleteWindow"]>();
const deleteLog = vi.fn<FleetMaintenanceDeps["deleteLog"]>();
const updateRouting = vi.fn<FleetMaintenanceDeps["updateRouting"]>();

const maintenanceDeps: FleetMaintenanceDeps = {
  listWindows,
  listLog,
  createWindow,
  createLog,
  deleteWindow,
  deleteLog,
  updateRouting,
};

function makePrinter(overrides: Partial<PrinterRead> = {}): PrinterRead {
  return {
    ...anEditingBase(),
    provider_material_sync_enabled: true,
    operator_release_required: false,
    id: 1,
    name: "Voron 2.4",
    provider: "moonraker",
    moonraker_url: "http://10.0.0.1:7125",
    has_bambu_access_code: false,
    has_prusalink_password: false,
    has_prusalink_api_key: false,
    has_elegoo_centauri_access_code: false,
    has_octoprint_api_key: false,
    has_duet_password: false,
    has_raise3d_password: false,
    has_flashforge_check_code: false,
    has_api_key: false,
    access: { role: "admin", can_view: true, can_print: true, can_control: true, can_admin: true },
    capabilities: {
      can_start: true,
      can_pause: true,
      can_resume: true,
      can_cancel: true,
      can_live_status: true,
      can_upload: true,
      can_list_files: true,
      can_send_gcode: true,
      can_measure_consumption: true,
      can_import_history: true,
      controls: [],
      accepted_print_formats: ["gcode_text"],
      support_notes: [],
      unsupported_actions: [],
    },
    notes: null,
    group: null,
    is_default: false,
    drain_mode: false,
    drain_reason: null,
    drain_updated_at: null,
    status: "ready",
    last_seen_at: null,
    last_error: null,
    created_at: "2026-01-01T00:00:00Z",
    updated_at: "2026-01-01T00:00:00Z",
    ...overrides,
  };
}

function makeJob(overrides: Partial<PrintJobRead> = {}): PrintJobRead {
  return {
    id: 1,
    printer_id: 1,
    file_id: 10,
    model_id: 1,
    display_name: overrides.remote_filename ?? "bracket.gcode",
    remote_filename: "bracket.gcode",
    state: "queued",
    progress: 0,
    source: "vault",
    external_display_name: null,
    external_task_id: null,
    external_subtask_id: null,
    external_project_id: null,
    external_profile_id: null,
    external_gcode_file: null,
    external_plate_index: null,
    plate_index: null,
    external_current_layer: null,
    external_total_layers: null,
    external_nozzle_diameter: null,
    artifact_evidence: "vault",
    artifact_capture_error: null,
    error: null,
    routing_strategy: "least_busy",
    queue_position: 1,
    provider_job_id: null,
    blocked_reason: null,
    dispatch_claimed_at: null,
    dispatch_attempts: 0,
    retryable: false,
    requested_by: null,
    spool_id: null,
    spool_name: null,
    started_at: null,
    finished_at: null,
    created_at: "2026-07-15T00:00:00Z",
    updated_at: "2026-07-15T00:00:00Z",
    ...overrides,
  };
}

function makeSummary(overrides: Partial<FleetSummary> = {}): FleetSummary {
  return {
    total_printers: 0,
    queued_jobs: 0,
    active_jobs: 0,
    draining_printers: 0,
    maintenance_printers: 0,
    attention_jobs: 0,
    printers: [],
    ...overrides,
  };
}

/** FleetQueuePanel's history window is part of the fleet-queue query key. */
const FLEET_QUEUE_HISTORY_LIMIT = 20;

/**
 * Renders the queue panel over its real query hooks: the cache is seeded with
 * the given jobs and summary and held stale-free, so the first render already
 * has data and nothing falls back to the network. `QueryApiProvider` keeps the
 * `refetch()` the panel fires after a mutation resolving to the same data.
 */
function renderQueuePanel(
  seed: { printers?: PrinterRead[]; jobs?: PrintJobRead[]; summary?: FleetSummary } = {},
) {
  const jobs = seed.jobs ?? [];
  const summary = seed.summary ?? makeSummary();
  const client = new QueryClient({
    defaultOptions: {
      queries: { retry: false, staleTime: Infinity, refetchOnWindowFocus: false },
    },
  });
  client.setQueryData([...queryKeys.fleetQueue, FLEET_QUEUE_HISTORY_LIMIT], jobs);
  client.setQueryData(queryKeys.fleetSummary, summary);
  const api: QueryApi = {
    ...defaultQueryApi,
    listFleetQueue: () => Promise.resolve(jobs),
    getFleetSummary: () => Promise.resolve(summary),
  };

  render(
    <QueryApiProvider value={api}>
      <QueryClientProvider client={client}>
        <FleetQueuePanel printers={seed.printers ?? [makePrinter()]} deps={queueDeps} />
      </QueryClientProvider>
    </QueryApiProvider>,
  );
  return client;
}

beforeEach(() => {
  maintenanceSocket = new MaintenanceSocket();
  setEventSocketFactory(async () => maintenanceSocket);
  vi.clearAllMocks();
  listWindows.mockResolvedValue([]);
  listLog.mockResolvedValue([]);
});

describe("FleetQueuePanel", () => {
  afterEach(() => vi.unstubAllGlobals());
  it.each([
    { label: "member", auth: memberSession({ verified: true }) },
    { label: "unverified administrator", auth: adminSession({ verified: false }) },
  ])("hides stock review for a $label", async ({ auth }) => {
    const app = renderApp(<FleetQueuePanel printers={[]} />, {
      auth,
      routes: {
        "GET /api/v1/fleet/queue": json([makeJob()]),
        "GET /api/v1/fleet/summary": json(makeSummary()),
      },
    });

    await screen.findByText("bracket.gcode");
    expect(screen.queryByRole("button", { name: "Review stock" })).toBeNull();
    expect(app.requests().filter(({ url }) => url.includes("/spoolman"))).toEqual([]);
  });

  it("opens stock review from an empty queue on demand", async () => {
    const user = userEvent.setup();
    const app = renderApp(<FleetQueuePanel printers={[]} />, {
      auth: adminSession({ verified: true }),
      routes: {
        "GET /api/v1/fleet/queue": json([]),
        "GET /api/v1/fleet/summary": json(makeSummary()),
        "GET /api/v1/spoolman": json(aSpoolmanStatus()),
        "GET /api/v1/spoolman/reservations/queue": json(null, 503),
      },
    });

    const review = await screen.findByRole("button", { name: "Review stock" });
    expect(app.requests().filter(({ url }) => url.includes("/reservations"))).toEqual([]);
    await user.click(review);
    await screen.findByRole("dialog", { name: "Review stock" });
    await waitFor(() =>
      expect(app.requests().filter(({ url }) => url.includes("/reservations"))).toHaveLength(1),
    );
  });

  it("hides stock review when Spoolman is disabled", async () => {
    const app = renderApp(<FleetQueuePanel printers={[]} />, {
      auth: adminSession({ verified: true }),
      routes: {
        "GET /api/v1/fleet/queue": json([makeJob()]),
        "GET /api/v1/fleet/summary": json(makeSummary()),
        "GET /api/v1/spoolman": json(aSpoolmanStatus({ enabled: false })),
      },
    });

    await screen.findByText("bracket.gcode");
    await waitFor(() =>
      expect(app.requests().some(({ url }) => url.endsWith("/spoolman"))).toBe(true),
    );
    expect(screen.queryByRole("button", { name: "Review stock" })).toBeNull();
    expect(app.requests().filter(({ url }) => url.includes("/reservations"))).toEqual([]);
  });

  it("opens the held job by exact identity", async () => {
    const user = userEvent.setup();
    const app = renderApp(<FleetQueuePanel printers={[]} />, {
      auth: adminSession({ verified: true }),
      routes: {
        "GET /api/v1/fleet/queue": json([{ ...makeJob(), stock_held: true }]),
        "GET /api/v1/fleet/summary": json(makeSummary()),
        "GET /api/v1/spoolman": json(aSpoolmanStatus()),
        "GET /api/v1/spoolman/reservations/queue": json(null, 503),
      },
    });

    const action = await screen.findByRole("button", { name: "Review stock for bracket.gcode" });
    await user.click(action);
    await waitFor(() =>
      expect(app.requests()).toContainEqual(
        expect.objectContaining({ url: "/api/v1/spoolman/reservations/queue?job_id=1" }),
      ),
    );
  });

  it("returns focus to the stock review opener", async () => {
    const user = userEvent.setup();
    renderApp(<FleetQueuePanel printers={[]} />, {
      auth: adminSession({ verified: true }),
      routes: {
        "GET /api/v1/fleet/queue": json([]),
        "GET /api/v1/fleet/summary": json(makeSummary()),
        "GET /api/v1/spoolman": json(aSpoolmanStatus()),
        "GET /api/v1/spoolman/reservations/queue": json(null, 503),
      },
    });

    const action = await screen.findByRole("button", { name: "Review stock" });
    await user.click(action);
    await user.click(screen.getByRole("button", { name: "Close" }));
    expect(action).toHaveFocus();
  });

  it("uses a German noun for the queue view group", () => {
    localStorage.setItem("printstash.locale", "de");
    renderQueuePanel();

    expect(screen.getByRole("group", { name: "Warteschlangenansicht" })).toBeVisible();
  });

  it("filters jobs from the farm dispatch board", async () => {
    const first = makePrinter();
    const second = makePrinter({ id: 2, name: "Spare" });
    const running = {
      printer_id: 1,
      name: first.name,
      group: null,
      status: "printing",
      progress: 0.42,
      remaining_minutes: 3,
      loaded_slots: [],
      nozzle_diameter_mm: null,
      current_job_id: 5,
      current_job_name: "花盆.3mf",
      current_priority: null,
      next_job_id: 6,
      next_job_name: "next.gcode",
      next_priority: "normal" as const,
      drain_mode: false,
      maintenance: false,
      pending_operator_release: false,
      failure_suspected: false,
    };
    renderQueuePanel({
      printers: [first, second, aFlashforgePrinter({ id: 3 })],
      summary: makeSummary({
        printers: [
          running,
          {
            ...running,
            printer_id: 3,
            name: "AD5X",
            status: "ready",
            progress: null,
            remaining_minutes: null,
          },
          {
            ...running,
            printer_id: 2,
            name: "Spare",
            status: "ready",
            current_job_id: null,
            current_job_name: null,
            next_job_name: null,
            pending_operator_release: true,
            failure_suspected: false,
          },
        ],
      }),
      jobs: [
        makeJob({ id: 6, remote_filename: "next.gcode" }),
        makeJob({ id: 7, printer_id: null, remote_filename: "unrouted.gcode" }),
      ],
    });
    const map = within(screen.getByRole("region", { name: "Farm routing" }));
    expect(map.getByText("42%")).toBeInTheDocument();
    expect(map.getByText("3m left")).toBeInTheDocument();
    expect(map.getByText("Available capacity")).toBeVisible();
    expect(map.queryByText("AD5X")).toBeNull();
    expect(map.getByText(/^All groups · \d+ printers$/)).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Table" }));
    const board = within(screen.getByRole("table", { name: "Farm dispatch" }));
    expect(board.getByText("1 of 2 printing")).toBeVisible();
    expect(board.getByRole("progressbar")).toHaveValue(42);
    expect(board.getByText("3m left")).toBeVisible();
    expect(board.getByTitle("花盆.3mf")).toHaveTextContent("花盆.3mf");
    expect(board.getByText("Remove the finished part")).toBeVisible();
    await userEvent.click(board.getByRole("button", { name: first.name }));
    const list = within(screen.getByRole("region", { name: "Queued print jobs" }));
    expect(list.getByText("next.gcode")).toBeVisible();
    expect(list.queryByText("unrouted.gcode")).toBeNull();
    await userEvent.selectOptions(screen.getByRole("combobox", { name: "Printer" }), "unassigned");
    expect(list.getByText("unrouted.gcode")).toBeVisible();
    expect(list.queryByText("next.gcode")).toBeNull();
  });

  it("shows reported time remaining before progress arrives", async () => {
    const printer = makePrinter();
    renderQueuePanel({
      printers: [printer],
      summary: makeSummary({
        printers: [
          {
            printer_id: printer.id,
            name: printer.name,
            group: null,
            status: "printing",
            progress: null,
            remaining_minutes: 0,
            loaded_slots: [],
            nozzle_diameter_mm: null,
            current_job_id: null,
            current_job_name: "tool.gcode",
            current_priority: null,
            next_job_id: null,
            next_job_name: null,
            next_priority: null,
            drain_mode: false,
            maintenance: false,
            pending_operator_release: false,
            failure_suspected: false,
          },
        ],
      }),
    });
    const map = within(screen.getByRole("region", { name: "Farm routing" }));
    expect(map.getByText("Awaiting progress")).toBeInTheDocument();
    expect(map.getByText("0m left")).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Table" }));
    const board = within(screen.getByRole("table", { name: "Farm dispatch" }));
    expect(board.getByText("0m left")).toBeVisible();
    expect(board.queryByRole("progressbar")).toBeNull();
  });

  it("names a queued job by its file instead of its delivery name", () => {
    renderQueuePanel({
      jobs: [
        makeJob({
          display_name: "窄边花盆_0.2mm_PLA.gcode",
          remote_filename: "0.2mm_PLA__vault-f5-abcdef012345.gcode",
        }),
      ],
    });

    const list = within(screen.getByRole("region", { name: "Queued print jobs" }));
    expect(list.getByText("窄边花盆_0.2mm_PLA.gcode")).toBeVisible();
    expect(list.getByRole("button", { name: "Edit 窄边花盆_0.2mm_PLA.gcode" })).toBeVisible();
    expect(screen.queryByText(/vault-f5/)).toBeNull();
  });

  it("switches the visible queue scope", async () => {
    renderQueuePanel({
      jobs: [
        makeJob({ id: 1, state: "queued", queue_position: 1, remote_filename: "first.gcode" }),
        makeJob({ id: 2, state: "queued", queue_position: 2, remote_filename: "second.gcode" }),
        makeJob({ id: 3, state: "printing", remote_filename: "active.gcode" }),
        makeJob({ id: 4, state: "completed", remote_filename: "done.gcode" }),
      ],
    });

    expect(screen.getByText("first.gcode")).toBeInTheDocument();
    expect(screen.queryByText("active.gcode")).not.toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Active" }));
    expect(screen.getByText("active.gcode")).toBeInTheDocument();
    expect(screen.queryByText("first.gcode")).not.toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Recent" }));
    expect(screen.getByText("done.gcode")).toBeInTheDocument();
  });

  it("shows the empty state when there are no jobs", () => {
    renderQueuePanel({ printers: [] });
    expect(screen.getByText("The queue is empty")).toBeInTheDocument();
  });

  it.each([
    ["offline", "Waiting for the printer to come back online"],
    ["printing", "Waiting for the current print to end"],
    ["error", "Waiting for the printer to accept work"],
  ] as const)("says what a job waits for when its printer is %s", (status, words) => {
    const printer = makePrinter({ status });
    renderQueuePanel({
      printers: [printer],
      jobs: [makeJob({ printer_id: printer.id, blocked_reason: "printer_unavailable" })],
    });

    const list = within(screen.getByRole("region", { name: "Queued print jobs" }));
    expect(list.getByText(words)).toBeVisible();
  });

  it("clears an empty printer filter from the queue", async () => {
    renderQueuePanel({
      jobs: [makeJob({ remote_filename: "bracket.gcode", blocked_reason: "printer_unavailable" })],
    });
    const list = within(screen.getByRole("region", { name: "Queued print jobs" }));
    await userEvent.selectOptions(screen.getByRole("combobox", { name: "Printer" }), "unassigned");
    expect(list.getByText("No jobs match these filters.")).toBeVisible();
    await userEvent.click(list.getByRole("button", { name: "Clear filters" }));
    expect(list.getByText("bracket.gcode")).toBeVisible();
    expect(list.getByText("Waiting for the printer to accept work")).toBeVisible();
  });

  it("says that a job waits for the error on its printer", () => {
    renderQueuePanel({ jobs: [makeJob({ blocked_reason: "printer_reports_error" })] });

    expect(screen.getByText("Waiting until someone clears the error on the printer")).toBeVisible();
  });

  it("does not call a print failed when nobody saw how it ended", async () => {
    renderQueuePanel({ jobs: [makeJob({ state: "failed", error: "provider_job_disappeared" })] });
    await userEvent.click(screen.getByRole("button", { name: "Recent" }));

    expect(screen.getByText("Print outcome unknown")).toBeVisible();
    expect(screen.queryByText("failed")).toBeNull();
  });

  it.each([
    ["provider_error", "The printer integration reported an error."],
    ["bambu_commands_unauthorized", /Turn on LAN Only and Developer Mode/],
    ["Nozzle too cold", "Nozzle too cold"],
  ])("says why a print failed with %s", async (error, reason) => {
    renderQueuePanel({ jobs: [makeJob({ state: "failed", error })] });
    await userEvent.click(screen.getByRole("button", { name: "Recent" }));

    expect(screen.getByText(reason)).toBeVisible();
  });

  it("skips queued labels when a print starts", async () => {
    const job = makeJob();
    const label = vi.fn<() => string>(() => "bracket.gcode");
    Object.defineProperty(job, "display_name", { get: label, enumerable: true });
    const client = renderQueuePanel({ jobs: [job] });
    expect(label).toHaveBeenCalled();
    label.mockClear();
    client.setQueryData(
      [...queryKeys.fleetQueue, FLEET_QUEUE_HISTORY_LIMIT],
      [job, makeJob({ id: 2, state: "printing" })],
    );
    await waitFor(() =>
      expect(screen.getByRole("button", { name: "Active" })).toHaveTextContent("1"),
    );
    expect(label).not.toHaveBeenCalled();
  });

  it("bounds priority reads for a full queue", () => {
    const priority = vi.fn<() => PrintJobRead["priority"]>(() => "normal");
    const jobs = Array.from({ length: 32 }, (_, id) =>
      Object.defineProperty(makeJob({ id: id + 1 }), "priority", {
        get: priority,
        enumerable: true,
      }),
    );
    renderQueuePanel({ jobs });
    expect(screen.getAllByRole("button", { name: "Move bracket.gcode down" })).toHaveLength(
      jobs.length,
    );
    expect(priority.mock.calls.length).toBeLessThanOrEqual(jobs.length * 6);
  });

  it("moves within the full priority lane under a printer filter", async () => {
    updateJob.mockResolvedValue(makeJob());
    renderQueuePanel({
      jobs: [
        makeJob({ id: 1, priority: "rush", printer_id: null }),
        makeJob({ id: 2, priority: "normal", printer_id: null }),
        makeJob({ id: 3, remote_filename: "visible.gcode" }),
      ],
    });
    await userEvent.selectOptions(screen.getByRole("combobox", { name: "Printer" }), "1");
    expect(screen.getByRole("button", { name: "Move visible.gcode down" })).toBeDisabled();
    await userEvent.click(screen.getByRole("button", { name: "Move visible.gcode up" }));
    expect(updateJob).toHaveBeenCalledWith(3, {
      queue_position: 1,
      expected_updated_at: "2026-07-15T00:00:00Z",
    });
  });

  it("updates a queued action after a fresh read", async () => {
    updateJob.mockResolvedValue(makeJob());
    const client = renderQueuePanel({ jobs: [makeJob()] });
    const updated_at = "2026-07-15T00:00:01Z";
    client.setQueryData(
      [...queryKeys.fleetQueue, FLEET_QUEUE_HISTORY_LIMIT],
      [makeJob({ updated_at, remote_filename: "new.gcode" }), makeJob({ id: 2 })],
    );
    await userEvent.click(await screen.findByRole("button", { name: "Move new.gcode down" }));
    expect(updateJob).toHaveBeenCalledWith(1, {
      queue_position: 2,
      expected_updated_at: updated_at,
    });
  });

  it("numbers the waiting jobs by their turn, and an edit keeps it", async () => {
    updateJob.mockResolvedValue(makeJob());
    renderQueuePanel({
      jobs: [
        makeJob({ id: 1, queue_position: 3, remote_filename: "first.gcode" }),
        makeJob({ id: 2, queue_position: 14, remote_filename: "second.gcode" }),
        makeJob({ id: 3, queue_position: 20, priority: "low", remote_filename: "spare.gcode" }),
      ],
    });
    const list = within(screen.getByRole("region", { name: "Queued print jobs" }));
    expect(list.getAllByText(/^Position/).map(({ textContent }) => textContent)).toEqual([
      "Position 1",
      "Position 2",
      "Position 1 · low",
    ]);

    await userEvent.click(screen.getByRole("button", { name: "Edit second.gcode" }));
    const dialog = within(screen.getByRole("dialog"));
    expect(dialog.getByDisplayValue("2")).toBeVisible();
    await userEvent.selectOptions(dialog.getByLabelText("Priority"), "rush");
    await userEvent.click(dialog.getByRole("button", { name: "Save job" }));

    await waitFor(() =>
      expect(updateJob).toHaveBeenCalledWith(2, {
        priority: "rush",
        expected_updated_at: "2026-07-15T00:00:00Z",
      }),
    );
  });

  it("moving a queued job down calls updateFleetJob with the new queue position", async () => {
    updateJob.mockResolvedValue(makeJob());
    renderQueuePanel({
      jobs: [
        makeJob({ id: 1, state: "queued", queue_position: 1, remote_filename: "first.gcode" }),
        makeJob({ id: 2, state: "queued", queue_position: 2, remote_filename: "second.gcode" }),
      ],
    });

    await userEvent.click(screen.getByRole("button", { name: "Move first.gcode down" }));

    await waitFor(() =>
      expect(updateJob).toHaveBeenCalledWith(1, {
        queue_position: 2,
        expected_updated_at: "2026-07-15T00:00:00Z",
      }),
    );
  });

  it("moving a queued job up calls updateFleetJob with the new queue position", async () => {
    updateJob.mockResolvedValue(makeJob());
    renderQueuePanel({
      jobs: [
        makeJob({ id: 1, state: "queued", queue_position: 1, remote_filename: "first.gcode" }),
        makeJob({ id: 2, state: "queued", queue_position: 2, remote_filename: "second.gcode" }),
      ],
    });

    await userEvent.click(screen.getByRole("button", { name: "Move second.gcode up" }));

    await waitFor(() =>
      expect(updateJob).toHaveBeenCalledWith(2, {
        queue_position: 1,
        expected_updated_at: "2026-07-15T00:00:00Z",
      }),
    );
  });

  it.each([
    [
      "cannot start prints",
      { start_block: "bambu_several_nozzles_unsupported" },
      /several nozzles/,
    ],
    ["is read-only", {}, "This printer does not take queued prints. Choose another one."],
  ] as const)("names the printer of a job when it %s", async (_why, over, reason) => {
    const taken = makePrinter({
      id: 2,
      name: "H2D",
      capabilities: { ...makePrinter().capabilities, can_start: false, can_upload: false },
      ...over,
    });
    renderQueuePanel({
      printers: [makePrinter(), taken],
      jobs: [makeJob({ printer_id: 2, routing_strategy: "manual" })],
    });
    await userEvent.click(screen.getByRole("button", { name: "Edit bracket.gcode" }));

    const dialog = within(screen.getByRole("dialog"));
    expect(dialog.getByRole("combobox", { name: "Printer" })).toHaveDisplayValue("H2D");
    expect(dialog.getByText(reason)).toBeVisible();
    expect(dialog.getByRole("button", { name: "Save job" })).toBeDisabled();
  });

  it("deleting a queued job confirms then calls deleteFleetJob", async () => {
    deleteJob.mockResolvedValue(undefined);
    renderQueuePanel({
      jobs: [
        makeJob({ id: 5, state: "queued", queue_position: 1, remote_filename: "cancel-me.gcode" }),
      ],
    });

    await userEvent.click(screen.getByRole("button", { name: "Delete cancel-me.gcode" }));
    await userEvent.click(screen.getByRole("button", { name: "Delete job" }));

    await waitFor(() => expect(deleteJob).toHaveBeenCalledWith(5));
  });

  it("edits routing, priority, and position for a queued job", async () => {
    updateJob.mockResolvedValue(makeJob());
    renderQueuePanel({
      jobs: [
        makeJob({
          id: 7,
          remote_filename: "edit-me.gcode",
          updated_at: "2026-07-15T00:00:00Z",
        }),
      ],
    });

    await userEvent.click(screen.getByRole("button", { name: "Edit edit-me.gcode" }));
    const dialog = screen.getByRole("dialog", { name: "Edit queue job" });
    await userEvent.selectOptions(within(dialog).getByLabelText("Routing"), "manual");
    await userEvent.selectOptions(within(dialog).getByLabelText("Printer"), "1");
    await userEvent.selectOptions(within(dialog).getByLabelText("Priority"), "rush");
    await userEvent.clear(within(dialog).getByLabelText("Queue position"));
    await userEvent.type(within(dialog).getByLabelText("Queue position"), "3");
    await userEvent.click(within(dialog).getByRole("button", { name: "Save job" }));

    await waitFor(() =>
      expect(updateJob).toHaveBeenCalledWith(
        7,
        expect.objectContaining({
          strategy: "manual",
          printer_id: 1,
          priority: "rush",
          queue_position: 3,
          expected_updated_at: "2026-07-15T00:00:00Z",
        }),
      ),
    );
  });

  describe("a scheduled job", () => {
    const start = new Date(Math.ceil(Date.now() / 60_000) * 60_000 + 8 * 3_600_000);
    const scheduled = (overrides: Partial<PrintJobRead> = {}) =>
      makeJob({
        start_mode: "at_time",
        scheduled_start_at: start.toISOString(),
        ...overrides,
      });

    it("shows its start on the row", () => {
      renderQueuePanel({ jobs: [scheduled(), makeJob({ id: 2 })] });

      expect(screen.getAllByText(`Starts ${startTime(start)}`)).toHaveLength(1);
      expect(screen.getAllByRole("button", { name: /Start .* now/ })).toHaveLength(1);
    });

    it("drops the schedule on Start now", async () => {
      const job = scheduled();
      updateJob.mockResolvedValue(job);
      renderQueuePanel({ jobs: [job] });
      await userEvent.click(screen.getByRole("button", { name: "Start bracket.gcode now" }));

      expect(updateJob).toHaveBeenCalledWith(job.id, {
        start: { mode: "asap" },
        expected_updated_at: job.updated_at,
      });
    });

    it("explains a missed latest start beside Start now", () => {
      renderQueuePanel({
        jobs: [
          scheduled({
            start_mode: "cheapest",
            hold_reason: "start_window_missed",
            scheduled_start_at: "2026-07-14T02:00:00Z",
            latest_start_at: "2026-07-14T08:00:00Z",
          }),
        ],
      });

      expect(
        screen.getByText("The latest start passed. Start it now or choose another time."),
      ).toBeVisible();
      expect(screen.getByRole("button", { name: "Start bracket.gcode now" })).toBeEnabled();
      expect(screen.queryByText(/^Starts/)).not.toBeInTheDocument();
    });

    it("starts the waiting copies of a batch from its heading", async () => {
      updateJob.mockResolvedValue(makeJob());
      renderQueuePanel({
        jobs: [
          scheduled({ id: 4, batch_id: 3, copy_index: 1 }),
          scheduled({ id: 5, batch_id: 3, copy_index: 2 }),
        ],
      });
      await userEvent.click(screen.getByRole("button", { name: "Start batch #3 now" }));

      expect(screen.queryByRole("button", { name: /Start bracket/ })).not.toBeInTheDocument();
      expect(updateJob).toHaveBeenCalledExactlyOnceWith(
        4,
        expect.objectContaining({ start: { mode: "asap" } }),
      );
    });

    it("keeps its start when an edit changes something else", async () => {
      const job = scheduled({ scheduled_start_at: "2026-07-14T02:00:00Z" });
      updateJob.mockResolvedValue(job);
      renderQueuePanel({ jobs: [job] });
      await userEvent.click(screen.getByRole("button", { name: "Edit bracket.gcode" }));
      const dialog = within(screen.getByRole("dialog", { name: "Edit queue job" }));
      await userEvent.selectOptions(dialog.getByLabelText("Priority"), "rush");
      await userEvent.click(dialog.getByRole("button", { name: "Save job" }));

      expect(updateJob).toHaveBeenCalledWith(job.id, {
        priority: "rush",
        expected_updated_at: job.updated_at,
      });
    });

    it("moves to another time from the edit dialog", async () => {
      const job = scheduled({ batch_id: 3 });
      updateJob.mockResolvedValue(job);
      renderQueuePanel({ jobs: [job] });
      await userEvent.click(screen.getByRole("button", { name: "Edit bracket.gcode" }));
      const dialog = within(screen.getByRole("dialog", { name: "Edit queue job" }));
      const at = localMinute(new Date(start.getTime() + 3_600_000));
      expect(dialog.getByLabelText("Start at")).toHaveValue(localMinute(start));
      fireEvent.change(dialog.getByLabelText("Start at"), { target: { value: at } });
      expect(
        dialog.getByText("The start applies to every waiting copy of the batch."),
      ).toBeVisible();
      await userEvent.click(dialog.getByRole("button", { name: "Save job" }));

      expect(updateJob).toHaveBeenCalledWith(job.id, {
        start: { mode: "at_time", at: new Date(at).toISOString() },
        expected_updated_at: job.updated_at,
      });
    });

    it("will not save a past time", async () => {
      renderQueuePanel({ jobs: [scheduled()] });
      await userEvent.click(screen.getByRole("button", { name: "Edit bracket.gcode" }));
      const dialog = within(screen.getByRole("dialog", { name: "Edit queue job" }));
      fireEvent.change(dialog.getByLabelText("Start at"), {
        target: { value: "2020-01-01T00:00" },
      });

      expect(dialog.getByText("Choose a time in the future.")).toBeVisible();
      expect(dialog.getByRole("button", { name: "Save job" })).toBeDisabled();
    });
  });

  it("limits manual destinations to printers the operator can schedule", async () => {
    renderQueuePanel({
      printers: [
        aPrinter(),
        aFlashforgePrinter({ id: 2 }),
        aPrinter({
          id: 3,
          name: "Restricted",
          access: printerAccess({
            role: "view",
            can_print: false,
            can_control: false,
            can_admin: false,
          }),
        }),
      ],
      jobs: [makeJob({ routing_strategy: "manual" })],
    });

    await userEvent.click(screen.getByRole("button", { name: "Edit bracket.gcode" }));

    const dialog = within(screen.getByRole("dialog", { name: "Edit queue job" }));
    const picker = within(dialog.getByRole("combobox", { name: "Printer" }));
    expect(picker.getAllByRole("option").map((item) => item.textContent)).toEqual([
      "Choose printer",
      "Voron",
    ]);
  });

  it("requires a replacement for a manual target that is now a monitor", async () => {
    renderQueuePanel({
      printers: [aFlashforgePrinter(), aPrinter({ id: 2 })],
      jobs: [makeJob({ routing_strategy: "manual" })],
    });

    await userEvent.click(screen.getByRole("button", { name: "Edit bracket.gcode" }));

    const dialog = within(screen.getByRole("dialog", { name: "Edit queue job" }));
    expect(dialog.getByRole("button", { name: "Save job" })).toBeDisabled();
    await userEvent.selectOptions(dialog.getByLabelText("Printer"), "2");
    expect(dialog.getByRole("button", { name: "Save job" })).toBeEnabled();
  });

  it("keeps an unchanged override out of the queue PATCH", async () => {
    const job = makeJob({ routing_strategy: "manual", compatibility_policy: "allow_mismatch" });
    updateJob.mockResolvedValue(job);
    renderQueuePanel({ jobs: [job] });
    await userEvent.click(screen.getByRole("button", { name: "Edit bracket.gcode" }));
    await userEvent.click(screen.getByRole("button", { name: "Save job" }));
    expect(updateJob).toHaveBeenCalledWith(job.id, { expected_updated_at: job.updated_at });
  });

  it("uses the original queue edit version on the reviewed PATCH", async () => {
    const job = makeJob({ plate_index: 2 });
    const confirmation = "a".repeat(64);
    let saves = 0;
    const app = renderApp(<FleetQueuePanel printers={[makePrinter({ id: 2 })]} />, {
      auth: adminSession({ verified: true }),
      routes: {
        "GET /api/v1/fleet/queue": json([job]),
        "GET /api/v1/fleet/summary": json(makeSummary()),
        "POST /api/v1/fleet/compatibility": json({
          file_id: job.file_id,
          requirements: [],
          nozzle_diameter_mm: null,
          printers: [
            {
              printer_id: 2,
              verdict: "mismatch",
              reasons: ["nozzle_diameter_mismatch"],
              missing_materials: [],
              color_advisories: [],
              compatibility_confirmation: confirmation,
            },
          ],
        }),
        "PATCH /api/v1/fleet/queue/1": () =>
          ++saves === 1
            ? json({ detail: "material_mismatch_confirmation_required" }, 409)
            : json({ detail: "queue_job_changed" }, 409),
      },
    });
    await userEvent.click(await screen.findByRole("button", { name: "Edit bracket.gcode" }));
    const dialog = screen.getByRole("dialog", { name: "Edit queue job" });
    await userEvent.selectOptions(within(dialog).getByLabelText("Routing"), "manual");
    await userEvent.selectOptions(within(dialog).getByLabelText("Printer"), "2");
    await userEvent.selectOptions(
      within(dialog).getByLabelText("Material compatibility"),
      "allow_mismatch",
    );
    await userEvent.click(within(dialog).getByRole("button", { name: "Save job" }));
    await screen.findByRole("dialog", { name: "Print with a known material mismatch?" });
    expect(saves).toBe(1);
    expect(
      JSON.parse(
        app.requestsWithMethod("POST").find(({ url }) => url.endsWith("/compatibility"))?.body ??
          "{}",
      ),
    ).toEqual({
      file_id: job.file_id,
      printer_ids: [2],
      plate_index: 2,
    });
    await userEvent.click(screen.getByRole("button", { name: "Print anyway" }));
    await waitFor(() => expect(saves).toBe(2));
    expect(JSON.parse(app.requestsWithMethod("PATCH")[1].body ?? "{}")).toMatchObject({
      expected_updated_at: job.updated_at,
      strategy: "manual",
      printer_id: 2,
      compatibility_policy: "allow_mismatch",
      compatibility_confirmation: confirmation,
    });
    expect(screen.getByRole("dialog", { name: "Edit queue job" })).toBeVisible();
  });

  it("retrying a failed retryable job calls retryFleetJob", async () => {
    retryJob.mockResolvedValue(makeJob({ id: 9, state: "queued" }));
    renderQueuePanel({
      jobs: [
        makeJob({ id: 9, state: "failed", retryable: true, remote_filename: "retry-me.gcode" }),
      ],
    });

    await userEvent.click(screen.getByRole("button", { name: "Recent" }));
    await userEvent.click(screen.getByRole("button", { name: "Retry" }));

    await waitFor(() => expect(retryJob).toHaveBeenCalledWith(9));
  });

  it("offers the bed release before a retry", async () => {
    renderQueuePanel({
      jobs: [makeJob({ id: 9, state: "failed", retryable: true, operator_gate_state: "pending" })],
    });

    await userEvent.click(screen.getByRole("button", { name: "Recent" }));

    expect(screen.getByRole("button", { name: "Release" })).toBeVisible();
    expect(screen.queryByRole("button", { name: "Retry" })).not.toBeInTheDocument();
  });

  it.each([
    ["Came out well", "good" as const],
    ["Came out badly", "bad" as const],
  ])("records the verdict and frees the bed with %s", async (name, verdict) => {
    const job = makeJob({
      id: 9,
      state: "completed",
      operator_gate_state: "pending",
      can_review: true,
    });
    reviewJob.mockResolvedValue({ verdict, failure_category: null, reviewed_at: job.updated_at });
    decideOperatorGate.mockResolvedValue(job);
    renderQueuePanel({ jobs: [job] });
    await userEvent.click(screen.getByRole("button", { name: "Recent" }));

    await userEvent.click(screen.getByRole("button", { name }));

    await waitFor(() => expect(decideOperatorGate).toHaveBeenCalledWith(9, "release"));
    expect(reviewJob).toHaveBeenCalledWith(9, { verdict });
  });

  it("frees the bed without an answer", async () => {
    const job = makeJob({
      id: 9,
      state: "completed",
      operator_gate_state: "pending",
      can_review: true,
    });
    decideOperatorGate.mockResolvedValue(job);
    renderQueuePanel({ jobs: [job] });
    await userEvent.click(screen.getByRole("button", { name: "Recent" }));

    await userEvent.click(screen.getByRole("button", { name: "Release only" }));

    await waitFor(() => expect(decideOperatorGate).toHaveBeenCalledWith(9, "release"));
    expect(reviewJob).not.toHaveBeenCalled();
  });

  it("keeps the bed when the verdict cannot be saved", async () => {
    reviewJob.mockRejectedValue(new Error("offline"));
    renderQueuePanel({
      jobs: [
        makeJob({ id: 9, state: "completed", operator_gate_state: "pending", can_review: true }),
      ],
    });
    await userEvent.click(screen.getByRole("button", { name: "Recent" }));

    await userEvent.click(screen.getByRole("button", { name: "Came out well" }));

    await waitFor(() => expect(screen.getByRole("button", { name: "Release only" })).toBeEnabled());
    expect(decideOperatorGate).not.toHaveBeenCalled();
  });

  it("resolves a stale active job as failed after confirmation", async () => {
    resolveJob.mockResolvedValue(makeJob({ id: 11, state: "failed" }));
    renderQueuePanel({
      jobs: [makeJob({ id: 11, state: "paused", remote_filename: "stale.gcode" })],
    });

    await userEvent.click(screen.getByRole("button", { name: "Active" }));
    await userEvent.click(screen.getByRole("button", { name: "Resolve" }));
    const dialog = screen.getByRole("dialog", { name: "Resolve stale job" });
    await userEvent.click(within(dialog).getByRole("button", { name: "Mark failed" }));

    await waitFor(() => expect(resolveJob).toHaveBeenCalledWith(11, "failed"));
    await waitFor(() => expect(dialog).not.toBeInTheDocument());
  });

  it("can record a stale active job as cancelled", async () => {
    resolveJob.mockResolvedValue(makeJob({ id: 12, state: "cancelled" }));
    renderQueuePanel({
      jobs: [makeJob({ id: 12, state: "paused", remote_filename: "cancelled.gcode" })],
    });

    await userEvent.click(screen.getByRole("button", { name: "Active" }));
    await userEvent.click(screen.getByRole("button", { name: "Resolve" }));
    const dialog = screen.getByRole("dialog", { name: "Resolve stale job" });
    await userEvent.click(within(dialog).getByRole("button", { name: "Mark cancelled" }));

    await waitFor(() => expect(resolveJob).toHaveBeenCalledWith(12, "cancelled"));
  });

  it("keeps the recovery choice open when resolution fails", async () => {
    resolveJob.mockRejectedValue(new Error("printer still active"));
    renderQueuePanel({
      jobs: [makeJob({ id: 13, state: "paused", remote_filename: "still-live.gcode" })],
    });

    await userEvent.click(screen.getByRole("button", { name: "Active" }));
    await userEvent.click(screen.getByRole("button", { name: "Resolve" }));
    const dialog = screen.getByRole("dialog", { name: "Resolve stale job" });
    await userEvent.click(within(dialog).getByRole("button", { name: "Mark failed" }));

    await waitFor(() => expect(resolveJob).toHaveBeenCalledWith(13, "failed"));
    expect(dialog).toBeInTheDocument();
  });

  it("closes the print-outcome question without recording an answer", async () => {
    renderQueuePanel({
      jobs: [
        makeJob({
          id: 15,
          state: "failed",
          error: "dispatch_outcome_unknown",
          remote_filename: "unconfirmed.3mf",
        }),
      ],
    });

    await userEvent.click(screen.getByRole("button", { name: "Recent" }));
    await userEvent.click(screen.getByRole("button", { name: "Resolve print outcome" }));
    const dialog = screen.getByRole("dialog", { name: "Resolve print outcome" });
    expect(within(dialog).getByRole("button", { name: "Did not print" })).toBeVisible();
    expect(within(dialog).getByRole("button", { name: "Printed" })).toBeVisible();
    await userEvent.click(within(dialog).getByRole("button", { name: "Cancel" }));

    await waitFor(() => expect(dialog).not.toBeInTheDocument());
    expect(screen.getByText("Print outcome unknown")).toBeVisible();
  });

  it.each([
    ["printer_file_not_visible", "does not see this file yet"],
    ["printer_file_list_too_large", "holds too many files"],
  ])("says why a job refused with %s can be retried", async (error, reason) => {
    renderQueuePanel({ jobs: [makeJob({ id: 17, state: "failed", error, retryable: true })] });

    await userEvent.click(screen.getByRole("button", { name: "Recent" }));

    expect(screen.getByText(new RegExp(reason))).toBeVisible();
    expect(screen.getByRole("button", { name: "Retry" })).toBeEnabled();
  });

  describe("a job restored from a backup", () => {
    const restored = makeJob({
      id: 16,
      hold_reason: "restored_from_backup",
      remote_filename: "restored.gcode",
    });
    const access = { role: "print", can_view: true, can_control: false, can_admin: false } as const;

    it("releases only the chosen job", async () => {
      decideOperatorGate.mockResolvedValue(makeJob({ id: 16 }));
      renderQueuePanel({
        printers: [makePrinter({ access: { ...access, can_print: true } })],
        jobs: [
          restored,
          makeJob({ ...restored, id: 17, queue_position: 2, display_name: "other.gcode" }),
        ],
      });

      expect(
        screen.getAllByText(
          "Restored from a backup. Check that it has not printed yet, then release it.",
        ),
      ).toHaveLength(2);
      await userEvent.click(screen.getByRole("button", { name: "Release restored.gcode" }));

      await waitFor(() => expect(decideOperatorGate).toHaveBeenCalledWith(16, "release"));
      expect(decideOperatorGate).toHaveBeenCalledTimes(1);
    });

    it.each([
      {
        label: "the printer without print access",
        job: restored,
        printer: makePrinter({ access: { ...access, role: "view", can_print: false } }),
      },
      {
        label: "an unassigned job as a member",
        job: { ...restored, printer_id: null },
        printer: makePrinter(),
      },
      {
        label: "a job held for another reason",
        job: { ...restored, hold_reason: "feed_slot_empty" },
        printer: makePrinter(),
      },
    ])("offers no release for $label", ({ job, printer }) => {
      renderQueuePanel({ printers: [printer], jobs: [job] });

      expect(screen.getByText("restored.gcode")).toBeVisible();
      expect(screen.queryByRole("button", { name: "Release restored.gcode" })).toBeNull();
    });

    it("lets an administrator release an unassigned job", async () => {
      renderApp(<FleetQueuePanel printers={[]} deps={queueDeps} />, {
        auth: adminSession({ verified: true }),
        routes: {
          "GET /api/v1/fleet/queue": json([{ ...restored, printer_id: null }]),
          "GET /api/v1/fleet/summary": json(makeSummary()),
          "GET /api/v1/spoolman": json(aSpoolmanStatus({ enabled: false })),
        },
      });

      await userEvent.click(await screen.findByRole("button", { name: "Release restored.gcode" }));

      await waitFor(() => expect(decideOperatorGate).toHaveBeenCalledWith(16, "release"));
    });
  });

  it("hides stale-job recovery without printer control access", () => {
    renderQueuePanel({
      printers: [
        makePrinter({
          access: {
            role: "print",
            can_view: true,
            can_print: true,
            can_control: false,
            can_admin: false,
          },
        }),
      ],
      jobs: [makeJob({ id: 14, state: "paused", remote_filename: "restricted.gcode" })],
    });

    expect(screen.queryByRole("button", { name: "Resolve" })).not.toBeInTheDocument();
  });
});

describe("FleetMaintenancePanel", () => {
  it("shows the empty state with no printers", () => {
    renderApp(
      <FleetMaintenancePanel
        printers={[]}
        onPrintersChanged={vi.fn<() => void>()}
        deps={maintenanceDeps}
      />,
    );
    expect(screen.getByText("No printers to maintain")).toBeInTheDocument();
  });

  it.each([
    { label: "fleet", compact: false },
    { label: "printer", compact: true },
  ])("omits monitor routing controls in $label maintenance", ({ compact }) => {
    renderApp(
      <FleetMaintenancePanel
        compact={compact}
        printers={[aFlashforgePrinter()]}
        onPrintersChanged={() => {}}
        deps={maintenanceDeps}
      />,
    );

    expect(screen.getByText("Read-only")).toBeVisible();
    expect(screen.queryByRole("button", { name: "Set default" })).toBeNull();
    expect(screen.queryByRole("button", { name: /More actions for/ })).toBeNull();
    expect(screen.queryByText("Takes prints from the queue")).toBeNull();
  });

  it("keeps service records available on a monitor", async () => {
    renderApp(
      <FleetMaintenancePanel
        printers={[aFlashforgePrinter()]}
        onPrintersChanged={() => {}}
        deps={maintenanceDeps}
      />,
    );

    await userEvent.click(screen.getByRole("button", { name: "Log service" }));

    expect(screen.getByRole("dialog", { name: "Log printer service" })).toBeVisible();
  });

  it("lets a printer admin unset a legacy monitor default", () => {
    renderApp(
      <FleetMaintenancePanel
        compact
        printers={[aFlashforgePrinter({ is_default: true })]}
        onPrintersChanged={() => {}}
        deps={maintenanceDeps}
      />,
    );

    expect(screen.getByRole("button", { name: "Unset default" })).toBeEnabled();
    expect(screen.queryByRole("button", { name: "Stop new jobs" })).toBeNull();
  });

  it("says why a printer takes no work instead of calling it read-only", () => {
    renderApp(
      <FleetMaintenancePanel
        printers={[
          makePrinter({
            capabilities: { ...makePrinter().capabilities, can_start: false },
            start_block: "bambu_model_unknown",
          }),
        ]}
        onPrintersChanged={() => {}}
        deps={maintenanceDeps}
      />,
    );

    expect(screen.getByText(/does not recognize this Bambu Lab model/)).toBeVisible();
    expect(screen.queryByText("Read-only")).toBeNull();
  });

  it("toggling soft drain calls updatePrinterRouting with drain_mode true", async () => {
    updateRouting.mockResolvedValue({});
    const onPrintersChanged = vi.fn<() => void>();
    renderApp(
      <FleetMaintenancePanel
        printers={[makePrinter({ drain_mode: false })]}
        onPrintersChanged={onPrintersChanged}
        deps={maintenanceDeps}
      />,
    );

    await userEvent.click(screen.getByRole("button", { name: /^More actions for/ }));
    expect(screen.getByRole("menuitem", { name: "Set default" })).toBeEnabled();
    await userEvent.click(screen.getByRole("menuitem", { name: "Stop new jobs" }));

    await waitFor(() =>
      expect(updateRouting).toHaveBeenCalledWith(1, {
        drain_mode: true,
        drain_reason: "Manual soft drain",
      }),
    );
    expect(onPrintersChanged).toHaveBeenCalled();
  });

  it.each([
    ["Manual soft drain", "Neue Aufträge wurden hier von Hand gesperrt"],
    ["Operator hold after job 1042", "Durch Bedienperson nach Druckauftrag 1042 pausiert"],
    [
      "bambu_commands_unauthorized",
      "Der Drucker hat den Befehl abgelehnt. Aktiviere LAN Only und Developer Mode am Drucker und versuche es erneut. Um ohne sie zu drucken, sende die Datei und starte sie am Bildschirm des Druckers.",
    ],
  ])("localizes the generated drain reason %s", (reason, label) => {
    renderApp(
      <FleetMaintenancePanel
        printers={[makePrinter({ drain_mode: true, drain_reason: reason })]}
        onPrintersChanged={() => {}}
        deps={maintenanceDeps}
      />,
      { locale: "de" },
    );

    expect(screen.getByText(label)).toBeVisible();
  });

  it.each(["Open", "Operator hold after job 1042 for service", "Operator hold after job 1042\n"])(
    "preserves the operator-written drain reason %j",
    (reason) => {
      renderApp(
        <FleetMaintenancePanel
          printers={[makePrinter({ drain_mode: true, drain_reason: reason })]}
          onPrintersChanged={() => {}}
          deps={maintenanceDeps}
        />,
        { locale: "de" },
      );

      expect(screen.getByText(reason.trim()).textContent).toBe(reason);
    },
  );

  it("resuming a drained printer calls updatePrinterRouting with drain_mode false", async () => {
    updateRouting.mockResolvedValue({});
    renderApp(
      <FleetMaintenancePanel
        printers={[makePrinter({ drain_mode: true, drain_reason: "Nozzle swap" })]}
        onPrintersChanged={vi.fn<() => void>()}
        deps={maintenanceDeps}
      />,
    );

    await userEvent.click(screen.getByRole("button", { name: /^More actions for/ }));
    await userEvent.click(screen.getByRole("menuitem", { name: "Take new jobs" }));

    await waitFor(() =>
      expect(updateRouting).toHaveBeenCalledWith(1, {
        drain_mode: false,
        drain_reason: null,
      }),
    );
  });

  it("scheduling a maintenance window calls createMaintenanceWindow with the entered fields", async () => {
    createWindow.mockResolvedValue(aMaintenanceWindow());
    renderApp(
      <FleetMaintenancePanel
        printers={[makePrinter()]}
        onPrintersChanged={vi.fn<() => void>()}
        deps={maintenanceDeps}
      />,
    );

    await userEvent.click(screen.getByRole("button", { name: "Schedule window" }));
    const dialog = screen.getByRole("dialog", { name: "Schedule maintenance" });
    await userEvent.type(within(dialog).getByLabelText("Starts"), "2026-08-01T09:00");
    await userEvent.type(within(dialog).getByLabelText("Ends"), "2026-08-01T11:00");
    await userEvent.type(within(dialog).getByLabelText("Reason"), "Nozzle swap");
    await userEvent.click(
      within(dialog).getByRole("button", { name: /Schedule window|Save service log/ }),
    );

    await waitFor(() =>
      expect(createWindow).toHaveBeenCalledWith(
        1,
        expect.objectContaining({ reason: "Nozzle swap" }),
      ),
    );
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    expect(listWindows).toHaveBeenCalledTimes(2);
    expect(listLog).toHaveBeenCalledOnce();
  });

  it("logging maintenance calls createMaintenanceLog with the category and note", async () => {
    createLog.mockResolvedValue(aMaintenanceLog());
    renderApp(
      <FleetMaintenancePanel
        printers={[makePrinter()]}
        onPrintersChanged={vi.fn<() => void>()}
        deps={maintenanceDeps}
      />,
    );

    await userEvent.click(screen.getByRole("button", { name: "Log service" }));
    const dialog = screen.getByRole("dialog", { name: "Log printer service" });
    await userEvent.clear(within(dialog).getByLabelText("Category"));
    await userEvent.type(within(dialog).getByLabelText("Category"), "belt");
    await userEvent.type(within(dialog).getByLabelText("Service notes"), "Tensioned X belt");
    await userEvent.clear(within(dialog).getByLabelText("Date"));
    await userEvent.type(within(dialog).getByLabelText("Date"), "2026-08-01");
    await userEvent.click(
      within(dialog).getByRole("button", { name: /Schedule window|Save service log/ }),
    );

    await waitFor(() =>
      expect(createLog).toHaveBeenCalledWith(1, {
        category: "belt",
        note: "Tensioned X belt",
        performed_at: new Date("2026-08-01T00:00").toISOString(),
      }),
    );
  });
});

/** Deferred HTTP responses verify publication ownership rather than effect invocation. */
describe("FleetMaintenancePanel remote ownership", () => {
  afterEach(() => vi.unstubAllGlobals());
  it("reuses maintenance reads for unchanged printer IDs", async () => {
    const app = renderApp(
      <FleetMaintenancePanel printers={[aPrinter()]} onPrintersChanged={() => {}} />,
      {
        routes: {
          "GET /api/v1/fleet/printers/1/maintenance-windows": json([aMaintenanceWindow()]),
          "GET /api/v1/fleet/printers/1/maintenance-log": json([aMaintenanceLog()]),
        },
      },
    );
    await userEvent.selectOptions(screen.getByRole("combobox", { name: "Windows" }), "all");
    await screen.findByText(/Tensioned X belt/);
    expect(app.requests()).toHaveLength(2);
    app.rerender(
      <FleetMaintenancePanel
        printers={[aPrinter({ name: "Renamed" })]}
        onPrintersChanged={() => {}}
      />,
    );
    await screen.findByRole("heading", { name: "Renamed" });
    await new Promise((resolve) => setTimeout(resolve, 30));
    expect(app.requests()).toHaveLength(2);
  });

  it("fetches maintenance only for an added printer", async () => {
    const app = renderApp(
      <FleetMaintenancePanel printers={[aPrinter()]} onPrintersChanged={() => {}} />,
      {
        routes: {
          "GET /api/v1/fleet/printers/1/maintenance-windows": json([aMaintenanceWindow()]),
          "GET /api/v1/fleet/printers/1/maintenance-log": json([aMaintenanceLog()]),
          "GET /api/v1/fleet/printers/2/maintenance-windows": json([]),
          "GET /api/v1/fleet/printers/2/maintenance-log": json([]),
        },
      },
    );
    await userEvent.selectOptions(screen.getByRole("combobox", { name: "Windows" }), "all");
    await screen.findByText(/Tensioned X belt/);
    app.rerender(
      <FleetMaintenancePanel
        printers={[aPrinter(), aPrinter({ id: 2, name: "Added" })]}
        onPrintersChanged={() => {}}
      />,
    );
    await waitFor(() =>
      expect(app.requests().filter((request) => request.url.includes("/printers/2/"))).toHaveLength(
        2,
      ),
    );
    expect(app.requests().filter((request) => request.url.includes("/printers/1/"))).toHaveLength(
      2,
    );
  });

  it("aborts removed printer maintenance reads", async () => {
    const pending = Promise.withResolvers<Response>();
    const signals: (AbortSignal | null | undefined)[] = [];
    const app = renderApp(
      <FleetMaintenancePanel printers={[aPrinter()]} onPrintersChanged={() => {}} />,
      {
        routes: {
          "GET /api/v1/fleet/printers/1": (_url, init) => {
            signals.push(init?.signal);
            return pending.promise;
          },
        },
      },
    );
    await waitFor(() => expect(signals).toHaveLength(2));
    app.rerender(<FleetMaintenancePanel printers={[]} onPrintersChanged={() => {}} />);
    expect(signals.every((signal) => signal?.aborted)).toBe(true);
    await act(async () => pending.resolve(json([aMaintenanceLog({ note: "Obsolete" })])));
    expect(screen.queryByText("Obsolete")).toBeNull();
  });

  it("shares maintenance reads between mounted panels", async () => {
    const app = renderApp(
      <>
        <FleetMaintenancePanel printers={[aPrinter()]} onPrintersChanged={() => {}} />
        <FleetMaintenancePanel printers={[aPrinter()]} onPrintersChanged={() => {}} />
      </>,
      {
        routes: {
          "GET /api/v1/fleet/printers/1/maintenance-windows": json([]),
          "GET /api/v1/fleet/printers/1/maintenance-log": json([aMaintenanceLog()]),
        },
      },
    );
    for (const filter of screen.getAllByRole("combobox", { name: "Windows" }))
      await userEvent.selectOptions(filter, "all");
    await waitFor(() => expect(screen.getAllByText(/Tensioned X belt/)).toHaveLength(2));
    expect(app.requests()).toHaveLength(2);
  });

  it("retains successful maintenance beside a failed resource", async () => {
    renderApp(<FleetMaintenancePanel printers={[aPrinter()]} onPrintersChanged={() => {}} />, {
      routes: {
        "GET /api/v1/fleet/printers/1/maintenance-windows": json([aMaintenanceWindow()]),
        "GET /api/v1/fleet/printers/1/maintenance-log": json({ detail: "unavailable" }, 503),
      },
    });
    await userEvent.selectOptions(screen.getByRole("combobox", { name: "Windows" }), "all");
    expect(await screen.findByText(/Nozzle swap/)).toBeVisible();
    expect(await screen.findByRole("alert")).toBeVisible();
  });

  it("preserves maintenance drafts during revalidation", async () => {
    const app = renderApp(
      <FleetMaintenancePanel printers={[aPrinter()]} onPrintersChanged={() => {}} />,
      {
        routes: {
          "GET /api/v1/fleet/printers/1/maintenance-windows": json([]),
          "GET /api/v1/fleet/printers/1/maintenance-log": json([]),
        },
      },
    );
    await userEvent.click(screen.getByRole("button", { name: "Log service" }));
    await userEvent.type(screen.getByLabelText("Service notes"), "Unsaved service details");
    await act(async () => app.client.invalidateQueries({ queryKey: ["printers"] }));
    expect(screen.getByLabelText("Service notes")).toHaveValue("Unsaved service details");
  });

  it("refreshes only confirmed maintenance windows", async () => {
    let windowReads = 0;
    const app = renderApp(
      <FleetMaintenancePanel printers={[aPrinter()]} onPrintersChanged={() => {}} />,
      {
        routes: {
          "GET /api/v1/fleet/printers/1/maintenance-windows": () =>
            json(++windowReads === 1 ? [aMaintenanceWindow()] : []),
          "GET /api/v1/fleet/printers/1/maintenance-log": json([aMaintenanceLog()]),
          "DELETE /api/v1/fleet/printers/1/maintenance-windows/1": json(null, 204),
        },
      },
    );
    await userEvent.selectOptions(screen.getByRole("combobox", { name: "Windows" }), "all");
    await screen.findByText(/Nozzle swap/);
    await userEvent.click(screen.getByRole("button", { name: "Delete maintenance window" }));
    await userEvent.click(
      within(screen.getByRole("dialog", { name: "Delete maintenance record?" })).getByRole(
        "button",
        { name: "Delete" },
      ),
    );
    await waitFor(() => expect(screen.queryByText(/Nozzle swap/)).toBeNull());
    expect(
      app.requests().filter((request) => request.url.endsWith("/maintenance-log")),
    ).toHaveLength(1);
    expect(windowReads).toBe(2);
  });

  it("filters upcoming maintenance by UTC when the API omits offsets", async () => {
    const now = vi.spyOn(Date, "now").mockReturnValue(Date.parse("2026-01-01T03:00:00Z"));
    try {
      renderApp(<FleetMaintenancePanel printers={[aPrinter()]} onPrintersChanged={() => {}} />, {
        routes: {
          "GET /api/v1/fleet/printers/1/maintenance-windows": json([
            aMaintenanceWindow({
              id: 1,
              starts_at: "2026-01-01T02:00:00",
              ends_at: "2026-01-01T02:30:00",
              reason: "Expired window",
            }),
            aMaintenanceWindow({
              id: 2,
              starts_at: "2026-01-01T03:15:00",
              ends_at: "2026-01-01T04:00:00",
              reason: "Service after cutoff",
            }),
          ]),
          "GET /api/v1/fleet/printers/1/maintenance-log": json([]),
        },
      });
      const start = new Date("2026-01-01T03:15:00Z").toLocaleString("en");
      expect(await screen.findByText(/Service after cutoff/)).toHaveTextContent(start);
      expect(screen.queryByText(/Expired window/)).not.toBeInTheDocument();
    } finally {
      now.mockRestore();
    }
  });

  it("refreshes only confirmed maintenance logs", async () => {
    let logReads = 0;
    const app = renderApp(
      <FleetMaintenancePanel printers={[aPrinter()]} onPrintersChanged={() => {}} />,
      {
        routes: {
          "GET /api/v1/fleet/printers/1/maintenance-windows": json([aMaintenanceWindow()]),
          "GET /api/v1/fleet/printers/1/maintenance-log": () =>
            json(++logReads === 1 ? [aMaintenanceLog()] : []),
          "DELETE /api/v1/fleet/printers/1/maintenance-log/1": json(null, 204),
        },
      },
    );
    await userEvent.selectOptions(screen.getByRole("combobox", { name: "Windows" }), "all");
    await screen.findByText(/Tensioned X belt/);
    await userEvent.click(screen.getByRole("button", { name: "Delete maintenance log" }));
    await userEvent.click(
      within(screen.getByRole("dialog", { name: "Delete maintenance record?" })).getByRole(
        "button",
        { name: "Delete" },
      ),
    );
    await waitFor(() => expect(screen.queryByText(/Tensioned X belt/)).toBeNull());
    expect(
      app.requests().filter((request) => request.url.endsWith("/maintenance-windows")),
    ).toHaveLength(1);
    expect(logReads).toBe(2);
  });

  it("retains maintenance data after a denied mutation", async () => {
    const app = renderApp(
      <FleetMaintenancePanel printers={[aPrinter()]} onPrintersChanged={() => {}} />,
      {
        routes: {
          "GET /api/v1/fleet/printers/1/maintenance-windows": json([]),
          "GET /api/v1/fleet/printers/1/maintenance-log": json([aMaintenanceLog()]),
          "DELETE /api/v1/fleet/printers/1/maintenance-log/1": json({ detail: "forbidden" }, 403),
        },
      },
    );
    await userEvent.selectOptions(screen.getByRole("combobox", { name: "Windows" }), "all");
    await screen.findByText(/Tensioned X belt/);
    await userEvent.click(screen.getByRole("button", { name: "Delete maintenance log" }));
    await userEvent.click(
      within(screen.getByRole("dialog", { name: "Delete maintenance record?" })).getByRole(
        "button",
        { name: "Delete" },
      ),
    );
    await waitFor(() => expect(app.requests()).toHaveLength(3));
    expect(screen.getByText(/Tensioned X belt/)).toBeVisible();
  });

  it("rejects maintenance mutation effects after scope retirement", async () => {
    const pending = Promise.withResolvers<Response>();
    const app = renderApp(
      <FleetMaintenancePanel printers={[aPrinter()]} onPrintersChanged={() => {}} />,
      {
        routes: {
          "GET /api/v1/fleet/printers/1/maintenance-windows": json([]),
          "GET /api/v1/fleet/printers/1/maintenance-log": json([]),
          "POST /api/v1/fleet/printers/1/maintenance-log": () => pending.promise,
        },
      },
    );
    await userEvent.click(screen.getByRole("button", { name: "Log service" }));
    await userEvent.type(screen.getByLabelText("Service notes"), "Retained draft");
    await userEvent.click(screen.getByRole("button", { name: "Save service log" }));
    act(() => retirePrivateSessionScope());
    await act(async () => {});
    const readsAfterRetirement = app
      .requests()
      .filter(
        (request) => request.url.endsWith("/maintenance-log") && request.method === "GET",
      ).length;
    await act(async () => pending.resolve(json(aMaintenanceLog())));
    expect(screen.getByLabelText("Service notes")).toHaveValue("Retained draft");
    expect(
      app
        .requests()
        .filter((request) => request.url.endsWith("/maintenance-log") && request.method === "GET"),
    ).toHaveLength(readsAfterRetirement);
    act(() => clearLogin());
  });
  it("refreshes active maintenance after event resync", async () => {
    const app = renderApp(
      <FleetMaintenancePanel printers={[aPrinter()]} onPrintersChanged={() => {}} />,
      {
        routes: {
          "GET /api/v1/fleet/printers/1/maintenance-windows": json([]),
          "GET /api/v1/fleet/printers/1/maintenance-log": json([aMaintenanceLog()]),
        },
      },
    );
    await userEvent.selectOptions(screen.getByRole("combobox", { name: "Windows" }), "all");
    await screen.findByText(/Tensioned X belt/);
    maintenanceSocket.onopen?.();
    act(() => maintenanceSocket.onmessage?.({ data: '{"type":"resync"}' }));
    await waitFor(() => expect(app.requests()).toHaveLength(4));
  });

  it("skips maintenance reads for an empty fleet", async () => {
    const app = renderApp(<FleetMaintenancePanel printers={[]} onPrintersChanged={() => {}} />);
    expect(screen.getByText("No printers to maintain")).toBeVisible();
    expect(app.requests()).toHaveLength(0);
  });
});
