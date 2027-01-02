/*
 * What actually came out of the printer, and how it got recorded.
 *
 * Two paths write here and they answer different questions. Importing from a
 * printer is a *reconciliation*: it pulls jobs the machine already ran, so
 * running it twice must not double the history — and when there is nothing new
 * it has to say so rather than looking like it failed. Logging by hand is for
 * everything the printer never reported: a print run before PrintStash existed,
 * or one on a machine it does not talk to at all.
 *
 * A manual entry can name a printer that is not registered, and that is
 * deliberate — refusing the free-text name would make the whole feature useless
 * to somebody logging a print from a friend's machine. It travels as a name with
 * no id, and conflating the two would attach the job to whichever printer
 * happened to be selected.
 *
 * The figures a job carries — filament, duration, cost — feed the statistics
 * page, so a field left empty has to arrive as "unknown" rather than as zero.
 */

import "@testing-library/jest-dom/vitest";
import { act, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from "vitest";

import { PrintHistorySection } from "@/components/model-detail/print-history-section";
import { queryKeys } from "@/lib/query-client";
import {
  aLocalSpool,
  aPrinter,
  aSpool,
  aSpoolmanStatus,
  printerCapabilities,
} from "@/test-support/factories";
import { json, memberSession, renderApp, type RenderAppOptions } from "@/test-support/render";
import type { FileRead, ModelPrintJobRead } from "@/types";

const FROZEN_NOW = "2026-01-01T00:00:00Z";

function aGcode(over: Partial<FileRead> = {}): FileRead {
  return {
    id: 20,
    model_id: 1,
    original_filename: "part.gcode",
    file_type: "gcode",
    version: 1,
    design_version_id: 1,
    size_bytes: 4096,
    sha256: "b".repeat(64),
    geometric_sha256: null,
    revision_label: "PLA draft",
    revision_status: null,
    revision_notes: null,
    is_recommended: true,
    uploaded_at: FROZEN_NOW,
    metadata: null,
    tags: [],
    ...over,
  };
}

function aPrintJob(over: Partial<ModelPrintJobRead> = {}): ModelPrintJobRead {
  return {
    id: 30,
    printer_id: 4,
    printer_name: "Voron",
    file_id: 20,
    remote_filename: "part.gcode",
    source: "printer",
    external_display_name: null,
    artifact_evidence: "matched",
    gcode_revision_number: 1,
    revision_label: "PLA draft",
    state: "completed",
    failure_category: null,
    material_type: "PLA",
    error: null,
    fault: null,
    filament_used_g: 42,
    actual_duration_s: 3600,
    filament_cost: 1.2,
    spool_id: null,
    spool_name: null,
    planned_spools: [],
    reported_spools: [],
    plate_index: null,
    batch_id: null,
    finish_photo_id: null,
    review: null,
    can_review: false,
    is_print: true,
    started_at: FROZEN_NOW,
    finished_at: FROZEN_NOW,
    created_at: FROZEN_NOW,
    ...over,
  };
}

function renderHistory(
  options: RenderAppOptions & {
    jobs?: ModelPrintJobRead[];
    initialEntry?: { fileId: number; state: "completed" | "failed" };
    /** Spoolman is on and the form reads its spools through `routes`. */
    readSpools?: boolean;
  } = {},
) {
  const {
    jobs = [aPrintJob()],
    initialEntry,
    seed = [],
    routes = {},
    readSpools = false,
    ...rest
  } = options;
  const spoolman: [readonly unknown[], unknown][] = readSpools
    ? [[queryKeys.spoolmanStatus, aSpoolmanStatus()]]
    : [
        [queryKeys.spoolmanStatus, { enabled: false, url: null, reachable: false }],
        [queryKeys.spools, []],
      ];
  const onJobCreated = vi.fn<(job: ModelPrintJobRead) => void>();
  const result = renderApp(
    <PrintHistorySection
      jobs={jobs}
      initialEntry={initialEntry}
      modelId={1}
      gcodeFiles={[aGcode()]}
      onJobCreated={onJobCreated}
      onCategorySaved={() => {}}
    />,
    {
      seed: [[queryKeys.printers, [aPrinter({ id: 4, name: "Voron" })]], ...spoolman, ...seed],
      routes: {
        "GET /api/v1/inventory": json({ source: "unconfigured", spools: [] }),
        "GET /api/v1/printers": json([aPrinter({ id: 4, name: "Voron" })]),
        "GET /api/v1/spoolman/status": json({ enabled: false, url: null, reachable: false }),
        "GET /api/v1/models/1/print-jobs": json(jobs),
        ...routes,
      },
      ...rest,
    },
  );
  return { ...result, onJobCreated };
}

async function openPrint(name: RegExp = / Voron/) {
  await userEvent.click(await screen.findByRole("button", { name }));
  return within(await screen.findByRole("dialog", { name }));
}

/** Open the add-a-print form. */
async function openForm(user: ReturnType<typeof userEvent.setup>) {
  await user.click(await screen.findByRole("button", { name: "Record result" }));
  await screen.findByRole("dialog", { name: "Record result" });
}

async function chooseVoron(user: ReturnType<typeof userEvent.setup>) {
  await user.click(await screen.findByRole("button", { name: /^Printer$/ }));
  await user.click(await screen.findByRole("option", { name: /^Voron$/ }));
}

beforeAll(async () => {
  await import("@/components/model-detail/record-result/record-result-dialog");
});

beforeEach(() => {
  window.localStorage.clear();
});

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("PrintHistorySection", () => {
  it.each([
    ["operator_marked_failed", "Eine Bedienperson hat diesen Druck als fehlgeschlagen markiert"],
    ["provider_job_disappeared", "Der Drucker meldet diesen Druckauftrag nicht mehr"],
    ["printer_not_ready", "Der Drucker ist nicht bereit. Prüfe seinen aktuellen Status"],
  ])("localizes the recorded failure code %s", (error, label) => {
    renderHistory({ locale: "de", jobs: [aPrintJob({ state: "failed", error })] });

    expect(screen.getByText(label)).toBeVisible();
  });

  it("says that a bare number is the error the printer gave", () => {
    renderHistory({ locale: "de", jobs: [aPrintJob({ state: "failed", error: "1299" })] });

    expect(screen.getByText("Druckerfehler 1299")).toBeVisible();
  });

  it.each([
    [{ code: "0700_8003", part: "ams", cause: null } as const, "The AMS reports a problem."],
    [
      { code: "0700_8011", part: "ams", cause: "filament_runout" } as const,
      "The filament ran out. Load another spool.",
    ],
    [{ code: "0C00_8001", part: null, cause: null } as const, "The printer reports a problem."],
  ])("words the fault %j as the printer page does", async (fault, wording) => {
    renderHistory({ jobs: [aPrintJob({ state: "failed", error: "50364419", fault })] });

    expect(await screen.findByText(wording.slice(0, -1))).toBeVisible();
    const print = await openPrint();
    expect(print.getByText(new RegExp(`^${RegExp.escape(wording)}`))).toBeVisible();
    expect(print.getByText(fault.code)).toBeVisible();
    expect(screen.queryByText(/50364419/)).toBeNull();
  });

  it.each(["provider_job_disappeared", "dispatch_outcome_unknown"])(
    "does not call a print failed when it ended with %s",
    (error) => {
      renderHistory({ jobs: [aPrintJob({ state: "failed", error })] });

      expect(screen.getByText(/^Print outcome unknown on /)).toBeVisible();
      expect(screen.queryByText(/^Failed/)).toBeNull();
    },
  );

  it.each([
    { source: "manual" as const, error: "operator_marked_failed" },
    { source: "printer" as const, error: "Open" },
  ])("preserves recorded failure text $error from $source", ({ source, error }) => {
    renderHistory({ locale: "de", jobs: [aPrintJob({ state: "failed", source, error })] });

    expect(screen.getByText(error)).toBeVisible();
  });

  it("keeps an unknown printer code in the localized failure message", () => {
    renderHistory({
      locale: "de",
      jobs: [aPrintJob({ state: "failed", error: "new_printer_detail" })],
    });

    expect(screen.getByText(/Fehler: new_printer_detail$/)).toBeVisible();
  });

  it("labels a partial stopped-run cost in its original currency", async () => {
    renderHistory({
      jobs: [
        aPrintJob({
          state: "cancelled",
          production_cost: {
            currency: "EUR",
            total: 0.25,
            material: null,
            machine: 0.25,
            estimated: true,
          },
        }),
      ],
    });

    const print = await openPrint();
    expect(print.getByText("Estimated partial cost · €0.25")).toBeVisible();
    expect(print.getByText("Machine · €0.25")).toBeVisible();
  });

  describe("listing prints", () => {
    it("lists the prints already recorded", async () => {
      renderHistory();

      const list = await screen.findByRole("list", { name: "Print history" });
      expect(screen.getByRole("heading", { name: /Print history · 1/ })).toBeVisible();
      expect(within(list).getByRole("button", { name: /^Printed on Voron/ })).toHaveTextContent(
        "1h 0m · 42g",
      );
    });

    it.each([
      ["the recorded cause", { failure_category: "layer_shift" as const }, "Layer shift · "],
      ["the printer's error", { error: "operator_marked_failed" }, "An operator marked this"],
      ["that nobody gave one", { failure_category: "unknown" as const }, "Reason not given · "],
      [
        "a person's answer over the report",
        { review: { verdict: "bad" as const, failure_category: "clog" as const, reviewed_at: "" } },
        "Came out badly · Nozzle clog · ",
      ],
    ])("gives %s as the reason a print failed", async (_label, over, reason) => {
      renderHistory({ jobs: [aPrintJob({ state: "failed", ...over })] });

      expect(await screen.findByRole("button", { name: /^Failed on Voron/ })).toHaveTextContent(
        reason,
      );
    });

    it("asks no reason of a print that somebody cancelled", async () => {
      renderHistory({
        jobs: [aPrintJob({ state: "cancelled", failure_category: "user_cancelled" })],
      });

      const row = await screen.findByRole("button", { name: /^Cancelled on Voron/ });
      expect(row).not.toHaveTextContent(/Reason not given|Cancelled by user/);
    });

    it("leaves unrecorded time out of a queued print", async () => {
      renderHistory({
        jobs: [aPrintJob({ state: "queued", actual_duration_s: null, filament_used_g: null })],
      });

      const row = await screen.findByRole("button", { name: /^Queued on Voron/ });
      expect(row).not.toHaveTextContent(/—|null|Not recorded/);
    });

    it("keeps the technical record in the print's own dialog", async () => {
      renderHistory();
      expect(await screen.findByRole("button", { name: /^Printed on Voron/ })).toBeVisible();
      expect(screen.queryByTestId("print-job-reproducibility")).not.toBeInTheDocument();

      const print = await openPrint();

      expect(print.getByTestId("print-job-reproducibility")).toHaveTextContent(
        "External/basic evidence",
      );
      expect(print.getByRole("button", { name: "Attempt history" })).toBeVisible();
    });

    it("returns to the same row when the print closes", async () => {
      const user = userEvent.setup();
      renderHistory({ jobs: [aPrintJob(), aPrintJob({ id: 31, state: "failed" })] });
      await openPrint(/^Failed on Voron/);

      await user.keyboard("{Escape}");

      await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
      expect(screen.getByRole("button", { name: /^Failed on Voron/ })).toHaveFocus();
    });

    it.each([
      { name: "only sent", job: { state: "completed", is_print: false }, notes: 1 },
      { name: "not even sent", job: { state: "failed", is_print: false }, notes: 1 },
      { name: "printed", job: { state: "completed", is_print: true }, notes: 0 },
      {
        name: "still in the queue",
        job: { state: "queued", is_print: false, finished_at: null },
        notes: 0,
      },
    ] as const)("notes a job without a print: $name", ({ job, notes }) => {
      renderHistory({ jobs: [aPrintJob(job)] });

      expect(screen.queryAllByText(/No print start recorded/)).toHaveLength(notes);
    });

    it.each([
      { is_print: true, asked: 1 },
      { is_print: false, asked: 0 },
    ])("asks why a print failed, not an upload: $is_print", async ({ is_print, asked }) => {
      renderHistory({
        jobs: [aPrintJob({ state: "failed", failure_category: "unknown", is_print })],
      });

      const print = await openPrint();
      expect(print.queryAllByRole("button", { name: /^Edit failure category/ })).toHaveLength(
        asked,
      );
    });

    it("names a file that was only sent as sent", () => {
      renderHistory({ jobs: [aPrintJob({ state: "completed", is_print: false })] });

      expect(screen.getByRole("button", { name: /^Sent to Voron/ })).toBeVisible();
      expect(screen.queryByText(/^Printed on/)).toBeNull();
    });

    it("says so when nothing has been printed", async () => {
      renderHistory({ jobs: [] });

      expect(await screen.findByText("No print history yet.")).toBeVisible();
      expect(screen.getByText(/Record a result after each print/)).toBeVisible();
      expect(screen.getByRole("heading", { name: /Print history · 0/ })).toBeVisible();
    });
  });

  describe("how a print came out", () => {
    it("shows its photo beside the question", async () => {
      renderHistory({ jobs: [aPrintJob({ finish_photo_id: 12, can_review: true })] });

      const print = await openPrint();
      expect(print.getByRole("button", { name: /^Open the photo of/ })).toBeVisible();
      expect(print.getByRole("button", { name: "Did it come out well?" })).toBeVisible();
    });

    it("states the cause of a badly judged print once", async () => {
      renderHistory({
        jobs: [
          aPrintJob({
            failure_category: "layer_shift",
            review: {
              verdict: "bad",
              failure_category: "layer_shift",
              reviewed_at: FROZEN_NOW,
            },
            can_review: true,
          }),
        ],
      });

      const print = await openPrint();
      expect(print.getAllByRole("button", { name: /Layer shift/ })).toHaveLength(1);
    });

    it("leaves a print without a photo as it was", async () => {
      renderHistory({ jobs: [aPrintJob()] });

      const print = await openPrint();
      expect(print.queryByRole("button", { name: /photo/ })).not.toBeInTheDocument();
      expect(print.queryByText("Did it come out well?")).not.toBeInTheDocument();
    });
  });

  describe("spools of each print", () => {
    it("shows the spool planned for each tool", async () => {
      renderHistory({
        jobs: [
          aPrintJob({
            planned_spools: [
              { tool_index: 0, spool_id: 12, spool_name: "PLA Red", spool_filament_id: 4 },
              { tool_index: 1, spool_id: 15, spool_name: null, spool_filament_id: null },
            ],
          }),
        ],
      });

      const print = await openPrint();
      const planned = print.getByText("Planned spools:").closest("div");
      expect(planned).toHaveTextContent("Tool 0: PLA Red (#12) · Tool 1: #15");
    });

    it("shows numeric Spoolman history beside a named plan", async () => {
      renderHistory({
        jobs: [
          aPrintJob({
            planned_spools: [
              { tool_index: null, spool_id: 12, spool_name: "PLA Red", spool_filament_id: 4 },
            ],
            reported_spools: [
              {
                provider: "spoolman",
                spool_id: 12,
                spool_name: "Untrusted PETG",
                spool_filament_id: 4,
              },
              { provider: "spoolman", spool_id: 15, spool_name: null, spool_filament_id: null },
              { provider: "acme-feeder", spool_id: 3, spool_name: null, spool_filament_id: null },
            ],
          }),
        ],
      });

      const print = await openPrint();
      expect(
        print.getByText("Printer-reported Spoolman numbers (unverified):").closest("div"),
      ).toHaveTextContent("#12 · #15");
      expect(screen.queryByText(/Untrusted PETG/)).not.toBeInTheDocument();
      expect(screen.getByText("Reported by acme-feeder:").closest("div")).toHaveTextContent("#3");
      expect(screen.getByText("Planned spools:").closest("div")).toHaveTextContent("PLA Red (#12)");
    });

    it("shows no spool line for a print that recorded none", async () => {
      renderHistory();

      const print = await openPrint();
      expect(print.queryByText("Planned spools:")).not.toBeInTheDocument();
    });
  });

  describe("repeating a print", () => {
    const repeatable = aPrintJob({
      source: "printer_history",
      artifact_evidence: "vault",
      printer_id: 4,
    });

    // Queue again is a lazy chunk; load it once so a slow import is not a
    // missing button.
    beforeAll(async () => {
      await import("@/components/fleet-add-job");
    });

    it("offers Queue again on a print of a saved revision", async () => {
      renderHistory({ jobs: [repeatable] });

      const print = await openPrint();
      expect(await print.findByRole("button", { name: "Queue again" })).toBeVisible();
    });

    it.each([
      [
        "where the user cannot print",
        {},
        aPrinter({ id: 4, name: "Voron", access: { ...aPrinter().access, can_print: false } }),
      ],
      [
        "on a captured outside print",
        { source: "external", artifact_evidence: "metadata_only" },
        aPrinter({ id: 4, name: "Voron" }),
      ],
    ])("omits Queue again %s", async (_label, over, printer) => {
      renderHistory({
        jobs: [aPrintJob({ ...repeatable, ...over })],
        seed: [[queryKeys.printers, [printer]]],
        routes: { "GET /api/v1/printers": json([printer]) },
      });

      const print = await openPrint();
      await act(async () => {});
      expect(print.getByRole("button", { name: "Attempt history" })).toBeVisible();
      expect(print.queryByRole("button", { name: "Queue again" })).not.toBeInTheDocument();
    });
  });

  describe("choosing how to record one", () => {
    it("opens on manual entry", async () => {
      const user = userEvent.setup();
      renderHistory();

      await openForm(user);

      expect(screen.getByRole("dialog", { name: "Record result" })).toBeInTheDocument();
    });

    it("offers importing from a printer instead", async () => {
      const user = userEvent.setup();
      renderHistory();
      await user.click(screen.getByRole("button", { name: "Import from printer" }));

      expect(screen.getByRole("dialog", { name: "Import from printer" })).toBeInTheDocument();
    });
  });

  describe("answering for a print already in the history", async () => {
    const finished = aPrintJob({
      id: 41,
      can_review: true,
      plate_index: 2,
      started_at: "2026-01-01T09:00:00Z",
      finished_at: "2026-01-01T11:30:00Z",
      planned_spools: [
        { tool_index: null, spool_id: 12, spool_name: "PLA Red", spool_filament_id: 4 },
      ],
    });
    const stopped = aPrintJob({
      id: 42,
      can_review: true,
      state: "cancelled",
      printer_name: "Prusa",
    });
    const failed = aPrintJob({
      id: 43,
      can_review: true,
      state: "failed",
      failure_category: "clog",
    });
    const review = { verdict: "bad", failure_category: null, reviewed_at: FROZEN_NOW };
    const REVIEWS = {
      "PUT /api/v1/print-jobs/41/review": json(review),
      "PUT /api/v1/print-jobs/42/review": json(review),
      "PUT /api/v1/print-jobs/43/review": json(review),
      "POST /api/v1/models/1/print-jobs": json(aPrintJob({ id: 50 })),
    };
    const asked = { fileId: 20, state: "completed" as const };
    const prints = () => within(screen.getByRole("group", { name: "Which print was it?" }));
    const renderAsked = async (options: Parameters<typeof renderHistory>[0]) => {
      const app = renderHistory({ initialEntry: asked, ...options });
      await screen.findByRole("dialog", { name: "Record result" });
      return app;
    };
    const put = (app: ReturnType<typeof renderHistory>) =>
      app.requestsWithMethod("PUT").map(({ url, body }) => ({ url, body: JSON.parse(body ?? "") }));

    it("tells the prints of the revision apart", async () => {
      await renderAsked({ jobs: [finished, stopped] });

      const row = prints().getByRole("radio", { name: /Voron · Plate 2/ });
      expect(row).toHaveAccessibleName(/Jan 1, 2026.*30.*PLA Red.*Success/);
      expect(prints().getByRole("radio", { name: /Prusa.*Cancelled/ })).toBeVisible();
    });

    it("lists the print that ended last first", async () => {
      const older = aPrintJob({ ...stopped, finished_at: "2025-12-01T00:00:00Z" });
      await renderAsked({ jobs: [older, finished] });

      expect(
        prints()
          .getAllByRole("radio")
          .map((radio) => radio.closest("label")?.textContent),
      ).toEqual([
        expect.stringMatching(/^Voron/),
        expect.stringMatching(/^Prusa/),
        "Another print that is not listed",
      ]);
    });

    it("judges the print without recording another one", async () => {
      const user = userEvent.setup();
      const app = await renderAsked({ jobs: [finished], routes: REVIEWS });

      expect(prints().getByRole("radio", { name: /Voron/ })).toBeChecked();
      await user.click(screen.getByRole("radio", { name: "Failed" }));
      await user.click(screen.getByRole("button", { name: "What went wrong? (optional)" }));
      await user.click(screen.getByRole("option", { name: "Adhesion" }));
      await user.click(screen.getByRole("button", { name: "Save" }));

      await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
      expect(put(app)).toEqual([
        {
          url: "/api/v1/print-jobs/41/review",
          body: { verdict: "bad", failure_category: "adhesion" },
        },
      ]);
      expect(app.requestsWithMethod("POST")).toEqual([]);
    });

    it("waits for a choice between several unanswered prints", async () => {
      const user = userEvent.setup();
      const app = await renderAsked({
        jobs: [finished, stopped],
        routes: REVIEWS,
      });
      expect(screen.getByText("Choose the print.")).toBeVisible();
      expect(screen.queryByRole("group", { name: "Observed outcome" })).not.toBeInTheDocument();
      expect(screen.getByRole("button", { name: "Save record" })).toBeDisabled();

      await user.click(prints().getByRole("radio", { name: /Voron/ }));
      await user.click(screen.getByRole("button", { name: "Save" }));

      await waitFor(() =>
        expect(put(app)).toEqual([
          { url: "/api/v1/print-jobs/41/review", body: { verdict: "good" } },
        ]),
      );
    });

    it("suggests Failed for a print that was stopped", async () => {
      await renderAsked({ jobs: [stopped] });

      expect(screen.getByRole("radio", { name: "Failed" })).toBeChecked();
      expect(screen.queryByRole("radio", { name: "Cancelled" })).not.toBeInTheDocument();
    });

    it("lets a stopped print be a success", async () => {
      const user = userEvent.setup();
      const app = await renderAsked({ jobs: [stopped], routes: REVIEWS });

      await user.click(screen.getByRole("radio", { name: "Success" }));
      await user.click(screen.getByRole("button", { name: "Save" }));

      await waitFor(() =>
        expect(put(app)).toEqual([
          { url: "/api/v1/print-jobs/42/review", body: { verdict: "good" } },
        ]),
      );
    });

    it("starts from the answer a print already has", async () => {
      const user = userEvent.setup();
      await renderAsked({
        jobs: [
          aPrintJob({
            ...finished,
            review: { verdict: "bad", failure_category: "clog", reviewed_at: FROZEN_NOW },
          }),
        ],
      });

      await user.click(prints().getByRole("radio", { name: /Came out badly · Nozzle clog/ }));

      expect(screen.getByRole("radio", { name: "Failed" })).toBeChecked();
    });

    it("still records a print that is not listed", async () => {
      const user = userEvent.setup();
      const app = await renderAsked({ jobs: [finished], routes: REVIEWS });

      await user.click(prints().getByRole("radio", { name: "Another print that is not listed" }));
      await user.click(screen.getByRole("button", { name: "Save record" }));

      await waitFor(() => expect(app.requestsWithMethod("POST")).toHaveLength(1));
      expect(app.requestsWithMethod("PUT")).toEqual([]);
    });

    it("keeps a hand-written draft when a print ends meanwhile", async () => {
      const user = userEvent.setup();
      const section = (jobs: ModelPrintJobRead[]) => (
        <PrintHistorySection
          jobs={jobs}
          initialEntry={{ fileId: 20, state: "failed" }}
          modelId={1}
          gcodeFiles={[aGcode()]}
          onJobCreated={() => {}}
          onCategorySaved={() => {}}
        />
      );
      const app = renderApp(section([]), {
        seed: [
          [queryKeys.printers, [aPrinter({ id: 4, name: "Voron" })]],
          [queryKeys.spoolmanStatus, { enabled: false, url: null, reachable: false }],
        ],
      });
      await user.type(
        await screen.findByRole("textbox", { name: "What went wrong" }),
        "Corner lifted",
      );

      app.rerender(section([finished]));

      expect(prints().getByRole("radio", { name: /Voron/ })).not.toBeChecked();
      expect(screen.getByRole("textbox", { name: "What went wrong" })).toHaveValue("Corner lifted");
    });

    it("lets a print the printer reported as failed be a success", async () => {
      const user = userEvent.setup();
      const app = await renderAsked({ jobs: [failed], routes: REVIEWS });
      expect(prints().getByRole("radio", { name: /Voron.*Failed/ })).not.toBeChecked();

      await user.click(prints().getByRole("radio", { name: /Voron.*Failed/ }));
      expect(screen.getByRole("radio", { name: "Failed" })).toBeChecked();
      await user.click(screen.getByRole("radio", { name: "Success" }));
      await user.click(screen.getByRole("button", { name: "Save" }));

      await waitFor(() =>
        expect(put(app)).toEqual([
          { url: "/api/v1/print-jobs/43/review", body: { verdict: "good" } },
        ]),
      );
    });

    it("keeps the cause a failed print already has", async () => {
      const user = userEvent.setup();
      const app = await renderAsked({ jobs: [failed], routes: REVIEWS });

      await user.click(prints().getByRole("radio", { name: /Voron.*Failed/ }));
      await user.click(screen.getByRole("button", { name: "Save" }));

      await waitFor(() =>
        expect(put(app)).toEqual([
          {
            url: "/api/v1/print-jobs/43/review",
            body: { verdict: "bad", failure_category: "clog" },
          },
        ]),
      );
    });

    it("starts from the unanswered print when another one failed", async () => {
      await renderAsked({ jobs: [failed, finished] });

      expect(prints().getByRole("radio", { name: /PLA Red/ })).toBeChecked();
    });

    it("asks how a print ended when nobody saw its end", async () => {
      const user = userEvent.setup();
      const unseen = aPrintJob({ ...failed, error: "provider_job_disappeared" });
      const app = await renderAsked({ jobs: [unseen], routes: REVIEWS });

      expect(prints().getByRole("radio", { name: /Voron.*Print outcome unknown/ })).toBeChecked();
      expect(screen.getByRole("radio", { name: "Failed" })).not.toBeChecked();
      await user.click(screen.getByRole("radio", { name: "Success" }));
      await user.click(screen.getByRole("button", { name: "Save" }));

      await waitFor(() =>
        expect(put(app)).toEqual([
          { url: "/api/v1/print-jobs/43/review", body: { verdict: "good" } },
        ]),
      );
    });

    it("shows a print that never started without asking about it", async () => {
      await renderAsked({ jobs: [aPrintJob({ state: "failed", can_review: false })] });

      expect(prints().getByRole("radio", { name: /Voron.*Failed/ })).toBeDisabled();
      expect(
        prints().getByRole("radio", { name: "Another print that is not listed" }),
      ).toBeChecked();
    });

    it.each([
      ["another revision with the same file name", { file_id: 21 }],
      ["a job cancelled before it started", { state: "cancelled" as const, started_at: null }],
      ["a print that is still running", { state: "printing" as const }],
    ])("leaves out %s", async (_label, over) => {
      await renderAsked({
        jobs: [aPrintJob({ ...over, can_review: false })],
      });

      expect(screen.queryByRole("group", { name: "Which print was it?" })).toBeNull();
    });

    it("keeps the choice when the server refuses the answer", async () => {
      const user = userEvent.setup();
      await renderAsked({
        jobs: [stopped],
        routes: {
          "PUT /api/v1/print-jobs/42/review": json({ detail: "review_belongs_to_build" }, 409),
        },
      });

      await user.click(screen.getByRole("button", { name: "Save" }));

      expect(
        await screen.findByText("The pieces confirmed in the build already answer this."),
      ).toBeVisible();
      expect(prints().getByRole("radio", { name: /Prusa/ })).toBeChecked();
    });
  });

  describe("logging a print by hand", () => {
    const stock = aSpool({ selection_target: `spoolman-target-e${"a".repeat(32)}-v2` });
    it("hides private inventory from a member even with a warm cache", async () => {
      const app = renderHistory({
        auth: memberSession(),
        readSpools: true,
        seed: [[queryKeys.spools, [stock]]],
      });
      await openForm(userEvent.setup());
      expect(screen.queryByRole("button", { name: /Spool \(optional\)/ })).toBeNull();
      expect(app.requests().some((request) => request.url.includes("/spoolman"))).toBe(false);
    });

    it("limits a print deduction to the remaining local stock", async () => {
      const user = userEvent.setup();
      const roll = aLocalSpool({ name: "Copper", remaining_g: 50 });
      const app = renderHistory({
        routes: {
          "GET /api/v1/inventory": json({ source: "local", spools: [roll] }),
          "POST /api/v1/models/1/print-jobs": json(aPrintJob({ id: 31 })),
        },
      });
      await openForm(user);
      await user.click(screen.getByRole("radio", { name: "Success" }));
      await chooseVoron(user);
      await user.click(await screen.findByRole("button", { name: "Spool" }));
      await user.click(await screen.findByRole("option", { name: /Copper/ }));
      const input = screen.getByLabelText("Filament used (g)");
      const save = screen.getByRole("button", { name: "Save record" });
      await user.type(input, "51");
      expect(save).toBeDisabled();
      await user.clear(input);
      await user.type(input, "12.5");
      await user.click(save);
      await waitFor(() => expect(app.requestsWithMethod("POST")).toHaveLength(1));
      expect(JSON.parse(app.requestsWithMethod("POST")[0].body ?? "{}")).toMatchObject({
        local_usage: {
          spool_id: roll.id,
          label_ref: roll.label_ref,
          revision: roll.revision,
          grams: 12.5,
        },
      });
    });

    async function recordWithSpool() {
      const user = userEvent.setup();
      const app = renderHistory({
        readSpools: true,
        seed: [[queryKeys.spools, [stock]]],
        routes: {
          "GET /api/v1/spoolman/spools": json([stock]),
          "POST /api/v1/models/1/print-jobs": json(aPrintJob({ id: 31 })),
        },
      });
      await openForm(user);
      await user.click(screen.getByRole("radio", { name: "Success" }));
      await chooseVoron(user);
      await user.click(screen.getByRole("button", { name: /Spool \(optional\)/ }));
      await user.click(await screen.findByRole("option", { name: /PLA Red/ }));
      return { user, app, save: screen.getByRole("button", { name: "Save record" }) };
    }

    it("keeps the selected identity when expired inventory recovers", async () => {
      const { user, app, save } = await recordWithSpool();
      try {
        vi.useFakeTimers({ toFake: ["Date"] });
        vi.setSystemTime(Date.now() + 300_001);
        await user.click(screen.getByRole("radio", { name: "Failed" }));
        expect(save).toBeDisabled();
        expect(app.requestsWithMethod("POST")).toHaveLength(0);
        await user.click(screen.getByRole("button", { name: "Retry" }));
        await waitFor(() => expect(save).toBeEnabled());
        await user.click(save);
        await waitFor(() => expect(app.requestsWithMethod("POST")).toHaveLength(1));
        expect(JSON.parse(app.requestsWithMethod("POST")[0].body ?? "{}")).toMatchObject({
          spool_id: 12,
          spool_filament_id: 4,
          spool_name: "PLA Red",
        });
      } finally {
        vi.useRealTimers();
      }
    });

    it("never substitutes a same-number spool from a replacement inventory", async () => {
      const { user, app, save } = await recordWithSpool();
      act(() =>
        app.client.setQueryData(queryKeys.spools, [
          {
            ...stock,
            selection_target: `spoolman-target-e${"b".repeat(32)}-v3`,
            filament_name: "Blue",
          },
        ]),
      );
      await waitFor(() => expect(save).toBeDisabled());
      await user.click(screen.getByRole("button", { name: /Spool \(optional\)/ }));
      await user.click(await screen.findByRole("option", { name: "No spool" }));
      await user.click(save);
      await waitFor(() => expect(app.requestsWithMethod("POST")).toHaveLength(1));
      expect(JSON.parse(app.requestsWithMethod("POST")[0].body ?? "{}")).toMatchObject({
        spool_id: null,
        spool_filament_id: null,
        spool_name: null,
      });
    });

    it("allows explicit clearing after inventory access is refused", async () => {
      const { user, app, save } = await recordWithSpool();
      app.route({ "GET /api/v1/spoolman/spools": json({}, 403) });
      await act(async () => app.client.refetchQueries({ queryKey: queryKeys.spools }));
      const clear = await screen.findByRole("button", { name: "Clear spool selection" });
      expect(save).toBeDisabled();
      expect(screen.queryByText(/PLA Red/)).toBeNull();
      await user.click(clear);
      expect(app.requestsWithMethod("POST")).toHaveLength(0);
      await user.click(save);
      await waitFor(() => expect(app.requestsWithMethod("POST")).toHaveLength(1));
      expect(JSON.parse(app.requestsWithMethod("POST")[0].body ?? "{}")).toMatchObject({
        spool_id: null,
        spool_filament_id: null,
        spool_name: null,
      });
    });

    it("POSTs the print the user described", async () => {
      const user = userEvent.setup();
      const { requestsWithMethod } = renderHistory({
        routes: { "POST /api/v1/models/1/print-jobs": json(aPrintJob({ id: 31 })) },
      });
      await openForm(user);
      await user.click(screen.getByRole("radio", { name: "Success" }));
      await chooseVoron(user);

      await user.click(screen.getByRole("button", { name: "Save record" }));

      await waitFor(() =>
        expect(requestsWithMethod("POST").some((call) => call.url.includes("print-jobs"))).toBe(
          true,
        ),
      );
    });

    it("starts from the only registered printer", async () => {
      const user = userEvent.setup();
      const app = renderHistory({
        jobs: [],
        routes: { "POST /api/v1/models/1/print-jobs": json(aPrintJob({ id: 31 })) },
      });
      await openForm(user);

      await user.click(screen.getByRole("radio", { name: "Success" }));
      await user.click(screen.getByRole("button", { name: "Save record" }));

      await waitFor(() => expect(app.requestsWithMethod("POST")).toHaveLength(1));
      expect(JSON.parse(app.requestsWithMethod("POST")[0].body ?? "{}")).toMatchObject({
        printer_id: 4,
        started_at: null,
        finished_at: null,
        spool_id: null,
      });
    });

    it("replaces the only registered printer with another one", async () => {
      const user = userEvent.setup();
      const app = renderHistory({
        jobs: [],
        routes: { "POST /api/v1/models/1/print-jobs": json(aPrintJob({ id: 31 })) },
      });
      await openForm(user);

      await user.click(screen.getByRole("radio", { name: "Success" }));
      await user.click(screen.getByRole("button", { name: /^Printer$/ }));
      await user.click(screen.getByRole("button", { name: "Other (not listed)…" }));
      await user.type(screen.getByRole("textbox", { name: "Printer name" }), "Garage MK4");
      await user.click(screen.getByRole("button", { name: "Save record" }));

      await waitFor(() => expect(app.requestsWithMethod("POST")).toHaveLength(1));
      expect(JSON.parse(app.requestsWithMethod("POST")[0].body ?? "{}")).toMatchObject({
        printer_id: null,
        printer_name: "Garage MK4",
      });
    });

    it("shows a spool list Spoolman could not answer as an error with Retry", async () => {
      const user = userEvent.setup();
      const { route } = renderHistory({
        readSpools: true,
        routes: {
          "GET /api/v1/spoolman/spools": json(
            { detail: { code: "spoolman_unavailable", reason: "unreachable", http_status: null } },
            503,
          ),
        },
      });
      await openForm(user);

      expect(await screen.findByText("Couldn't load Spoolman spools.")).toBeInTheDocument();
      expect(
        screen.getByText("Couldn't connect to Spoolman. Check the address and that it's running."),
      ).toBeInTheDocument();

      route({ "GET /api/v1/spoolman/spools": json([{ id: 3, name: "Galaxy black" }]) });
      await user.click(screen.getByRole("button", { name: "Retry" }));

      await waitFor(() => expect(screen.queryByText("Couldn't load Spoolman spools.")).toBeNull());
      expect(screen.getAllByText(/Spool \(optional\)/).length).toBeGreaterThan(0);
    });

    it("validates the next required result field before saving", async () => {
      const user = userEvent.setup();
      const printers = [aPrinter({ id: 4, name: "Voron" }), aPrinter({ id: 5, name: "Prusa" })];
      renderHistory({ seed: [[queryKeys.printers, printers]] });
      await openForm(user);
      const save = screen.getByRole("button", { name: "Save record" });

      expect(save).toBeDisabled();
      expect(screen.getByText("Choose the observed outcome.")).toBeVisible();
      expect(save).toHaveAccessibleDescription("Choose the observed outcome.");

      await user.click(screen.getByRole("radio", { name: "Failed" }));
      expect(screen.getByText("Choose the printer that ran it.")).toBeVisible();
      expect(save).toBeDisabled();

      await chooseVoron(user);
      expect(save).toBeEnabled();
      expect(screen.queryByText("Choose the printer that ran it.")).toBeNull();
    });

    it("submits the chosen print result", async () => {
      const user = userEvent.setup();
      const view = renderHistory({
        routes: { "POST /api/v1/models/1/print-jobs": json(aPrintJob({ id: 31 })) },
      });
      await openForm(user);
      await user.click(screen.getByRole("radio", { name: "Cancelled" }));
      await chooseVoron(user);
      await user.type(screen.getByRole("textbox", { name: "What went wrong" }), "Out of filament");
      await user.click(screen.getByRole("button", { name: "Save record" }));

      await waitFor(() => expect(view.requestsWithMethod("POST")).toHaveLength(1));
      expect(JSON.parse(view.requestsWithMethod("POST")[0].body ?? "{}")).toMatchObject({
        printer_id: 4,
        file_id: 20,
        state: "cancelled",
        error: "Out of filament",
      });
    });

    it("tells the page about the print it recorded", async () => {
      // The list above is the caller's state, so a job the section keeps to
      // itself is one the user cannot see until a reload.
      const user = userEvent.setup();
      const { onJobCreated } = renderHistory({
        routes: { "POST /api/v1/models/1/print-jobs": json(aPrintJob({ id: 31 })) },
      });
      await openForm(user);
      await user.click(screen.getByRole("radio", { name: "Success" }));
      await chooseVoron(user);

      await user.click(screen.getByRole("button", { name: "Save record" }));

      await waitFor(() => expect(onJobCreated).toHaveBeenCalled());
    });
  });

  describe("failure note keyboard submission", () => {
    it("focuses the failure note from a revision shortcut", async () => {
      renderHistory({ initialEntry: { fileId: 20, state: "failed" } });

      expect(await screen.findByRole("textbox", { name: "What went wrong" })).toHaveFocus();
      expect(screen.getByRole("radio", { name: "Failed" })).toBeChecked();
    });

    it("saves the selected revision failure note with Control Enter", async () => {
      const user = userEvent.setup();
      const view = renderHistory({
        initialEntry: { fileId: 20, state: "failed" },
        routes: {
          "POST /api/v1/models/1/print-jobs": json(
            aPrintJob({
              id: 31,
              state: "failed",
              error: "Corner lifted",
              failure_category: "adhesion",
            }),
          ),
        },
      });
      await chooseVoron(user);
      await user.click(screen.getByRole("button", { name: /^Failure category$/ }));
      await user.click(screen.getByRole("option", { name: "Adhesion" }));
      await user.type(screen.getByRole("textbox", { name: "What went wrong" }), "Corner lifted");

      await user.keyboard("{Control>}{Enter}{/Control}");

      await waitFor(() => expect(view.requestsWithMethod("POST")).toHaveLength(1));
      expect(JSON.parse(view.requestsWithMethod("POST")[0].body ?? "{}")).toMatchObject({
        printer_id: 4,
        file_id: 20,
        state: "failed",
        error: "Corner lifted",
        failure_category: "adhesion",
      });
    });

    it("keeps an incomplete failure note as a draft", async () => {
      const user = userEvent.setup();
      const printers = [aPrinter({ id: 4, name: "Voron" }), aPrinter({ id: 5, name: "Prusa" })];
      const view = renderHistory({
        initialEntry: { fileId: 20, state: "failed" },
        seed: [[queryKeys.printers, printers]],
      });
      await user.type(
        await screen.findByRole("textbox", { name: "What went wrong" }),
        "Corner lifted",
      );

      await user.keyboard("{Control>}{Enter}{/Control}");

      expect(view.requestsWithMethod("POST")).toEqual([]);
      expect(screen.getByRole("textbox", { name: "What went wrong" })).toHaveValue("Corner lifted");
      expect(screen.getByRole("button", { name: "Save record" })).toBeDisabled();
    });
  });

  describe("importing from a printer", () => {
    it("asks the printer for jobs it already ran", async () => {
      const user = userEvent.setup();
      const { requestsWithMethod } = renderHistory({
        routes: {
          "POST /api/v1/models/1/print-jobs/import-printer/4": json([
            { id: 31, printer_name: "Voron", state: "completed" },
          ]),
        },
      });
      await user.click(screen.getByRole("button", { name: "Import from printer" }));
      await chooseVoron(user);

      await user.click(screen.getByRole("button", { name: /Fetch & Import/i }));

      await waitFor(() =>
        expect(
          requestsWithMethod("POST").some((call) => call.url.includes("import-printer/4")),
        ).toBe(true),
      );
    });

    it("offers only the printers that keep a history", async () => {
      // History import is a provider capability, not a Moonraker feature: a
      // Centauri Carbon keeps one, a PrusaLink printer does not.
      const user = userEvent.setup();
      const printers = [
        aPrinter({ id: 4, name: "Voron" }),
        aPrinter({
          id: 5,
          name: "Carbon",
          provider: "elegoo_centauri",
        }),
        aPrinter({
          id: 6,
          name: "Mini",
          provider: "prusalink",
          capabilities: printerCapabilities({ can_import_history: false }),
        }),
      ];
      renderHistory({
        seed: [[queryKeys.printers, printers]],
        routes: { "GET /api/v1/printers": json(printers) },
      });
      await user.click(screen.getByRole("button", { name: "Import from printer" }));

      await user.click(await screen.findByRole("button", { name: /^Printer$/ }));

      expect(screen.getByRole("option", { name: "Voron" })).toBeVisible();
      expect(screen.getByRole("option", { name: "Carbon" })).toBeVisible();
      expect(screen.queryByRole("option", { name: "Mini" })).toBeNull();
    });

    it("offers manual entry when no printer can supply history", async () => {
      const user = userEvent.setup();
      renderHistory({
        seed: [[queryKeys.printers, []]],
        routes: { "GET /api/v1/printers": json([]) },
      });
      await user.click(screen.getByRole("button", { name: "Import from printer" }));
      await user.click(await screen.findByRole("button", { name: "Add record manually" }));
      expect(screen.getByRole("dialog", { name: "Record result" })).toBeVisible();
    });
    it("cannot import until a printer is chosen", async () => {
      // The import is scoped to one machine, so "which printer?" has no default.
      const user = userEvent.setup();
      renderHistory();
      await user.click(screen.getByRole("button", { name: "Import from printer" }));

      expect(screen.getByRole("button", { name: /Fetch & Import/i })).toBeDisabled();
    });

    it("says so when the printer had nothing new", async () => {
      // An import that silently does nothing is indistinguishable from one that
      // failed.
      const user = userEvent.setup();
      renderHistory({
        routes: { "POST /api/v1/models/1/print-jobs/import-printer/4": json([]) },
      });
      await user.click(screen.getByRole("button", { name: "Import from printer" }));
      await chooseVoron(user);

      await user.click(screen.getByRole("button", { name: /Fetch & Import/i }));

      expect(await screen.findByText("No new jobs to import")).toBeInTheDocument();
    });
  });
});
