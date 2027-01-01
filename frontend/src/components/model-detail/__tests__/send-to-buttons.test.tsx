/*
 * Sending a model to a printer, with every warning that stands between the user
 * and a wasted spool.
 *
 * The material check has three answers and this component has to show all three
 * differently. A *proven* mismatch is confirmed explicitly and the override is
 * recorded, because somebody chose to print PETG on a PLA-loaded machine and that
 * decision needs an author. A spool with no tracked remaining weight is
 * *unknown*, not sufficient — assuming it has enough is how a print fails at 90%.
 * And a compatible spool goes through silently.
 *
 * The batch path is separate because it is atomic: asking for four copies must
 * create one batch, not four independent jobs. Four jobs cannot be cancelled as a
 * unit, which is the whole reason a user asked for a batch.
 */

import "@testing-library/jest-dom/vitest";
import type { ComponentProps } from "react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { TestRouter } from "@/test-support/router";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { SendToButtons, type SendToCommands } from "@/components/model-detail/send-to-buttons";
import { localMinute, startTime } from "@/features/printers/start-schedule";
import { clearLogin } from "@/lib/auth-store";
import { ApiError } from "@/lib/errors";
import { storeLogin } from "@/lib/auth";
import { aMaterialSlot, aRevision, aPrinter, aMetadata, aSpool } from "@/test-support/factories";
import { aFleetRow, aFleetSummary } from "@/test-support/fleet-summary";
import { AuthContext, type AuthState } from "@/lib/auth-context";
import type { FailedDestination } from "@/lib/api/fleet";
import { queryKeys } from "@/lib/query-client";
import type {
  CompatibilityRead,
  MaterialSlotRead,
  MetadataRead,
  PrintBatchRead,
  PrintJobRead,
  PrinterMaterialStateRead,
  SpoolmanStatus,
  SpoolRead,
} from "@/types";

const checkFleetCompatibility = vi.fn<SendToCommands["checkFleetCompatibility"]>();
const createFleetBatch = vi.fn<SendToCommands["createFleetBatch"]>();
const requestId = expect.stringMatching(/^[0-9a-f]{32}$/);
const enqueueFleetJob = vi.fn<SendToCommands["enqueueFleetJob"]>();
const sendToPrinter = vi.fn<SendToCommands["sendToPrinter"]>();
const getFailedDestination = vi.fn<SendToCommands["getFailedDestination"]>();
const commands: SendToCommands = {
  checkFleetCompatibility,
  createFleetBatch,
  enqueueFleetJob,
  sendToPrinter,
  getFailedDestination,
};

const printer = aPrinter({
  id: 7,
  name: "Farm printer",
  moonraker_url: "http://farm",
  last_seen_at: null,
});

const adminUser = { id: 1, username: "admin", email: null, is_superuser: true };

// The panel reads the session through the real context; nothing in these cases
// signs in or out, so the auth commands are inert.
const adminAuth: AuthState = {
  user: adminUser,
  loading: false,
  verified: true,
  login: async () => {},
  establishVerifiedSession: () => {},
  logout: async () => {},
  refresh: async () => {},
};

const queuedJob: PrintJobRead = {
  id: 1,
  printer_id: 7,
  file_id: 42,
  model_id: 1,
  display_name: "cube.gcode",
  model_name: null,
  remote_filename: "cube.gcode",
  state: "queued",
  is_print: false,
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
};

const queuedBatch: PrintBatchRead = {
  id: 1,
  file_id: 42,
  model_id: 1,
  quantity: 1,
  routing_strategy: "least_busy",
  priority: "normal",
  target_group: null,
  compatibility_policy: "safe",
  requested_by: null,
  created_at: "2026-07-15T00:00:00Z",
  updated_at: "2026-07-15T00:00:00Z",
  jobs: [],
};

const NO_SLICER_METADATA: MetadataRead = {
  slicer_name: null,
  slicer_version: null,
  printer_model: null,
  nozzle_diameter_mm: null,
  layer_height_mm: null,
  first_layer_height_mm: null,
  infill_percent: null,
  wall_loops: null,
  top_shell_layers: null,
  bottom_shell_layers: null,
  support_material: null,
  nozzle_temperature_c: null,
  bed_temperature_c: null,
  layer_count: null,
  exposure_time_s: null,
  resin_volume_ml: null,
  estimated_time_s: null,
  filament_weight_g: null,
  filament_length_mm: null,
  filament_cost: null,
  material_type: null,
  material_brand: null,
  bbox_x_mm: null,
  bbox_y_mm: null,
  bbox_z_mm: null,
  volume_mm3: null,
  volume_measurement: {
    state: "legacy_unassessed",
    unit: "mm3",
    method: null,
    value_mm3: null,
    cause: null,
  },
  triangle_count: null,
};

/** Slicer metadata whose only interesting fact is the filament estimate. */
function weighing(grams: number): MetadataRead {
  return { ...NO_SLICER_METADATA, filament_weight_g: grams };
}

function spoolmanStatus(enabled: boolean): SpoolmanStatus {
  return {
    edit_epoch: "a".repeat(32),
    edit_version: 1,
    enabled,
    base_url: null,
    has_api_key: false,
    write_enabled: false,
    write_force: false,
    connected: enabled,
    version: null,
    error: null,
    http_status: null,
    native_hook_detected: false,
  };
}

interface PanelOptions {
  preselectFileId?: number;
  preselectPlate?: number;
  onDelivered?: (fileId: number, message: string) => void;
  onOpenChange?: (open: boolean) => void;
  onJobs?: (jobIds: number[]) => void;
  initialDeliveryMode?: "send" | "queue";
  initialCopies?: number;
  open?: boolean;
  preselectPrinterId?: number;
  /** Slicer metadata on the single G-code revision the panel offers. */
  metadata?: MetadataRead | null;
  spools?: SpoolRead[];
  /** Spoolman is on but its spool list is read over the (stubbed) network. */
  readSpools?: boolean;
  queryRetry?: number;
  printerFilesUnavailable?: ComponentProps<typeof SendToButtons>["printerFilesUnavailable"];
  filename?: string;
  plates?: number[];
  files?: ComponentProps<typeof SendToButtons>["gcodeFiles"];
  printers?: ReturnType<typeof aPrinter>[];
  /** Recorded printer slots, seeded before the panel can preselect a printer. */
  materialStates?: PrinterMaterialStateRead[];
  lastFailure?: FailedDestination;
}

// The shared reads (printers, Spoolman) go through the real query hooks against
// a cache seeded with fresh data, so nothing refetches and the panel sees the
// same shapes the API returns.
function renderPanel({
  preselectPlate,
  preselectFileId = preselectPlate === undefined ? undefined : 42,
  onDelivered,
  onOpenChange,
  onJobs,
  metadata = null,
  spools,
  readSpools = false,
  queryRetry,
  printerFilesUnavailable,
  filename = "cube.gcode",
  plates,
  files,
  printers = [printer],
  initialDeliveryMode = "send",
  initialCopies,
  open,
  preselectPrinterId,
  materialStates = [],
  lastFailure,
}: PanelOptions = {}) {
  const client = new QueryClient({
    defaultOptions: {
      queries: { retry: queryRetry ?? false, staleTime: Number.POSITIVE_INFINITY },
    },
  });
  if (plates !== undefined) client.setQueryData(["gcode-plates", 42], { plates });
  client.setQueryData(queryKeys.printers, printers);
  client.setQueryData(
    queryKeys.fleetSummary,
    aFleetSummary(printers.map((item) => aFleetRow(item))),
  );
  for (const state of materialStates) {
    client.setQueryData(["printers", state.printer_id, "material-state"], state);
  }
  client.setQueryData(queryKeys.spoolmanStatus, spoolmanStatus(readSpools || spools !== undefined));
  if (!readSpools) client.setQueryData(queryKeys.spools, spools ?? []);

  if (lastFailure) getFailedDestination.mockResolvedValue(lastFailure);
  const panel = (
    currentOpen: boolean | undefined,
    currentFileId: number | undefined,
    currentFiles = files,
    currentPrinterId = preselectPrinterId,
  ) => (
    <TestRouter>
      <QueryClientProvider client={client}>
        <AuthContext.Provider value={adminAuth}>
          <SendToButtons
            commands={commands}
            onDelivered={onDelivered}
            onOpenChange={onOpenChange}
            onJobs={onJobs}
            initialCopies={initialCopies}
            preselectFileId={currentFileId}
            preselectPlate={preselectPlate}
            initialDeliveryMode={initialDeliveryMode}
            open={currentOpen}
            preselectPrinterId={currentPrinterId}
            compact={open !== undefined}
            gcodeFiles={
              currentFiles ?? [
                {
                  id: 42,
                  original_filename: filename,
                  version: 1,
                  gcode_revision_number: 1,
                  revision_label: null,
                  revision_status: "needs_test",
                  is_recommended: true,
                  metadata,
                },
              ]
            }
            printerFiles={[]}
            printerFilesUnavailable={printerFilesUnavailable}
          />
        </AuthContext.Provider>
      </QueryClientProvider>
    </TestRouter>
  );
  const rendered = render(panel(open, preselectFileId));
  return {
    ...rendered,
    client,
    refreshFiles: (
      next: NonNullable<PanelOptions["files"]>,
      intent: number | null = preselectFileId ?? null,
    ) => rendered.rerender(panel(open, intent ?? undefined, next)),
    refreshPrinter: (id: number) => rendered.rerender(panel(open, preselectFileId, files, id)),
    setOpen: (next: boolean, fileId = preselectFileId) => rendered.rerender(panel(next, fileId)),
  };
}

beforeEach(() => {
  // `useRequireAuth` gates the send buttons on a stored session.
  storeLogin("", adminUser, { silent: true });
  sendToPrinter.mockReset();
  getFailedDestination.mockReset();
  getFailedDestination.mockResolvedValue(null);
  enqueueFleetJob.mockReset();
  enqueueFleetJob.mockResolvedValue(queuedJob);
  createFleetBatch.mockReset();
  createFleetBatch.mockResolvedValue(queuedBatch);
  checkFleetCompatibility.mockReset();
  checkFleetCompatibility.mockImplementation(async (file_id, ids) => ({
    file_id,
    requirements: [],
    nozzle_diameter_mm: null,
    printers: ids.map((printer_id) => ({
      printer_id,
      verdict: "unknown",
      reasons: [],
      missing_materials: [],
      color_advisories: [],
    })),
  }));
});

async function chooseGroup(name: string) {
  await userEvent.click(screen.getByRole("radio", { name: "Group" }));
  await userEvent.click(screen.getByRole("button", { name: "Target group" }));
  await userEvent.click(await screen.findByRole("option", { name }));
}

describe("Printer status summary", () => {
  it("summarizes unavailable printers without listing machine names", () => {
    renderPanel({
      open: false,
      printers: [
        aPrinter({ id: 91, name: "Workshop offline", status: "offline" }),
        aPrinter({ id: 92, name: "Workshop error", status: "error" }),
        aPrinter({ id: 93, name: "Workshop ready", status: "ready" }),
        aPrinter({ id: 94, name: "Workshop paused", status: "paused" }),
      ],
    });

    expect(screen.getByText("1 ready")).toBeVisible();
    expect(screen.getByText("1 in use")).toBeVisible();
    expect(screen.getByText("2 unavailable")).toBeVisible();
    expect(screen.queryByText("Workshop offline")).not.toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Manage printers" })).toHaveAttribute(
      "href",
      "/printers",
    );
  });
});

describe("SendToQueue", () => {
  it("preserves the inspector's explicit printer through confirmation", async () => {
    const chosen = aPrinter({ id: 9, name: "Chosen printer" });
    sendToPrinter.mockResolvedValue(queuedJob);
    renderPanel({ open: true, preselectPrinterId: 9, printers: [printer, chosen] });
    await userEvent.click(await screen.findByRole("button", { name: /^Destination$/ }));
    expect(await screen.findByRole("option", { name: /^Chosen printer/ })).toHaveAttribute(
      "aria-selected",
      "true",
    );
    expect(screen.getByRole("option", { name: /^Farm printer/ })).toHaveAttribute(
      "aria-selected",
      "false",
    );
    await userEvent.click(screen.getByRole("button", { name: "Done" }));
    expect(sendToPrinter).not.toHaveBeenCalled();
    await userEvent.click(screen.getByRole("button", { name: "Send to printer" }));
    await waitFor(() =>
      expect(sendToPrinter).toHaveBeenCalledWith(
        9,
        expect.objectContaining({ file_id: 42, start_print: false }),
      ),
    );
    expect(sendToPrinter).toHaveBeenCalledOnce();
  });

  it("does not replace an explicitly denied printer with a default target", async () => {
    const denied = aPrinter({
      id: 9,
      name: "Denied printer",
      access: { ...printer.access, can_print: false },
    });
    renderPanel({ open: true, preselectPrinterId: 9, printers: [printer, denied] });
    await userEvent.click(await screen.findByRole("button", { name: /^Destination$/ }));
    expect(await screen.findByRole("option", { name: /^Farm printer/ })).toHaveAttribute(
      "aria-selected",
      "false",
    );
    expect(screen.getByRole("option", { name: /^Denied printer/ })).toHaveAttribute(
      "aria-disabled",
      "true",
    );
    await userEvent.click(screen.getByRole("button", { name: "Done" }));
    expect(screen.getByRole("button", { name: "Send to printer" })).toBeDisabled();
    expect(sendToPrinter).not.toHaveBeenCalled();
  });

  describe("after the last print of the file failed", () => {
    const failedOn = aPrinter({ id: 7, name: "Neptune 4", start_block: "bambu_model_unknown" });
    const other = aPrinter({ id: 8, name: "Neptune 4 Plus" });
    const failure = { printer: { id: 7, name: "Neptune 4" } };

    it.each(["send", "queue"] as const)(
      "starts a %s on the printer where it failed",
      async (initialDeliveryMode) => {
        renderPanel({
          open: true,
          printers: [other, failedOn],
          lastFailure: failure,
          initialDeliveryMode,
        });

        expect(
          await screen.findByText("The last print of this file failed on Neptune 4."),
        ).toBeVisible();
        expect(
          screen.getByRole("button", {
            name: initialDeliveryMode === "send" ? /^Destination$/ : "Printer",
          }),
        ).toHaveTextContent(/Neptune 4(?! Plus)/);
      },
    );

    it("selects nothing when that printer cannot take the file", async () => {
      renderPanel({ open: true, printers: [other], lastFailure: failure });

      expect(await screen.findByRole("button", { name: "Send to printer" })).toBeDisabled();
    });

    it("sends to another printer only after a confirmation", async () => {
      sendToPrinter.mockResolvedValue(queuedJob);
      renderPanel({ open: true, printers: [other], lastFailure: failure });
      await userEvent.click(await screen.findByRole("button", { name: /^Destination$/ }));
      await userEvent.click(await screen.findByRole("option", { name: /^Neptune 4 Plus/ }));
      await userEvent.click(screen.getByRole("button", { name: "Done" }));
      await userEvent.click(screen.getByRole("button", { name: "Send to printer" }));

      const review = within(await screen.findByRole("dialog", { name: "Use another printer?" }));
      expect(sendToPrinter).not.toHaveBeenCalled();
      await userEvent.click(review.getByRole("button", { name: "Use this printer" }));

      await waitFor(() => expect(sendToPrinter).toHaveBeenCalledOnce());
      expect(sendToPrinter).toHaveBeenCalledWith(8, expect.anything());
    });
  });

  it("retires send preflight with its session", async () => {
    const pending =
      Promise.withResolvers<Awaited<ReturnType<SendToCommands["checkFleetCompatibility"]>>>();
    checkFleetCompatibility.mockReturnValue(pending.promise);
    const deliveries: number[] = [];
    sendToPrinter.mockImplementation(async (id) => {
      deliveries.push(id);
      return queuedJob;
    });
    renderPanel();
    await userEvent.click(screen.getByRole("button", { name: "Send to printer" }));
    await userEvent.click(screen.getAllByRole("button", { name: "Send to printer" }).at(-1)!);
    await act(async () => clearLogin());
    await act(async () =>
      pending.resolve({ file_id: 42, requirements: [], nozzle_diameter_mm: null, printers: [] }),
    );
    expect(deliveries).toEqual([]);
  });
  it("discards a bound mismatch review from a closed draft", async () => {
    const pending =
      Promise.withResolvers<Awaited<ReturnType<SendToCommands["checkFleetCompatibility"]>>>();
    checkFleetCompatibility.mockReturnValue(pending.promise);
    const panel = renderPanel({
      open: true,
      initialDeliveryMode: "queue",
      spools: [aSpool({ selection_target: `spoolman-target-e${"a".repeat(32)}-v2` })],
    });
    await pickSpool(/PLA Red/);
    await userEvent.click(screen.getByRole("button", { name: "Add to queue" }));
    expect(checkFleetCompatibility).toHaveBeenCalledWith(42, [7]);
    panel.setOpen(false);
    panel.setOpen(true);
    await act(async () =>
      pending.resolve({
        file_id: 42,
        requirements: [],
        nozzle_diameter_mm: null,
        printers: [
          {
            printer_id: 7,
            verdict: "mismatch",
            reasons: ["nozzle_diameter_mismatch"],
            missing_materials: [],
            color_advisories: [],
            compatibility_confirmation: "a".repeat(64),
          },
        ],
      }),
    );
    expect(screen.queryByRole("button", { name: "Print anyway" })).not.toBeInTheDocument();
    expect(enqueueFleetJob).not.toHaveBeenCalled();
  });

  describe("a failure that changes while the dialog is open", () => {
    const failed = { printer: { id: 7, name: "Neptune 4" } };
    const farm = [printer, aPrinter({ id: 8, name: "Neptune 4 Plus" })];
    const open = async () => {
      renderPanel({ open: true, printers: farm });
      const send = await screen.findByRole("button", { name: "Send to printer" });
      await waitFor(() => expect(send).toBeEnabled());
      return send;
    };

    it("is shown instead of sending", async () => {
      const send = await open();
      getFailedDestination.mockResolvedValue({ printer: { id: 8, name: "Neptune 4 Plus" } });
      await userEvent.click(send);

      expect(
        await screen.findByText("The last print of this file failed on Neptune 4 Plus."),
      ).toBeVisible();
      expect(sendToPrinter).not.toHaveBeenCalled();
    });

    it("holds the file while it cannot be read again", async () => {
      const send = await open();
      getFailedDestination.mockRejectedValue(new ApiError(503, "unavailable", ""));
      await userEvent.click(send);

      expect(await screen.findByRole("alert")).toHaveTextContent(
        "Couldn't check where this file last failed.",
      );
      expect(send).toBeDisabled();
      expect(sendToPrinter).not.toHaveBeenCalled();
    });

    it("asks without naming a printer the reader may not see", async () => {
      renderPanel({ open: true, printers: farm, lastFailure: { printer: null } });
      await screen.findByText("The last print of this file failed on a printer you can't use now.");
      expect(screen.getByRole("button", { name: "Send to printer" })).toBeDisabled();
      await userEvent.click(screen.getByRole("button", { name: /^Destination$/ }));
      await userEvent.click(await screen.findByRole("option", { name: /^Neptune 4 Plus/ }));
      await userEvent.click(screen.getByRole("button", { name: "Done" }));
      await userEvent.click(screen.getByRole("button", { name: "Send to printer" }));

      expect(await screen.findByRole("dialog", { name: "Use another printer?" })).toBeVisible();
      expect(sendToPrinter).not.toHaveBeenCalled();
    });

    it("does not ask on the printer that failed", async () => {
      sendToPrinter.mockResolvedValue(queuedJob);
      renderPanel({ open: true, printers: farm, lastFailure: failed });
      const send = screen.getByRole("button", { name: "Send to printer" });
      await waitFor(() => expect(send).toBeEnabled());
      await userEvent.click(send);

      await waitFor(() => expect(sendToPrinter).toHaveBeenCalledWith(7, expect.anything()));
    });
  });

  describe("a file sent without a start", () => {
    const line = "Start the print on the printer’s screen.";

    it("says where a Bambu print is started until a start is chosen", async () => {
      renderPanel({ open: true, printers: [{ ...printer, provider: "bambu_lan" }] });
      expect(await screen.findByText(line)).toBeVisible();

      await userEvent.click(screen.getByRole("checkbox", { name: "Start print immediately" }));

      expect(screen.queryByText(line)).not.toBeInTheDocument();
    });

    it("says nothing about the screen of another printer", () => {
      renderPanel({ open: true });
      expect(screen.queryByText(line)).not.toBeInTheDocument();
    });
  });

  describe("a printer with a print in the way", () => {
    const reason =
      "Printing or paused: Farm printer. Send without starting, or add the job to the queue to print it afterwards.";

    it.each(["printing", "paused"] as const)(
      "takes the file without a start while it is %s",
      async (status) => {
        renderPanel({ open: true, printers: [{ ...printer, status }] });

        expect(await screen.findByText(reason)).toBeVisible();
        expect(screen.getByRole("checkbox", { name: "Start print immediately" })).toBeDisabled();
        await userEvent.click(screen.getByRole("button", { name: "Send to printer" }));

        await waitFor(() => expect(sendToPrinter).toHaveBeenCalledTimes(1));
        expect(sendToPrinter.mock.calls[0]?.[1]).toMatchObject({ start_print: false });
      },
    );

    it("offers only the queue on a printer that takes no file while it prints", async () => {
      const bambu = { ...printer, provider: "bambu_lan" as const, status: "paused" as const };
      renderPanel({ open: true, printers: [bambu] });

      expect(
        (
          await screen.findAllByText(
            "Printing or paused: Farm printer. Add the job to the queue to print it afterwards.",
          )
        )[0],
      ).toBeVisible();
      expect(screen.queryByText(reason)).not.toBeInTheDocument();
      expect(screen.getByRole("button", { name: "Send to printer" })).toBeDisabled();
    });

    it("withdraws a start that was chosen before the print began", async () => {
      const panel = renderPanel({ open: true });
      const start = screen.getByRole("checkbox", { name: "Start print immediately" });
      await userEvent.click(start);
      expect(screen.getByRole("button", { name: "Send & start print" })).toBeEnabled();

      act(() => {
        panel.client.setQueryData(queryKeys.printers, [{ ...printer, status: "printing" }]);
      });

      await waitFor(() =>
        expect(screen.getByRole("button", { name: "Send & start print" })).toBeDisabled(),
      );
      expect(
        screen.getByRole("button", { name: "Send & start print" }),
      ).toHaveAccessibleDescription(reason);
      await userEvent.click(start);
      expect(start).not.toBeChecked();
      expect(screen.getByRole("button", { name: "Send to printer" })).toBeEnabled();
      expect(sendToPrinter).not.toHaveBeenCalled();
    });
  });

  describe("a mismatch known before the print is sent", () => {
    const words = /^The selected G-code material or nozzle does not match/;
    const spare = aPrinter({ id: 8, name: "Spare printer" });

    function mismatchOn(...mismatched: number[]) {
      checkFleetCompatibility.mockImplementation(async (file_id, ids) => ({
        file_id,
        requirements: [],
        nozzle_diameter_mm: null,
        printers: ids.map((printer_id) => ({
          printer_id,
          verdict: mismatched.includes(printer_id) ? "mismatch" : "compatible",
          reasons: mismatched.includes(printer_id) ? ["material_type_mismatch"] : [],
          missing_materials: [],
          color_advisories: [],
          compatibility_confirmation: "a".repeat(64),
        })),
      }));
    }

    async function chooseDestination(name: RegExp) {
      await userEvent.click(screen.getByRole("button", { name: "Destination" }));
      await userEvent.click(await screen.findByRole("option", { name }));
      await userEvent.click(screen.getByRole("button", { name: "Done" }));
    }

    it("is told in the queue without queueing anything", async () => {
      mismatchOn(7);
      renderPanel({ open: true, initialDeliveryMode: "queue" });

      expect(await screen.findByText(words)).toBeVisible();
      expect(checkFleetCompatibility.mock.calls).toEqual([[42, [7]]]);
      expect(screen.getByRole("button", { name: "Add to queue" })).toBeEnabled();
      expect(enqueueFleetJob).not.toHaveBeenCalled();
    });

    it("shares its read with the filaments of the file", async () => {
      mismatchOn(7);
      renderPanel({
        open: true,
        initialDeliveryMode: "queue",
        onDelivered: vi.fn<NonNullable<PanelOptions["onDelivered"]>>(),
      });

      expect(await screen.findByText(words)).toBeVisible();
      expect(checkFleetCompatibility).toHaveBeenCalledOnce();
    });

    it("is still reviewed at the command", async () => {
      mismatchOn(7);
      renderPanel({ open: true, initialDeliveryMode: "queue" });
      await screen.findByText(words);

      await userEvent.click(screen.getByRole("button", { name: "Add to queue" }));

      expect(
        await screen.findByRole("dialog", { name: "Print with a known material mismatch?" }),
      ).toBeVisible();
      expect(checkFleetCompatibility).toHaveBeenCalledTimes(2);
      expect(enqueueFleetJob).not.toHaveBeenCalled();
    });

    it("reads the plate that will print", async () => {
      mismatchOn(7);
      renderPanel({
        open: true,
        initialDeliveryMode: "queue",
        filename: "cube.gcode.3mf",
        plates: [1, 2],
      });
      expect(checkFleetCompatibility).not.toHaveBeenCalled();

      await userEvent.click(screen.getByRole("radio", { name: /Plate 02/ }));

      expect(await screen.findByText(words)).toBeVisible();
      expect(checkFleetCompatibility.mock.calls).toEqual([[42, [7], 2]]);
    });

    it("goes with the printer it was about", async () => {
      mismatchOn(7);
      renderPanel({
        open: true,
        initialDeliveryMode: "queue",
        preselectPrinterId: 7,
        printers: [printer, spare],
      });
      await screen.findByText(words);

      await userEvent.click(screen.getByRole("button", { name: "Printer" }));
      await userEvent.click(await screen.findByRole("option", { name: /^Spare printer/ }));

      await waitFor(() => expect(checkFleetCompatibility).toHaveBeenLastCalledWith(42, [8]));
      expect(screen.queryByText(words)).toBeNull();
    });

    it("waits for a direct print to ask for the start", async () => {
      mismatchOn(7);
      renderPanel({ open: true });
      expect(checkFleetCompatibility).not.toHaveBeenCalled();

      await userEvent.click(screen.getByRole("checkbox", { name: "Start print immediately" }));

      expect(await screen.findByText(words)).toBeVisible();
      expect(sendToPrinter).not.toHaveBeenCalled();
    });

    it("stands beside the one destination it is about", async () => {
      mismatchOn(8);
      renderPanel({ open: true, preselectPrinterId: 7, printers: [printer, spare] });
      await chooseDestination(/^Spare printer/);

      await userEvent.click(screen.getByRole("checkbox", { name: "Start print immediately" }));

      const told = await screen.findByText(words);
      expect(told.closest("li")).toHaveTextContent("Spare printer");
      expect(screen.getAllByText(words)).toHaveLength(1);
    });

    it.each([
      ["the reader may not compare them", () => mismatchOnDenied()],
      ["the printer fits", () => mismatchOn()],
    ])("says nothing when %s", async (_case, answer) => {
      answer();
      renderPanel({ open: true, initialDeliveryMode: "queue" });

      await waitFor(() => expect(checkFleetCompatibility).toHaveBeenCalledOnce());
      expect(screen.queryByText(words)).toBeNull();
      expect(screen.queryByRole("alert")).toBeNull();
      expect(screen.getByRole("button", { name: "Add to queue" })).toBeEnabled();
    });

    function mismatchOnDenied() {
      checkFleetCompatibility.mockRejectedValue(new ApiError(403, "permission_denied", ""));
    }

    it("is withdrawn once the reader may no longer compare them", async () => {
      mismatchOn(7);
      const { client } = renderPanel({ open: true, initialDeliveryMode: "queue" });
      await screen.findByText(words);

      mismatchOnDenied();
      await act(() => client.refetchQueries({ queryKey: ["fleet", "compatibility"] }));

      await waitFor(() => expect(screen.queryByText(words)).toBeNull());
    });

    it("reads nothing while the dialog is closed", () => {
      mismatchOn(7);
      renderPanel({ open: false, initialDeliveryMode: "queue" });

      expect(checkFleetCompatibility).not.toHaveBeenCalled();
    });

    it("goes when the queue may choose any printer of a group", async () => {
      mismatchOn(7);
      renderPanel({
        open: true,
        initialDeliveryMode: "queue",
        printers: [{ ...printer, group: "Rack" }],
      });
      await screen.findByText(words);

      await chooseGroup("Rack");

      expect(screen.queryByText(words)).toBeNull();
    });
  });

  it("discards a bound mismatch review after the destination loses print access", async () => {
    const pending =
      Promise.withResolvers<Awaited<ReturnType<SendToCommands["checkFleetCompatibility"]>>>();
    checkFleetCompatibility.mockReturnValue(pending.promise);
    const panel = renderPanel({
      open: true,
      spools: [aSpool({ selection_target: `spoolman-target-e${"a".repeat(32)}-v2` })],
    });
    await pickSpool(/PLA Red/);
    await userEvent.click(screen.getByRole("checkbox", { name: "Start print immediately" }));
    await userEvent.click(screen.getByRole("button", { name: "Send & start print" }));
    expect(checkFleetCompatibility).toHaveBeenCalledWith(42, [7]);
    await act(async () => {
      panel.client.setQueryData(queryKeys.printers, [
        { ...printer, access: { ...printer.access, can_print: false } },
      ]);
      pending.resolve({
        file_id: 42,
        requirements: [],
        nozzle_diameter_mm: null,
        printers: [
          {
            printer_id: 7,
            verdict: "mismatch",
            reasons: ["nozzle_diameter_mismatch"],
            missing_materials: [],
            color_advisories: [],
            compatibility_confirmation: "a".repeat(64),
          },
        ],
      });
    });
    expect(screen.queryByRole("button", { name: "Print anyway" })).not.toBeInTheDocument();
    expect(sendToPrinter).not.toHaveBeenCalled();
  });

  it("retires printer failure feedback with its session", async () => {
    const pending = Promise.withResolvers<PrintJobRead>();
    sendToPrinter.mockReturnValue(pending.promise);
    renderPanel();
    await userEvent.click(screen.getByRole("button", { name: "Send to printer" }));
    await userEvent.click(screen.getAllByRole("button", { name: "Send to printer" }).at(-1)!);
    await act(async () => clearLogin());
    await act(async () => pending.reject(new ApiError(502, "printer_unreachable", "")));
    expect(screen.queryByText(/Farm printer: /)).not.toBeInTheDocument();
  });
  it("uses provider format capabilities for BGCODE actions", async () => {
    const textOnly = aPrinter({
      id: 8,
      name: "Text-only printer",
      capabilities: {
        ...printer.capabilities,
        accepted_print_formats: ["gcode_text"],
      },
    });
    const prusa = aPrinter({
      id: 9,
      name: "Core One",
      provider: "prusalink",
      capabilities: {
        ...printer.capabilities,
        accepted_print_formats: ["gcode_text", "bgcode_binary"],
      },
    });
    renderPanel({ filename: "plate.bgcode", printers: [textOnly, prusa] });

    await userEvent.click(screen.getByRole("button", { name: "Send to printer" }));

    await userEvent.click(screen.getByRole("button", { name: /^Destination$/ }));
    expect(
      await screen.findByRole("option", { name: /Text-only printer.*Format unsupported/ }),
    ).toHaveAttribute("aria-disabled", "true");
    expect(screen.getByRole("option", { name: /^Core One/ })).not.toHaveAttribute("aria-disabled");
  });

  it("refreshes fleet projections after a queue command", async () => {
    const app = renderPanel();
    app.client.setQueryData(queryKeys.fleetQueue, []);
    const user = userEvent.setup();
    await user.click(screen.getByRole("button", { name: /Send to printer/ }));
    await user.click(screen.getByRole("radio", { name: "Add to queue" }));
    await user.click(screen.getAllByRole("button", { name: "Add to queue" }).at(-1)!);
    await waitFor(() =>
      expect(app.client.getQueryState(queryKeys.fleetQueue)?.isInvalidated).toBe(true),
    );
    expect(app.client.getQueryState(queryKeys.fleetSummary)?.isInvalidated).toBe(true);
  });
  it("explains a queue the server refused with its code", async () => {
    enqueueFleetJob.mockRejectedValue(new ApiError(409, "fleet_queue_closed", ""));
    renderPanel();

    await userEvent.click(screen.getByRole("button", { name: "Send to printer" }));
    await userEvent.click(screen.getByRole("radio", { name: "Add to queue" }));
    await userEvent.click(screen.getAllByRole("button", { name: "Add to queue" }).at(-1)!);

    expect(
      await screen.findByText(
        "This request could not be completed. Try again. Error: fleet_queue_closed",
      ),
    ).toBeInTheDocument();
  });
  it("lets the least busy printer of any group take the print", async () => {
    renderPanel();

    await userEvent.click(screen.getByRole("button", { name: "Send to printer" }));
    await userEvent.click(screen.getByRole("radio", { name: "Add to queue" }));
    await userEvent.click(screen.getByRole("radio", { name: "Group" }));
    await userEvent.click(screen.getAllByRole("button", { name: "Add to queue" }).at(-1)!);

    await waitFor(() =>
      expect(enqueueFleetJob).toHaveBeenCalledWith(
        expect.objectContaining({
          file_id: 42,
          strategy: "least_busy",
          printer_id: undefined,
          target_group: null,
        }),
        requestId,
      ),
    );
  });

  it("shows a spool list Spoolman could not answer as an error with Retry", async () => {
    const outage = {
      detail: { code: "spoolman_unavailable", reason: "http", http_status: 401 },
    };
    const fetch = vi
      .fn<typeof globalThis.fetch>()
      .mockResolvedValueOnce(
        new Response(JSON.stringify(outage), {
          status: 503,
          headers: { "content-type": "application/json" },
        }),
      )
      .mockResolvedValueOnce(
        new Response(JSON.stringify([{ id: 3, name: "Galaxy black", remaining_weight: 900 }]), {
          headers: { "content-type": "application/json" },
        }),
      );
    vi.stubGlobal("fetch", fetch);
    try {
      renderPanel({ readSpools: true });

      await userEvent.click(screen.getByRole("button", { name: "Send to printer" }));

      expect(await screen.findByText("Couldn't load Spoolman spools.")).toBeInTheDocument();
      expect(screen.getByText("Spoolman answered HTTP 401.")).toBeInTheDocument();
      await userEvent.click(screen.getByRole("button", { name: "Retry" }));
      await userEvent.click(await screen.findByRole("button", { name: "Spool" }));
      expect(await screen.findByRole("option", { name: /Galaxy black/ })).toBeInTheDocument();
      expect(screen.queryByText("Couldn't load Spoolman spools.")).toBeNull();
    } finally {
      vi.unstubAllGlobals();
    }
  });

  it("says when it could not check which files are already on the printers", async () => {
    const retry = vi.fn<() => void>();
    renderPanel({
      printerFilesUnavailable: {
        error: new Error('HTTP 500: {"detail": "boom"}'),
        retry,
        retrying: false,
      },
    });

    await userEvent.click(screen.getByRole("button", { name: "Send to printer" }));

    expect(
      await screen.findByText("Couldn't check which files are already on the printers."),
    ).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Retry" }));
    expect(retry).toHaveBeenCalledOnce();
  });

  async function pickSpool(
    name: RegExp,
    click: (element: HTMLElement) => boolean | Promise<void> = userEvent.click,
  ) {
    await click(screen.getByRole("button", { name: "Spool" }));
    await click(await screen.findByRole("option", { name }));
  }

  it("warns when the selected spool doesn't have enough filament left, but doesn't block sending", async () => {
    renderPanel({
      metadata: weighing(250),
      spools: [
        {
          id: 1,
          filament_id: null,
          name: "Almost empty",
          filament_name: null,
          vendor_name: null,
          material: null,
          color_hex: null,
          cost_per_kg: null,
          remaining_weight: 10,
          used_weight: null,
          archived: false,
          location: null,
        },
      ],
    });

    await userEvent.click(screen.getByRole("button", { name: "Send to printer" }));
    await pickSpool(/Almost empty/);

    expect(await screen.findByText(/needs ~250g.*10g left/)).toBeInTheDocument();
    expect(screen.getAllByRole("button", { name: "Send to printer" }).at(-1)).not.toBeDisabled();
  });

  it("warns when the spool has no tracked remaining weight instead of assuming it's plenty", async () => {
    renderPanel({
      metadata: weighing(250),
      spools: [
        {
          id: 1,
          filament_id: null,
          name: "Untracked",
          filament_name: null,
          vendor_name: null,
          material: null,
          color_hex: null,
          cost_per_kg: null,
          remaining_weight: null,
          used_weight: null,
          archived: false,
          location: null,
        },
      ],
    });

    await userEvent.click(screen.getByRole("button", { name: "Send to printer" }));
    await pickSpool(/Untracked/);

    expect(await screen.findByText(/no tracked remaining weight/)).toBeInTheDocument();
  });

  it("sends the exact spool found by ID among identical labels", async () => {
    const target = `spoolman-target-e${"a".repeat(32)}-v2`;
    const spool = aSpool({ id: 12, location: "Shelf A", selection_target: target });
    renderPanel({
      open: true,
      spools: [{ ...spool, id: 112, location: "Shelf B" }, spool],
    });
    const picker = screen.getByRole("button", { name: "Spool" });
    await userEvent.click(picker);
    await userEvent.type(screen.getByRole("combobox", { name: "Search" }), "#12");
    expect(screen.getAllByRole("option")).toHaveLength(1);
    await userEvent.keyboard("{Enter}");
    expect(picker).toHaveFocus();
    expect(await screen.findByText("Spoolman location: Shelf A")).toBeVisible();

    await userEvent.click(screen.getByRole("button", { name: "Send to printer" }));

    await waitFor(() =>
      expect(sendToPrinter).toHaveBeenCalledWith(
        7,
        expect.objectContaining({ spool_id: 12, spool_selection_target: target }),
      ),
    );
  });

  it("blocks a selected spool when its inventory target changes", async () => {
    const choice = aSpool({
      location: "Original shelf",
      selection_target: `spoolman-target-e${"a".repeat(32)}-v2`,
    });
    const { client } = renderPanel({ open: true, spools: [choice] });
    await pickSpool(/PLA Red/);

    act(() =>
      client.setQueryData(queryKeys.spools, [
        {
          ...choice,
          location: "Replacement shelf",
          selection_target: `spoolman-target-e${"b".repeat(32)}-v3`,
        },
      ]),
    );

    expect(await screen.findByText(/The selection for PLA Red is no longer current/)).toBeVisible();
    expect(screen.queryByText("Spoolman location: Original shelf")).toBeNull();
    expect(screen.queryByText("Spoolman location: Replacement shelf")).toBeNull();
    expect(screen.getByRole("button", { name: "Send to printer" })).toBeDisabled();
    expect(sendToPrinter).not.toHaveBeenCalled();
  });

  it("shows the second copy shortage for the verified queue draft", async () => {
    const target = `spoolman-target-e${"a".repeat(32)}-v2`;
    const fetchPreview = vi.fn<typeof fetch>(
      async () =>
        new Response(
          JSON.stringify({
            state: "shortage",
            reason: "insufficient_stock",
            file_id: 42,
            plate_index: null,
            printer_id: 7,
            quantity: 2,
            first_short_copy: 2,
            observation: {
              state: "fresh",
              observed_at: "2026-12-12T00:00:00Z",
              fresh_until: new Date(Date.now() + 60_000).toISOString(),
            },
            rolls: [
              {
                stock: {
                  spool_id: 12,
                  name: "PLA Red",
                  filament_id: 1,
                  material: "PLA",
                  color_hex: null,
                  location: null,
                  observed_g: "100",
                  pending_g: "60",
                  margin_g: "0",
                  free_g: "40",
                },
                tool_indexes: [],
                demand_g: "60",
                shortage_g: "20",
                replacements: [],
              },
            ],
          }),
          { headers: { "content-type": "application/json" } },
        ),
    );
    vi.stubGlobal("fetch", fetchPreview);
    try {
      renderPanel({
        open: true,
        initialDeliveryMode: "queue",
        spools: [aSpool({ selection_target: target })],
      });
      await pickSpool(/PLA Red/, fireEvent.click);
      fireEvent.click(screen.getByRole("button", { name: "More copies" }));

      await waitFor(() => {
        const request = fetchPreview.mock.calls.find(
          ([url, init]) =>
            String(url).endsWith("/spoolman/reservations/preview") &&
            init?.method === "POST" &&
            JSON.parse(String(init.body)).quantity === 2,
        );
        expect(request).toBeDefined();
        expect(JSON.parse(String(request?.[1]?.body))).toMatchObject({
          mode: "queue",
          file_id: 42,
          printer_id: 7,
          strategy: "manual",
          quantity: 2,
          spool_id: 12,
          spool_selection_target: target,
        });
      });
      expect(await screen.findByText(/Copy 2.*Farm printer.*20 g short/i)).toBeVisible();
      expect(screen.getByText("100 g")).toBeVisible();
      expect(screen.getByText("40 g")).toBeVisible();
      expect(createFleetBatch).not.toHaveBeenCalled();
    } finally {
      vi.unstubAllGlobals();
    }
  });

  it("uses the existing picker to confirm a compatible replacement", async () => {
    const target = `spoolman-target-e${"a".repeat(32)}-v2`;
    const fetchPreview = vi.fn<typeof fetch>(async (url, init) => {
      if (!String(url).endsWith("/reservations/preview")) throw new Error("Unexpected request");
      const { spool_id } = JSON.parse(String(init?.body));
      return new Response(
        JSON.stringify({
          state: spool_id === 12 ? "shortage" : "fits",
          reason: spool_id === 12 ? "insufficient_stock" : null,
          file_id: 42,
          plate_index: null,
          printer_id: 7,
          quantity: 1,
          first_short_copy: null,
          observation: { state: "fresh", observed_at: null, fresh_until: null },
          rolls: [
            {
              stock: {
                spool_id,
                name: null,
                filament_id: 4,
                material: "PLA",
                color_hex: null,
                location: null,
                observed_g: "100",
                pending_g: "60",
                margin_g: "0",
                free_g: "40",
              },
              tool_indexes: [],
              demand_g: "60",
              shortage_g: spool_id === 12 ? "20" : null,
              replacements:
                spool_id === 12
                  ? [
                      {
                        spool_id: 15,
                        spool_filament_id: 4,
                        spool_selection_target: target,
                        name: "PLA Blue",
                        material: "PLA",
                        color_hex: null,
                        location: "Shelf B",
                        free_g: "90",
                        loading: { printer_id: 7, slot_key: "external", tool_indexes: [] },
                      },
                    ]
                  : [],
            },
          ],
        }),
        { headers: { "content-type": "application/json" } },
      );
    });
    vi.stubGlobal("fetch", fetchPreview);
    try {
      renderPanel({
        open: true,
        initialDeliveryMode: "queue",
        spools: [
          aSpool({ selection_target: target }),
          aSpool({ id: 15, filament_name: "PLA Blue", selection_target: target }),
        ],
      });
      await pickSpool(/PLA Red/, fireEvent.click);
      expect(await screen.findByText(/#15.*PLA Blue.*Shelf B/)).toBeVisible();
      expect(
        screen.getByText(/Load the replacement on Farm printer.*External spool/),
      ).toBeVisible();

      expect(screen.getByRole("button", { name: "Spool" })).toHaveTextContent("PLA Red");
      await pickSpool(/PLA Blue/, fireEvent.click);
      await waitFor(() => {
        const preview = fetchPreview.mock.calls
          .filter(([url]) => String(url).endsWith("/reservations/preview"))
          .at(-1);
        expect(JSON.parse(String(preview?.[1]?.body))).toMatchObject({
          spool_id: 15,
          spool_selection_target: target,
        });
      });
      expect(screen.getByRole("button", { name: "Spool" })).toHaveTextContent("PLA Blue");
      expect(enqueueFleetJob).not.toHaveBeenCalled();
      expect(sendToPrinter).not.toHaveBeenCalled();
    } finally {
      vi.unstubAllGlobals();
    }
  });

  it.each([
    "stock_shortage",
    "printer_not_ready",
    "printer_busy",
    "bed_release_required",
    "printer_did_not_answer",
    "printer_file_not_visible",
    "printer_file_list_too_large",
    "dispatch_interrupted_before_start",
    "feed_spool_mapping_conflict",
  ])("keeps a %s refusal as the only retry after a partial verified start", async (refusal) => {
    const target = `spoolman-target-e${"a".repeat(32)}-v2`;
    const destinations = [
      printer,
      aPrinter({ id: 9, name: "Spare printer" }),
      aPrinter({ id: 10, name: "Third printer" }),
    ];
    renderPanel({
      open: true,
      printers: destinations,
      spools: [aSpool({ selection_target: target })],
    });
    sendToPrinter.mockImplementation(async (id) => {
      if (id === 9) throw new ApiError(409, refusal, "");
      if (id === 10) throw new ApiError(502, "dispatch_outcome_unknown", "");
      return queuedJob;
    });
    vi.stubGlobal(
      "fetch",
      vi.fn<typeof fetch>(
        async (url) =>
          new Response(
            JSON.stringify(
              String(url).endsWith("/api/v1/printers")
                ? destinations
                : {
                    state: "no_plan",
                    reason: null,
                    file_id: 42,
                    plate_index: null,
                    printer_id: 9,
                    quantity: 1,
                    first_short_copy: null,
                    observation: { state: "not_required", observed_at: null, fresh_until: null },
                    rolls: [],
                  },
            ),
            { headers: { "content-type": "application/json" } },
          ),
      ),
    );
    try {
      await waitFor(() =>
        expect(screen.getByRole("button", { name: "Destination" })).toHaveTextContent(
          "Farm printer",
        ),
      );
      fireEvent.click(screen.getByRole("button", { name: "Destination" }));
      fireEvent.click(await screen.findByRole("option", { name: /^Spare printer/ }));
      fireEvent.click(await screen.findByRole("option", { name: /^Third printer/ }));
      fireEvent.click(screen.getByRole("button", { name: "Done" }));
      await pickSpool(/PLA Red/, fireEvent.click);
      fireEvent.click(screen.getByRole("checkbox", { name: "Start print immediately" }));

      const button = screen.getByRole("button", { name: "Send & start print" });
      fireEvent.click(button);
      await waitFor(() => expect(button).toBeEnabled());
      expect(screen.getByRole("button", { name: "Destination" })).toHaveTextContent(
        "Spare printer",
      );
      expect(screen.getByRole("button", { name: "Destination" })).not.toHaveTextContent(
        /Farm printer|Third printer/,
      );
      expect(screen.getByRole("button", { name: "Spool" })).toHaveTextContent("PLA Red");
      expect(sendToPrinter).toHaveBeenCalledTimes(3);

      sendToPrinter.mockResolvedValue(queuedJob);
      fireEvent.click(button);
      await waitFor(() =>
        expect(sendToPrinter.mock.calls.map(([id]) => id)).toEqual([7, 9, 10, 9]),
      );
    } finally {
      vi.unstubAllGlobals();
    }
  });

  it("uses each direct recipient’s own reviewed mismatch proof", async () => {
    const destinations = [
      printer,
      aPrinter({ id: 8, name: "Second printer" }),
      aPrinter({ id: 9, name: "Spare printer" }),
    ];
    checkFleetCompatibility.mockImplementation(async (file_id, ids) => ({
      file_id,
      requirements: [],
      nozzle_diameter_mm: null,
      printers: ids.map((printer_id) => ({
        printer_id,
        verdict: printer_id === 9 ? "compatible" : "mismatch",
        reasons: printer_id === 9 ? [] : ["nozzle_diameter_mismatch"],
        missing_materials: [],
        color_advisories: [],
        compatibility_confirmation:
          printer_id === 9 ? null : (printer_id === 7 ? "a" : "b").repeat(64),
      })),
    }));
    renderPanel({
      open: true,
      printers: destinations,
      spools: [aSpool({ selection_target: `spoolman-target-e${"a".repeat(32)}-v2` })],
    });
    sendToPrinter.mockResolvedValue(queuedJob);
    await userEvent.click(screen.getByRole("button", { name: "Destination" }));
    await userEvent.click(await screen.findByRole("option", { name: /^Second printer/ }));
    await userEvent.click(await screen.findByRole("option", { name: /^Spare printer/ }));
    await userEvent.click(screen.getByRole("button", { name: "Done" }));
    await pickSpool(/PLA Red/);
    await userEvent.click(screen.getByRole("checkbox", { name: "Start print immediately" }));
    await userEvent.click(screen.getByRole("button", { name: "Send & start print" }));

    const review = await screen.findByRole("dialog", {
      name: "Print with a known material mismatch?",
    });
    expect(review).toHaveTextContent("Second printer · Nozzle");
    expect(sendToPrinter).not.toHaveBeenCalled();
    await userEvent.click(screen.getByRole("button", { name: "Print anyway" }));
    await waitFor(() => expect(sendToPrinter).toHaveBeenCalledTimes(3));
    expect(
      sendToPrinter.mock.calls.map(([id, payload]) => [
        id,
        payload.compatibility_policy,
        payload.compatibility_confirmation,
      ]),
    ).toEqual([
      [7, "allow_mismatch", "a".repeat(64)],
      [8, "allow_mismatch", "b".repeat(64)],
      [9, "safe", undefined],
    ]);
    expect(sendToPrinter.mock.calls[2][1]).not.toHaveProperty("compatibility_confirmation");
  });

  it.each([
    {
      code: "printer_not_ready",
      nextProof: "a",
      needsReview: false,
      advice: /the printer is not ready/i,
    },
    {
      code: "printer_not_ready",
      nextProof: "b",
      needsReview: true,
      advice: /the printer is not ready/i,
    },
    {
      code: "bed_release_required",
      nextProof: "a",
      needsReview: false,
      advice: /take the finished part off the bed/i,
    },
    {
      code: "material_mismatch_confirmation_required",
      nextProof: "b",
      needsReview: true,
      advice: /review the machine, material or nozzle mismatch/i,
    },
  ])(
    "rechecks the reviewed proof after $code with proof $nextProof",
    async ({ code, nextProof, needsReview, advice }) => {
      let proof = "a".repeat(64);
      checkFleetCompatibility.mockImplementation(async (file_id) => ({
        file_id,
        requirements: [],
        nozzle_diameter_mm: null,
        printers: [
          {
            printer_id: 7,
            verdict: "mismatch",
            reasons: ["nozzle_diameter_mismatch"],
            missing_materials: [],
            color_advisories: [],
            compatibility_confirmation: proof,
          },
        ],
      }));
      renderPanel({
        open: true,
        spools: [aSpool({ selection_target: `spoolman-target-e${"a".repeat(32)}-v2` })],
      });
      sendToPrinter.mockRejectedValueOnce(new ApiError(409, code, "")).mockResolvedValue(queuedJob);
      await pickSpool(/PLA Red/);
      await userEvent.click(screen.getByRole("checkbox", { name: "Start print immediately" }));
      const send = screen.getByRole("button", { name: "Send & start print" });
      await userEvent.click(send);
      await userEvent.click(await screen.findByRole("button", { name: "Print anyway" }));
      await waitFor(() => expect(sendToPrinter).toHaveBeenCalledTimes(1));

      expect(await screen.findByText(advice)).toBeVisible();
      expect(
        screen.queryByText(/check the printer and queue before sending to this destination/i),
      ).not.toBeInTheDocument();
      expect(screen.getByRole("button", { name: "Destination" })).toHaveTextContent("Farm printer");
      expect(screen.getByRole("button", { name: "Spool" })).toHaveTextContent("PLA Red");
      proof = nextProof.repeat(64);
      await waitFor(() => expect(send).toBeEnabled());
      await userEvent.click(send);
      let callsBeforeConfirmation: number | null = null;
      if (needsReview) {
        const confirm = await screen.findByRole("button", { name: "Print anyway" });
        callsBeforeConfirmation = sendToPrinter.mock.calls.length;
        await userEvent.click(confirm);
      }
      expect(callsBeforeConfirmation).toBe(needsReview ? 1 : null);
      await waitFor(() => expect(sendToPrinter).toHaveBeenCalledTimes(2));
      expect(sendToPrinter.mock.calls[1][1].compatibility_confirmation).toBe(proof);
    },
  );

  it.each([1, 2])("carries the same target when queueing %i copies", async (copies) => {
    const target = `spoolman-target-e${"a".repeat(32)}-v2`;
    renderPanel({
      open: true,
      initialDeliveryMode: "queue",
      spools: [aSpool({ selection_target: target })],
    });
    await pickSpool(/PLA Red/);
    if (copies === 2) await userEvent.click(screen.getByRole("button", { name: "More copies" }));

    await userEvent.click(screen.getByRole("button", { name: "Add to queue" }));

    const command = copies === 1 ? enqueueFleetJob : createFleetBatch;
    await waitFor(() =>
      expect(command).toHaveBeenCalledWith(
        expect.objectContaining({ spool_id: 12, spool_selection_target: target }),
        requestId,
      ),
    );
  });

  it("queues the copies it was opened with", async () => {
    const onJobs = vi.fn<(jobIds: number[]) => void>();
    createFleetBatch.mockResolvedValueOnce({
      ...queuedBatch,
      jobs: [queuedJob, { ...queuedJob, id: 2 }],
    });
    renderPanel({ open: true, initialDeliveryMode: "queue", initialCopies: 2, onJobs });
    await userEvent.click(screen.getByRole("button", { name: "Add to queue" }));
    await waitFor(() => expect(onJobs).toHaveBeenCalledExactlyOnceWith([1, 2]));
    expect(createFleetBatch).toHaveBeenCalledWith(
      expect.objectContaining({ quantity: 2 }),
      requestId,
    );
  });

  it("reports the job of a direct send", async () => {
    const onJobs = vi.fn<(jobIds: number[]) => void>();
    sendToPrinter.mockResolvedValue(queuedJob);
    renderPanel({ open: true, onJobs });
    await userEvent.click(screen.getByRole("button", { name: "Send to printer" }));
    await waitFor(() => expect(onJobs).toHaveBeenCalledExactlyOnceWith([1]));
  });

  it.each(["queue", "batch", "send"] as const)(
    "closes after a verified %s receipt without rereading the preview",
    async (mode) => {
      const onOpenChange = vi.fn<(open: boolean) => void>();
      const receipt = Promise.withResolvers<PrintJobRead>();
      if (mode === "queue") enqueueFleetJob.mockReturnValueOnce(receipt.promise);
      if (mode === "batch")
        createFleetBatch.mockReturnValueOnce(
          receipt.promise.then((job) => ({ ...queuedBatch, jobs: [job] })),
        );
      if (mode === "send") sendToPrinter.mockReturnValueOnce(receipt.promise);
      const fetchBoundary = observeSubmitPreviews();
      try {
        renderPanel({
          open: true,
          onOpenChange,
          initialDeliveryMode: mode === "send" ? "send" : "queue",
          spools: [aSpool({ selection_target: `spoolman-target-e${"a".repeat(32)}-v2` })],
        });
        if (mode !== "send")
          if (mode === "batch")
            await userEvent.click(screen.getByRole("button", { name: "More copies" }));
        if (mode === "send")
          await userEvent.click(screen.getByRole("checkbox", { name: "Start print immediately" }));
        await pickSpool(/PLA Red/);
        const previews = () =>
          fetchBoundary.mock.calls.filter(([url]) => String(url).endsWith("/reservations/preview"));
        await waitFor(() => expect(previews()).toHaveLength(1));

        const name = mode === "send" ? "Send & start print" : "Add to queue";
        await userEvent.click(screen.getByRole("button", { name }));
        const write =
          mode === "queue" ? enqueueFleetJob : mode === "batch" ? createFleetBatch : sendToPrinter;
        await waitFor(() => expect(write).toHaveBeenCalledOnce());
        await act(async () => receipt.resolve(queuedJob));
        expect(onOpenChange).toHaveBeenCalledExactlyOnceWith(false);
        expect(previews()).toHaveLength(1);
      } finally {
        vi.unstubAllGlobals();
      }
    },
  );

  function observeSubmitPreviews() {
    const fetchBoundary = vi.fn<typeof fetch>(async (url) => {
      if (String(url).endsWith("/api/v1/printers")) return Response.json([printer]);
      if (String(url).endsWith("/reservations/preview"))
        return Response.json({ state: "no_plan", observation: { state: "not_required" } });
      return Response.json({}, { status: 404 });
    });
    vi.stubGlobal("fetch", fetchBoundary);
    return fetchBoundary;
  }

  it.each(["reopened", "replacement"] as const)(
    "refreshes a %s draft after the old receipt",
    async (kind) => {
      const onOpenChange = vi.fn<(open: boolean) => void>();
      const onDelivered = vi.fn<(fileId: number, message: string) => void>();
      const receipt = Promise.withResolvers<PrintJobRead>();
      enqueueFleetJob.mockReturnValueOnce(receipt.promise);
      const fetchBoundary = observeSubmitPreviews();
      const previews = () =>
        fetchBoundary.mock.calls.filter(([url]) => String(url).endsWith("/reservations/preview"));
      try {
        const panel = renderPanel({
          open: true,
          onOpenChange,
          onDelivered,
          initialDeliveryMode: "queue",
          preselectPrinterId: printer.id,
          files: [aRevision({ id: 42, is_recommended: true }), aRevision({ id: 43 })],
          spools: [aSpool({ selection_target: `spoolman-target-e${"a".repeat(32)}-v2` })],
        });
        await userEvent.click(screen.getByRole("button", { name: "Printer" }));
        await userEvent.click(await screen.findByRole("option", { name: /^Farm printer/ }));
        await pickSpool(/PLA Red/);
        await waitFor(() => expect(previews()).toHaveLength(1));
        await userEvent.click(screen.getByRole("button", { name: "Add to queue" }));
        await waitFor(() => expect(enqueueFleetJob).toHaveBeenCalledOnce());

        if (kind === "reopened") {
          panel.setOpen(false);
          panel.setOpen(true);
        } else {
          panel.setOpen(true, 43);
        }
        await waitFor(() => expect(previews()).toHaveLength(2));
        await act(async () => receipt.resolve(queuedJob));
        expect(onOpenChange).not.toHaveBeenCalled();
        expect(onDelivered).not.toHaveBeenCalled();
        await waitFor(() => expect(previews()).toHaveLength(3));
        expect(JSON.parse(String(previews()[2]?.[1]?.body)).file_id).toBe(
          kind === "reopened" ? 42 : 43,
        );
      } finally {
        vi.unstubAllGlobals();
      }
    },
  );

  it.each(["send", "queue", "batch"] as const)(
    "holds the %s write when picker stock fails during compatibility",
    async (mode) => {
      const choice = aSpool({
        selection_target: `spoolman-target-e${"a".repeat(32)}-v2`,
      });
      const pending =
        Promise.withResolvers<Awaited<ReturnType<SendToCommands["checkFleetCompatibility"]>>>();
      sendToPrinter.mockResolvedValue(queuedJob);
      const { client } = renderPanel({
        open: true,
        initialDeliveryMode: mode === "send" ? "send" : "queue",
        spools: [choice],
        queryRetry: 1,
      });
      if (mode !== "send")
        if (mode === "batch")
          await userEvent.click(screen.getByRole("button", { name: "More copies" }));
      await pickSpool(/PLA Red/);
      const submit = screen.getByRole("button", {
        name: mode === "send" ? "Send to printer" : "Add to queue",
      });
      checkFleetCompatibility.mockClear();
      checkFleetCompatibility.mockReturnValueOnce(pending.promise);
      await userEvent.click(submit);
      expect(checkFleetCompatibility).toHaveBeenCalledOnce();

      vi.stubGlobal("fetch", () => Promise.resolve(new Response("{}", { status: 503 })));
      try {
        // Release preflight after the first failed read, inside the ordinary
        // query client's retry window.
        void client.refetchQueries({ queryKey: queryKeys.spools });
        await waitFor(() =>
          expect(client.getQueryState(queryKeys.spools)?.fetchFailureCount).toBe(1),
        );
        await act(async () =>
          pending.resolve({
            file_id: 42,
            requirements: [],
            nozzle_diameter_mm: null,
            printers: [],
          }),
        );
        expect(sendToPrinter).not.toHaveBeenCalled();
        expect(enqueueFleetJob).not.toHaveBeenCalled();
        expect(createFleetBatch).not.toHaveBeenCalled();
        expect(screen.getByRole("dialog")).toBeVisible();

        act(() => client.setQueryData(queryKeys.spools, [choice]));
        await waitFor(() => expect(submit).toBeEnabled());
        expect(screen.queryByText(/The selected spools need to be checked again/)).toBeNull();
        await userEvent.click(submit);
        const command =
          mode === "send" ? sendToPrinter : mode === "queue" ? enqueueFleetJob : createFleetBatch;
        await waitFor(() =>
          expect(command.mock.lastCall?.[mode === "send" ? 1 : 0]).toMatchObject({
            spool_id: choice.id,
            spool_selection_target: choice.selection_target,
          }),
        );
      } finally {
        vi.unstubAllGlobals();
      }
    },
  );

  it("omits a spool selection from an automatically routed batch", async () => {
    const target = `spoolman-target-e${"a".repeat(32)}-v2`;
    renderPanel({
      open: true,
      initialDeliveryMode: "queue",
      metadata: weighing(950),
      printers: [{ ...printer, group: "Workshop" }],
      spools: [aSpool({ selection_target: target })],
    });
    await pickSpool(/PLA Red/);
    await chooseGroup("Workshop");
    await userEvent.click(screen.getByRole("button", { name: "More copies" }));
    expect(screen.queryByText(/needs ~950g/)).toBeNull();

    await userEvent.click(screen.getByRole("button", { name: "Add to queue" }));

    await waitFor(() => expect(createFleetBatch).toHaveBeenCalledOnce());
    const payload = createFleetBatch.mock.calls[0]?.[0];
    expect(payload).toMatchObject({ spool_id: null, quantity: 2 });
    expect(payload).not.toHaveProperty("spool_selection_target");
  });

  it("retries only the printer with a definite stale admission refusal", async () => {
    const target = `spoolman-target-e${"a".repeat(32)}-v2`;
    const latest = `spoolman-target-e${"b".repeat(32)}-v1`;
    renderPanel({
      open: true,
      printers: [
        printer,
        aPrinter({ id: 9, name: "Spare printer" }),
        aPrinter({ id: 10, name: "Third printer" }),
      ],
      spools: [aSpool({ selection_target: target })],
    });
    sendToPrinter.mockImplementation(async (id) => {
      if (id === 9) throw new ApiError(412, "spool_selection_target_changed", "");
      if (id === 10) throw new ApiError(503, "spool_selection_target_changed", "");
      return queuedJob;
    });
    await userEvent.click(screen.getByRole("button", { name: /^Destination$/ }));
    await userEvent.click(await screen.findByRole("option", { name: /^Spare printer/ }));
    await userEvent.click(await screen.findByRole("option", { name: /^Third printer/ }));
    await userEvent.click(screen.getByRole("button", { name: "Done" }));
    await pickSpool(/PLA Red/);
    const fetchRepairedInventory = vi.fn<typeof fetch>(async (input) => {
      if (!String(input).endsWith("/api/v1/spoolman/spools"))
        throw new Error(`Unexpected request: ${String(input)}`);
      return new Response(JSON.stringify([aSpool({ selection_target: latest })]), {
        headers: { "Content-Type": "application/json" },
      });
    });
    vi.stubGlobal("fetch", fetchRepairedInventory);
    try {
      await userEvent.click(screen.getByRole("button", { name: "Send to printer" }));
      expect(
        await screen.findByText(/The selection for PLA Red is no longer current/),
      ).toBeVisible();

      await waitFor(() => expect(fetchRepairedInventory).toHaveBeenCalled());
      expect(screen.getByRole("button", { name: "Send to printer" })).toBeDisabled();
      expect(sendToPrinter).toHaveBeenCalledTimes(3);
      await userEvent.click(await screen.findByRole("button", { name: "Spool" }));
      await userEvent.click(await screen.findByRole("option", { name: /PLA Red/ }));
      sendToPrinter.mockResolvedValue(queuedJob);
      await userEvent.click(screen.getByRole("button", { name: "Send to printer" }));

      await waitFor(() =>
        expect(sendToPrinter).toHaveBeenLastCalledWith(
          9,
          expect.objectContaining({ spool_selection_target: latest }),
        ),
      );
      expect(sendToPrinter.mock.calls.map(([id]) => id)).toEqual([7, 9, 10, 9]);
    } finally {
      vi.unstubAllGlobals();
    }
  });

  it("lets the operator clear a stale spool when inventory goes away", async () => {
    const target = `spoolman-target-e${"a".repeat(32)}-v2`;
    const { client } = renderPanel({ open: true, spools: [aSpool({ selection_target: target })] });
    await pickSpool(/PLA Red/);
    act(() => client.setQueryData(queryKeys.spools, []));

    await userEvent.click(await screen.findByRole("button", { name: "Clear spool selection" }));
    await userEvent.click(screen.getByRole("button", { name: "Send to printer" }));

    await waitFor(() => expect(sendToPrinter).toHaveBeenCalledOnce());
    expect(sendToPrinter.mock.calls[0]?.[1]).toMatchObject({ spool_id: null });
    expect(sendToPrinter.mock.calls[0]?.[1]).not.toHaveProperty("spool_selection_target");
  });

  it("hides the inventory selection label after access is denied", async () => {
    const target = `spoolman-target-e${"a".repeat(32)}-v2`;
    const { client } = renderPanel({
      open: true,
      spools: [aSpool({ location: "Private shelf", selection_target: target })],
    });
    await pickSpool(/PLA Red/);
    await userEvent.click(screen.getByRole("button", { name: "Spool" }));
    expect(await screen.findByRole("option", { name: /Private shelf/ })).toBeVisible();
    vi.stubGlobal("fetch", () =>
      Promise.resolve(new Response('{"detail":"forbidden"}', { status: 403 })),
    );
    try {
      await act(async () => client.refetchQueries({ queryKey: queryKeys.spools }));

      expect(await screen.findByRole("button", { name: "Clear spool selection" })).toBeVisible();
      expect(screen.queryByText(/PLA Red/)).toBeNull();
      expect(screen.queryByText(/Private shelf/)).toBeNull();
      expect(screen.queryByRole("combobox", { name: "Search" })).toBeNull();
      expect(screen.getByRole("button", { name: "Send to printer" })).toBeDisabled();
    } finally {
      vi.unstubAllGlobals();
    }
  });

  it.each([
    ["another reviewed mismatch", "a".repeat(64), 1],
    ["another reviewed mismatch in a batch", "a".repeat(64), 2],
    ["no mismatch", null, 1],
  ])(
    "repeats a lost request under its key when the proof replaces %s",
    async (_case, earlier, copies) => {
      const reportWith = (proof: string | null): CompatibilityRead => ({
        file_id: 42,
        requirements: [],
        nozzle_diameter_mm: null,
        printers: [
          {
            printer_id: 7,
            verdict: proof ? "mismatch" : "compatible",
            reasons: proof ? ["nozzle_diameter_mismatch"] : [],
            missing_materials: [],
            color_advisories: [],
            compatibility_confirmation: proof,
          },
        ],
      });
      const write = copies === 1 ? enqueueFleetJob : createFleetBatch;
      write.mockRejectedValue(new TypeError("Failed to fetch"));
      checkFleetCompatibility.mockResolvedValue(reportWith(earlier));
      renderPanel({
        open: true,
        initialDeliveryMode: "queue",
        spools: [aSpool({ selection_target: `spoolman-target-e${"a".repeat(32)}-v2` })],
      });
      await pickSpool(/PLA Red/);
      if (copies === 2) await userEvent.click(screen.getByRole("button", { name: "More copies" }));
      const submit = screen.getByRole("button", { name: "Add to queue" });

      await userEvent.click(submit);
      if (earlier)
        await userEvent.click(await screen.findByRole("button", { name: "Print anyway" }));
      await waitFor(() => expect(write).toHaveBeenCalledOnce());
      const later = "b".repeat(64);
      checkFleetCompatibility.mockResolvedValue(reportWith(later));
      await userEvent.click(submit);
      await userEvent.click(await screen.findByRole("button", { name: "Print anyway" }));
      await waitFor(() => expect(write).toHaveBeenCalledTimes(2));

      const [lost, repeated] = write.mock.calls;
      expect(repeated?.[0]).toMatchObject({ compatibility_confirmation: later });
      expect(repeated?.[1]).toBe(lost?.[1]);
    },
  );

  it.each([1, 2])("queues %i copies with the reviewed mismatch proof", async (copies) => {
    const confirmation = "a".repeat(64);
    checkFleetCompatibility.mockResolvedValue({
      file_id: 42,
      requirements: [],
      nozzle_diameter_mm: null,
      printers: [
        {
          printer_id: 7,
          verdict: "mismatch",
          reasons: ["nozzle_diameter_mismatch"],
          missing_materials: [],
          color_advisories: [],
          compatibility_confirmation: confirmation,
        },
      ],
    });
    renderPanel({
      open: true,
      initialDeliveryMode: "queue",
      filename: "cube.gcode.3mf",
      plates: [1, 2],
      spools: [aSpool({ selection_target: `spoolman-target-e${"a".repeat(32)}-v2` })],
    });
    await userEvent.click(screen.getByRole("radio", { name: /Plate 02/ }));
    await pickSpool(/PLA Red/);
    if (copies === 2) await userEvent.click(screen.getByRole("button", { name: "More copies" }));
    await userEvent.click(
      screen.getByRole("checkbox", { name: "Allow material or nozzle mismatch" }),
    );
    await userEvent.click(screen.getByRole("button", { name: "Add to queue" }));

    const write = copies === 1 ? enqueueFleetJob : createFleetBatch;
    const review = await screen.findByRole("dialog", {
      name: "Print with a known material mismatch?",
    });
    expect(review).toHaveTextContent("Farm printer");
    expect(checkFleetCompatibility).toHaveBeenLastCalledWith(42, [7], 2);
    expect(write).not.toHaveBeenCalled();
    await userEvent.click(screen.getByRole("button", { name: "Print anyway" }));
    expect(write).toHaveBeenCalledWith(
      expect.objectContaining({
        file_id: 42,
        printer_id: 7,
        plate_index: 2,
        compatibility_policy: "allow_mismatch",
        compatibility_confirmation: confirmation,
      }),
      requestId,
    );
  });

  it("sends the proof of a file sliced for another printer", async () => {
    const confirmation = "c".repeat(64);
    checkFleetCompatibility.mockResolvedValue({
      file_id: 42,
      sliced_for: "Voron 2.4",
      requirements: [],
      nozzle_diameter_mm: null,
      printers: [
        {
          printer_id: 7,
          verdict: "mismatch",
          reasons: ["sliced_for_other_machine"],
          missing_materials: [],
          color_advisories: [],
          compatibility_confirmation: confirmation,
        },
      ],
    });
    renderPanel({ open: true });
    sendToPrinter.mockResolvedValue(queuedJob);
    await userEvent.click(screen.getByRole("checkbox", { name: "Start print immediately" }));
    await userEvent.click(screen.getByRole("button", { name: "Send & start print" }));

    const review = await screen.findByRole("dialog", {
      name: "Print a file sliced for Voron 2.4?",
    });
    expect(review).toHaveTextContent("Sliced for Voron 2.4");
    expect(sendToPrinter).not.toHaveBeenCalled();
    await userEvent.click(screen.getByRole("button", { name: "Print anyway" }));

    await waitFor(() =>
      expect(sendToPrinter).toHaveBeenCalledWith(
        7,
        expect.objectContaining({
          compatibility_policy: "allow_mismatch",
          compatibility_confirmation: confirmation,
        }),
      ),
    );
  });

  it("asks about another machine even when a mismatch was allowed", async () => {
    checkFleetCompatibility.mockResolvedValue({
      file_id: 42,
      sliced_for: "Voron 2.4",
      requirements: [],
      nozzle_diameter_mm: null,
      printers: [
        {
          printer_id: 7,
          verdict: "mismatch",
          reasons: ["sliced_for_other_machine"],
          missing_materials: [],
          color_advisories: [],
          compatibility_confirmation: "c".repeat(64),
        },
      ],
    });
    renderPanel({ open: true, initialDeliveryMode: "queue" });
    await userEvent.click(
      screen.getByRole("checkbox", { name: "Allow material or nozzle mismatch" }),
    );
    await userEvent.click(screen.getAllByRole("button", { name: "Add to queue" }).at(-1)!);

    await screen.findByRole("dialog", { name: "Print a file sliced for Voron 2.4?" });
    expect(enqueueFleetJob).not.toHaveBeenCalled();
    await userEvent.click(screen.getByRole("button", { name: "Print anyway" }));

    await waitFor(() =>
      expect(enqueueFleetJob).toHaveBeenCalledWith(
        expect.objectContaining({ compatibility_confirmation: "c".repeat(64) }),
        requestId,
      ),
    );
  });

  it("confirms a known manual mismatch and records the override policy", async () => {
    checkFleetCompatibility.mockResolvedValue({
      file_id: 42,
      requirements: [{ tool_index: 0, material_type: "PLA", color_hex: null }],
      nozzle_diameter_mm: 0.4,
      printers: [
        {
          printer_id: 7,
          verdict: "mismatch",
          reasons: ["material_type_mismatch"],
          missing_materials: ["pla"],
          color_advisories: [],
        },
      ],
    });
    renderPanel();

    await userEvent.click(screen.getByRole("button", { name: "Send to printer" }));
    await userEvent.click(screen.getByRole("radio", { name: "Add to queue" }));
    await userEvent.click(screen.getAllByRole("button", { name: "Add to queue" }).at(-1)!);
    expect(await screen.findByText("Print with a known material mismatch?")).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Print anyway" }));

    await waitFor(() =>
      expect(enqueueFleetJob).toHaveBeenCalledWith(
        expect.objectContaining({
          compatibility_policy: "allow_mismatch",
          printer_id: 7,
        }),
        requestId,
      ),
    );
  });

  it("creates an atomic batch when copies is greater than one", async () => {
    renderPanel({ printers: [{ ...printer, group: "Workshop" }] });

    await userEvent.click(screen.getByRole("button", { name: "Send to printer" }));
    await userEvent.click(screen.getByRole("radio", { name: "Add to queue" }));
    await userEvent.clear(screen.getByLabelText("Copies"));
    await userEvent.type(screen.getByLabelText("Copies"), "3");
    await userEvent.click(screen.getByRole("radio", { name: "Rush" }));
    await chooseGroup("Workshop");
    await userEvent.click(screen.getAllByRole("button", { name: "Add to queue" }).at(-1)!);

    await waitFor(() =>
      expect(createFleetBatch).toHaveBeenCalledWith(
        expect.objectContaining({
          file_id: 42,
          quantity: 3,
          priority: "rush",
          target_group: "Workshop",
        }),
        requestId,
      ),
    );
  });
  it("gives one start to the whole batch", async () => {
    renderPanel({ initialDeliveryMode: "queue" });
    await userEvent.click(screen.getByRole("button", { name: "Send to printer" }));
    await userEvent.clear(screen.getByLabelText("Copies"));
    await userEvent.type(screen.getByLabelText("Copies"), "3");
    await userEvent.click(screen.getByRole("radio", { name: "At a time" }));
    const at = localMinute(new Date(Date.now() + 8 * 3_600_000));
    fireEvent.change(screen.getByLabelText("Start at"), { target: { value: at } });
    expect(screen.getByText(new RegExp(`Starts ${startTime(new Date(at))}$`))).toBeVisible();
    await userEvent.click(screen.getAllByRole("button", { name: "Add to queue" }).at(-1)!);

    await waitFor(() =>
      expect(createFleetBatch).toHaveBeenCalledWith(
        expect.objectContaining({
          quantity: 3,
          start: { mode: "at_time", at: new Date(at).toISOString() },
        }),
        requestId,
      ),
    );
  });

  it("explains a past start beside the disabled command", async () => {
    renderPanel({ initialDeliveryMode: "queue" });
    await userEvent.click(screen.getByRole("button", { name: "Send to printer" }));
    await userEvent.click(screen.getByRole("radio", { name: "At a time" }));
    fireEvent.change(screen.getByLabelText("Start at"), { target: { value: "2020-01-01T00:00" } });

    expect(screen.getAllByText("Choose a time in the future.")).toHaveLength(2);
    expect(screen.getAllByRole("button", { name: "Add to queue" }).at(-1)).toBeDisabled();
  });

  it("forgets a chosen start when the dialog opens again", async () => {
    const panel = renderPanel({
      open: true,
      initialDeliveryMode: "queue",
      onOpenChange: vi.fn<(open: boolean) => void>(),
    });
    await userEvent.click(screen.getByRole("radio", { name: "At a time" }));
    panel.setOpen(false);
    panel.setOpen(true);

    expect(await screen.findByRole("radio", { name: "As soon as possible" })).toBeChecked();
  });

  it("uploads to every printer the user picked", async () => {
    // "Send now" is per-printer, unlike the queue: the fleet does not choose,
    // so each selected machine gets its own upload.
    sendToPrinter.mockResolvedValue(queuedJob);
    renderPanel({ printers: [printer, aPrinter({ id: 9, name: "Spare printer" })] });

    await userEvent.click(screen.getByRole("button", { name: "Send to printer" }));
    await userEvent.click(screen.getByRole("button", { name: /^Destination$/ }));
    await userEvent.click(await screen.findByRole("option", { name: /^Spare printer/ }));
    await userEvent.click(screen.getByRole("button", { name: "Done" }));
    await userEvent.click(screen.getAllByRole("button", { name: "Send to printer" }).at(-1)!);

    await waitFor(() =>
      expect(sendToPrinter).toHaveBeenCalledWith(
        7,
        expect.objectContaining({ file_id: 42, start_print: false }),
      ),
    );
    expect(sendToPrinter).toHaveBeenCalledWith(
      9,
      expect.objectContaining({ file_id: 42, start_print: false }),
    );
  });

  it("keeps a direct send safe unless the user overrode the check", async () => {
    // `allow_mismatch` is how a nozzle-incompatible file gets onto a printer;
    // it must never be the default a plain send carries.
    sendToPrinter.mockResolvedValue(queuedJob);
    renderPanel();

    await userEvent.click(screen.getByRole("button", { name: "Send to printer" }));
    await userEvent.click(screen.getAllByRole("button", { name: "Send to printer" }).at(-1)!);

    await waitFor(() =>
      expect(sendToPrinter).toHaveBeenCalledWith(
        7,
        expect.objectContaining({ compatibility_policy: "safe" }),
      ),
    );
  });

  it("reports which printer a partly-failed send did not reach", async () => {
    // "Sent" over a fleet where one machine refused is how somebody walks away
    // from a print that never started.
    // Each reason is the localized message with its code and reference, so a
    // report can say what the printer answered.
    sendToPrinter.mockRejectedValue(new ApiError(502, "printer_unreachable", "", "3f9a1c2b4d5e"));
    renderPanel();

    await userEvent.click(screen.getByRole("button", { name: "Send to printer" }));
    await userEvent.click(screen.getAllByRole("button", { name: "Send to printer" }).at(-1)!);

    expect(
      await screen.findByText(
        /Farm printer: The server had a problem\. Try again in a moment\. Error: printer_unreachable Reference: 3f9a1c2b4d5e/,
      ),
    ).toBeInTheDocument();
  });

  it("will not send once the user deselects every printer", async () => {
    // A direct send names its target; with none there is nothing to send to.
    renderPanel();

    await userEvent.click(screen.getByRole("button", { name: "Send to printer" }));
    await userEvent.click(screen.getByRole("button", { name: /^Destination$/ }));
    await userEvent.click(await screen.findByRole("option", { name: /^Farm printer/ }));
    await userEvent.click(screen.getByRole("button", { name: "Done" }));

    expect(screen.getAllByRole("button", { name: "Send to printer" }).at(-1)).toBeDisabled();
  });

  it("opens the overview queue action with the queue mode selected", async () => {
    renderPanel({ initialDeliveryMode: "queue", open: true });
    await waitFor(() => expect(screen.getByRole("radio", { name: "Add to queue" })).toBeChecked());
    expect(screen.queryByRole("button", { name: "Send to printer" })).not.toBeInTheDocument();
    expect(enqueueFleetJob).not.toHaveBeenCalled();
  });
});

describe("Print revision draft", () => {
  const first = aRevision({
    id: 42,
    original_filename: "first.gcode",
    gcode_revision_number: 1,
    is_recommended: true,
  });
  const second = aRevision({
    id: 43,
    original_filename: "second.gcode.3mf",
    gcode_revision_number: 2,
    is_recommended: false,
  });
  const files = [first, second];
  const chosen = aPrinter({ id: 9, name: "Chosen printer" });

  async function chooseSecond(client: QueryClient) {
    client.setQueryData(["gcode-plates", 43], { plates: [2, 10] });
    const revision = await screen.findByRole("button", { name: "Revision" });
    expect(revision).toHaveTextContent("Rev 1");
    await userEvent.click(revision);
    await userEvent.click(await screen.findByRole("option", { name: /^Rev 2/ }));
    await userEvent.click(await screen.findByRole("radio", { name: /^Plate 10/ }));
  }

  it("blocks the queue when the inspector replaces a withdrawn revision", async () => {
    const panel = renderPanel({
      open: true,
      files,
      preselectFileId: 42,
      initialDeliveryMode: "queue",
    });
    const replacement = aRevision({ id: 44, gcode_revision_number: 3, is_recommended: true });
    panel.refreshFiles([replacement], 44);
    expect(screen.getByRole("button", { name: "Revision" })).toHaveTextContent("Choose a revision");
    expect(screen.getByRole("button", { name: "Add to queue" })).toBeDisabled();
    expect(enqueueFleetJob).not.toHaveBeenCalled();
  });

  it("keeps a valid manual choice when the inspector drops its preselection", async () => {
    const panel = renderPanel({ open: true, files, preselectFileId: 42 });
    await chooseSecond(panel.client);
    panel.refreshFiles(files, null);
    expect(screen.getByRole("button", { name: "Revision" })).toHaveTextContent("Rev 2");
    expect(screen.getByRole("radio", { name: /^Plate 10/ })).toBeChecked();
  });

  it("keeps the chosen plate when the inspector recommends another revision", async () => {
    const panel = renderPanel({ open: true, files, preselectFileId: 42 });
    await chooseSecond(panel.client);
    const replacement = aRevision({ id: 44, gcode_revision_number: 3, is_recommended: true });
    panel.refreshFiles([second, replacement], 44);
    expect(screen.getByRole("button", { name: "Revision" })).toHaveTextContent("Rev 2");
    expect(screen.getByRole("radio", { name: /^Plate 10/ })).toBeChecked();
  });

  it("keeps the chosen printer when the inspector changes its default", async () => {
    const panel = renderPanel({
      open: true,
      files,
      initialDeliveryMode: "queue",
      printers: [printer, chosen, aPrinter({ id: 11, name: "New default" })],
      preselectPrinterId: printer.id,
      onDelivered: vi.fn<(fileId: number, message: string) => void>(),
    });
    const picker = await screen.findByRole("button", { name: "Printer" });
    await userEvent.click(picker);
    await userEvent.click(await screen.findByRole("option", { name: /^Chosen printer/ }));
    panel.refreshPrinter(11);
    expect(picker).toHaveTextContent("Chosen printer");
    await userEvent.click(screen.getByRole("button", { name: "Add to queue" }));
    expect(enqueueFleetJob).toHaveBeenCalledExactlyOnceWith(
      expect.objectContaining({ printer_id: 9 }),
      requestId,
    );
  });

  it("requires a fresh choice after the selected revision disappears", async () => {
    const panel = renderPanel({ open: true, files, preselectFileId: 42 });
    await chooseSecond(panel.client);
    panel.refreshFiles([first]);

    const revision = screen.getByRole("button", { name: "Revision" });
    const submit = screen.getByRole("button", { name: "Send to printer" });
    expect(revision).toHaveTextContent("Choose a revision");
    expect(submit).toBeDisabled();
    panel.refreshFiles(files);
    expect(submit).toBeDisabled();
    expect(sendToPrinter).not.toHaveBeenCalled();

    await userEvent.click(revision);
    await userEvent.click(await screen.findByRole("option", { name: /^Rev 1/ }));
    await userEvent.click(submit);
    expect(sendToPrinter).toHaveBeenCalledExactlyOnceWith(
      7,
      expect.objectContaining({ file_id: 42, plate_index: undefined }),
    );
  });

  it.each(["controlled", "internal"])(
    "reopens on the initial revision after cancelling the %s dialog",
    async (kind) => {
      const controlled = kind === "controlled";
      const onOpenChange = vi.fn<(open: boolean) => void>();
      const panel = renderPanel(controlled ? { files, open: true, onOpenChange } : { files });
      const open = () => userEvent.click(screen.getByRole("button", { name: "Send to printer" }));
      if (!controlled) await open();
      await chooseSecond(panel.client);
      await userEvent.click(screen.getByRole("button", { name: "Cancel" }));
      expect(onOpenChange.mock.calls).toEqual(controlled ? [[false]] : []);
      if (controlled) panel.setOpen(false);
      await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
      if (controlled) panel.setOpen(true);
      else await open();
      expect(await screen.findByRole("button", { name: "Revision" })).toHaveTextContent("Rev 1");
      expect(sendToPrinter).not.toHaveBeenCalled();
    },
  );

  it("retries the chosen revision after a refused queue write", async () => {
    enqueueFleetJob.mockRejectedValueOnce(new ApiError(409, "fleet_queue_closed", ""));
    const panel = renderPanel({
      open: true,
      files,
      preselectFileId: 42,
      initialDeliveryMode: "queue",
      onDelivered: vi.fn<(fileId: number, message: string) => void>(),
    });
    await chooseSecond(panel.client);
    const submit = screen.getByRole("button", { name: "Add to queue" });
    await userEvent.click(submit);
    expect(await screen.findByText(/fleet_queue_closed/)).toBeVisible();
    panel.refreshFiles([...files]);
    expect(enqueueFleetJob).toHaveBeenCalledOnce();
    await userEvent.click(submit);
    const payload = expect.objectContaining({ file_id: 43, printer_id: 7, plate_index: 10 });
    const key = enqueueFleetJob.mock.calls[0]?.[1];
    expect(key).toMatch(/^[0-9a-f]{32}$/);
    expect(enqueueFleetJob.mock.calls).toEqual([
      [payload, key],
      [payload, key],
    ]);
  });

  it("queues the same revision again as a new request after reopening", async () => {
    enqueueFleetJob.mockRejectedValueOnce(new TypeError("Failed to fetch"));
    const panel = renderPanel({
      open: true,
      files,
      preselectFileId: 42,
      initialDeliveryMode: "queue",
      onOpenChange: vi.fn<(open: boolean) => void>(),
      onDelivered: vi.fn<(fileId: number, message: string) => void>(),
    });
    await chooseSecond(panel.client);
    await userEvent.click(screen.getByRole("button", { name: "Add to queue" }));
    await waitFor(() => expect(enqueueFleetJob).toHaveBeenCalledOnce());
    panel.setOpen(false);
    panel.setOpen(true);
    await chooseSecond(panel.client);
    await userEvent.click(screen.getByRole("button", { name: "Add to queue" }));
    await waitFor(() => expect(enqueueFleetJob).toHaveBeenCalledTimes(2));

    const [lost, repeated] = enqueueFleetJob.mock.calls;
    expect(repeated?.[0]).toEqual(lost?.[0]);
    expect(repeated?.[1]).not.toBe(lost?.[1]);
  });

  describe.each(["send", "queue"] as const)("%s", (mode) => {
    async function startPreflight() {
      const pending =
        Promise.withResolvers<Awaited<ReturnType<SendToCommands["checkFleetCompatibility"]>>>();
      const answer = checkFleetCompatibility.getMockImplementation();
      checkFleetCompatibility.mockImplementation((fileId, ids, plate) =>
        fileId === 43 || !answer ? pending.promise : answer(fileId, ids, plate),
      );
      const panel = renderPanel({
        open: true,
        files,
        preselectFileId: 42,
        initialDeliveryMode: mode,
        onDelivered: vi.fn<(fileId: number, message: string) => void>(),
      });
      await chooseSecond(panel.client);
      checkFleetCompatibility.mockClear();
      await userEvent.dblClick(
        screen.getByRole("button", {
          name: mode === "send" ? "Send to printer" : "Add to queue",
        }),
      );
      const preflights = checkFleetCompatibility.mock.calls.filter(([fileId]) => fileId === 43);
      expect(preflights).toEqual([[43, [7], 10]]);
      return {
        ...panel,
        finish: () =>
          pending.resolve({
            file_id: 43,
            requirements: [],
            nozzle_diameter_mm: null,
            printers: [],
          }),
      };
    }

    it("submits once through an equivalent refresh during preflight", async () => {
      sendToPrinter.mockResolvedValue(queuedJob);
      const panel = await startPreflight();
      panel.refreshFiles([...files]);
      await act(async () => panel.finish());
      const payload = { file_id: 43, plate_index: 10 };
      const direct = [7, expect.objectContaining(payload)];
      const queued = [expect.objectContaining({ ...payload, printer_id: 7 }), requestId];
      expect(sendToPrinter.mock.calls).toEqual(mode === "send" ? [direct] : []);
      expect(enqueueFleetJob.mock.calls).toEqual(mode === "queue" ? [queued] : []);
    });

    it.each(["print access is revoked", "the plate disappears", "the revision disappears"])(
      "holds the command when %s during preflight",
      async (change) => {
        const { client, refreshFiles, finish } = await startPreflight();
        if (change === "the revision disappears") refreshFiles([first]);
        // Resolve in the same turn as a cache update, before React necessarily renders it.
        await act(async () => {
          if (change === "print access is revoked") {
            client.setQueryData(queryKeys.printers, [
              { ...printer, access: { ...printer.access, can_print: false } },
            ]);
          } else if (change === "the plate disappears") {
            client.setQueryData(["gcode-plates", 43], { plates: [2, 3] });
          }
          finish();
        });
        expect(sendToPrinter).not.toHaveBeenCalled();
        expect(enqueueFleetJob).not.toHaveBeenCalled();
      },
    );

    it.each([
      { label: "the same array", next: files },
      { label: "a new array", next: [...files] },
      { label: "equivalent records", next: files.map((file) => ({ ...file })) },
    ])("keeps the chosen revision after $label", async ({ next }) => {
      sendToPrinter.mockResolvedValue(queuedJob);
      const panel = renderPanel({
        open: true,
        files,
        preselectFileId: 42,
        printers: [printer, chosen],
        onDelivered: vi.fn<(fileId: number, message: string) => void>(),
        initialDeliveryMode: mode,
      });
      await chooseSecond(panel.client);
      const destination = mode === "send" ? "Destination" : "Printer";
      await userEvent.click(screen.getByRole("button", { name: destination }));
      await userEvent.click(await screen.findByRole("option", { name: /^Chosen printer/ }));
      if (mode === "send") await userEvent.click(screen.getByRole("button", { name: "Done" }));

      panel.refreshFiles(next);

      expect.soft(screen.getByRole("button", { name: "Revision" })).toHaveTextContent("Rev 2");
      expect.soft(screen.queryByRole("radio", { name: /^Plate 10/ })).toBeChecked();
      expect
        .soft(screen.getByRole("button", { name: destination }))
        .toHaveTextContent("Chosen printer");
      await userEvent.click(
        screen.getByRole("button", { name: mode === "send" ? "Send to printer" : "Add to queue" }),
      );
      const payload = { file_id: 43, plate_index: 10 };
      const direct = [9, expect.objectContaining(payload)];
      const queued = [expect.objectContaining({ ...payload, printer_id: 9 }), requestId];
      expect(sendToPrinter.mock.calls).toEqual(mode === "send" ? [direct] : []);
      expect(enqueueFleetJob.mock.calls).toEqual(mode === "queue" ? [queued] : []);
    });
  });
});

describe("Prepare print filaments", () => {
  const moonraker = aPrinter({ id: 7, name: "Workshop Klipper", provider: "moonraker" });
  const spool = (position: string, over: Partial<MaterialSlotRead> = {}) =>
    aMaterialSlot({
      slot_key: `holder-${position}`,
      label: `Holder ${position}`,
      source: "manual",
      ...over,
    });
  const holding = (id: number, slots: MaterialSlotRead[]): PrinterMaterialStateRead => ({
    printer_id: id,
    updated_at: "2026-01-01T04:30:00Z",
    provider_sync_enabled: true,
    tools: [],
    slots,
  });
  const prepare = (options: PanelOptions = {}) =>
    renderPanel({
      open: true,
      initialDeliveryMode: "queue",
      onDelivered: vi.fn<(fileId: number, message: string) => void>(),
      printers: [moonraker],
      ...options,
    });
  function declare(requirements: CompatibilityRead["requirements"]) {
    checkFleetCompatibility.mockImplementation(async (file_id) => ({
      file_id,
      requirements,
      nozzle_diameter_mm: null,
      printers: [],
    }));
  }
  const listed = async (name: string) =>
    within(await screen.findByRole("region", { name }))
      .getAllByRole("listitem")
      .map((row) => row.textContent);

  it("compares the selected plate's filaments with the printer's slots", async () => {
    const { client } = prepare({
      filename: "project.gcode.3mf",
      plates: [1, 2],
      materialStates: [
        holding(7, [
          spool("A", { material_type: "PLA", color_hex: "#000000" }),
          spool("B", { state: "unknown" }),
        ]),
      ],
    });
    act(() => {
      client.setQueryData(["gcode-plates", 42], {
        plates: [1, 2],
        filaments_by_plate: {
          1: [{ tool_index: 0, material_type: "PLA", color_hex: "#000000", used_g: 12.5 }],
          2: [{ tool_index: 2, material_type: "PETG", color_hex: "#FFFFFF", used_g: 40 }],
        },
      });
    });

    await userEvent.click(await screen.findByRole("radio", { name: /^Plate 01/ }));
    expect(await listed("Filaments on this plate")).toEqual(["Filament 11BlackPLA12.5 g"]);
    await userEvent.click(screen.getByRole("radio", { name: /^Plate 02/ }));
    expect(await listed("Filaments on this plate")).toEqual(["Filament 33WhitePETGNot found40 g"]);
  });

  it("lists the filaments a G-code file declares", async () => {
    declare([
      { tool_index: 0, material_type: "PLA", color_hex: "#000000" },
      { tool_index: 1, material_type: "PETG", color_hex: null },
    ]);
    prepare({
      metadata: weighing(90),
      materialStates: [holding(7, [spool("A", { material_type: "PLA", color_hex: "#FF0000" })])],
    });

    expect(await listed("Filaments in this file")).toEqual([
      "Filament 11BlackPLADifferent color",
      "Filament 22PETGNot found",
    ]);
  });

  it("gives the file's weight to its only filament", async () => {
    declare([{ tool_index: 0, material_type: "PLA", color_hex: null }]);
    prepare({ metadata: weighing(90), materialStates: [holding(7, [])] });

    expect(await listed("Filaments in this file")).toEqual(["Filament 11PLA90 g"]);
  });

  it("compares again when the printer changes", async () => {
    declare([{ tool_index: 0, material_type: "PETG", color_hex: null }]);
    prepare({
      printers: [moonraker, aPrinter({ id: 9, name: "Second printer", provider: "moonraker" })],
      preselectPrinterId: 7,
      materialStates: [
        holding(7, [spool("A", { material_type: "PLA" })]),
        holding(9, [spool("A", { material_type: "PETG" })]),
      ],
    });
    expect(await screen.findByText("Not found")).toBeVisible();

    await userEvent.click(screen.getByRole("button", { name: "Printer" }));
    await userEvent.click(await screen.findByRole("option", { name: /^Second printer/ }));

    await waitFor(() => expect(screen.queryByText("Not found")).not.toBeInTheDocument());
    expect(await listed("Filaments in this file")).toEqual(["Filament 11PETG"]);
    expect(await listed("Recorded printer slots")).toEqual(["Holder APETG"]);
  });

  it("queues a print whose material no slot reports", async () => {
    declare([{ tool_index: 0, material_type: "PETG", color_hex: null }]);
    prepare({ materialStates: [holding(7, [spool("A", { material_type: "PLA" })])] });
    expect(await screen.findByText("Not found")).toBeVisible();

    await userEvent.click(screen.getByRole("button", { name: "Add to queue" }));

    await waitFor(() => expect(enqueueFleetJob).toHaveBeenCalledTimes(1));
    expect(enqueueFleetJob.mock.calls[0]?.[0]).toMatchObject({
      printer_id: 7,
      compatibility_policy: "safe",
    });
  });

  it("offers a retry when the file's filaments cannot be read", async () => {
    checkFleetCompatibility.mockRejectedValueOnce(new ApiError(503, "fleet_unavailable", ""));
    prepare({ materialStates: [holding(7, [spool("A", { material_type: "PLA" })])] });
    expect(await screen.findByText("Couldn't read which filaments this file needs.")).toBeVisible();
    expect(screen.getByRole("button", { name: "Add to queue" })).toBeEnabled();

    declare([{ tool_index: 0, material_type: "PLA", color_hex: null }]);
    await userEvent.click(screen.getByRole("button", { name: "Retry" }));

    expect(await listed("Filaments in this file")).toEqual(["Filament 11PLA"]);
  });

  it("leaves a plate's filaments to the feed picker when it lists them", async () => {
    const { client } = prepare({
      filename: "project.gcode.3mf",
      plates: [2],
      printers: [aPrinter({ id: 7, name: "Farm printer", provider: "bambu_lan" })],
      materialStates: [
        holding(7, [
          aMaterialSlot({ slot_key: "ams:0:1", source: "bambu_ams", material_type: "PLA" }),
        ]),
      ],
    });
    act(() => {
      client.setQueryData(["gcode-plates", 42], {
        plates: [2],
        filaments_by_plate: {
          2: [{ tool_index: 0, material_type: "PLA", color_hex: "#FF0000", used_g: 40 }],
        },
      });
    });

    expect(await screen.findByText("Filament feeds")).toBeVisible();
    expect(
      screen.queryByRole("region", { name: "Filaments on this plate" }),
    ).not.toBeInTheDocument();
  });
});

describe("Bambu print options", () => {
  const prepare = (options: PanelOptions = {}) =>
    renderPanel({
      open: true,
      onDelivered: vi.fn<(fileId: number, message: string) => void>(),
      preselectPlate: 2,
      filename: "project.gcode.3mf",
      plates: [2],
      printers: [
        aPrinter({
          id: 7,
          name: "Farm printer",
          provider: "bambu_lan",
          start_options: ["bed_levelling", "timelapse"],
        }),
      ],
      ...options,
    });

  it("queues with the options someone chose", async () => {
    prepare({ initialDeliveryMode: "queue" });
    await userEvent.selectOptions(await screen.findByLabelText("Timelapse video"), "On");
    await userEvent.click(screen.getByRole("button", { name: "Add to queue" }));
    await waitFor(() =>
      expect(enqueueFleetJob).toHaveBeenCalledWith(
        expect.objectContaining({ start_options: { timelapse: true } }),
        expect.any(String),
      ),
    );
  });

  it("offers them for a direct send only when it starts the print", async () => {
    prepare();
    const start = await screen.findByRole("checkbox", { name: "Start print immediately" });
    expect(screen.queryByLabelText("Timelapse video")).not.toBeInTheDocument();
    await userEvent.click(start);
    await userEvent.selectOptions(await screen.findByLabelText("Timelapse video"), "Off");
    await userEvent.click(screen.getByRole("button", { name: /^Send/ }));
    await waitFor(() =>
      expect(sendToPrinter).toHaveBeenCalledWith(
        7,
        expect.objectContaining({ start_print: true, start_options: { timelapse: false } }),
      ),
    );
  });
});

describe("Prepare print destination", () => {
  const prepare = (options: PanelOptions = {}) =>
    renderPanel({
      open: true,
      onDelivered: vi.fn<(fileId: number, message: string) => void>(),
      ...options,
    });

  it("preselects the only eligible printer without sending", async () => {
    const noAccess = aPrinter({
      id: 8,
      name: "Shared printer",
      access: { ...printer.access, can_print: false },
    });
    const noUpload = aPrinter({
      id: 9,
      name: "Watch-only printer",
      capabilities: { ...printer.capabilities, can_upload: false },
    });
    prepare({ printers: [noAccess, printer, noUpload] });

    expect(await screen.findByRole("button", { name: "Remove Farm printer" })).toBeVisible();
    expect(screen.queryByText("Choose a printer to continue.")).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Send to printer" })).toBeEnabled();
    expect(sendToPrinter).not.toHaveBeenCalled();
  });

  it("preselects the only eligible printer for a manual queue", async () => {
    prepare({ initialDeliveryMode: "queue" });

    await userEvent.click(await screen.findByRole("button", { name: "Printer" }));
    expect(await screen.findByRole("option", { name: /^Farm printer/ })).toHaveAttribute(
      "aria-selected",
      "true",
    );
    expect(enqueueFleetJob).not.toHaveBeenCalled();
  });

  const several = [
    aPrinter({ id: 9, name: "Second printer", status: "offline" }),
    aPrinter({ ...printer, status: "ready" }),
  ];

  it("asks for a send destination when several printers accept the revision", async () => {
    prepare({ printers: several });

    await userEvent.click(await screen.findByRole("button", { name: "Destination" }));
    for (const option of await screen.findAllByRole("option", { name: /printer/ })) {
      expect(option).toHaveAttribute("aria-selected", "false");
    }
    expect(screen.getByRole("button", { name: "Send to printer" })).toHaveAccessibleDescription(
      "Choose a printer to continue.",
    );
  });

  it("proposes a ready printer for the queue with its state", async () => {
    prepare({ initialDeliveryMode: "queue", printers: several });

    await waitFor(() =>
      expect(screen.getByRole("button", { name: "Printer" })).toHaveTextContent(
        "Farm printerready",
      ),
    );
  });

  it("keeps a cleared destination cleared when the printers refresh", async () => {
    const { client } = prepare();
    await userEvent.click(await screen.findByRole("button", { name: "Remove Farm printer" }));

    act(() => client.setQueryData(queryKeys.printers, [{ ...printer }]));

    expect(await screen.findByText("Choose a printer to continue.")).toBeVisible();
    expect(screen.queryByRole("button", { name: "Remove Farm printer" })).not.toBeInTheDocument();
  });

  describe("with revisions in different formats", () => {
    const gcodePrinter = aPrinter({ id: 7, name: "Gcode printer" });
    const bgcodePrinter = aPrinter({
      id: 9,
      name: "Bgcode printer",
      capabilities: { ...printer.capabilities, accepted_print_formats: ["bgcode_binary"] },
    });
    const files = [
      aRevision({ id: 42, original_filename: "part.gcode", is_recommended: true }),
      aRevision({ id: 43, original_filename: "part.bgcode", version: 2 }),
    ];

    it.each(["send", "queue"] as const)(
      "preselects the sole %s printer for the revision it opens on",
      async (mode) => {
        const panel = prepare({
          open: false,
          initialDeliveryMode: mode,
          files,
          printers: [gcodePrinter, bgcodePrinter],
        });

        panel.setOpen(true, 43);

        await userEvent.click(
          await screen.findByRole("button", { name: mode === "send" ? "Destination" : "Printer" }),
        );
        expect(await screen.findByRole("option", { name: /^Bgcode printer/ })).toHaveAttribute(
          "aria-selected",
          "true",
        );
      },
    );

    it("follows the sole printer when the operator switches revision", async () => {
      prepare({ files, printers: [gcodePrinter, bgcodePrinter] });
      expect(await screen.findByRole("button", { name: "Remove Gcode printer" })).toBeVisible();

      await userEvent.click(screen.getByRole("button", { name: "Revision" }));
      await userEvent.click(await screen.findByRole("option", { name: /part\.bgcode/ }));

      expect(await screen.findByRole("button", { name: "Remove Bgcode printer" })).toBeVisible();
      expect(
        screen.queryByRole("button", { name: "Remove Gcode printer" }),
      ).not.toBeInTheDocument();
    });

    it("drops its own pick when the new revision has several eligible printers", async () => {
      const both = aPrinter({
        id: 11,
        name: "Both printer",
        capabilities: {
          ...printer.capabilities,
          accepted_print_formats: ["gcode_text", "bgcode_binary"],
        },
      });
      prepare({ files, printers: [both, bgcodePrinter] });
      expect(await screen.findByRole("button", { name: "Remove Both printer" })).toBeVisible();

      await userEvent.click(screen.getByRole("button", { name: "Revision" }));
      await userEvent.click(await screen.findByRole("option", { name: /part\.bgcode/ }));

      expect(await screen.findByText("Choose a printer to continue.")).toBeVisible();
    });

    it("keeps the operator's destination when the revision changes", async () => {
      const both = aPrinter({
        id: 11,
        name: "Both printer",
        capabilities: {
          ...printer.capabilities,
          accepted_print_formats: ["gcode_text", "bgcode_binary"],
        },
      });
      prepare({ files, printers: [both, gcodePrinter, bgcodePrinter] });
      await userEvent.click(await screen.findByRole("button", { name: "Destination" }));
      await userEvent.click(await screen.findByRole("option", { name: /^Both printer/ }));
      await userEvent.click(screen.getByRole("button", { name: "Done" }));

      await userEvent.click(screen.getByRole("button", { name: "Revision" }));
      await userEvent.click(await screen.findByRole("option", { name: /part\.bgcode/ }));

      expect(await screen.findByRole("button", { name: "Remove Both printer" })).toBeVisible();
      expect(
        screen.queryByRole("button", { name: "Remove Bgcode printer" }),
      ).not.toBeInTheDocument();
    });
  });

  it("preselects the sole printer again on the next opening", async () => {
    const panel = prepare();
    await userEvent.click(await screen.findByRole("button", { name: "Remove Farm printer" }));

    panel.setOpen(false);
    panel.setOpen(true);

    expect(await screen.findByRole("button", { name: "Remove Farm printer" })).toBeVisible();
  });
});

describe("Send destination when printers are out of service", () => {
  const offline = aPrinter({ id: 8, name: "Neptune 4", status: "offline", is_default: true });
  const drained = aPrinter({ id: 9, name: "Voron", drain_mode: true });

  it("proposes the ready printer instead of the first one", async () => {
    renderPanel({ open: true, printers: [offline, drained, printer] });

    await waitFor(() =>
      expect(screen.getByRole("button", { name: "Destination" })).toHaveTextContent("Farm printer"),
    );
    expect(screen.getByRole("button", { name: "Send to printer" })).toBeEnabled();
  });

  it("leaves the destination empty when none is available", async () => {
    renderPanel({ open: true, printers: [offline, drained] });

    await waitFor(() =>
      expect(screen.getByRole("button", { name: "Send to printer" })).toHaveAccessibleDescription(
        "Choose a printer to continue.",
      ),
    );
    expect(screen.getByRole("button", { name: "Send to printer" })).toBeDisabled();
  });

  it("says why each printer is out of service", async () => {
    renderPanel({ open: true, printers: [offline, drained] });

    await userEvent.click(await screen.findByRole("button", { name: "Destination" }));

    expect(await screen.findByRole("option", { name: /^Neptune 4.*offline/ })).toBeVisible();
    expect(screen.getByRole("option", { name: /^Voron.*No new jobs/ })).toBeVisible();
  });

  it("keeps the proposed printer when it goes offline", async () => {
    const { client } = renderPanel({ open: true, printers: [printer, drained] });
    const destination = await screen.findByRole("button", { name: "Destination" });
    await waitFor(() => expect(destination).toHaveTextContent("Farm printer"));

    act(() =>
      client.setQueryData(queryKeys.printers, [
        { ...printer, status: "offline" },
        { ...drained, drain_mode: false },
      ]),
    );

    await screen.findByText(/offline/);
    expect(destination).toHaveTextContent("Farm printer");
  });
});

describe("SendToButtons sliced archives", () => {
  it("shows the QIDI Box slots a Moonraker printer reports", async () => {
    const box = (position: number, state: "loaded" | "empty", number: number | null) => ({
      label: `Box 1 slot ${position}`,
      slot_key: `qidi_box:0:${position}`,
      source: "qidi_box" as const,
      presence_basis: "sensor" as const,
      confidence: "provider_reported" as const,
      observed_at: "2026-01-01T04:30:00Z",
      stale: false,
      state,
      material_type: null,
      material_brand: null,
      color_hex: null,
      spool_id: null,
      spool_name: null,
      spool_filament_id: null,
      tool_key: null,
      external_spool_id: number,
    });
    renderPanel({
      open: true,
      initialDeliveryMode: "queue",
      onDelivered: vi.fn<(fileId: number, message: string) => void>(),
      printers: [aPrinter({ id: 7, name: "QIDI Plus4", provider: "moonraker" })],
      materialStates: [
        {
          printer_id: 7,
          updated_at: "2026-01-01T04:30:00Z",
          provider_sync_enabled: true,
          slots: [box(1, "loaded", 7), box(2, "empty", null)],
          tools: [],
        } satisfies PrinterMaterialStateRead,
      ],
    });

    const unit = await screen.findByRole("region", { name: "QIDI Box 1" });
    expect(
      within(unit)
        .getAllByRole("listitem")
        .map((slot) => slot.textContent),
    ).toEqual(["1Slot 1Loaded", "2Slot 2empty"]);
  });

  it("shows what the CFS reports in each slot", async () => {
    const slot = (position: string, over: Partial<MaterialSlotRead>): MaterialSlotRead => ({
      label: `CFS 1 slot ${position}`,
      slot_key: `creality_cfs:1:${position}`,
      presence_basis: "unknown",
      source: "creality_cfs",
      confidence: "provider_reported",
      observed_at: "2026-01-01T04:30:00Z",
      stale: false,
      state: "loaded",
      material_type: null,
      material_brand: null,
      color_hex: null,
      spool_id: null,
      spool_name: null,
      spool_filament_id: null,
      tool_key: null,
      ...over,
    });
    renderPanel({
      open: true,
      initialDeliveryMode: "queue",
      onDelivered: vi.fn<(fileId: number, message: string) => void>(),
      printers: [aPrinter({ id: 7, name: "Creality K2", provider: "moonraker" })],
      materialStates: [
        {
          printer_id: 7,
          updated_at: "2026-01-01T04:30:00Z",
          provider_sync_enabled: true,
          slots: [
            slot("A", { material_type: "PLA", color_hex: "#000000" }),
            slot("B", { state: "unknown" }),
          ],
          tools: [],
        },
      ],
    });

    const unit = await screen.findByRole("region", { name: "CFS 1" });
    expect(
      within(unit)
        .getAllByRole("listitem")
        .map((slot) => slot.textContent),
    ).toEqual(["BlackASlot APLA", "BSlot Bunknown"]);
    expect(within(unit).getByTitle("Black")).toBeVisible();
  });

  it("shows recorded Moonraker slots when inventory is off", async () => {
    renderPanel({
      open: true,
      initialDeliveryMode: "queue",
      onDelivered: vi.fn<(fileId: number, message: string) => void>(),
      printers: [aPrinter({ id: 7, name: "Farm printer", provider: "moonraker" })],
      materialStates: [
        {
          printer_id: 7,
          updated_at: "2026-01-01T04:30:00Z",
          provider_sync_enabled: true,
          slots: [
            {
              label: "Moonraker active spool",
              slot_key: "tool0",
              source: "moonraker_spoolman",
              presence_basis: "unknown",
              confidence: "externally_tracked",
              observed_at: "2026-01-01T04:30:00Z",
              stale: true,
              state: "unknown",
              material_type: null,
              material_brand: null,
              color_hex: null,
              spool_id: null,
              spool_name: null,
              spool_filament_id: null,
              tool_key: "tool0",
              external_spool_id: 7,
            },
          ],
          tools: [],
        } satisfies PrinterMaterialStateRead,
      ],
    });
    const recorded = await screen.findByRole("region", { name: "Recorded printer slots" });
    expect(within(recorded).getByText("Moonraker reported Spoolman #7 (unverified)")).toBeVisible();

    await userEvent.click(screen.getByRole("radio", { name: "Group" }));
    expect(
      screen.queryByRole("region", { name: "Recorded printer slots" }),
    ).not.toBeInTheDocument();
  });

  it("keeps recorded AMS slots visible beside feed choices", async () => {
    const { client } = renderPanel({
      open: true,
      initialDeliveryMode: "queue",
      onDelivered: vi.fn<(fileId: number, message: string) => void>(),
      preselectPlate: 2,
      filename: "project.gcode.3mf",
      plates: [2],
      printers: [aPrinter({ id: 7, name: "Farm printer", provider: "bambu_lan" })],
      materialStates: [
        {
          printer_id: 7,
          updated_at: "2026-01-01T04:30:00Z",
          provider_sync_enabled: true,
          slots: [
            {
              label: "Mismatched AMS slot",
              slot_key: "ams:0:1",
              source: "bambu_ams",
              presence_basis: "unknown",
              confidence: "provider_reported",
              observed_at: "2026-01-01T04:30:00Z",
              state: "loaded",
              material_type: "ABS",
              material_brand: null,
              color_hex: "#0000FF",
              spool_id: null,
              spool_name: null,
              spool_filament_id: null,
              tool_key: null,
              stale: false,
            },
          ],
          tools: [],
        } satisfies PrinterMaterialStateRead,
      ],
    });
    act(() => {
      client.setQueryData(["gcode-plates", 42], {
        plates: [2],
        filaments_by_plate: {
          2: [{ tool_index: 0, material_type: "PLA", color_hex: "#FF0000", used_g: 40 }],
        },
      });
    });
    expect(await screen.findByText("Filament feeds")).toBeVisible();
    const ams = await screen.findByRole("region", { name: "AMS A" });
    expect(within(ams).getByRole("listitem")).toHaveTextContent("A2ABS");
  });

  it("compares a spool with the selected plate estimate", async () => {
    const { client } = renderPanel({
      open: true,
      preselectPlate: 2,
      filename: "project.gcode.3mf",
      metadata: weighing(950),
      plates: [2],
      spools: [aSpool({ remaining_weight: 150 })],
    });
    act(() =>
      client.setQueryData(["gcode-plates", 42], {
        plates: [2],
        plate_metadata: [{ number: 2, metadata: { filament_weight_g: 250 } }],
      }),
    );
    await userEvent.click(screen.getByRole("button", { name: "Spool" }));
    await userEvent.click(await screen.findByRole("option", { name: /PLA Red/ }));
    expect(await screen.findByText(/needs ~250g/)).toBeVisible();
    expect(screen.queryByText(/needs ~950g/)).toBeNull();
  });

  it("shows each named plate with its own estimates", async () => {
    const { client } = renderPanel({ open: true, filename: "project.gcode.3mf", plates: [2, 10] });
    act(() => {
      client.setQueryData(["gcode-plates", 42], {
        plates: [2, 10],
        identities: [{ number: 2, name: "Wall mount" }],
        plate_metadata: [
          { number: 2, metadata: aMetadata({ estimated_time_s: 2465, filament_weight_g: 13.03 }) },
        ],
      });
    });
    expect(
      await screen.findByRole("radio", { name: /Plate 02.*Wall mount.*41m 5s.*13.03 g/ }),
    ).toBeVisible();
  });

  it.each(["send", "queue"] as const)("carries the inspected plate into %s", async (mode) => {
    renderPanel({
      open: true,
      preselectPlate: 10,
      initialDeliveryMode: mode,
      filename: "project.gcode.3mf",
      plates: [2, 10],
    });
    expect(await screen.findByRole("group", { name: "Sliced plate" })).toHaveTextContent(
      "Plate 10",
    );
    await userEvent.click(screen.getByRole("radio", { name: /^Plate 02/ }));
    expect(screen.getByRole("radio", { name: /^Plate 02/ })).toBeChecked();
  });
  it("carries the preview plate into Prepare print while requiring a printer", async () => {
    const onDelivered = vi.fn<(fileId: number, message: string) => void>();
    renderPanel({
      open: true,
      onDelivered,
      preselectPlate: 10,
      filename: "project.gcode.3mf",
      plates: [2, 10],
      printers: [printer, aPrinter({ id: 9, name: "Second printer" })],
    });
    expect(
      await screen.findByRole("radio", { name: /Plate 10.*Selected in preview/ }),
    ).toBeChecked();
    expect(await screen.findByText("Choose a printer to continue.")).toBeVisible();
    expect(screen.getByRole("button", { name: "Send to printer" })).toBeDisabled();
  });

  it("requires a choice when several plates exist", async () => {
    renderPanel({ open: true, filename: "project.gcode.3mf", plates: [2, 10] });
    for (const choice of await screen.findAllByRole("radio", { name: /^Plate / })) {
      expect(choice).not.toBeChecked();
    }
    expect(screen.getByRole("button", { name: "Send to printer" })).toBeDisabled();
    expect(sendToPrinter).not.toHaveBeenCalled();
  });

  it("submits the chosen plate to the printer", async () => {
    sendToPrinter.mockResolvedValue(queuedJob);
    renderPanel({ open: true, filename: "project.GCODE.3MF", plates: [2, 10] });
    await userEvent.click(await screen.findByRole("radio", { name: /^Plate 10/ }));
    await userEvent.click(screen.getByRole("button", { name: "Send to printer" }));
    await waitFor(() =>
      expect(sendToPrinter).toHaveBeenCalledWith(
        7,
        expect.objectContaining({ file_id: 42, plate_index: 10, start_print: false }),
      ),
    );
  });

  it("accepts a corrected quantity after invalid input", async () => {
    renderPanel({ open: true, initialDeliveryMode: "queue" });
    const copies = screen.getByRole("spinbutton", { name: "Copies" });
    const submit = screen.getByRole("button", { name: "Add to queue" });
    for (const value of ["", "0", "-1", "1.5"]) {
      await userEvent.clear(copies);
      if (value) await userEvent.type(copies, value);
      expect(copies).toHaveAttribute("aria-invalid", "true");
      expect(copies).toHaveAccessibleDescription("Enter a whole number of copies, at least 1.");
      expect(submit).toBeDisabled();
    }
    expect(createFleetBatch).not.toHaveBeenCalled();
    expect(enqueueFleetJob).not.toHaveBeenCalled();
    await userEvent.clear(copies);
    await userEvent.type(copies, "2");
    expect(submit).toBeEnabled();
  });

  it("queues the chosen plate", async () => {
    renderPanel({
      open: true,
      initialDeliveryMode: "queue",
      filename: "project.gcode.3mf",
      plates: [2, 10],
    });
    await userEvent.click(await screen.findByRole("radio", { name: /^Plate 02/ }));
    await userEvent.click(screen.getByRole("button", { name: "Add to queue" }));
    await waitFor(() =>
      expect(enqueueFleetJob).toHaveBeenCalledWith(
        expect.objectContaining({ file_id: 42, plate_index: 2 }),
        requestId,
      ),
    );
  });

  it("requires a new plate choice after changing revisions", async () => {
    const { client } = renderPanel({
      open: true,
      plates: [2, 10],
      files: [
        aRevision({
          id: 42,
          file_type: "gcode",
          original_filename: "first.gcode.3mf",
          is_recommended: true,
          gcode_revision_number: 1,
        }),
        aRevision({
          id: 43,
          file_type: "gcode",
          original_filename: "second.gcode.3mf",
          is_recommended: false,
          gcode_revision_number: 2,
        }),
      ],
    });
    client.setQueryData(["gcode-plates", 43], { plates: [2, 10] });
    await userEvent.click(await screen.findByRole("radio", { name: /^Plate 10/ }));
    await userEvent.click(screen.getByRole("button", { name: /^Revision$/ }));
    await userEvent.click(await screen.findByRole("option", { name: /^Rev 2/ }));
    for (const choice of await screen.findAllByRole("radio", { name: /^Plate / })) {
      expect(choice).not.toBeChecked();
    }
    expect(screen.getByRole("button", { name: "Send to printer" })).toBeDisabled();
    expect(sendToPrinter).not.toHaveBeenCalled();
  });

  it("batches the chosen plate", async () => {
    renderPanel({
      open: true,
      initialDeliveryMode: "queue",
      filename: "project.gcode.3mf",
      plates: [2, 10],
    });
    await userEvent.click(await screen.findByRole("radio", { name: /^Plate 10/ }));
    await userEvent.clear(screen.getByLabelText("Copies"));
    await userEvent.type(screen.getByLabelText("Copies"), "3");
    await userEvent.click(screen.getByRole("button", { name: "Add to queue" }));
    await waitFor(() =>
      expect(createFleetBatch).toHaveBeenCalledWith(
        expect.objectContaining({ file_id: 42, plate_index: 10, quantity: 3 }),
        requestId,
      ),
    );
  });

  it("selects the only available sliced plate", async () => {
    renderPanel({ open: true, filename: "project.gcode.3mf", plates: [10] });
    expect(await screen.findByRole("group", { name: "Sliced plate" })).toHaveTextContent(
      "Plate 10",
    );
    await waitFor(() =>
      expect(screen.getByRole("button", { name: "Send to printer" })).toBeEnabled(),
    );
  });

  it("blocks unsliced archives", async () => {
    renderPanel({ open: true, filename: "project.gcode.3mf", plates: [] });
    expect(await screen.findByRole("alert")).toHaveTextContent("This 3MF has no sliced G-code");
    expect(screen.getByRole("button", { name: "Send to printer" })).toBeDisabled();
  });
});
