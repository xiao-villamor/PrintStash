/** Files browse the provider's exact paths; Jobs presents reported runs and their evidence. */
import "@testing-library/jest-dom/vitest";
import { act, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import {
  PrinterFiles,
  PrinterJobHistory,
  PrinterRecentRuns,
} from "@/components/printer-file-history";
import { printerArtifactInventory } from "@/features/printers/artifact-identity";
import { printerKeys } from "@/features/printers/queries";
import {
  aModel,
  aPrinter,
  aPrinterFile,
  aPrintJob,
  aRevision,
  printerAccess,
  printerCapabilities,
} from "@/test-support/factories";
import { watchDownloads } from "@/test-support/downloads";
import { json, renderApp } from "@/test-support/render";
import type { PrintPhoto } from "@/lib/api/failure-alerts";
import type { PrinterFileRead } from "@/types";

const printer = aPrinter({ id: 4 });
const file = aPrinterFile({
  model_name: "Thermal calibration coupon",
  original_filename: "coupon-original.gcode",
  remote_filename: "thermal-coupon__vault-f20-abc.gcode",
  last_seen_at: "2026-01-01T03:22:06.123456",
});
const nested = aPrinterFile({
  id: 51,
  file_id: null,
  model_id: null,
  model_name: null,
  original_filename: null,
  remote_filename: "Calibration/March/Bed/bed-square.gcode",
  matched_by: "none",
});
const started = "2026-01-01T03:22:00Z";
const completed = aPrintJob({
  id: 7,
  file_id: 20,
  model_id: 1,
  remote_filename: file.remote_filename,
  state: "completed",
  started_at: started,
  finished_at: "2026-01-01T03:23:06",
  printer_id: 4,
  progress: 1,
});
/** The printer was out of reach when it ended: its end was noticed two days later. */
const unwatched = { ...completed, finished_at: "2026-01-03T03:22:00Z", elapsed_known: false };
const external = aPrintJob({
  id: 6,
  printer_id: 4,
  state: "failed",
  started_at: null,
  finished_at: "2026-01-01T03:20:05Z",
  source: "external",
  artifact_evidence: "metadata_only",
  external_display_name: "Prime tower",
  external_gcode_file: "other/tower.gcode",
});

function fileProps(files: readonly PrinterFileRead[] = [file, nested]) {
  return {
    printer,
    files,
    startingId: null,
    deletingId: null,
    syncing: false,
    onSync: vi.fn<() => void>(),
    onStart: vi.fn<(file: PrinterFileRead) => void>(),
    onDelete: vi.fn<(file: PrinterFileRead) => void>(),
    onOpenJobs: vi.fn<() => void>(),
  };
}

describe("Printer files", () => {
  it("keeps the four columns for one file", () => {
    renderApp(<PrinterFiles {...fileProps([file])} />);
    const table = screen.getByRole("table", { name: "Printer files" });
    expect(
      within(table)
        .getAllByRole("columnheader")
        .map((header) => header.textContent),
    ).toEqual(["Name", "Size", "Library", "Last seen"]);
    expect(within(table).getByRole("heading", { name: file.model_name ?? "" })).toBeVisible();
  });

  it("shows the printer’s last-seen instant in the operator’s timezone", () => {
    renderApp(<PrinterFiles {...fileProps([file])} />);
    const instant = new Date("2026-01-01T03:22:06.123Z");
    const full = instant.toLocaleString("en", { dateStyle: "medium", timeStyle: "long" });
    const short = instant.toLocaleString("en", { dateStyle: "short", timeStyle: "short" });
    expect(within(screen.getByRole("table")).getByText(short)).toHaveAttribute("title", full);
    expect(
      within(screen.getByRole("complementary", { name: "Selected file" })).getByText(full),
    ).toHaveAttribute("datetime", instant.toISOString());
  });

  it("selects a file from its size cell", async () => {
    const user = userEvent.setup();
    const other = aPrinterFile({ id: 53, model_name: "Second part", size_bytes: 2048 });
    renderApp(<PrinterFiles {...fileProps([file, other])} />);
    const row = screen.getByRole("row", { name: /Second part/ });
    await user.click(within(row).getByText("2 KB", { exact: true }));
    const button = within(row).getByRole("button", { name: "Second part" });
    expect(button).toHaveFocus();
    expect(button).toHaveAttribute("aria-pressed", "true");
    expect(
      within(screen.getByRole("complementary", { name: "Selected file" })).getAllByText(
        "Second part",
      ),
    ).toHaveLength(2);
  });

  it.each([
    ["vault_marker", "Saved Revision ID"],
    ["upload_history", "Upload history"],
    ["filename", "Original filename"],
    ["sliced_archive", "Sliced archive name"],
    ["size", "File size"],
    ["future_provider_code", "Other match method"],
  ])("names the %s match method in the inspector", (method, label) => {
    renderApp(<PrinterFiles {...fileProps([aPrinterFile({ ...file, matched_by: method })])} />);
    const inspector = within(screen.getByRole("complementary", { name: "Selected file" }));
    expect(inspector.getByText(label, { selector: "dd" })).toBeVisible();
  });

  it("traverses nested paths by keyboard with breadcrumb return", async () => {
    const user = userEvent.setup();
    renderApp(<PrinterFiles {...fileProps()} />);
    const folders = within(screen.getByRole("navigation", { name: "Folders" }));
    for (const folder of ["Calibration", "March", "Bed"]) {
      const button = folders.getByRole("button", { name: folder });
      button.focus();
      await user.keyboard("{Enter}");
    }
    const table = screen.getByRole("table", { name: "Printer files" });
    expect(within(table).getByRole("button", { name: "bed-square.gcode" })).toBeVisible();
    const path = within(screen.getByRole("navigation", { name: "Printer file path" }));
    expect(path.getByText("Bed")).toHaveAttribute("aria-current", "location");
    await user.click(path.getByRole("button", { name: "gcodes" }));
    expect(
      within(table).queryByRole("button", { name: "bed-square.gcode" }),
    ).not.toBeInTheDocument();
  });

  it.each(["THERMAL calibration", "COUPON-original.gcode", "thermal-coupon__vault"])(
    "matches printer paths, original names, or Models via %s",
    async (search) => {
      const user = userEvent.setup();
      renderApp(<PrinterFiles {...fileProps()} />);
      const query = screen.getByRole("searchbox", { name: "Search files" });
      await user.type(query, search);
      const table = within(screen.getByRole("table", { name: "Printer files" }));
      expect(table.getByRole("button", { name: "Thermal calibration coupon" })).toBeVisible();
      expect(query).toHaveFocus();
    },
  );

  it("passes the selected remote file unchanged to Start", async () => {
    const user = userEvent.setup();
    const props = fileProps();
    renderApp(<PrinterFiles {...props} />);
    await user.type(screen.getByRole("searchbox", { name: "Search files" }), "bed-square");
    const inspector = within(screen.getByRole("complementary", { name: "Selected file" }));
    expect(inspector.getByText(nested.remote_filename, { exact: true })).toBeVisible();
    await user.click(inspector.getByRole("button", { name: "Start" }));
    expect(props.onStart).toHaveBeenCalledExactlyOnceWith(nested);
  });

  it("disables deletion of the active remote file", () => {
    renderApp(
      <PrinterFiles
        {...fileProps([nested])}
        files={[file]}
        activeFilename={file.remote_filename}
      />,
    );
    expect(screen.getByRole("button", { name: "Delete" })).toBeDisabled();
  });

  it("keeps all write controls disabled for a view-only printer grant", () => {
    renderApp(
      <PrinterFiles
        {...fileProps([file])}
        printer={aPrinter({
          ...printer,
          access: printerAccess({ can_admin: false, can_print: false }),
        })}
      />,
    );
    for (const name of ["Sync printer files", "Start", "Delete"]) {
      expect(screen.getByRole("button", { name })).toBeDisabled();
    }
    expect(screen.getByRole("link", { name: "Open Model" })).toHaveAttribute("href", "/models/1");
  });

  it("browses Bambu cache archives without offering a plain G-code start", () => {
    renderApp(
      <PrinterFiles
        {...fileProps([aPrinterFile({ ...file, remote_filename: "plate.3mf" })])}
        printer={aPrinter({ ...printer, provider: "bambu_lan" })}
      />,
    );
    expect(
      within(screen.getByRole("navigation", { name: "Printer file path" })).getByText("/cache"),
    ).toBeVisible();
    expect(screen.getByRole("table", { name: "Printer files" })).toBeVisible();
    expect(screen.queryByRole("button", { name: "Start" })).not.toBeInTheDocument();
  });

  it("starts the selected cached Bambu project with its saved plate", async () => {
    const project = aPrinterFile({
      ...file,
      original_filename: "project.gcode.3mf",
      remote_filename: "project.3mf",
      matched_by: "vault_marker",
      plate_index: 2,
    });
    const props = fileProps([project]);
    renderApp(
      <PrinterFiles {...props} printer={aPrinter({ ...printer, provider: "bambu_lan" })} />,
    );
    const inspector = within(screen.getByRole("complementary", { name: "Selected file" }));
    expect(inspector.getByText("Plate")).toBeVisible();
    await userEvent.click(inspector.getByRole("button", { name: "Start" }));
    expect(props.onStart).toHaveBeenCalledWith(project);
  });

  it("deletes a cached Bambu print after asking its owner", async () => {
    const props = fileProps([file]);
    renderApp(
      <PrinterFiles {...props} printer={aPrinter({ ...printer, provider: "bambu_lan" })} />,
    );
    await userEvent.click(screen.getByRole("button", { name: "Delete" }));
    expect(props.onDelete).toHaveBeenCalledWith(file);
  });

  it("saves a cached Bambu print from the printer", async () => {
    const saved = watchDownloads();
    renderApp(
      <PrinterFiles
        {...fileProps([file])}
        printer={aPrinter({ ...printer, provider: "bambu_lan" })}
      />,
      { routes: { [`GET /api/v1/printers/${file.printer_id}/files`]: new Response("print") } },
    );
    await userEvent.click(screen.getByRole("button", { name: "Download" }));
    await waitFor(() => expect(saved).toHaveLength(1));
  });

  it("offers Jobs as the alternative for a transfer-only provider", async () => {
    const user = userEvent.setup();
    const props = fileProps([]);
    renderApp(
      <PrinterFiles
        {...props}
        printer={aPrinter({
          ...printer,
          provider: "bambu_lan",
          capabilities: printerCapabilities({ can_list_files: false }),
        })}
      />,
    );
    expect(screen.queryByRole("table")).not.toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Open in Jobs" }));
    expect(props.onOpenJobs).toHaveBeenCalledOnce();
  });

  it("renders empty inventory without file actions", () => {
    renderApp(<PrinterFiles {...fileProps([])} />);
    expect(screen.getByText("No printer files synced yet.")).toBeVisible();
    expect(screen.queryByRole("button", { name: "Delete" })).not.toBeInTheDocument();
  });

  it("shows a read error in place of an empty inventory", async () => {
    const app = renderApp(<PrinterFiles {...fileProps([])} />);
    const failure = Promise.withResolvers<PrinterFileRead[]>();
    let query: Promise<PrinterFileRead[] | undefined> | undefined;
    await act(async () => {
      query = app.client
        .fetchQuery({
          queryKey: printerKeys.files(printer.id),
          queryFn: () => failure.promise,
        })
        .catch(() => undefined);
    });
    expect(await screen.findByText("Loading...")).toBeVisible();
    await act(async () => {
      failure.reject(new Error("offline"));
      await query;
    });
    expect(await screen.findByText("Could not load printer files.")).toBeVisible();
  });
});

const answered = aPrintJob({
  ...completed,
  finish_photo_id: 12,
  can_review: true,
  review: { verdict: "bad", failure_category: "spaghetti", reviewed_at: started },
});

describe("PrinterRecentRuns", () => {
  it("asks in place only about the last print", () => {
    const earlier = { ...completed, can_review: true };
    renderApp(
      <PrinterRecentRuns
        printerId={4}
        jobs={[{ ...earlier, id: 8, finished_at: "2026-01-01T04:00:00Z" }, earlier]}
        inventory={printerArtifactInventory([file])}
        jobsHref="/printers/4?tab=jobs"
      />,
    );

    const [last, before] = screen.getAllByRole("listitem");
    expect(within(last!).getByRole("group", { name: "Did it come out well?" })).toBeVisible();
    expect(within(before!).getByRole("button", { name: "Did it come out well?" })).toBeVisible();
  });

  it("says why a failed print failed", () => {
    renderApp(
      <PrinterRecentRuns
        printerId={4}
        jobs={[{ ...external, error: "provider_error" }]}
        inventory={printerArtifactInventory([])}
        jobsHref="/printers/4?tab=jobs"
      />,
    );

    const run = within(screen.getByRole("listitem"));
    expect(run.getByText("The printer integration reported an error.")).toBeVisible();
  });

  it.each([
    { run: "an unwatched run", job: unwatched, ended_at: "2026-01-03T03:22:00.000Z", shown: "" },
    {
      run: "an unwatched run the printer measured at zero",
      job: { ...unwatched, actual_duration_s: 0 },
      ended_at: "2026-01-03T03:22:00.000Z",
      shown: " · 0s",
    },
    {
      run: "a watched run",
      job: { ...completed, elapsed_known: true },
      ended_at: "2026-01-01T03:23:06.000Z",
      shown: " · 1m 6s",
    },
  ])("shows the end of $run with no invented duration", ({ job, ended_at, shown }) => {
    renderApp(
      <PrinterRecentRuns
        printerId={4}
        jobs={[job]}
        inventory={printerArtifactInventory([file])}
        jobsHref="/printers/4?tab=jobs"
      />,
    );

    const ended = within(screen.getByRole("listitem")).getByRole("time");
    expect(ended).toHaveAttribute("datetime", ended_at);
    expect(ended.parentElement?.textContent).toBe(`${ended.textContent}${shown}`);
  });

  it("names a print started at the printer after its file", () => {
    const local = aPrintJob({
      id: 9,
      printer_id: 4,
      source: "external",
      state: "completed",
      artifact_evidence: "metadata_only",
      remote_filename: "local/Bracket.gcode",
      finished_at: "2026-01-01T03:20:05Z",
    });
    renderApp(
      <PrinterRecentRuns
        printerId={4}
        jobs={[local]}
        inventory={printerArtifactInventory([])}
        jobsHref="/printers/4?tab=jobs"
      />,
    );

    expect(screen.getByRole("listitem")).toHaveTextContent("Bracket.gcode");
    expect(screen.queryByText("External print evidence")).toBeNull();
  });
});

describe("Printer Jobs", () => {
  it("shows the photo of a print large from its row", async () => {
    renderApp(<PrinterJobHistory printer={printer} files={[file]} jobs={[answered, external]} />);
    const table = within(screen.getByRole("table", { name: "Print history" }));
    expect(table.getAllByRole("button", { name: /^Open the photo/ })).toHaveLength(1);

    await userEvent.click(
      table.getByRole("button", { name: "Open the photo of Thermal calibration coupon" }),
    );

    expect(screen.getByRole("dialog", { name: "Thermal calibration coupon" })).toBeVisible();
  });

  it("keeps the printer's outcome beside a bad answer", () => {
    renderApp(<PrinterJobHistory printer={printer} files={[file]} jobs={[answered]} />);

    const table = within(screen.getByRole("table", { name: "Print history" }));
    expect(
      table.getByRole("cell", {
        name: /^Failed\s*Printer reported: Completed\s*Came out badly · Spaghetti$/,
      }),
    ).toBeVisible();
  });

  it("finds a cancelled print by the answer it was given until the answer is removed", async () => {
    const cancelled = aPrintJob({ ...completed, state: "cancelled", can_review: true });
    const good = {
      ...cancelled,
      review: { verdict: "good" as const, failure_category: null, reviewed_at: started },
    };
    const table = () => within(screen.getByRole("table", { name: "Print history" }));
    const page = renderApp(<PrinterJobHistory printer={printer} files={[file]} jobs={[good]} />);
    await userEvent.selectOptions(screen.getByRole("combobox", { name: "Outcome" }), "Completed");
    expect(
      table().getByRole("cell", {
        name: /^Completed\s*Printer reported: Cancelled\s*Came out well$/,
      }),
    ).toBeVisible();

    page.rerender(<PrinterJobHistory printer={printer} files={[file]} jobs={[cancelled]} />);
    expect(table().getByText("No runs match your filters.")).toBeVisible();
    await userEvent.selectOptions(screen.getByRole("combobox", { name: "Outcome" }), "Cancelled");
    expect(table().getByRole("cell", { name: "Cancelled" })).toBeVisible();
  });

  it("lists a sent file without counting a print", async () => {
    const sent = aPrintJob({ ...completed, id: 9, started_at: null, is_print: false });
    renderApp(<PrinterJobHistory printer={printer} files={[file]} jobs={[completed, sent]} />);
    const table = within(screen.getByRole("table", { name: "Print history" }));

    expect(screen.getByText("1 run · 1 file sent")).toBeVisible();
    expect(
      table.getByRole("cell", { name: /^Sent to printer\s*No print start recorded$/ }),
    ).toBeVisible();
    await userEvent.selectOptions(screen.getByRole("combobox", { name: "Outcome" }), "Completed");
    expect(table.queryByText("Sent to printer")).toBeNull();
    expect(table.getAllByRole("row")).toHaveLength(2);
    expect(screen.getByText("1 run")).toBeVisible();
  });

  it("counts the rows a filter leaves", async () => {
    const sent = aPrintJob({ ...completed, id: 9, started_at: null, is_print: false });
    const jobs = [completed, aPrintJob({ ...completed, id: 8 }), external, sent];
    renderApp(<PrinterJobHistory printer={printer} files={[file]} jobs={jobs} />);
    const outcome = screen.getByRole("combobox", { name: "Outcome" });
    expect(screen.getByText("3 runs · 1 file sent")).toBeVisible();

    await userEvent.selectOptions(outcome, "Failed");
    expect(screen.getByText("1 run")).toBeVisible();

    await userEvent.selectOptions(outcome, "Sent to printer");
    expect(screen.getByText("1 file sent")).toBeVisible();
  });

  describe("the photos of a failure alert", () => {
    const cancelled = aPrintJob({ ...completed, state: "cancelled" });
    const PHOTOS = "GET /api/v1/printers/4/jobs/7/photos";
    const photo = (id: number, alert: PrintPhoto["alert"]) => ({
      id,
      kind: alert ? "alert" : "finish",
      captured_at: "2026-12-30T07:40:03Z",
      content_type: "image/jpeg",
      size_bytes: 10,
      width: 640,
      height: 360,
      alert,
    });
    const dismissed: NonNullable<PrintPhoto["alert"]> = {
      raised_at: "2026-12-30T07:40:03Z",
      state: "dismissed",
      closed_at: "2026-12-30T07:43:10Z",
    };
    const inspector = () => within(screen.getByRole("complementary", { name: "Selected run" }));

    it("stay with the print once the alert was dismissed", async () => {
      renderApp(
        <PrinterJobHistory printer={printer} files={[file]} jobs={[cancelled]} canViewPhotos />,
        { routes: { [PHOTOS]: json([photo(5, dismissed), photo(6, null)]) } },
      );
      const section = within(
        await inspector().findByRole("region", { name: "Failure alert photos" }),
      );
      expect(section.getByText(/^Raised /)).toBeVisible();
      expect(section.getByText(/^Marked as not a failure /)).toBeVisible();

      await userEvent.click(section.getByRole("button", { name: /Failure alert of/ }));

      expect(await screen.findByRole("dialog", { name: /^Failure alert of/ })).toBeVisible();
      expect(screen.getAllByRole("button", { name: /Failure alert of/ })).toHaveLength(1);
    });

    it("say so when the print ended without an answer", async () => {
      const ended: PrintPhoto["alert"] = { ...dismissed, state: "ended" };
      renderApp(
        <PrinterJobHistory printer={printer} files={[file]} jobs={[cancelled]} canViewPhotos />,
        { routes: { [PHOTOS]: json([photo(5, ended)]) } },
      );

      expect(await inspector().findByText(/^Unanswered when the print ended /)).toBeVisible();
    });

    it("are not requested without permission to see the camera", async () => {
      const app = renderApp(
        <PrinterJobHistory printer={printer} files={[file]} jobs={[cancelled]} />,
      );
      await screen.findByRole("complementary", { name: "Selected run" });

      expect(app.requests().filter(({ url }) => url.includes("/photos"))).toEqual([]);
    });

    it("report a failed read", async () => {
      renderApp(
        <PrinterJobHistory printer={printer} files={[file]} jobs={[cancelled]} canViewPhotos />,
        { routes: { [PHOTOS]: json({ detail: "forbidden" }, 403) } },
      );

      expect(
        await inspector().findByText("Could not load the failure alert photos."),
      ).toBeVisible();
    });
  });

  it("asks about the print named in the address", () => {
    renderApp(
      <PrinterJobHistory
        printer={printer}
        files={[file]}
        jobs={[external, { ...completed, can_review: true }]}
      />,
      { at: "/printers/4?tab=jobs&job=7" },
    );

    const inspector = within(screen.getByRole("complementary", { name: "Selected run" }));
    expect(inspector.getByText("Run #7", { exact: false })).toBeVisible();
    expect(inspector.getByRole("group", { name: "Did it come out well?" })).toBeVisible();
  });

  it("reads a linked print that is older than the list", async () => {
    renderApp(<PrinterJobHistory printer={printer} files={[file]} jobs={[external]} />, {
      at: "/printers/4?tab=jobs&job=7",
      routes: { "GET /api/v1/printers/4/jobs?job_id=7": json([completed]) },
    });

    const inspector = within(screen.getByRole("complementary", { name: "Selected run" }));
    expect(await inspector.findByText("Run #7", { exact: false })).toBeVisible();
  });

  it("uses the German noun for the print history column", () => {
    renderApp(<PrinterJobHistory printer={printer} files={[file]} jobs={[completed]} />, {
      locale: "de",
    });

    expect(screen.getByRole("columnheader", { name: "Druck" })).toBeVisible();
  });

  it("qualifies a completed external run with no recorded start", () => {
    renderApp(
      <PrinterJobHistory
        printer={printer}
        files={[]}
        jobs={[aPrintJob({ ...external, state: "completed", started_at: null })]}
      />,
    );
    const outcome = /Completed\s*No print start recorded/;
    const history = within(screen.getByRole("table", { name: "Print history" }));
    expect(history.getByRole("cell", { name: outcome })).toBeVisible();
    expect(history.getByRole("button", { name: "Prime tower" })).toHaveAccessibleDescription(
      outcome,
    );
    const inspector = within(screen.getByRole("complementary", { name: "Selected run" }));
    expect(inspector.getByText("No print start recorded")).toBeVisible();
  });

  it("joins visible matching inventory without resolving every run", async () => {
    await import("@/components/fleet-add-job");
    const otherFile = aPrinterFile({ id: 54, file_id: 22, model_id: 2, model_name: "Holder" });
    const rows = [
      completed,
      aPrintJob({ ...completed, id: 8, file_id: 22, model_id: 2 }),
      external,
    ];
    const app = renderApp(
      <PrinterJobHistory printer={printer} files={[file, otherFile]} jobs={rows} />,
      { routes: { "GET /api/v1/models/1": json(aModel({ files: [aRevision({ id: 20 })] })) } },
    );
    expect(screen.getByRole("heading", { name: "Thermal calibration coupon" })).toBeVisible();
    expect(screen.getByRole("heading", { name: "Holder" })).toBeVisible();
    expect(screen.getByRole("heading", { name: "Prime tower" })).toBeVisible();
    expect(await screen.findByRole("button", { name: "Queue again" })).toBeVisible();
    expect(
      app
        .requests()
        .map(({ url }) => url)
        .filter((url) => url.includes("/models/")),
    ).toEqual(["/api/v1/models/1"]);
  });

  it("does not join inventory whose Model id is hidden or different", () => {
    renderApp(
      <PrinterJobHistory
        printer={printer}
        jobs={[completed]}
        files={[aPrinterFile({ ...file, model_id: 42 })]}
      />,
    );
    expect(screen.getByRole("heading", { name: file.remote_filename })).toBeVisible();
    expect(
      screen.queryByRole("heading", { name: "Thermal calibration coupon" }),
    ).not.toBeInTheDocument();
  });

  it("shows a duration only for runs with both timestamps", () => {
    renderApp(<PrinterJobHistory printer={printer} files={[file]} jobs={[completed, external]} />);
    const table = within(screen.getByRole("table", { name: "Print history" }));
    const timed = table.getByRole("row", { name: /Thermal calibration coupon/ });
    const unknown = table.getByRole("row", { name: /Prime tower/ });
    expect(within(timed).getAllByRole("cell").at(-1)).toHaveTextContent("1m 6s");
    expect(within(unknown).getAllByRole("cell").at(-1)).toHaveTextContent("—");
  });

  it.each([
    {
      run: "an unwatched end",
      job: unwatched,
      ended_at: "2026-01-03T03:22:00.000Z",
      cell: "—",
      detail: "Not recorded",
    },
    {
      run: "a start noticed late",
      job: { ...completed, started_at: "2026-01-01T03:23:00Z", elapsed_known: false },
      ended_at: "2026-01-01T03:23:06.000Z",
      cell: "—",
      detail: "Not recorded",
    },
    {
      run: "an unwatched end with a measured zero",
      job: { ...unwatched, actual_duration_s: 0 },
      ended_at: "2026-01-03T03:22:00.000Z",
      cell: "0s",
      detail: "0s",
    },
    {
      run: "a watched run",
      job: { ...completed, elapsed_known: true },
      ended_at: "2026-01-01T03:23:06.000Z",
      cell: "1m 6s",
      detail: "1m 6s",
    },
  ])("shows $cell as the duration of $run", ({ job, ended_at, cell, detail }) => {
    renderApp(<PrinterJobHistory printer={printer} files={[file]} jobs={[job]} />);

    const row = within(screen.getByRole("row", { name: /Thermal calibration coupon/ }));
    expect(row.getAllByRole("cell").at(-1)).toHaveTextContent(cell);
    const run = within(screen.getByRole("complementary", { name: "Selected run" }));
    expect(run.getByText("Duration").parentElement).toHaveTextContent(`Duration${detail}`);
    const finished = within(run.getByText("Finished").parentElement!).getByRole("time");
    expect(finished).toHaveAttribute("datetime", ended_at);
  });

  it("does not call a run failed when nobody saw how it ended", () => {
    const vanished = { ...external, error: "provider_job_disappeared" };
    renderApp(<PrinterJobHistory printer={printer} files={[file]} jobs={[vanished]} />);
    const row = within(screen.getByRole("row", { name: /Prime tower/ }));

    expect(row.getByRole("cell", { name: "Print outcome unknown" })).toBeVisible();
    expect(row.queryByText("Failed")).toBeNull();
  });

  it("says why the selected run failed", () => {
    const refused = { ...external, error: "provider_error" };
    renderApp(<PrinterJobHistory printer={printer} files={[file]} jobs={[refused]} />);

    const detail = within(screen.getByRole("complementary", { name: "Selected run" }));
    expect(detail.getByText("The printer integration reported an error.")).toBeVisible();
  });

  it("selects a run from its result cell", async () => {
    const user = userEvent.setup();
    renderApp(<PrinterJobHistory printer={printer} files={[file]} jobs={[completed, external]} />);
    const row = screen.getByRole("row", { name: /Prime tower/ });
    await user.click(within(row).getByRole("cell", { name: "Failed" }));
    const button = within(row).getByRole("button", { name: "Prime tower" });
    expect(button).toHaveFocus();
    expect(button).toHaveAttribute("aria-pressed", "true");
  });

  it("describes each feed's printer-estimated spool use in plain words", () => {
    const fed = {
      ...completed,
      feed_assignment: [
        {
          filament_index: 0,
          slot_key: "ams:0:0",
          expected_material: "PLA",
          expected_color: "#445566FF",
          expected_tray_uuid: null,
          spool_replaced: false,
          printer_estimated_usage_pct_points: 12,
        },
      ],
    };
    renderApp(<PrinterJobHistory printer={printer} files={[file]} jobs={[fed]} />);
    const run = within(screen.getByRole("complementary", { name: "Selected run" }));
    expect(run.getByText("Used about 12% of the spool (printer estimate)")).toBeVisible();
  });

  it("retains the full instant behind a compact row timestamp", () => {
    renderApp(<PrinterJobHistory printer={printer} files={[file]} jobs={[completed]} />);
    const finished = new Date("2026-01-01T03:23:06Z");
    const short = finished.toLocaleString("en", { dateStyle: "short", timeStyle: "short" });
    const full = finished.toLocaleString("en", { dateStyle: "medium", timeStyle: "long" });
    const table = within(screen.getByRole("table", { name: "Print history" }));
    expect(table.getByText(short)).toHaveAttribute("title", full);
    expect(
      within(screen.getByRole("complementary", { name: "Selected run" })).getByText(full),
    ).toHaveAttribute("datetime", finished.toISOString());
  });

  it("selects a run within the current history filters", async () => {
    const user = userEvent.setup();
    renderApp(<PrinterJobHistory printer={printer} files={[file]} jobs={[completed, external]} />);
    const history = within(screen.getByRole("table", { name: "Print history" }));
    const inspector = within(screen.getByRole("complementary", { name: "Selected run" }));
    await user.selectOptions(screen.getByRole("combobox", { name: "Outcome" }), "failed");
    expect(
      history.queryByRole("button", { name: "Thermal calibration coupon" }),
    ).not.toBeInTheDocument();
    expect(inspector.getByText("Prime tower")).toBeVisible();
    expect(inspector.queryByRole("link", { name: "Open Model" })).not.toBeInTheDocument();
    await user.type(screen.getByRole("searchbox", { name: "Search runs" }), "thermal");
    expect(history.getByText("No runs match your filters.")).toBeVisible();
    expect(inspector.queryByRole("button", { name: "Evidence" })).not.toBeInTheDocument();
  });

  it("keeps run columns in empty history", () => {
    renderApp(<PrinterJobHistory printer={printer} files={[]} jobs={[]} />);
    expect(screen.getByText("No print jobs yet.")).toBeVisible();
    expect(screen.getAllByRole("columnheader").map((header) => header.textContent)).toEqual([
      "Print",
      "Outcome",
      "Finished",
      "Duration",
    ]);
  });
});

describe("files of an integration that only watches", () => {
  const watched = (can_upload: boolean) =>
    aPrinter({
      id: 4,
      capabilities: printerCapabilities({ can_list_files: false, can_upload }),
    });

  it("explains that it cannot receive files", () => {
    renderApp(<PrinterFiles {...fileProps([])} printer={watched(false)} />);

    expect(
      screen.getByText(
        "This integration only reads the printer's activity. It cannot receive files.",
      ),
    ).toBeVisible();
    expect(screen.queryByText("Files you send appear in Jobs.")).not.toBeInTheDocument();
  });

  it("still points to Jobs when files can be sent", () => {
    renderApp(<PrinterFiles {...fileProps([])} printer={watched(true)} />);

    expect(screen.getByText("Files you send appear in Jobs.")).toBeVisible();
  });
});
