/*
 * The queue an operator actually drives a print farm from.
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
 */

import { anEditingBase } from "@/test-support/factories";
import "@testing-library/jest-dom/vitest";
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { FleetQueuePanel, type FleetQueueDeps } from "@/components/fleet-panels";
import { localMinute, startTime } from "@/features/printers/start-schedule";
import { defaultQueryApi, QueryApiProvider, type QueryApi } from "@/lib/queries";
import {
  aFlashforgePrinter,
  aPrinter,
  aSpoolmanStatus,
  printerAccess,
} from "@/test-support/factories";
import { adminSession, memberSession, json, renderApp } from "@/test-support/render";
import { TestRouter } from "@/test-support/router";
import { queryKeys } from "@/lib/query-client";
import type { FleetSummary, PrinterRead, PrintJobRead } from "@/types";

const deleteJob = vi.fn<FleetQueueDeps["deleteJob"]>();
const updateJob = vi.fn<FleetQueueDeps["updateJob"]>();
const retryJob = vi.fn<FleetQueueDeps["retryJob"]>();
const resolveJob = vi.fn<FleetQueueDeps["resolveJob"]>();
const decideOperatorGate = vi.fn<FleetQueueDeps["decideOperatorGate"]>();
const reviewJob = vi.fn<FleetQueueDeps["reviewJob"]>();
const getFailedDestination = vi.fn<FleetQueueDeps["getFailedDestination"]>();

const queueDeps: FleetQueueDeps = {
  deleteJob,
  updateJob,
  retryJob,
  resolveJob,
  decideOperatorGate,
  reviewJob,
  getFailedDestination,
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
    model_name: null,
    remote_filename: "bracket.gcode",
    state: "queued",
    is_print: true,
    progress: 0,
    elapsed_known: false,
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

function makeRow(
  overrides: Partial<FleetSummary["printers"][number]> = {},
): FleetSummary["printers"][number] {
  return {
    printer_id: 1,
    name: "Voron 2.4",
    group: null,
    status: "ready",
    progress: null,
    loaded_slots: [],
    nozzle_diameter_mm: null,
    current_job_id: null,
    current_job_name: null,
    current_priority: null,
    next_job_id: null,
    next_job_name: null,
    next_priority: null,
    drain_mode: false,
    maintenance: false,
    pending_operator_release: false,
    failure_suspected: false,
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
    <TestRouter initialEntries={["/printers?tab=queue"]}>
      <QueryApiProvider value={api}>
        <QueryClientProvider client={client}>
          <FleetQueuePanel printers={seed.printers ?? [makePrinter()]} deps={queueDeps} />
        </QueryClientProvider>
      </QueryApiProvider>
    </TestRouter>,
  );
  return client;
}

beforeEach(() => {
  vi.clearAllMocks();
  getFailedDestination.mockResolvedValue(null);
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

  it("names the jobs by their Model in every view", async () => {
    const waiting = makeJob({
      id: 6,
      model_name: "Tool tray",
      display_name: "tray_0.2mm_PLA.gcode",
      printer_id: 1,
    });
    renderQueuePanel({
      jobs: [waiting],
      summary: makeSummary({
        printers: [makeRow({ next_job_id: 6, next_job_name: "tray_0.2mm_PLA.gcode" })],
      }),
    });
    const list = within(screen.getByRole("region", { name: "Queued print jobs" }));
    expect(list.getByText("Tool tray")).toBeVisible();
    expect(list.getByText("First in line")).toBeVisible();
    const map = within(screen.getByRole("region", { name: "Farm routing" }));
    expect(await map.findByText("Tool tray")).toBeInTheDocument();
    expect(map.getByText("Goes to Voron 2.4")).toBeInTheDocument();

    await userEvent.click(screen.getByRole("button", { name: "Table" }));

    const board = within(screen.getByRole("table", { name: "Farm dispatch" }));
    expect(board.getByText("Tool tray")).toBeVisible();
    expect(screen.queryByText("tray_0.2mm_PLA.gcode")).toBeNull();
  });

  it("adds the file when two files of one Model wait", () => {
    renderQueuePanel({
      jobs: [
        makeJob({ id: 1, file_id: 10, model_name: "Tool tray", display_name: "left.gcode" }),
        makeJob({ id: 2, file_id: 11, model_name: "Tool tray", display_name: "right.gcode" }),
      ],
    });

    const list = within(screen.getByRole("region", { name: "Queued print jobs" }));
    expect(list.getByText("First in line · left.gcode")).toBeVisible();
    expect(list.getByText("Position 2 · right.gcode")).toBeVisible();
  });

  it("opens in the view chosen last", async () => {
    const summary = makeSummary({ printers: [makeRow()] });
    renderQueuePanel({ summary });
    expect(screen.getByRole("button", { name: "Map" })).toHaveAttribute("aria-pressed", "true");
    await userEvent.click(screen.getByRole("button", { name: "Table" }));
    cleanup();

    renderQueuePanel({ summary });

    expect(screen.getByRole("button", { name: "Table" })).toHaveAttribute("aria-pressed", "true");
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
    expect(screen.getByText("Jobs wait here until a printer is free.")).toBeVisible();
  });

  it.each([
    ["offline", ["Waiting for Voron 2.4", "Offline. Prints when it is back"]],
    ["printing", ["Waiting for Voron 2.4", "Another print is running"]],
    ["error", ["queued", "Waiting for the printer to accept work"]],
  ] as const)("says what a job waits for when its printer is %s", (status, words) => {
    const printer = makePrinter({ status });
    renderQueuePanel({
      printers: [printer],
      jobs: [makeJob({ printer_id: printer.id, blocked_reason: "printer_unavailable" })],
    });

    const list = within(screen.getByRole("region", { name: "Queued print jobs" }));
    for (const text of words) expect(list.getByText(text)).toBeVisible();
  });

  describe("a batch seen in part", () => {
    const copies = [
      makeJob({ id: 422, batch_id: 3, copy_index: 1, batch_quantity: 2, state: "printing" }),
      makeJob({ id: 423, batch_id: 3, copy_index: 2, batch_quantity: 2 }),
    ];

    it("tells the queued copies from the size of the batch", () => {
      renderQueuePanel({ jobs: copies });

      const list = within(screen.getByRole("region", { name: "Queued print jobs" }));
      expect(list.getByRole("heading", { name: "Batch #3 · 1 of 2 copies" })).toBeVisible();
    });

    it.each([
      ["Active", "Active print jobs"],
      ["Recent", "Recent print jobs"],
    ])("keeps the size of the batch in %s", async (view, region) => {
      renderQueuePanel({
        jobs: [
          makeJob({ id: 419, batch_id: 2, copy_index: 2, batch_quantity: 2, state: "printing" }),
          makeJob({ id: 418, batch_id: 2, copy_index: 1, batch_quantity: 2, state: "failed" }),
        ],
      });
      await userEvent.click(screen.getByRole("button", { name: view }));

      const list = within(screen.getByRole("region", { name: region }));
      expect(list.getByRole("heading", { name: "Batch #2 · 1 of 2 copies" })).toBeVisible();
    });

    it("counts a whole batch once", () => {
      renderQueuePanel({ jobs: copies.map((job) => ({ ...job, state: "queued" as const })) });

      expect(screen.getByRole("heading", { name: "Batch #3 · 2 copies" })).toBeVisible();
    });
  });

  describe("a job that waits for maintenance", () => {
    const until = new Date(2027, 5, 15, 7, 27).toISOString();
    const waiting = (overrides: Partial<PrintJobRead> = {}) =>
      makeJob({
        blocked_reason: "printer_unavailable",
        waits_for_maintenance_until: until,
        ...overrides,
      });
    const words = `Maintenance until ${startTime(new Date(until))}`;

    it.each([
      ["is refused by its printer", {}],
      ["was not looked at yet", { blocked_reason: null }],
      ["goes to the default printer", { blocked_reason: "default_printer_unavailable" }],
    ])("says until when in the list when it %s", (_case, overrides) => {
      renderQueuePanel({ jobs: [waiting(overrides)] });

      const list = within(screen.getByRole("region", { name: "Queued print jobs" }));
      expect(list.getByText("Waiting for Voron 2.4")).toBeVisible();
      expect(list.getByText(words)).toBeVisible();
      expect(list.queryByText("Waiting for the printer to accept work")).toBeNull();
    });

    describe("when any printer of a group may take it", () => {
      const anywhere = (overrides: Partial<PrintJobRead> = {}) =>
        waiting({
          printer_id: null,
          routing_strategy: "least_busy",
          target_group: "Rack",
          blocked_reason: "no_eligible_printer",
          ...overrides,
        });

      it.each(["no_eligible_printer", "no_machine_compatible_printer", null])(
        "names the group in the list when its reason is %s",
        (blocked_reason) => {
          renderQueuePanel({ jobs: [anywhere({ blocked_reason })] });

          const list = within(screen.getByRole("region", { name: "Queued print jobs" }));
          expect(list.getByText("Waiting for Rack")).toBeVisible();
          expect(list.getByText(words)).toBeVisible();
        },
      );

      it("names the group on the map", async () => {
        renderQueuePanel({
          jobs: [anywhere()],
          summary: makeSummary({ printers: [makeRow({ maintenance: true })] }),
        });

        const map = within(screen.getByRole("region", { name: "Farm routing" }));
        expect(await map.findByText("Waiting for Rack")).toBeInTheDocument();
        expect(map.getByText(words)).toBeInTheDocument();
      });

      it.each([
        ["no hour is known", { waits_for_maintenance_until: null }],
        ["another reason holds it", { blocked_reason: "no_material_compatible_printer" }],
      ])("tells only the reason when %s", (_case, overrides) => {
        renderQueuePanel({ jobs: [anywhere(overrides)] });

        const list = within(screen.getByRole("region", { name: "Queued print jobs" }));
        expect(list.queryByText("Waiting for Rack")).toBeNull();
        expect(list.queryByText(words)).toBeNull();
      });
    });

    it("says until when on the map", async () => {
      renderQueuePanel({
        jobs: [waiting()],
        summary: makeSummary({ printers: [makeRow({ maintenance: true })] }),
      });

      const map = within(screen.getByRole("region", { name: "Farm routing" }));
      expect(await map.findByText(words)).toBeInTheDocument();
    });

    it("keeps a reason a person must act on", () => {
      renderQueuePanel({ jobs: [waiting({ blocked_reason: "bed_not_released" })] });

      const list = within(screen.getByRole("region", { name: "Queued print jobs" }));
      expect(list.queryByText(words)).toBeNull();
    });
  });

  describe("a job that was retried", () => {
    it("lists where each earlier start failed", async () => {
      const past = (printer_id: number, printer_name: string, error: string | null) => ({
        printer_id,
        printer_name,
        error,
        failed_at: "2026-07-15T07:00:00Z",
      });
      renderQueuePanel({
        printers: [makePrinter({ id: 3, name: "A2L" })],
        jobs: [
          makeJob({
            id: 418,
            printer_id: 3,
            state: "failed",
            error: "provider_error",
            earlier_attempts: [past(1, "P2S", "file_blob_missing"), past(2, "H2S", null)],
          }),
        ],
      });
      await userEvent.click(screen.getByRole("button", { name: "Recent" }));

      const list = within(screen.getByRole("region", { name: "Recent print jobs" }));
      expect(list.getByText("A2L")).toBeVisible();
      expect(
        list.getByText(/^Earlier attempt on P2S: The print file is missing from storage\./),
      ).toBeVisible();
      expect(
        list.getByText(/^Earlier attempt on H2S: The reason was not received\./),
      ).toBeVisible();
    });
  });

  describe("a failure without a reason", () => {
    it("says that it is missing with the way to the printer", async () => {
      renderQueuePanel({ jobs: [makeJob({ id: 444, state: "failed", error: null })] });
      await userEvent.click(screen.getByRole("button", { name: "Recent" }));

      const list = within(screen.getByRole("region", { name: "Recent print jobs" }));
      expect(
        list.getByText("The reason was not received. Check the printer's screen and log."),
      ).toBeVisible();
      expect(list.getByRole("link", { name: "Open printer" })).toHaveAttribute(
        "href",
        "/printers/1",
      );
    });

    it("adds nothing to a failure that has one", async () => {
      renderQueuePanel({ jobs: [makeJob({ state: "failed", error: "provider_error" })] });
      await userEvent.click(screen.getByRole("button", { name: "Recent" }));

      expect(screen.getByText("The printer integration reported an error.")).toBeVisible();
      expect(screen.queryByText(/The reason was not received/)).toBeNull();
    });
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

  it("does not call a sent file a print in recent work", async () => {
    renderQueuePanel({ jobs: [makeJob({ state: "completed", is_print: false })] });
    await userEvent.click(screen.getByRole("button", { name: "Recent" }));

    const list = within(screen.getByRole("region", { name: /print jobs$/ }));
    expect(list.getByText("Sent to printer")).toBeVisible();
    expect(list.queryByText(/^completed$/i)).toBeNull();
  });

  it("keeps the printer's cancellation beside a good answer in recent work", async () => {
    renderQueuePanel({
      jobs: [
        makeJob({
          state: "cancelled",
          review: { verdict: "good", failure_category: null, reviewed_at: "2026-01-01T00:00:00Z" },
        }),
      ],
    });
    await userEvent.click(screen.getByRole("button", { name: "Recent" }));

    expect(screen.getByText("Completed")).toBeVisible();
    expect(screen.getByText("Printer reported: Cancelled")).toBeVisible();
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

  it("numbers the waiting jobs by a turn that an edit keeps", async () => {
    updateJob.mockResolvedValue(makeJob());
    renderQueuePanel({
      jobs: [
        makeJob({ id: 1, queue_position: 3, remote_filename: "first.gcode" }),
        makeJob({ id: 2, queue_position: 14, remote_filename: "second.gcode" }),
        makeJob({ id: 3, queue_position: 20, priority: "low", remote_filename: "spare.gcode" }),
      ],
    });
    const list = within(screen.getByRole("region", { name: "Queued print jobs" }));
    const places = list.getAllByText(/^(First in line|Position)/);
    expect(places.map(({ textContent }) => textContent)).toEqual([
      "First in line",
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

  describe("a waiting job whose file last failed", () => {
    const neptune = makePrinter({ id: 1, name: "Neptune 4" });
    const plus = makePrinter({ id: 2, name: "Neptune 4 Plus" });
    const waiting = makeJob({ id: 7, printer_id: 1, routing_strategy: "manual" });
    const failed = { printer: { id: 1, name: "Neptune 4" } };

    async function edit(label: string, value: string) {
      updateJob.mockResolvedValue(waiting);
      renderQueuePanel({ printers: [neptune, plus], jobs: [waiting] });
      await userEvent.click(screen.getByRole("button", { name: "Edit bracket.gcode" }));
      const dialog = within(screen.getByRole("dialog", { name: "Edit queue job" }));
      await userEvent.selectOptions(dialog.getByLabelText(label), value);
      const save = dialog.getByRole("button", { name: "Save job" });
      await waitFor(() => expect(save).toBeEnabled());
      await userEvent.click(save);
    }

    it("moves to another printer only after a confirmation", async () => {
      getFailedDestination.mockResolvedValue(failed);
      await edit("Printer", "2");

      const review = within(await screen.findByRole("dialog", { name: "Use another printer?" }));
      expect(review.getByText(/failed on Neptune 4\..*Neptune 4 Plus/)).toBeVisible();
      expect(updateJob).not.toHaveBeenCalled();
      await userEvent.click(review.getByRole("button", { name: "Use this printer" }));

      await waitFor(() => expect(updateJob).toHaveBeenCalledOnce());
      expect(updateJob).toHaveBeenCalledWith(7, expect.objectContaining({ printer_id: 2 }));
    });

    it("saves other changes on the same printer without a question", async () => {
      getFailedDestination.mockResolvedValue(failed);
      await edit("Priority", "rush");

      await waitFor(() => expect(updateJob).toHaveBeenCalledOnce());
      expect(getFailedDestination).not.toHaveBeenCalled();
    });

    it("stays where it is when the failure changes before the confirmation", async () => {
      getFailedDestination.mockResolvedValue(failed);
      await edit("Printer", "2");
      const review = within(await screen.findByRole("dialog", { name: "Use another printer?" }));
      getFailedDestination.mockResolvedValue({ printer: { id: 2, name: "Neptune 4 Plus" } });
      await userEvent.click(review.getByRole("button", { name: "Use this printer" }));

      expect(
        await screen.findByText("The last print of this file failed on Neptune 4 Plus."),
      ).toBeVisible();
      expect(updateJob).not.toHaveBeenCalled();
    });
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

  describe("a mismatch known before the edit is saved", () => {
    const words = /^The selected G-code material or nozzle does not match/;

    async function openEdit(job: PrintJobRead, answer?: () => Response) {
      const app = renderApp(
        <FleetQueuePanel printers={[makePrinter(), makePrinter({ id: 2, name: "Trident" })]} />,
        {
          auth: adminSession({ verified: true }),
          routes: {
            "GET /api/v1/fleet/queue": json([job]),
            "GET /api/v1/fleet/summary": json(makeSummary()),
            "GET /api/v1/fleet/failed-destination": json(null),
            "POST /api/v1/fleet/compatibility": (_url, init) => {
              const { file_id, printer_ids } = JSON.parse(String(init?.body));
              return (
                answer?.() ??
                json({
                  file_id,
                  requirements: [],
                  nozzle_diameter_mm: null,
                  printers: printer_ids.map((printer_id: number) => ({
                    printer_id,
                    verdict: printer_id === 1 ? "mismatch" : "compatible",
                    reasons: printer_id === 1 ? ["material_type_mismatch"] : [],
                    missing_materials: [],
                    color_advisories: [],
                  })),
                })
              );
            },
          },
        },
      );
      const checks = () =>
        app
          .requestsWithMethod("POST")
          .filter(({ url }) => url.endsWith("/compatibility"))
          .map(({ body }) => JSON.parse(body ?? "{}"));
      const edit = await screen.findByRole("button", { name: "Edit bracket.gcode" });
      expect(checks()).toEqual([]);
      await userEvent.click(edit);
      return {
        app,
        checks,
        dialog: within(screen.getByRole("dialog", { name: "Edit queue job" })),
      };
    }

    it("is told for the job's own plate on its own printer", async () => {
      const job = makeJob({ routing_strategy: "manual", plate_index: 2 });
      const { app, checks, dialog } = await openEdit(job);

      expect(await dialog.findByText(words)).toBeVisible();
      expect(checks()).toEqual([{ file_id: job.file_id, printer_ids: [1], plate_index: 2 }]);
      expect(dialog.getByRole("button", { name: "Save job" })).toBeEnabled();
      expect(app.requestsWithMethod("PATCH")).toEqual([]);
    });

    it("follows the destination of the draft", async () => {
      const { checks, dialog } = await openEdit(makeJob({ routing_strategy: "manual" }));
      await dialog.findByText(words);

      await userEvent.selectOptions(dialog.getByLabelText("Printer"), "2");
      await waitFor(() => expect(checks()).toHaveLength(2));
      expect(dialog.queryByText(words)).toBeNull();

      await userEvent.selectOptions(dialog.getByLabelText("Printer"), "1");
      expect(await dialog.findByText(words)).toBeVisible();
      await userEvent.selectOptions(dialog.getByLabelText("Routing"), "least_busy");
      expect(dialog.queryByText(words)).toBeNull();
      expect(checks()).toHaveLength(2);
    });

    it("stays silent for a reader who may not compare them", async () => {
      const { checks, dialog } = await openEdit(makeJob({ routing_strategy: "manual" }), () =>
        json({ detail: "permission_denied" }, 403),
      );

      await waitFor(() => expect(checks()).toHaveLength(1));
      expect(dialog.queryByText(words)).toBeNull();
      expect(dialog.queryByRole("alert")).toBeNull();
      expect(dialog.getByRole("button", { name: "Save job" })).toBeEnabled();
    });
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
        "GET /api/v1/fleet/failed-destination": json(null),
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
