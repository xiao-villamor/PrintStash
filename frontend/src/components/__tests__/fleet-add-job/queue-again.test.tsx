/** Repeating a completed print must keep its saved Revision, plate and destination through explicit operator confirmation. */
import "@testing-library/jest-dom/vitest";
import { act, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it } from "vitest";
import { FleetQueueAgainAction } from "@/components/fleet-add-job";
import { clearLogin } from "@/lib/auth-store";
import { queryKeys } from "@/lib/query-client";
import {
  aModel,
  aPrinter,
  aPrintJob,
  aRevision,
  aSpool,
  aSpoolmanStatus,
  FROZEN_NOW,
  printerAccess,
  printerCapabilities,
} from "@/test-support/factories";
import {
  adminSession,
  json,
  memberSession,
  renderApp,
  type RouteTable,
} from "@/test-support/render";
import type {
  CompatibilityRead,
  PrinterMaterialStateRead,
  PrinterRead,
  PrintJobRead,
  PrintJobSpoolsRead,
} from "@/types";

const printer = aPrinter({ id: 8, name: "Workshop" });
const revision = aRevision({ id: 7, model_id: 13, revision_label: "First print" });
const recommended = aRevision({
  ...revision,
  id: 9,
  revision_label: "New recommendation",
  is_recommended: true,
});
const model = aModel({
  id: 13,
  name: "Bracket",
  effective_role: "edit",
  files: [recommended, revision],
});
const completed = aPrintJob({
  id: 10,
  model_id: model.id,
  file_id: revision.id,
  printer_id: printer.id,
  state: "completed",
  started_at: FROZEN_NOW,
});
const compatibility: CompatibilityRead = {
  file_id: revision.id,
  requirements: [],
  nozzle_diameter_mm: null,
  printers: [
    {
      printer_id: printer.id,
      verdict: "unknown",
      reasons: [],
      missing_materials: [],
      color_advisories: [],
    },
  ],
};

function setup(
  job: PrintJobRead = completed,
  routes: RouteTable = {},
  destination: PrinterRead = printer,
  auth = memberSession(),
) {
  return renderApp(<FleetQueueAgainAction job={job} printer={destination} />, {
    auth,
    routes: {
      "GET /api/v1/models/13": json(model),
      "POST /api/v1/fleet/compatibility": json(compatibility),
      "POST /api/v1/fleet/queue": json(aPrintJob({ ...completed, id: 11, state: "queued" })),
      ...routes,
    },
  });
}

beforeEach(() => localStorage.clear());

describe("Queue again", () => {
  it("opens the exact saved Revision without creating a job", async () => {
    const app = setup();
    await waitFor(() => expect(screen.getByRole("button", { name: "Queue again" })).toBeEnabled());
    await userEvent.click(screen.getByRole("button", { name: "Queue again" }));

    expect(await screen.findByText("Bracket · First print")).toBeVisible();
    expect(screen.getByText("Workshop")).toBeVisible();
    expect(screen.queryByText(/New recommendation/)).not.toBeInTheDocument();
    expect(app.requestsWithMethod("POST")).toHaveLength(0);
  });

  it("submits the saved Revision to the same printer after confirmation", async () => {
    const app = setup();
    await waitFor(() => expect(screen.getByRole("button", { name: "Queue again" })).toBeEnabled());
    await userEvent.click(screen.getByRole("button", { name: "Queue again" }));
    const save = await screen.findByRole("button", { name: "Add to queue" });
    await waitFor(() => expect(save).toBeEnabled());
    await userEvent.click(save);

    await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
    const [check, queue] = app.requestsWithMethod("POST");
    expect(check?.url).toMatch(/\/fleet\/compatibility$/);
    expect(queue?.url).toMatch(/\/fleet\/queue$/);
    expect(JSON.parse(queue?.body ?? "{}")).toEqual({
      file_id: revision.id,
      printer_id: printer.id,
      strategy: "manual",
      target_group: null,
      priority: "normal",
      compatibility_policy: "safe",
    });
  });

  it.each([
    ["active print", aPrintJob({ ...completed, state: "printing" })],
    ["queued attempt", aPrintJob({ ...completed, state: "queued" })],
    ["transfer-only job", aPrintJob({ ...completed, started_at: null })],
    [
      "remote-only print",
      aPrintJob({ ...completed, source: "external", artifact_evidence: "metadata_only" }),
    ],
    [
      "captured remote archive",
      aPrintJob({ ...completed, source: "external", artifact_evidence: "gcode_archived" }),
    ],
    ["multipart build attempt", aPrintJob({ ...completed, batch_id: 2, copy_index: 1 })],
    ["different printer", aPrintJob({ ...completed, printer_id: 4 })],
  ] as const)("omits the action for a %s", (_label, job) => {
    const app = setup(job);
    expect(screen.queryByRole("button", { name: "Queue again" })).not.toBeInTheDocument();
    expect(app.requests()).toHaveLength(0);
  });

  it.each([
    ["failed print", aPrintJob({ ...completed, state: "failed" })],
    ["cancelled print", aPrintJob({ ...completed, state: "cancelled" })],
    ["run imported from the printer", aPrintJob({ ...completed, source: "printer_history" })],
    ["print logged by hand", aPrintJob({ ...completed, source: "manual", started_at: null })],
  ] as const)("offers the action for a %s", async (_label, job) => {
    setup(job);
    await waitFor(() => expect(screen.getByRole("button", { name: "Queue again" })).toBeEnabled());
  });

  it("omits the action for a view-only printer grant", () => {
    setup(completed, {}, aPrinter({ ...printer, access: printerAccess({ can_print: false }) }));
    expect(screen.queryByRole("button", { name: "Queue again" })).not.toBeInTheDocument();
  });

  it.each([
    ["Model access denied", json({ detail: "collection_permission_denied" }, 403)],
    ["Model missing", json({ detail: "model_not_found" }, 404)],
    ["Model view grant", json(aModel({ ...model, effective_role: "view" }))],
    ["different Model", json(aModel({ ...model, id: 14 }))],
    ["missing exact Revision", json(aModel({ ...model, files: [recommended] }))],
    [
      "wrong Revision type",
      json(aModel({ ...model, files: [aRevision({ ...revision, file_type: "stl" })] })),
    ],
    [
      "wrong Revision owner",
      json(aModel({ ...model, files: [aRevision({ ...revision, model_id: 14 })] })),
    ],
  ] as const)("disables the action with %s", async (_label, response) => {
    const app = setup(completed, { "GET /api/v1/models/13": response });
    await waitFor(() => expect(app.client.isFetching()).toBe(0));
    expect(screen.getByRole("button", { name: "Queue again" })).toBeDisabled();
    expect(app.requestsWithMethod("POST")).toHaveLength(0);
  });

  it("disables binary G-code for a text-only printer", async () => {
    const app = setup(
      completed,
      {
        "GET /api/v1/models/13": json(
          aModel({
            ...model,
            files: [aRevision({ ...revision, original_filename: "bracket.BGCODE" })],
          }),
        ),
      },
      aPrinter({
        ...printer,
        capabilities: printerCapabilities({ accepted_print_formats: ["gcode_text"] }),
      }),
    );
    await waitFor(() => expect(app.client.isFetching()).toBe(0));
    expect(screen.getByRole("button", { name: "Queue again" })).toBeDisabled();
  });

  it("keeps Save disabled when the saved plate no longer exists", async () => {
    setup(aPrintJob({ ...completed, plate_index: 4 }), {
      "GET /api/v1/models/13": json(
        aModel({
          ...model,
          files: [aRevision({ ...revision, original_filename: "bracket.gcode.3mf" })],
        }),
      ),
      "GET /api/v1/files/7/gcode-plates": json({
        plates: [1, 2],
        plate_metadata: [],
        identities: [],
      }),
    });
    await waitFor(() => expect(screen.getByRole("button", { name: "Queue again" })).toBeEnabled());
    await userEvent.click(screen.getByRole("button", { name: "Queue again" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("This Revision cannot be queued");
    expect(screen.getByRole("button", { name: "Add to queue" })).toBeDisabled();
  });

  it("keeps Save disabled if the Model grant is revoked while the dialog opens", async () => {
    const pending = Promise.withResolvers<Response>();
    let initialRead = true;
    const app = setup(completed, {
      "GET /api/v1/models/13": () => {
        if (!initialRead) return pending.promise;
        initialRead = false;
        return json(model);
      },
    });
    await waitFor(() => expect(screen.getByRole("button", { name: "Queue again" })).toBeEnabled());
    await userEvent.click(screen.getByRole("button", { name: "Queue again" }));
    expect(screen.getByRole("button", { name: "Add to queue" })).toBeDisabled();

    await act(async () => pending.resolve(json(aModel({ ...model, effective_role: "view" }))));
    expect(await screen.findByRole("alert")).toHaveTextContent("This Revision cannot be queued");
    expect(screen.getByRole("button", { name: "Add to queue" })).toBeDisabled();
    expect(app.requestsWithMethod("POST")).toHaveLength(0);
  });

  it("retires the confirmation when its session ends", async () => {
    const pending = Promise.withResolvers<Response>();
    const app = setup(completed, { "POST /api/v1/fleet/compatibility": () => pending.promise });
    await waitFor(() => expect(screen.getByRole("button", { name: "Queue again" })).toBeEnabled());
    await userEvent.click(screen.getByRole("button", { name: "Queue again" }));
    const save = await screen.findByRole("button", { name: "Add to queue" });
    await waitFor(() => expect(save).toBeEnabled());
    await userEvent.click(save);
    await act(async () => clearLogin());
    await act(async () => pending.resolve(json(compatibility)));
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    expect(app.requestsWithMethod("POST")).toHaveLength(1);
  });
});

describe("Queue again with spools", () => {
  const selectionTarget = `spoolman-target-e${"a".repeat(32)}-v2`;
  const red = aSpool({ selection_target: selectionTarget });
  const blue = aSpool({
    id: 15,
    filament_id: 5,
    filament_name: "PLA Blue",
    selection_target: selectionTarget,
  });
  const twoTools: CompatibilityRead = {
    ...compatibility,
    requirements: [
      { tool_index: 0, material_type: "PLA", color_hex: "#FF0000" },
      { tool_index: 1, material_type: "PLA", color_hex: "#0000FF" },
    ],
  };
  const previousPlan: PrintJobSpoolsRead = {
    selection_target: selectionTarget,
    planned: [
      { tool_index: 0, spool_id: 12, spool_name: "PLA Red", spool_filament_id: 4 },
      { tool_index: 1, spool_id: 15, spool_name: "PLA Blue", spool_filament_id: 5 },
    ],
    reported: [{ provider: "spoolman", spool_id: 12, spool_name: null, spool_filament_id: null }],
  };
  const noSlots: PrinterMaterialStateRead = {
    printer_id: printer.id,
    updated_at: FROZEN_NOW,
    provider_sync_enabled: false,
    tools: [],
    slots: [],
  };

  function spoolRoutes(routes: RouteTable = {}): RouteTable {
    return {
      "GET /api/v1/spoolman": json(aSpoolmanStatus()),
      "GET /api/v1/spoolman/spools": json([red, blue]),
      "POST /api/v1/fleet/compatibility": json(twoTools),
      "GET /api/v1/printers/8/material-state": json(noSlots),
      "GET /api/v1/fleet/queue/10/spools": json(previousPlan),
      ...routes,
    };
  }

  function setupWithInventory(job: PrintJobRead, routes: RouteTable) {
    return setup(job, routes, printer, adminSession());
  }

  async function openRepeat() {
    await waitFor(() => expect(screen.getByRole("button", { name: "Queue again" })).toBeEnabled());
    await userEvent.click(screen.getByRole("button", { name: "Queue again" }));
    return screen.findByRole("group", { name: "Spools" });
  }

  async function submittedQueue(app: ReturnType<typeof setupWithInventory>) {
    const save = screen.getByRole("button", { name: "Add to queue" });
    await waitFor(() => expect(save).toBeEnabled());
    await userEvent.click(save);
    await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
    const queue = app.requestsWithMethod("POST").find((r) => r.url.endsWith("/fleet/queue"));
    return JSON.parse(queue?.body ?? "{}");
  }

  it("offers each tool the spool it used last time", async () => {
    setupWithInventory(completed, spoolRoutes());

    const spools = await openRepeat();

    await waitFor(() =>
      expect(within(spools).getByRole("button", { name: /Tool 0/ })).toHaveTextContent("PLA Red"),
    );
    expect(within(spools).getByRole("button", { name: /Tool 1/ })).toHaveTextContent("PLA Blue");
  });

  it("queues a new attempt with the confirmed plan", async () => {
    const app = setupWithInventory(completed, spoolRoutes());
    const spools = await openRepeat();
    await waitFor(() =>
      expect(within(spools).getByRole("button", { name: /Tool 1/ })).toHaveTextContent("PLA Blue"),
    );

    const body = await submittedQueue(app);

    expect(body.spool_plan).toEqual(previousPlan.planned);
    expect(body.spool_selection_target).toBe(selectionTarget);
    expect(body).not.toHaveProperty("spool_id");
  });

  it("submits the spool the operator changed a tool to", async () => {
    const app = setupWithInventory(completed, spoolRoutes());
    const spools = await openRepeat();
    const tool1 = within(spools).getByRole("button", { name: /Tool 1/ });
    await waitFor(() => expect(tool1).toHaveTextContent("PLA Blue"));

    await userEvent.click(tool1);
    await userEvent.click(await screen.findByRole("option", { name: /No spool/ }));
    const body = await submittedQueue(app);

    expect(body.spool_plan).toEqual([previousPlan.planned[0]]);
  });

  it("shows a named hint for a previous plan without proof", async () => {
    const app = setupWithInventory(
      completed,
      spoolRoutes({
        "GET /api/v1/fleet/queue/10/spools": json({
          planned: previousPlan.planned,
          reported: previousPlan.reported,
        }),
      }),
    );
    const spools = await openRepeat();

    expect(await within(spools).findByText(/Previously selected spool: PLA Red/)).toBeVisible();
    expect(within(spools).getByRole("button", { name: /Tool 0/ })).toHaveTextContent("No spool");
    const body = await submittedQueue(app);
    expect(body).not.toHaveProperty("spool_selection_target");
    expect(body).not.toHaveProperty("spool_plan");
  });

  it("requires explicit recovery for each changed choice in a repeat plan", async () => {
    const app = setupWithInventory(completed, spoolRoutes());
    const spools = await openRepeat();
    const tool0 = within(spools).getByRole("button", { name: /Tool 0/ });
    const tool1 = within(spools).getByRole("button", { name: /Tool 1/ });
    await waitFor(() => expect(tool0).toHaveTextContent("PLA Red"));
    const latestTarget = `spoolman-target-e${"b".repeat(32)}-v3`;
    act(() =>
      app.client.setQueryData(queryKeys.spools, [
        { ...red, selection_target: latestTarget },
        { ...blue, selection_target: latestTarget },
      ]),
    );
    const submit = screen.getByRole("button", { name: "Add to queue" });
    expect(await within(spools).findByText(/The selection for PLA Red/)).toBeVisible();
    expect(submit).toBeDisabled();

    await userEvent.click(tool0);
    await userEvent.click(await screen.findByRole("option", { name: /PLA Red/ }));
    expect(submit).toBeDisabled();
    await userEvent.click(tool1);
    await userEvent.click(await screen.findByRole("option", { name: "No spool" }));

    const body = await submittedQueue(app);
    expect(body.spool_plan).toEqual([previousPlan.planned[0]]);
    expect(body.spool_selection_target).toBe(latestTarget);
  });

  it("does not load inventory for a user with only printer rights", async () => {
    const app = setup(completed, spoolRoutes());
    await userEvent.click(await screen.findByRole("button", { name: "Queue again" }));
    await screen.findByRole("button", { name: "Add to queue" });
    expect(screen.queryByRole("group", { name: "Spools" })).toBeNull();
    expect(app.requestsWithMethod("GET").some(({ url }) => url.includes("/spoolman"))).toBe(false);
  });

  it("leaves a spool that left the inventory unset", async () => {
    const app = setupWithInventory(
      completed,
      spoolRoutes({ "GET /api/v1/spoolman/spools": json([red]) }),
    );

    const spools = await openRepeat();

    expect(
      await within(spools).findByText(
        "Previous spool PLA Blue (#15) is no longer in the inventory.",
      ),
    ).toBeVisible();
    const body = await submittedQueue(app);
    expect(body.spool_plan).toEqual([previousPlan.planned[0]]);
  });

  it("keeps recorded slots independent of matching inventory IDs", async () => {
    setupWithInventory(
      completed,
      spoolRoutes({
        "GET /api/v1/printers/8/material-state": json({
          ...noSlots,
          slots: [
            {
              slot_key: "tool0",
              label: "Tool 0",
              tool_key: "tool0",
              state: "loaded",
              source: "moonraker_spoolman",
              confidence: "externally_tracked",
              material_type: "PLA",
              material_brand: null,
              color_hex: null,
              spool_id: 12,
              spool_name: "Unrelated PETG",
              spool_filament_id: 4,
              observed_at: "2026-01-01T04:30:00",
              stale: false,
            },
          ],
        }),
      }),
    );

    const spools = await openRepeat();

    await userEvent.click(await screen.findByText("Recorded printer slots"));
    expect(screen.getByText(/^Tracked spool · #12 · Unrelated PETG/)).toBeVisible();
    const observedAt = "2026-01-01T04:30:00.000Z";
    expect(screen.getByText(new Date(observedAt).toLocaleString("en"))).toHaveAttribute(
      "datetime",
      observedAt,
    );
    expect(within(spools).queryByText(/not loaded on this printer/)).toBeNull();
  });

  it("creates no attempt until the operator submits", async () => {
    const app = setupWithInventory(completed, spoolRoutes());

    await openRepeat();

    expect(app.requestsWithMethod("POST").some((r) => r.url.endsWith("/fleet/queue"))).toBe(false);
  });

  it("offers a retry when the spool list cannot be read", async () => {
    let reads = 0;
    setupWithInventory(
      completed,
      spoolRoutes({
        "GET /api/v1/spoolman/spools": () =>
          ++reads === 1
            ? json(
                {
                  detail: { code: "spoolman_unavailable", reason: "http", http_status: 401 },
                },
                503,
              )
            : json([red, blue]),
      }),
    );
    await waitFor(() => expect(screen.getByRole("button", { name: "Queue again" })).toBeEnabled());
    await userEvent.click(screen.getByRole("button", { name: "Queue again" }));

    expect(await screen.findByText("Couldn't load Spoolman spools.")).toBeInTheDocument();
    expect(screen.queryByRole("group", { name: "Spools" })).not.toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Retry" }));

    const spools = await screen.findByRole("group", { name: "Spools" });
    await waitFor(() =>
      expect(within(spools).getByRole("button", { name: /Tool 0/ })).toHaveTextContent("PLA Red"),
    );
    expect(screen.queryByText("Couldn't load Spoolman spools.")).toBeNull();
  });

  it("leaves the spool section out when Spoolman is off", async () => {
    const app = setupWithInventory(
      completed,
      spoolRoutes({ "GET /api/v1/spoolman": json(aSpoolmanStatus({ enabled: false })) }),
    );
    await waitFor(() => expect(screen.getByRole("button", { name: "Queue again" })).toBeEnabled());
    await userEvent.click(screen.getByRole("button", { name: "Queue again" }));
    await screen.findByRole("button", { name: "Add to queue" });

    expect(screen.queryByRole("group", { name: "Spools" })).not.toBeInTheDocument();
    expect(app.requests().some((r) => r.url.endsWith("/spools"))).toBe(false);
  });
});
