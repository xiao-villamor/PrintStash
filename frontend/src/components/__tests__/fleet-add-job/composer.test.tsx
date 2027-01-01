/**
 * The queue dialog of Printers follows the one a Model opens: it proposes a
 * printer, takes copies, and says beside its command what will happen or what
 * is missing. A batch holds one spool, so copies must never drop a tool's spool.
 */
import "@testing-library/jest-dom/vitest";
import { screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { FleetAddJobDialog } from "@/components/fleet-add-job";
import {
  aMetadata,
  aModel,
  aModelListItem,
  aPrinter,
  aPrintJob,
  aRevision,
  aSpool,
  aSpoolmanStatus,
} from "@/test-support/factories";
import { adminSession, json, renderApp, type RouteTable } from "@/test-support/render";
import type { CompatibilityRead, PrinterRead } from "@/types";

const file = aRevision({ id: 7, model_id: 1, gcode_revision_number: 1 });
const bench = aPrinter({ id: 8, name: "Bench", status: "ready", group: "Workshop" });
const report = (tools: number): CompatibilityRead => ({
  file_id: 7,
  requirements: Array.from({ length: tools }, (_, tool_index) => ({
    tool_index,
    material_type: "PLA",
    color_hex: null,
  })),
  nozzle_diameter_mm: null,
  printers: [
    {
      printer_id: 8,
      verdict: "compatible",
      reasons: [],
      missing_materials: [],
      color_advisories: [],
    },
  ],
});
const queued = aPrintJob({ id: 9, file_id: 7, printer_id: 8 });

function openDialog(printers: PrinterRead[] = [bench], routes: RouteTable = {}) {
  const onClose = vi.fn<() => void>();
  const dialog = (rows: PrinterRead[]) => (
    <FleetAddJobDialog open onClose={onClose} printers={rows} />
  );
  const app = renderApp(dialog(printers), {
    auth: adminSession({ verified: true }),
    routes: {
      "GET /api/v1/models/page": json({
        items: [aModelListItem({ id: 1, name: "Bracket" })],
        total: 1,
        next_cursor: null,
      }),
      "GET /api/v1/fleet/failed-destination": json(null),
      "GET /api/v1/models/1": json(aModel({ id: 1, name: "Bracket", files: [file] })),
      "POST /api/v1/fleet/compatibility": json(report(1)),
      "POST /api/v1/fleet/queue": json(queued),
      "POST /api/v1/fleet/batches": json({ id: 3, jobs: [queued, { ...queued, id: 10 }] }),
      ...routes,
    },
  });
  return {
    onClose,
    refresh: (rows: PrinterRead[]) => app.rerender(dialog(rows)),
    commands: () =>
      app
        .requestsWithMethod("POST")
        .filter(({ url }) => /\/fleet\/(queue|batches)$/.test(url))
        .map(({ url, body }) => [url.split("/").at(-1), JSON.parse(body ?? "{}")]),
  };
}

async function chooseModel() {
  await userEvent.click(screen.getByRole("button", { name: "Model" }));
  await userEvent.click(await screen.findByRole("button", { name: "Bracket" }));
  await userEvent.click(await screen.findByRole("button", { name: /Revision 1/ }));
}

const command = () => screen.getByRole("button", { name: "Add to queue" });
const printer = () => screen.getByRole("button", { name: "Printer" });

beforeEach(() => localStorage.clear());

describe("Queue composer", () => {
  describe("the proposed printer", () => {
    it("is one that can print now", () => {
      openDialog([
        aPrinter({ id: 2, name: "Enclosed", status: "offline", is_default: true }),
        bench,
      ]);

      expect(printer()).toHaveTextContent("Benchready");
    });

    it("stays when a refresh finds a better one", () => {
      const app = openDialog([aPrinter({ id: 2, name: "Enclosed", status: "offline" })]);

      app.refresh([aPrinter({ id: 2, name: "Enclosed", status: "offline" }), bench]);

      expect(printer()).toHaveTextContent("Enclosedoffline");
    });

    it("leaves the choice open once it is withdrawn", async () => {
      const app = openDialog([bench]);
      await chooseModel();

      app.refresh([aPrinter({ id: 2, name: "Enclosed", status: "ready" })]);

      expect(printer()).toHaveTextContent("Choose printer");
      expect(command()).toHaveAccessibleDescription("Choose a printer for the queue.");
      expect(command()).toBeDisabled();
    });
  });

  describe("a known mismatch", () => {
    const mismatch: CompatibilityRead = {
      ...report(1),
      printers: [
        {
          printer_id: 8,
          verdict: "mismatch",
          reasons: ["material_type_mismatch"],
          missing_materials: ["PLA"],
          color_advisories: [],
        },
      ],
    };

    it("is told before the print is queued", async () => {
      const app = openDialog([bench], { "POST /api/v1/fleet/compatibility": json(mismatch) });
      await chooseModel();

      expect(await screen.findByText(/^The selected G-code material or nozzle/)).toBeVisible();
      expect(command()).toBeEnabled();
      expect(app.commands()).toEqual([]);
    });

    it("names the machine a file was sliced for", async () => {
      openDialog([bench], {
        "POST /api/v1/fleet/compatibility": json({
          ...mismatch,
          sliced_for: "Neptune 4 Pro",
          printers: [{ ...mismatch.printers[0], reasons: ["sliced_for_other_machine"] }],
        }),
      });
      await chooseModel();

      expect(
        await screen.findByText(
          "This file was sliced for Neptune 4 Pro. Allow the mismatch to confirm it for this printer.",
        ),
      ).toBeVisible();
    });

    it("goes away with a printer that fits", async () => {
      openDialog([bench, aPrinter({ id: 9, name: "Spare", status: "ready" })], {
        "POST /api/v1/fleet/compatibility": (_url, init) =>
          json(
            JSON.parse(String(init?.body)).printer_ids[0] === 8
              ? mismatch
              : { ...report(1), printers: [{ ...report(1).printers[0], printer_id: 9 }] },
          ),
      });
      await chooseModel();
      await screen.findByText(/^The selected G-code material or nozzle/);

      await userEvent.click(printer());
      await userEvent.click(await screen.findByRole("option", { name: /Spare/ }));

      await waitFor(() =>
        expect(screen.queryByText(/^The selected G-code material or nozzle/)).toBeNull(),
      );
    });
  });

  describe("what the command says", () => {
    it("asks for the model first", () => {
      openDialog();

      expect(command()).toBeDisabled();
      expect(command()).toHaveAccessibleDescription("Choose a model to continue.");
    });

    it("tells the place in the queue with what each copy takes", async () => {
      openDialog([bench], {
        "GET /api/v1/models/1": json(
          aModel({
            id: 1,
            name: "Bracket",
            files: [
              aRevision({
                id: 7,
                model_id: 1,
                gcode_revision_number: 1,
                metadata: aMetadata({ estimated_time_s: 25200, filament_weight_g: 150 }),
              }),
            ],
          }),
        ),
      });
      await chooseModel();
      await waitFor(() =>
        expect(command()).toHaveAccessibleDescription("Goes last in the queue · 7h 0m 0s · 150 g"),
      );

      await userEvent.click(screen.getByRole("button", { name: "More copies" }));
      await userEvent.click(screen.getByRole("radio", { name: "Rush" }));

      expect(command()).toHaveAccessibleDescription(
        "Goes ahead of the prints that are not urgent · 2 × 7h 0m 0s · 2 × 150 g",
      );
    });

    it("names a copy count it cannot use", async () => {
      openDialog();
      await chooseModel();

      await userEvent.clear(screen.getByLabelText("Copies"));

      expect(command()).toHaveAccessibleDescription("Enter a whole number of copies, at least 1.");
      expect(command()).toBeDisabled();
    });
  });

  it("takes the only plate of a sliced project", async () => {
    const app = openDialog([bench], {
      "GET /api/v1/models/1": json(
        aModel({
          id: 1,
          name: "Bracket",
          files: [{ ...file, original_filename: "bracket.gcode.3mf" }],
        }),
      ),
      "GET /api/v1/files/7/gcode-plates": json({
        plates: [4],
        identities: [],
        plate_metadata: [],
      }),
    });
    await chooseModel();
    expect(await screen.findByRole("group", { name: "Sliced plate" })).toHaveTextContent(
      "Plate 04",
    );

    await userEvent.click(command());

    await waitFor(() => expect(app.onClose).toHaveBeenCalledOnce());
    expect(app.commands()).toEqual([["queue", expect.objectContaining({ plate_index: 4 })]]);
  });

  it("queues copies as one batch", async () => {
    const app = openDialog();
    await chooseModel();
    await userEvent.click(screen.getByRole("button", { name: "More copies" }));

    await userEvent.click(command());

    await waitFor(() => expect(app.onClose).toHaveBeenCalledOnce());
    expect(app.commands()).toEqual([
      ["batches", expect.objectContaining({ file_id: 7, printer_id: 8, quantity: 2 })],
    ]);
  });

  it("limits the queue to the chosen group", async () => {
    const app = openDialog();
    await chooseModel();
    await userEvent.click(screen.getByRole("radio", { name: "Group" }));
    expect(screen.getByRole("button", { name: "Target group" })).toHaveTextContent("Any group");
    await userEvent.click(screen.getByRole("button", { name: "Target group" }));
    await userEvent.click(await screen.findByRole("option", { name: "Workshop" }));

    await userEvent.click(command());

    await waitFor(() => expect(app.onClose).toHaveBeenCalledOnce());
    expect(app.commands()).toEqual([
      ["queue", expect.objectContaining({ strategy: "least_busy", target_group: "Workshop" })],
    ]);
  });

  describe("copies with a chosen spool", () => {
    const spool = aSpool({ id: 12, selection_target: `spoolman-target-e${"a".repeat(32)}-v2` });
    const stock = (tools: number): RouteTable => ({
      "GET /api/v1/spoolman": json(aSpoolmanStatus()),
      "GET /api/v1/spoolman/spools": json([spool]),
      "GET /api/v1/printers/8/material-state": json({
        printer_id: 8,
        updated_at: null,
        provider_sync_enabled: true,
        slots: [],
        tools: [],
      }),
      "POST /api/v1/fleet/compatibility": json(report(tools)),
      "POST /api/v1/spoolman/reservations/preview": json({
        state: "no_plan",
        observation: { state: "not_required" },
      }),
    });
    async function chooseSpool(field: RegExp) {
      await userEvent.click(await screen.findByRole("button", { name: field }));
      await userEvent.click(await screen.findByRole("option", { name: /PLA Red/ }));
      await userEvent.click(screen.getByRole("button", { name: "More copies" }));
    }

    it("share the spool of the whole print", async () => {
      const app = openDialog([bench], stock(1));
      await chooseModel();
      await chooseSpool(/^Spool/);

      await userEvent.click(command());

      await waitFor(() => expect(app.onClose).toHaveBeenCalledOnce());
      const [[endpoint, batch]] = app.commands();
      expect(endpoint).toBe("batches");
      expect(batch).toMatchObject({
        quantity: 2,
        spool_id: 12,
        spool_selection_target: spool.selection_target,
      });
      expect(batch).not.toHaveProperty("spool_plan");
    });

    it("wait while each tool has its own", async () => {
      const app = openDialog([bench], stock(2));
      await chooseModel();
      await chooseSpool(/^Tool 0/);

      expect(command()).toBeDisabled();
      expect(command()).toHaveAccessibleDescription(
        "Copies share one spool. Choose one copy to use a spool per tool.",
      );

      await userEvent.click(screen.getByRole("button", { name: "Fewer copies" }));
      await userEvent.click(command());

      await waitFor(() => expect(app.onClose).toHaveBeenCalledOnce());
      expect(app.commands()).toEqual([
        [
          "queue",
          expect.objectContaining({
            spool_plan: [expect.objectContaining({ tool_index: 0, spool_id: 12 })],
          }),
        ],
      ]);
    });
  });
});
