/**
 * Export 3MF turns a set into one file for a slicer. The person must know before
 * exporting which copies stay out of the bed, must never be able to export a part
 * that has no usable mesh, and must reach the finished file or the reason there is
 * none without leaving the dialog. The server decides what fits; these tests hold
 * the dialog to showing that decision and to sending exactly the shown selection.
 */
import "@testing-library/jest-dom/vitest";

import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from "vitest";

import { MultipartExportAction } from "@/components/multipart-export-action";
import { queryKeys } from "@/lib/query-client";
import { resetTasksForNewSetup } from "@/lib/task-center";
import { watchDownloads } from "@/test-support/downloads";
import { aJob, aPrinter } from "@/test-support/factories";
import { json, renderApp, type RouteTable } from "@/test-support/render";
import type { JobStatus } from "@/types";
import type { ExportOptionsRead, ExportPartRead, ExportPlanRead } from "@/types/multipart-exports";

const OPTIONS = "GET /api/v1/multipart-models/7/export";
const PLAN = "POST /api/v1/multipart-models/7/export/plan";
const CREATE = "POST /api/v1/multipart-models/7/export";

const CHASSIS: ExportPartRead = {
  id: 1,
  name: "Chassis",
  quantity: 1,
  files: [
    { id: 11, model_name: "Chassis", filename: "chassis.stl", width_mm: 120.25, depth_mm: 80 },
  ],
  reason: null,
};
const WHEEL: ExportPartRead = {
  id: 2,
  name: "Wheel",
  quantity: 6,
  files: [
    { id: 21, model_name: "Wheel", filename: "wheel.stl", width_mm: 40, depth_mm: 40 },
    { id: 22, model_name: "Wide wheel", filename: "wide.3mf", width_mm: null, depth_mm: null },
  ],
  reason: null,
};
const KNOB: ExportPartRead = {
  id: 3,
  name: "Knob",
  quantity: 1,
  files: [],
  reason: "unsupported_format",
};
const LID: ExportPartRead = { id: 4, name: "Lid", quantity: 1, files: [], reason: "no_mesh" };

const FITS: ExportPlanRead = { placed: 7, left_out: [], unmeasured: [] };

function anExportJob(over: Partial<JobStatus> = {}): JobStatus {
  return aJob({
    job_id: "export-1",
    kind: "library.multipart_export",
    state: "running",
    stage: "inspecting",
    current_item: "Lunar rover",
    model_id: null,
    file_id: null,
    ...over,
  });
}

interface ExportScreen {
  parts?: ExportPartRead[];
  unavailable?: number;
  plan?: ExportPlanRead;
  routes?: RouteTable;
}

async function openDialog({
  parts = [CHASSIS, WHEEL],
  unavailable = 0,
  plan = FITS,
  routes = {},
}: ExportScreen = {}) {
  const user = userEvent.setup();
  const options: ExportOptionsRead = { parts, unavailable_parts: unavailable };
  const app = renderApp(<MultipartExportAction set={{ id: 7, name: "Lunar rover" }} />, {
    seed: [
      [
        queryKeys.printers,
        [
          aPrinter({ id: 1, name: "Voron", model_name: "Voron 2.4 300", is_default: true }),
          aPrinter({ id: 2, name: "Mini", model_name: "Prusa MINI+", is_default: false }),
        ],
      ],
    ],
    routes: {
      [OPTIONS]: json(options),
      [PLAN]: json(plan),
      [CREATE]: json({ job_id: "export-1", state: "queued", message: "" }, 202),
      "GET /api/v1/jobs": json([]),
      ...routes,
    },
  });
  await user.click(screen.getByRole("button", { name: "Export 3MF" }));
  const dialog = within(
    await screen.findByRole("dialog", { description: /laid out on your bed/ }, { timeout: 5000 }),
  );
  return { user, dialog, app };
}

async function openExport(screenState: ExportScreen = {}) {
  const opened = await openDialog(screenState);
  await waitFor(() => expect(submitButton(opened.dialog)).toBeEnabled(), { timeout: 5000 });
  return opened;
}

type Dialog = ReturnType<typeof within>;

function submitButton(dialog: Dialog) {
  return dialog.getByRole("button", { name: "Export 3MF" });
}

function sent(app: ReturnType<typeof renderApp>, path: string) {
  return app
    .requestsWithMethod("POST")
    .filter(({ url }) => url.endsWith(path))
    .map(({ body }) => JSON.parse(body));
}

beforeAll(() => import("@/components/multipart-export-dialog"));
beforeEach(() => resetTasksForNewSetup());
afterEach(() => {
  resetTasksForNewSetup();
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

describe("choosing parts", () => {
  it("starts with every part at its quantity on the default printer", async () => {
    const { dialog } = await openExport();

    expect(dialog.getByText("2 of 2 parts")).toBeVisible();
    expect(dialog.getByText("· 7 copies")).toBeVisible();
    expect(dialog.getByText("120.3 × 80 mm")).toBeVisible();
    expect(dialog.getByRole("textbox", { name: "Quantity of Wheel" })).toHaveValue("6");
    expect(dialog.getByRole("combobox", { name: "Printer" })).toHaveDisplayValue("Voron");
    expect(dialog.getByRole("textbox", { name: "Bed width (mm)" })).toHaveValue("300");
    expect(dialog.getByText("Everything fits on the bed.")).toBeVisible();
  });

  it("exports the chosen alternative at the chosen quantity", async () => {
    const { user, dialog, app } = await openExport();
    await user.selectOptions(
      dialog.getByRole("combobox", { name: "File for Wheel" }),
      "Wide wheel · wide.3mf",
    );
    expect(dialog.getByText("Not measured yet")).toBeVisible();
    await user.clear(dialog.getByRole("textbox", { name: "Quantity of Wheel" }));
    await user.type(dialog.getByRole("textbox", { name: "Quantity of Wheel" }), "4");
    await user.click(dialog.getByRole("checkbox", { name: "Include Chassis" }));
    await waitFor(() => expect(submitButton(dialog)).toBeEnabled());
    await user.click(submitButton(dialog));

    await waitFor(() =>
      expect(sent(app, "/export")).toEqual([
        {
          parts: [{ part_id: 2, file_id: 22, quantity: 4 }],
          bed_width_mm: 300,
          bed_depth_mm: 300,
          spacing_mm: 4,
        },
      ]),
    );
  });

  it("clears the whole selection, then restores it", async () => {
    const { user, dialog } = await openExport();
    const all = dialog.getByRole("checkbox", { name: "Select all" });

    await user.click(all);
    expect(dialog.getByText("Choose at least one part.")).toBeVisible();
    expect(submitButton(dialog)).toBeDisabled();

    await user.click(all);
    expect(dialog.getByText("2 of 2 parts")).toBeVisible();
  });

  it("shows why a part cannot be exported", async () => {
    const { dialog } = await openExport({ parts: [CHASSIS, KNOB, LID] });

    expect(dialog.getByText("Only STL and 3MF files can be exported")).toBeVisible();
    expect(dialog.getByText("No 3D file to export")).toBeVisible();
    expect(dialog.getByRole("checkbox", { name: "Include Knob" })).toBeDisabled();
    expect(dialog.getByText("1 of 3 parts")).toBeVisible();
  });

  it("stops an unusable quantity before asking the server", async () => {
    const { user, dialog, app } = await openExport();
    const plans = sent(app, "/plan").length;
    await user.clear(dialog.getByRole("textbox", { name: "Quantity of Wheel" }));

    expect(dialog.getByText("Enter quantities from 1 to 1000.")).toBeVisible();
    expect(submitButton(dialog)).toBeDisabled();
    expect(sent(app, "/plan")).toHaveLength(plans);
  });
});

describe("choosing a bed", () => {
  it("fills the size of the chosen printer", async () => {
    const { user, dialog } = await openExport();
    await user.selectOptions(dialog.getByRole("combobox", { name: "Printer" }), "Mini");

    expect(dialog.getByRole("textbox", { name: "Bed width (mm)" })).toHaveValue("180");
    expect(dialog.getByRole("textbox", { name: "Bed depth (mm)" })).toHaveValue("180");
  });

  it("becomes a custom size when a side is typed", async () => {
    const { user, dialog } = await openExport();
    await user.type(dialog.getByRole("textbox", { name: "Bed width (mm)" }), "0000");

    expect(dialog.getByRole("combobox", { name: "Printer" })).toHaveDisplayValue("Custom size");
    expect(dialog.getByText("Enter 10 to 5,000")).toBeVisible();
    expect(submitButton(dialog)).toBeDisabled();
  });

  it("offers the exported bed again the next time", async () => {
    const { user, dialog } = await openExport();
    await user.clear(dialog.getByRole("textbox", { name: "Spacing (mm)" }));
    await user.type(dialog.getByRole("textbox", { name: "Spacing (mm)" }), "9");
    await waitFor(() => expect(submitButton(dialog)).toBeEnabled());
    await user.click(submitButton(dialog));
    await user.click((await dialog.findAllByRole("button", { name: "Close" }))[0]);
    await user.click(await screen.findByRole("button", { name: "Export 3MF" }));

    expect(await screen.findByRole("textbox", { name: "Spacing (mm)" })).toHaveValue("9");
  });
});

describe("what does not fit", () => {
  it("names the copies that stay out beside their parts", async () => {
    const { dialog } = await openExport({
      plan: {
        placed: 4,
        left_out: [
          { part_id: 1, quantity: 1, reason: "too_large" },
          { part_id: 2, quantity: 2, reason: "no_room" },
        ],
        unmeasured: [],
      },
    });

    expect(dialog.getByText("Larger than the bed")).toBeVisible();
    expect(dialog.getByText("No room for 2 copies")).toBeVisible();
    expect(dialog.getByText("3 copies do not fit and stay out.")).toBeVisible();
    expect(submitButton(dialog)).toBeEnabled();
  });

  it("refuses an export that would be empty", async () => {
    const { dialog } = await openDialog({
      plan: {
        placed: 0,
        left_out: [{ part_id: 1, quantity: 1, reason: "too_large" }],
        unmeasured: [],
      },
    });

    expect(await dialog.findByText("No selected part fits this bed.")).toBeVisible();
    expect(submitButton(dialog)).toBeDisabled();
  });

  it("allows parts that are only measured during the export", async () => {
    const { dialog } = await openExport({ plan: { placed: 0, left_out: [], unmeasured: [2] } });

    expect(dialog.getByText("1 part is measured during the export and may not fit.")).toBeVisible();
    expect(dialog.queryByText("Everything fits on the bed.")).toBeNull();
  });

  it("shows why the bed could not be checked", async () => {
    const { dialog } = await openDialog({
      routes: { [PLAN]: json({ detail: "multipart_export_too_many_copies" }, 422) },
    });

    expect(
      await dialog.findByText("One export holds up to 1,000 copies. Lower the quantities."),
    ).toBeVisible();
    expect(submitButton(dialog)).toBeDisabled();
  });
});

describe("a set that cannot be exported", () => {
  it("says that the set is empty", async () => {
    const { dialog } = await openDialog({ parts: [], unavailable: 2 });

    expect(await dialog.findByText("This set has no parts to export.")).toBeVisible();
    expect(dialog.getByText(/^2 parts/)).toBeVisible();
    expect(dialog.queryByRole("button", { name: "Export 3MF" })).toBeNull();
  });

  it("retries a failed read", async () => {
    const { user, dialog, app } = await openDialog({
      routes: { [OPTIONS]: json({ detail: "server_error" }, 500) },
    });
    const retry = await dialog.findByRole("button", { name: /try again|retry/i });
    app.route({ [OPTIONS]: json({ parts: [CHASSIS], unavailable_parts: 0 }) });
    await user.click(retry);

    expect(await dialog.findByText("Chassis")).toBeVisible();
  });

  it("offers no retry where exports are not installed", async () => {
    const { dialog } = await openDialog({
      routes: { [OPTIONS]: json({ detail: "multipart_export_unavailable" }, 503) },
    });

    expect(await dialog.findByText("This installation can't write 3MF exports.")).toBeVisible();
    expect(dialog.queryByRole("button", { name: /try again|retry/i })).toBeNull();
  });
});

describe("following an export", () => {
  it("starts one export for a double click", async () => {
    const { user, dialog, app } = await openExport();
    await user.dblClick(submitButton(dialog));

    expect(await dialog.findByText("Waiting to start")).toBeVisible();
    expect(sent(app, "/export")).toHaveLength(1);
  });

  it.each([
    [{ state: "queued", stage: null }, "Waiting to start"],
    [{ stage: "inspecting" }, "Measuring the parts…"],
    [{ stage: "archiving" }, "Writing the 3MF…"],
  ] as const)("tells what a Job in %j is doing", async (job, text) => {
    const { user, dialog } = await openExport({
      routes: { "GET /api/v1/jobs": json([anExportJob(job)]) },
    });
    await user.click(submitButton(dialog));

    expect(await dialog.findByText(text)).toBeVisible();
    expect(
      dialog.getByText("You can close this. The download will be in Notifications."),
    ).toBeVisible();
  });

  it("offers the finished file with what was left out", async () => {
    const saved = watchDownloads();
    const { user, dialog } = await openExport({
      routes: {
        "GET /api/v1/jobs": json([
          anExportJob({
            state: "completed",
            completion: "partial",
            result: {
              export_id: "abc",
              filename: "Lunar rover.3mf",
              size_bytes: 2048,
              requested_pieces: 7,
              placed_pieces: 4,
              left_out: [
                { part: "Chassis", quantity: 1, reason: "unreadable" },
                { part: "Wheel", quantity: 2, reason: "no_room" },
              ],
            },
          }),
        ]),
        "GET /api/v1/multipart-exports/abc/file": () => new Response("3mf"),
      },
    });
    await user.click(submitButton(dialog));

    expect(await dialog.findByText("Ready to download. Some parts were left out.")).toBeVisible();
    expect(dialog.getByText("The file can't be read")).toBeVisible();
    expect(dialog.getByText("× 2")).toBeVisible();
    expect(dialog.getByText("4 of 7 pieces in this file")).toBeVisible();
    await user.click(dialog.getByRole("button", { name: "Download Lunar rover.3mf" }));
    await waitFor(() => expect(saved.map(({ name }) => name)).toEqual(["Lunar rover.3mf"]));
  });

  it("keeps the selection after a failed export", async () => {
    const { user, dialog } = await openExport({
      routes: {
        "GET /api/v1/jobs": json([
          anExportJob({ state: "failed", error: "multipart_export_nothing_fits" }),
        ]),
      },
    });
    await user.click(dialog.getByRole("checkbox", { name: "Include Chassis" }));
    await waitFor(() => expect(submitButton(dialog)).toBeEnabled());
    await user.click(submitButton(dialog));

    expect(await dialog.findByRole("alert")).toHaveTextContent("No selected part fits this bed.");
    await user.click(dialog.getByRole("button", { name: "Change selection" }));
    expect(dialog.getByText("1 of 2 parts")).toBeVisible();
  });

  it("stays on the selection when the server refuses it", async () => {
    const { user, dialog } = await openExport({
      routes: { [CREATE]: json({ detail: "multipart_export_file_unavailable" }, 409) },
    });
    await user.click(submitButton(dialog));

    expect(await dialog.findByRole("alert")).toHaveTextContent(
      "The set or one of its files changed. Open the export again.",
    );
    expect(submitButton(dialog)).toBeEnabled();
  });
});
