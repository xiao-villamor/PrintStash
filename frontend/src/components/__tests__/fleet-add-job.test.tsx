/** Queue creation retains real revision/target context through permission, compatibility and session edges. */
import "@testing-library/jest-dom/vitest";
import { act, fireEvent, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { FleetAddJobDialog } from "@/components/fleet-add-job";
import { localMinute, startTime } from "@/features/printers/start-schedule";
import {
  aCardRevision,
  aModel,
  aModelListItem,
  aPrinter,
  aPrintJob,
  aRevision,
  aSpool,
  aSpoolmanStatus,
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
import { clearLogin } from "@/lib/auth-store";
import { queryKeys } from "@/lib/query-client";
import type { CompatibilityRead, PrinterRead } from "@/types";

const file = aRevision({ id: 7, model_id: 1, gcode_revision_number: 1, is_recommended: true });
const model = aModel({ id: 1, name: "Bracket", files: [file] });
const printer = aPrinter({ id: 8, name: "Workshop" });
function report(verdict: "compatible" | "unknown" | "mismatch" = "unknown"): CompatibilityRead {
  return {
    file_id: 7,
    requirements: [],
    nozzle_diameter_mm: null,
    printers: [
      { printer_id: 8, verdict, reasons: [], missing_materials: [], color_advisories: [] },
    ],
  };
}
function setup(
  routes: RouteTable = {},
  printers: PrinterRead[] = [printer],
  member = false,
  fixedPrinterId?: number,
) {
  const onClose = vi.fn<() => void>();
  return {
    onClose,
    ...renderApp(
      <FleetAddJobDialog
        open
        onClose={onClose}
        printers={printers}
        fixedPrinterId={fixedPrinterId}
      />,
      {
        auth: member ? memberSession() : adminSession({ verified: true }),
        routes: {
          "GET /api/v1/models/page": json({
            items: [aModelListItem({ id: 1, name: "Bracket" })],
            total: 1,
            next_cursor: null,
          }),
          "GET /api/v1/models/1": json(model),
          "GET /api/v1/fleet/failed-destination": json(null),
          "POST /api/v1/fleet/compatibility": json(report()),
          "POST /api/v1/fleet/queue": json(aPrintJob({ id: 9, file_id: 7, printer_id: 8 })),
          ...routes,
        },
      },
    ),
  };
}
async function selectRevision() {
  await userEvent.click(screen.getByRole("button", { name: "Model" }));
  await userEvent.click(await screen.findByRole("button", { name: "Bracket" }));
  await userEvent.click(await screen.findByRole("button", { name: /Revision 1/ }));
  await waitFor(() => expect(screen.getByRole("button", { name: "Add to queue" })).toBeEnabled());
}
beforeEach(() => localStorage.clear());

describe("Fleet Add to queue", () => {
  it("shows the state of the chosen printer beside its name", async () => {
    setup({}, [aPrinter({ id: 8, name: "Workshop", status: "ready", drain_mode: true })]);
    expect(screen.getByRole("button", { name: "Printer" })).toHaveTextContent(
      "WorkshopNo new jobs",
    );
  });

  it.each([
    ["is stopped", { drain_mode: true }],
    ["cannot start prints", { start_block: "bambu_several_nozzles_unsupported" }],
  ] as const)("does not start on a printer that %s", async (_why, stopped) => {
    const app = setup({}, [
      aPrinter({ id: 2, name: "Stopped", is_default: true, ...stopped }),
      printer,
    ]);
    await selectRevision();
    await userEvent.click(screen.getByRole("button", { name: "Add to queue" }));
    await waitFor(() => expect(app.onClose).toHaveBeenCalledOnce());

    const command = app.requestsWithMethod("POST").find(({ url }) => url.endsWith("/fleet/queue"));
    expect(JSON.parse(command?.body ?? "{}")).toMatchObject({ printer_id: 8 });
  });

  it("keeps automatic routing free of printer observation reads", async () => {
    const app = setup();
    await userEvent.click(screen.getByRole("radio", { name: "Group" }));
    await selectRevision();

    expect(
      screen.queryByRole("region", { name: "Recorded printer slots" }),
    ).not.toBeInTheDocument();
    expect(
      app
        .requestsWithMethod("GET")
        .filter(({ url }) => /\/material-state$|\/fleet\/queue\/[^/]+\/spools$/.test(url)),
    ).toEqual([]);
  });

  it("requires an explicit plate for a newly selected sliced Revision", async () => {
    const app = setup({
      "GET /api/v1/models/1": json({
        ...model,
        files: [{ ...file, original_filename: "bracket.gcode.3mf" }],
      }),
      "GET /api/v1/files/7/gcode-plates": json({
        plates: [1, 2],
        identities: [],
        plate_metadata: [],
      }),
    });
    await userEvent.click(screen.getByRole("button", { name: "Model" }));
    await userEvent.click(await screen.findByRole("button", { name: "Bracket" }));
    await userEvent.click(await screen.findByRole("button", { name: /Revision 1/ }));
    const save = screen.getByRole("button", { name: "Add to queue" });
    expect(save).toBeDisabled();
    await userEvent.click(await screen.findByRole("radio", { name: "Plate 02" }));
    await userEvent.click(save);
    await waitFor(() =>
      expect(
        app
          .requestsWithMethod("POST")
          .some(
            (r) => r.url.endsWith("/fleet/queue") && JSON.parse(r.body ?? "{}").plate_index === 2,
          ),
      ).toBe(true),
    );
  });
  it("queues a sliced plate with the options someone chose", async () => {
    const bambu = aPrinter({
      id: 8,
      name: "Workshop",
      provider: "bambu_lan",
      start_options: ["bed_levelling", "timelapse"],
    });
    const app = setup(
      {
        "GET /api/v1/models/1": json({
          ...model,
          files: [{ ...file, original_filename: "bracket.gcode.3mf" }],
        }),
        "GET /api/v1/files/7/gcode-plates": json({
          plates: [1, 2],
          identities: [],
          plate_metadata: [],
        }),
        "GET /api/v1/printers/8/material-state": json({
          printer_id: 8,
          updated_at: null,
          provider_sync_enabled: true,
          slots: [],
          tools: [],
        }),
      },
      [bambu],
    );
    await userEvent.click(screen.getByRole("button", { name: "Model" }));
    await userEvent.click(await screen.findByRole("button", { name: "Bracket" }));
    await userEvent.click(await screen.findByRole("button", { name: /Revision 1/ }));
    await userEvent.click(await screen.findByRole("radio", { name: "Plate 02" }));
    await userEvent.selectOptions(await screen.findByLabelText("Bed leveling"), "Off");
    await userEvent.click(screen.getByRole("button", { name: "Add to queue" }));
    await waitFor(() =>
      expect(
        app
          .requestsWithMethod("POST")
          .filter(({ url }) => url.endsWith("/fleet/queue"))
          .map(({ body }) => JSON.parse(body).start_options),
      ).toEqual([{ bed_levelling: false }]),
    );
  });

  it("selects a revision from an additional real cursor page", async () => {
    const app = setup({
      "GET /api/v1/models/page": (url) =>
        json(
          new URL(url, "http://test").searchParams.has("cursor")
            ? { items: [aModelListItem({ id: 1, name: "Bracket" })], total: 2, next_cursor: null }
            : {
                items: [aModelListItem({ id: 2, name: "Earlier model" })],
                total: 2,
                next_cursor: "next",
              },
        ),
    });
    await userEvent.click(screen.getByRole("button", { name: "Model" }));
    await userEvent.click(await screen.findByRole("button", { name: "Load more" }));
    await userEvent.click(await screen.findByRole("button", { name: "Bracket" }));
    await userEvent.click(await screen.findByRole("button", { name: /Revision 1/ }));
    expect(screen.getByRole("button", { name: "Add to queue" })).toBeEnabled();
    const request = app
      .requests()
      .find((request) => request.method === "GET" && request.url.includes("cursor=next"));
    expect(new URL(request?.url ?? "", "http://test").searchParams.get("limit")).toBe("24");
  });

  it("keeps binary-only targets unavailable for text G-code", async () => {
    setup({}, [
      aPrinter({
        ...printer,
        capabilities: printerCapabilities({ accepted_print_formats: ["bgcode_binary"] }),
      }),
    ]);
    await userEvent.click(screen.getByRole("button", { name: "Model" }));
    await userEvent.click(await screen.findByRole("button", { name: "Bracket" }));
    await userEvent.click(await screen.findByRole("button", { name: /Revision 1/ }));
    expect(screen.getByRole("button", { name: "Add to queue" })).toBeDisabled();
    expect(screen.queryByRole("option", { name: "Workshop" })).not.toBeInTheDocument();
  });

  it("sends administrator automatic routing to the existing queue owner", async () => {
    const app = setup();
    await selectRevision();
    await userEvent.click(screen.getByRole("radio", { name: "Group" }));
    await userEvent.click(screen.getByRole("button", { name: "Add to queue" }));
    await waitFor(() => expect(app.onClose).toHaveBeenCalledOnce());
    const command = app
      .requestsWithMethod("POST")
      .find((request) => request.url.endsWith("/fleet/queue"));
    expect(JSON.parse(command?.body ?? "{}")).toMatchObject({
      file_id: 7,
      strategy: "least_busy",
      compatibility_policy: "safe",
    });
    expect(JSON.parse(command?.body ?? "{}")).not.toHaveProperty("printer_id");
  });

  describe("a scheduled start", () => {
    const queued = (app: ReturnType<typeof setup>) =>
      JSON.parse(
        app.requestsWithMethod("POST").find(({ url }) => url.endsWith("/fleet/queue"))?.body ??
          "{}",
      );
    const inHours = (hours: number) => localMinute(new Date(Date.now() + hours * 3_600_000));

    it("queues a print for a chosen time", async () => {
      const app = setup();
      await selectRevision();
      await userEvent.click(screen.getByRole("radio", { name: "At a time" }));
      const at = inHours(8);
      fireEvent.change(screen.getByLabelText("Start at"), { target: { value: at } });
      expect(screen.getByText(`Starts ${startTime(new Date(at))}`)).toBeVisible();
      await userEvent.click(screen.getByRole("button", { name: "Add to queue" }));

      await waitFor(() => expect(app.onClose).toHaveBeenCalledOnce());
      expect(queued(app).start).toEqual({ mode: "at_time", at: new Date(at).toISOString() });
    });

    it("queues a print for the cheapest start before a latest time", async () => {
      const app = setup({
        "GET /api/v1/fleet/cheapest-start": json({
          status: "available",
          start_at: new Date(Date.now() + 3_600_000).toISOString(),
          saving_percent: 40,
          saving_amount: null,
          currency: "EUR",
        }),
      });
      await selectRevision();
      const cheapest = screen.getByRole("radio", { name: "When electricity is cheapest" });
      await waitFor(() => expect(cheapest).toBeEnabled());
      await userEvent.click(cheapest);
      const latest = inHours(30);
      fireEvent.change(screen.getByLabelText("Start no later than"), {
        target: { value: latest },
      });
      await userEvent.click(screen.getByRole("button", { name: "Add to queue" }));

      await waitFor(() => expect(app.onClose).toHaveBeenCalledOnce());
      expect(queued(app).start).toEqual({
        mode: "cheapest",
        latest_start_at: new Date(latest).toISOString(),
      });
    });

    it("leaves the start out of a print that starts as soon as possible", async () => {
      const app = setup();
      await selectRevision();
      await userEvent.click(screen.getByRole("button", { name: "Add to queue" }));

      await waitFor(() => expect(app.onClose).toHaveBeenCalledOnce());
      expect(queued(app)).not.toHaveProperty("start");
    });

    it("will not queue a print for a past time", async () => {
      setup();
      await selectRevision();
      await userEvent.click(screen.getByRole("radio", { name: "At a time" }));
      fireEvent.change(screen.getByLabelText("Start at"), {
        target: { value: "2020-01-01T00:00" },
      });

      expect(screen.getByRole("alert")).toHaveTextContent("Choose a time in the future.");
      expect(screen.getByRole("button", { name: "Add to queue" })).toBeDisabled();
    });

    it("words a start the server refused", async () => {
      setup({ "POST /api/v1/fleet/queue": json({ detail: "start_time_past" }, 409) });
      await selectRevision();
      await userEvent.click(screen.getByRole("radio", { name: "At a time" }));
      await userEvent.click(screen.getByRole("button", { name: "Add to queue" }));

      expect(await screen.findByRole("alert")).toHaveTextContent("Choose a time in the future.");
    });
  });

  it("keeps the detail printer as the manual destination even with another default", async () => {
    const app = setup(
      {},
      [aPrinter({ id: 2, name: "Default", is_default: true }), printer],
      false,
      8,
    );
    await selectRevision();
    expect(screen.queryByRole("group", { name: "Destination" })).not.toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Add to queue" }));
    await waitFor(() => expect(app.onClose).toHaveBeenCalledOnce());

    const command = app.requestsWithMethod("POST").find(({ url }) => url.endsWith("/fleet/queue"));
    expect(JSON.parse(command?.body ?? "{}")).toMatchObject({
      file_id: 7,
      printer_id: 8,
      strategy: "manual",
    });
  });

  it("blocks a targeted revision when the printer does not accept its format", async () => {
    setup(
      {},
      [
        aPrinter({ id: 2, name: "Default", is_default: true }),
        aPrinter({
          ...printer,
          capabilities: printerCapabilities({ accepted_print_formats: ["bgcode_binary"] }),
        }),
      ],
      false,
      8,
    );
    await userEvent.click(screen.getByRole("button", { name: "Model" }));
    await userEvent.click(await screen.findByRole("button", { name: "Bracket" }));
    await userEvent.click(await screen.findByRole("button", { name: /Revision 1/ }));

    expect(
      await screen.findByText("This Revision cannot be queued on this printer."),
    ).toBeVisible();
    expect(screen.getByRole("button", { name: "Add to queue" })).toBeDisabled();
  });

  it("guards a double gesture while compatibility is pending", async () => {
    const pending = Promise.withResolvers<Response>();
    const app = setup({
      "POST /api/v1/fleet/compatibility": async () => (await pending.promise).clone(),
    });
    const checks = () =>
      app
        .requestsWithMethod("POST")
        .filter((request) => request.url.endsWith("/fleet/compatibility")).length;
    await selectRevision();
    await waitFor(() => expect(checks()).toBe(1));
    await userEvent.dblClick(screen.getByRole("button", { name: "Add to queue" }));
    expect(checks()).toBe(2);
    await act(async () => pending.resolve(json(report())));
    await waitFor(() => expect(app.onClose).toHaveBeenCalledOnce());
    expect(
      app.requestsWithMethod("POST").filter((request) => request.url.endsWith("/fleet/queue")),
    ).toHaveLength(1);
  });

  it("keys a command by its content, so only an unchanged one repeats", async () => {
    const keys: (string | null)[] = [];
    let reply = () => Promise.reject<Response>(new TypeError("Failed to fetch"));
    const app = setup({
      "POST /api/v1/fleet/queue": (_url, init) => {
        keys.push(new Headers(init?.headers).get("Idempotency-Key"));
        return reply();
      },
    });
    await selectRevision();
    const submit = screen.getByRole("button", { name: "Add to queue" });

    await userEvent.click(submit);
    expect(await screen.findByRole("alert")).toBeVisible();
    await userEvent.click(submit);
    await waitFor(() => expect(keys).toHaveLength(2));
    await userEvent.click(screen.getByRole("radio", { name: "Rush" }));
    reply = () => Promise.resolve(json(aPrintJob({ id: 9, file_id: 7, printer_id: 8 })));
    await userEvent.click(submit);
    await waitFor(() => expect(app.onClose).toHaveBeenCalledOnce());

    expect(keys[0]).toMatch(/^[0-9a-f]{32}$/);
    expect(keys[1]).toBe(keys[0]);
    expect(keys[2]).not.toBe(keys[0]);
  });

  it("asks under a new key once the queue refuses the old one", async () => {
    const keys: (string | null)[] = [];
    setup({
      "POST /api/v1/fleet/queue": (_url, init) => {
        keys.push(new Headers(init?.headers).get("Idempotency-Key"));
        return json({ detail: "enqueue_request_conflict" }, 409);
      },
    });
    await selectRevision();
    const submit = screen.getByRole("button", { name: "Add to queue" });

    await userEvent.click(submit);
    expect(await screen.findByRole("alert")).toHaveTextContent("Check the queue");
    await userEvent.click(submit);
    await waitFor(() => expect(keys).toHaveLength(2));

    expect(keys[1]).not.toBe(keys[0]);
  });

  it("closes after a verified receipt without rereading the preview", async () => {
    const receipt = Promise.withResolvers<Response>();
    const spool = aSpool({ selection_target: `spoolman-target-e${"a".repeat(32)}-v2` });
    const app = setup({
      "GET /api/v1/spoolman": json(aSpoolmanStatus()),
      "GET /api/v1/spoolman/spools": json([spool]),
      "POST /api/v1/spoolman/reservations/preview": json({
        state: "no_plan",
        observation: { state: "not_required" },
      }),
      "POST /api/v1/fleet/queue": () => receipt.promise,
    });
    const queueWrites = () =>
      app.requestsWithMethod("POST").filter(({ url }) => url.endsWith("/fleet/queue"));
    const previews = () =>
      app.requestsWithMethod("POST").filter(({ url }) => url.endsWith("/reservations/preview"));

    await selectRevision();
    await userEvent.click(await screen.findByRole("button", { name: "Spool" }));
    await userEvent.click(await screen.findByRole("option", { name: /PLA Red/ }));
    await waitFor(() => expect(previews()).toHaveLength(1));
    await userEvent.click(screen.getByRole("button", { name: "Add to queue" }));
    await waitFor(() => expect(queueWrites()).toHaveLength(1));

    // The parent receives the close request while its controlled dialog is still mounted.
    await act(async () => receipt.resolve(json(aPrintJob({ id: 9, file_id: 7, printer_id: 8 }))));
    expect(app.onClose).toHaveBeenCalledOnce();
    expect(previews()).toHaveLength(1);
  });

  describe("a file whose last print failed", () => {
    const failedOn = aPrinter({ id: 7, name: "Neptune 4", status: "offline" });
    const other = aPrinter({ id: 8, name: "Neptune 4 Plus" });
    const lastFailure = json({ printer: { id: 7, name: "Neptune 4" } });
    const queued = (app: ReturnType<typeof setup>) =>
      app.requestsWithMethod("POST").filter(({ url }) => url.endsWith("/fleet/queue"));

    it("stays on the printer where it failed", async () => {
      setup({ "GET /api/v1/fleet/failed-destination": lastFailure }, [other, failedOn]);
      await selectRevision();

      expect(screen.getByRole("button", { name: "Printer" })).toHaveTextContent(
        /Neptune 4(?! Plus)/,
      );
      expect(screen.getByText("The last print of this file failed on Neptune 4.")).toBeVisible();
    });

    it("chooses no other printer when that one is gone", async () => {
      const app = setup({ "GET /api/v1/fleet/failed-destination": lastFailure }, [other]);
      await userEvent.click(screen.getByRole("button", { name: "Model" }));
      await userEvent.click(await screen.findByRole("button", { name: "Bracket" }));
      await userEvent.click(await screen.findByRole("button", { name: /Revision 1/ }));
      await screen.findByText("The last print of this file failed on Neptune 4.");

      expect(screen.getByRole("button", { name: "Add to queue" })).toBeDisabled();
      expect(queued(app)).toHaveLength(0);
    });

    it("asks before the queue opened from another printer takes it", async () => {
      const app = setup(
        {
          "GET /api/v1/printers/8": json(other),
          "GET /api/v1/fleet/failed-destination": lastFailure,
        },
        [other],
        false,
        8,
      );
      await selectRevision();
      await userEvent.click(screen.getByRole("button", { name: "Add to queue" }));

      expect(await screen.findByRole("dialog", { name: "Use another printer?" })).toBeVisible();
      expect(queued(app)).toHaveLength(0);
    });

    it.each([
      ["an administrator", false],
      ["a member", true],
    ])("queues on another printer only once %s confirms it", async (_who, member) => {
      const app = setup(
        { "GET /api/v1/fleet/failed-destination": lastFailure },
        [other, failedOn],
        member,
      );
      await selectRevision();
      await userEvent.click(screen.getByRole("button", { name: "Printer" }));
      await userEvent.click(await screen.findByRole("option", { name: /Neptune 4 Plus/ }));
      await userEvent.click(screen.getByRole("button", { name: "Add to queue" }));

      const review = within(await screen.findByRole("dialog", { name: "Use another printer?" }));
      expect(review.getByText(/failed on Neptune 4\..*Neptune 4 Plus/)).toBeVisible();
      expect(queued(app)).toHaveLength(0);

      await userEvent.click(review.getByRole("button", { name: "Use this printer" }));

      await waitFor(() => expect(queued(app)).toHaveLength(1));
      expect(JSON.parse(queued(app)[0].body ?? "{}")).toMatchObject({ printer_id: 8 });
    });
  });

  it("keeps the safe policy warning for a known mismatch", async () => {
    const app = setup({ "POST /api/v1/fleet/compatibility": json(report("mismatch")) });
    await selectRevision();
    await userEvent.click(screen.getByRole("button", { name: "Add to queue" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("does not match");
    expect(
      app.requestsWithMethod("POST").filter(({ url }) => url.endsWith("/fleet/queue")),
    ).toEqual([]);
  });

  it("enqueues the verified plan after mismatch review", async () => {
    const confirmation = "a".repeat(64);
    const spool = aSpool({ selection_target: `spoolman-target-e${"a".repeat(32)}-v2` });
    const assessment = report("mismatch");
    const app = setup({
      "GET /api/v1/spoolman": json(aSpoolmanStatus()),
      "GET /api/v1/spoolman/spools": json([spool]),
      "POST /api/v1/fleet/compatibility": json({
        ...assessment,
        printers: [
          {
            ...assessment.printers[0],
            reasons: ["nozzle_diameter_mismatch"],
            compatibility_confirmation: confirmation,
          },
        ],
      }),
    });
    const queueWrites = () =>
      app.requestsWithMethod("POST").filter(({ url }) => url.endsWith("/fleet/queue"));
    await selectRevision();
    await userEvent.click(await screen.findByRole("button", { name: "Spool" }));
    await userEvent.click(await screen.findByRole("option", { name: /PLA Red/ }));
    await userEvent.click(
      screen.getByRole("checkbox", { name: "Allow material or nozzle mismatch" }),
    );
    await userEvent.click(screen.getByRole("button", { name: "Add to queue" }));
    const review = await screen.findByRole("dialog", {
      name: "Print with a known material mismatch?",
    });
    expect(review).toHaveTextContent("Workshop");
    expect(queueWrites()).toEqual([]);
    await userEvent.click(screen.getByRole("button", { name: "Print anyway" }));
    await waitFor(() => expect(queueWrites()).toHaveLength(1));
    expect(JSON.parse(queueWrites()[0].body ?? "{}")).toMatchObject({
      file_id: 7,
      printer_id: 8,
      spool_selection_target: spool.selection_target,
      compatibility_policy: "allow_mismatch",
      compatibility_confirmation: confirmation,
    });
  });

  it("repeats a lost request under its key when the mismatch proof changes", async () => {
    const assessment = report("mismatch");
    let proof = "a".repeat(64);
    const writes: { key: string | null; body: string }[] = [];
    setup({
      "GET /api/v1/spoolman": json(aSpoolmanStatus()),
      "GET /api/v1/spoolman/spools": json([
        aSpool({ selection_target: `spoolman-target-e${"a".repeat(32)}-v2` }),
      ]),
      "POST /api/v1/fleet/compatibility": () =>
        json({
          ...assessment,
          printers: [
            {
              ...assessment.printers[0],
              reasons: ["nozzle_diameter_mismatch"],
              compatibility_confirmation: proof,
            },
          ],
        }),
      "POST /api/v1/fleet/queue": (_url, init) => {
        writes.push({
          key: new Headers(init?.headers).get("Idempotency-Key"),
          body: String(init?.body),
        });
        return Promise.reject(new TypeError("Failed to fetch"));
      },
    });
    await selectRevision();
    await userEvent.click(await screen.findByRole("button", { name: "Spool" }));
    await userEvent.click(await screen.findByRole("option", { name: /PLA Red/ }));
    await userEvent.click(
      screen.getByRole("checkbox", { name: "Allow material or nozzle mismatch" }),
    );
    const submit = screen.getByRole("button", { name: "Add to queue" });

    await userEvent.click(submit);
    await userEvent.click(await screen.findByRole("button", { name: "Print anyway" }));
    await waitFor(() => expect(writes).toHaveLength(1));
    proof = "b".repeat(64);
    await waitFor(() => expect(submit).toBeEnabled());
    await userEvent.click(submit);
    await userEvent.click(await screen.findByRole("button", { name: "Print anyway" }));
    await waitFor(() => expect(writes).toHaveLength(2));

    const [lost, repeated] = writes;
    expect(JSON.parse(repeated.body)).toMatchObject({ compatibility_confirmation: proof });
    expect(lost.key).toMatch(/^[0-9a-f]{32}$/);
    expect(repeated.key).toBe(lost.key);
  });

  it("holds the Fleet enqueue when picker stock fails during compatibility", async () => {
    const pending = Promise.withResolvers<Response>();
    const spool = aSpool();
    let checks = 0;
    let available = true;
    const app = setup({
      "GET /api/v1/spoolman": json(aSpoolmanStatus()),
      "GET /api/v1/spoolman/spools": () => (available ? json([spool]) : json({}, 503)),
      "POST /api/v1/fleet/compatibility": () => (++checks === 2 ? pending.promise : json(report())),
    });
    await selectRevision();
    await userEvent.click(await screen.findByRole("button", { name: /^Spool$/ }));
    await userEvent.click(await screen.findByRole("option", { name: /PLA Red/ }));
    await userEvent.click(screen.getByRole("button", { name: "Add to queue" }));
    await waitFor(() => expect(checks).toBe(2));
    available = false;
    await act(async () => app.client.refetchQueries({ queryKey: queryKeys.spools }));
    await act(async () => pending.resolve(json(report())));

    expect(
      app.requestsWithMethod("POST").filter((request) => request.url.endsWith("/fleet/queue")),
    ).toEqual([]);
    expect(screen.getByRole("dialog", { name: "Add to queue" })).toBeVisible();

    available = true;
    const retry = screen.getByRole("button", { name: "Retry" });
    await waitFor(() => expect(retry).toBeEnabled());
    await userEvent.click(retry);
    const save = screen.getByRole("button", { name: "Add to queue" });
    await waitFor(() => expect(save).toBeEnabled());
    expect(screen.queryByText(/The selected spools need to be checked again/)).toBeNull();
    await userEvent.click(save);
    await waitFor(() => expect(app.onClose).toHaveBeenCalledOnce());
    const queued = app
      .requestsWithMethod("POST")
      .find((request) => request.url.endsWith("/fleet/queue"));
    expect(JSON.parse(queued?.body ?? "{}").spool_plan).toEqual([
      {
        tool_index: null,
        spool_id: spool.id,
        spool_name: "PLA Red",
        spool_filament_id: spool.filament_id,
      },
    ]);
  });

  it("creates the selected real revision without requiring upload capability", async () => {
    const app = setup({}, [
      aPrinter({ ...printer, capabilities: printerCapabilities({ can_upload: false }) }),
    ]);
    app.client.setQueryData(queryKeys.fleetQueue, []);
    app.client.setQueryData(queryKeys.cardRevision(1), aCardRevision());
    await selectRevision();
    await userEvent.click(screen.getByRole("button", { name: "Add to queue" }));
    await waitFor(() => expect(app.onClose).toHaveBeenCalledOnce());
    const command = app
      .requestsWithMethod("POST")
      .find((request) => request.url.endsWith("/fleet/queue"));
    expect(app.client.getQueryState(queryKeys.fleetQueue)?.isInvalidated).toBe(true);
    expect(app.client.getQueryState(queryKeys.cardRevision(1))?.isInvalidated).toBe(true);
    expect(JSON.parse(command?.body ?? "{}")).toEqual({
      file_id: 7,
      strategy: "manual",
      printer_id: 8,
      target_group: null,
      priority: "normal",
      compatibility_policy: "safe",
    });
    expect(
      app
        .requestsWithMethod("POST")
        .filter((request) => request.url.endsWith("/fleet/compatibility")),
    ).toHaveLength(2);
  });

  it("restricts automatic routing to administrators", async () => {
    const app = setup({}, [printer], true);
    await selectRevision();
    expect(screen.queryByRole("group", { name: "Destination" })).not.toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Add to queue" }));
    await waitFor(() => expect(app.onClose).toHaveBeenCalledOnce());
    expect(
      JSON.parse(
        app.requestsWithMethod("POST").find((request) => request.url.endsWith("/fleet/queue"))
          ?.body ?? "{}",
      ).strategy,
    ).toBe("manual");
  });

  it("blocks an absent compatibility assessment for the requested target", async () => {
    const app = setup({ "POST /api/v1/fleet/compatibility": json({ ...report(), printers: [] }) });
    await selectRevision();
    await userEvent.click(screen.getByRole("button", { name: "Add to queue" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Compatibility check failed");
    expect(
      app.requestsWithMethod("POST").filter((request) => request.url.endsWith("/fleet/queue")),
    ).toHaveLength(0);
    expect(app.onClose).not.toHaveBeenCalled();
  });

  it("records a material override only after the explicit policy choice", async () => {
    const app = setup({ "POST /api/v1/fleet/compatibility": json(report("mismatch")) });
    await selectRevision();
    await userEvent.click(screen.getByRole("button", { name: "Add to queue" }));
    await screen.findByRole("alert");
    expect(
      app.requestsWithMethod("POST").some((request) => request.url.endsWith("/fleet/queue")),
    ).toBe(false);
    await userEvent.click(
      screen.getByRole("checkbox", { name: "Allow material or nozzle mismatch" }),
    );
    await userEvent.click(screen.getByRole("button", { name: "Add to queue" }));
    await waitFor(() => expect(app.onClose).toHaveBeenCalledOnce());
    expect(
      JSON.parse(
        app.requestsWithMethod("POST").find((request) => request.url.endsWith("/fleet/queue"))
          ?.body ?? "{}",
      ).compatibility_policy,
    ).toBe("allow_mismatch");
  });

  it("confirms a file sliced for another printer before queueing it", async () => {
    const confirmation = "c".repeat(64);
    const assessment = report("mismatch");
    const app = setup({
      "POST /api/v1/fleet/compatibility": json({
        ...assessment,
        sliced_for: "Voron 2.4",
        printers: [
          {
            ...assessment.printers[0],
            reasons: ["sliced_for_other_machine"],
            compatibility_confirmation: confirmation,
          },
        ],
      }),
    });
    const queueWrites = () =>
      app.requestsWithMethod("POST").filter(({ url }) => url.endsWith("/fleet/queue"));
    await selectRevision();
    await userEvent.click(screen.getByRole("button", { name: "Add to queue" }));
    expect(await screen.findByRole("alert")).toHaveTextContent(
      "This file was sliced for Voron 2.4.",
    );

    await userEvent.click(
      screen.getByRole("checkbox", { name: "Allow material or nozzle mismatch" }),
    );
    await userEvent.click(screen.getByRole("button", { name: "Add to queue" }));

    const review = await screen.findByRole("dialog", {
      name: "Print a file sliced for Voron 2.4?",
    });
    expect(review).toHaveTextContent("Workshop · Sliced for Voron 2.4");
    expect(queueWrites()).toEqual([]);
    await userEvent.click(screen.getByRole("button", { name: "Print anyway" }));
    await waitFor(() => expect(queueWrites()).toHaveLength(1));
    expect(JSON.parse(queueWrites()[0].body ?? "{}")).toMatchObject({
      compatibility_policy: "allow_mismatch",
      compatibility_confirmation: confirmation,
    });
  });

  it("disables the compatibility checkbox while saving the job", async () => {
    const pending = Promise.withResolvers<Response>();
    const app = setup({ "POST /api/v1/fleet/queue": () => pending.promise });
    await selectRevision();

    await userEvent.click(screen.getByRole("button", { name: "Add to queue" }));

    const checkbox = screen.getByRole("checkbox", { name: "Allow material or nozzle mismatch" });
    expect(checkbox).toBeDisabled();
    await act(async () => pending.resolve(json(aPrintJob({ id: 9, file_id: 7, printer_id: 8 }))));
    await waitFor(() => expect(app.onClose).toHaveBeenCalledOnce());
  });

  it("retires a delayed compatibility check with its session", async () => {
    const pending = Promise.withResolvers<Response>();
    const app = setup({ "POST /api/v1/fleet/compatibility": () => pending.promise });
    await selectRevision();
    await userEvent.click(screen.getByRole("button", { name: "Add to queue" }));
    await act(async () => clearLogin());
    await act(async () => pending.resolve(json(report())));
    expect(
      app.requestsWithMethod("POST").some((request) => request.url.endsWith("/fleet/queue")),
    ).toBe(false);
    expect(app.onClose).not.toHaveBeenCalled();
  });

  it("leaves denied targets unavailable after choosing a revision", async () => {
    setup({}, [aPrinter({ ...printer, access: printerAccess({ can_print: false }) })]);
    await userEvent.click(screen.getByRole("button", { name: "Model" }));
    await userEvent.click(await screen.findByRole("button", { name: "Bracket" }));
    await userEvent.click(await screen.findByRole("button", { name: /Revision 1/ }));
    expect(screen.getByRole("button", { name: "Add to queue" })).toBeDisabled();
    expect(screen.queryByRole("option", { name: "Workshop" })).not.toBeInTheDocument();
  });
});
