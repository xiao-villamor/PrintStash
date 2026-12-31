/*
 * A model's G-code revisions: the versions somebody actually prints from.
 *
 * One revision per model is *recommended*, and that is what the send-to button
 * reaches for. Recommending a second without unrecommending the first would make
 * "print this model" ambiguous, so the flag is exclusive and the exclusivity is
 * the property worth pinning — not the checkbox.
 *
 * A revision's status is how a user records that a slice failed, which is only
 * useful if it survives: the row's edit form has to send what was typed rather
 * than what was loaded. Deleting one is the destructive case, and it asks first
 * — a revision is bytes nobody can re-slice from memory.
 *
 * Comparing two revisions is the read-only half, and it defaults to the two most
 * recent because that is the comparison a user almost always wants; a default of
 * "nothing selected" makes them do the work twice.
 */
import { NO_PREVIEWS } from "@/types/previews";

import "@testing-library/jest-dom/vitest";
import { act, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { RevisionsTab } from "@/components/model-detail/revisions-tab";
import { clearLogin } from "@/lib/auth-store";
import { aMetadata, aModelPrintJob } from "@/test-support/factories";
import { json, renderApp, type RenderAppOptions } from "@/test-support/render";
import type {
  ArtifactOutcomeRead,
  FileRead,
  ModelPrinterFileRead,
  ModelPrintJobRead,
  ModelRead,
} from "@/types";

const FROZEN_NOW = "2026-01-01T00:00:00Z";

function aRevision(over: Partial<FileRead> = {}): FileRead {
  return {
    id: 20,
    model_id: 1,
    original_filename: "part_0.2mm.gcode",
    file_type: "gcode",
    version: 1,
    design_version_id: 1,
    gcode_revision_number: 1,
    size_bytes: 4096,
    sha256: "b".repeat(64),
    geometric_sha256: null,
    revision_label: "PLA draft",
    revision_status: "needs_test",
    revision_notes: null,
    is_recommended: false,
    uploaded_at: FROZEN_NOW,
    metadata: null,
    tags: [],
    ...over,
  };
}

/** The model the batch re-reads once its labels have landed. */
function aModel(over: Partial<ModelRead> = {}): ModelRead {
  return {
    previews: NO_PREVIEWS,
    has_custom_cover: false,
    edit_epoch: "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
    edit_version: 1,
    id: 1,
    name: "Benchy",
    slug: "benchy",
    hash: "a".repeat(64),
    collection: null,
    collection_id: null,
    collection_label: null,
    description: null,
    source_url: null,
    effective_role: "admin",
    tags: [],
    thumbnail_url: null,
    created_at: FROZEN_NOW,
    updated_at: FROZEN_NOW,
    files: [],
    starred: false,
    derivatives_revision: "0",
    active_design_version_id: 1,
    design_version_count: 1,
    ...over,
  };
}

function renderRevisions(
  options: RenderAppOptions & {
    revisions?: FileRead[];
    startComparing?: boolean;
    jobs?: ModelPrintJobRead[];
  } = {},
) {
  const {
    revisions = [aRevision(), aRevision({ id: 21, gcode_revision_number: 2, version: 2 })],
    routes = {},
    startComparing = false,
    jobs,
    ...rest
  } = options;
  const onModel = vi.fn<(model: ModelRead) => void>();
  const onAddRevision = vi.fn<() => void>();
  const onLogPrint = vi.fn<(fileId: number, state: "completed" | "failed") => void>();
  const content = (files: FileRead[]) => (
    <RevisionsTab
      modelId={1}
      gcodeFiles={files.filter((file) => file.file_type === "gcode")}
      allFiles={files}
      startComparing={startComparing}
      jobs={jobs}
      printerFilesByFileId={new Map<number, ModelPrinterFileRead[]>()}
      onModel={onModel}
      onAddRevision={onAddRevision}
      onLogPrint={onLogPrint}
      canEdit
    />
  );
  const result = renderApp(content(revisions), {
    routes: {
      "GET /api/v1/models/1/artifact-outcomes": json([]),
      ...routes,
    },
    ...rest,
  });
  return {
    ...result,
    onModel,
    onAddRevision,
    onLogPrint,
    rerenderRevisions: (files: FileRead[]) => result.rerender(content(files)),
  };
}

beforeEach(() => {
  window.localStorage.clear();
});

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("RevisionsTab", () => {
  describe("where a slicer upload was filed", () => {
    const note = "Several Models have this source file, so this G-code was kept on its own.";

    it("says why G-code with an ambiguous source has its own Model", async () => {
      renderRevisions({
        revisions: [
          aRevision({ metadata: aMetadata({ native_context: { source_match: "ambiguous" } }) }),
        ],
      });

      expect(await screen.findByText(note)).toBeVisible();
    });

    it("says nothing when the source was clear", async () => {
      renderRevisions({
        revisions: [aRevision({ metadata: aMetadata({ native_context: { source_match: null } }) })],
      });

      await screen.findByText("part_0.2mm.gcode");

      expect(screen.queryByText(note)).toBeNull();
    });
  });

  it("shows the selected revision filename once", async () => {
    renderRevisions({ revisions: [aRevision()] });

    const filename = await screen.findByText("part_0.2mm.gcode");
    expect(filename).toBeVisible();
    expect(screen.getAllByText("part_0.2mm.gcode")).toHaveLength(1);
  });

  it("counts the prints nobody saw end apart from the failed ones", () => {
    const revision = aRevision();
    const ended = (id: number, error: string | null) =>
      aModelPrintJob({ id, file_id: revision.id, state: "failed", error });
    renderRevisions({
      revisions: [revision],
      jobs: [
        ended(1, "0300_8003"),
        ended(2, "provider_job_disappeared"),
        ended(3, "dispatch_outcome_unknown"),
      ],
    });

    const printed = within(screen.getByRole("list", { name: "Results by printer" }));
    expect(printed.getByRole("listitem")).toHaveTextContent(
      /^Workshop1\sfailed · 2\sprint\soutcome\sunknown$/,
    );
  });

  it("counts no print for a file that was sent or could not be", () => {
    const revision = aRevision();
    const job = (id: number, state: "completed" | "failed", is_print: boolean) =>
      aModelPrintJob({ id, file_id: revision.id, state, is_print });
    renderRevisions({
      revisions: [revision],
      jobs: [job(1, "completed", true), job(2, "completed", false), job(3, "failed", false)],
    });

    const results = screen.getByRole("list", { name: "Results by printer" });
    expect(within(results).getByRole("listitem")).toHaveTextContent(/^Workshop1 good$/);
    expect(screen.getByText(/^1 print ·/)).toBeVisible();
  });

  describe("keyboard revision selection", () => {
    it("moves revision focus with the arrow selection", async () => {
      const user = userEvent.setup();
      renderRevisions();
      await user.click(await screen.findByRole("button", { name: /^Rev 1\s*PLA draft/ }));

      await user.keyboard("{ArrowDown}");

      const next = screen.getByRole("button", { name: /^Rev 2\s*PLA draft/ });
      expect(next).toHaveFocus();
      expect(next).toHaveAttribute("aria-pressed", "true");
    });

    it("keeps focus on the last revision at the boundary", async () => {
      const user = userEvent.setup();
      renderRevisions();
      await user.click(await screen.findByRole("button", { name: /^Rev 2\s*PLA draft/ }));

      await user.keyboard("{ArrowDown}");

      expect(screen.getByRole("button", { name: /^Rev 2\s*PLA draft/ })).toHaveFocus();
    });
  });

  describe("revision print shortcuts", () => {
    it.each([
      ["1", "completed"],
      ["2", "failed"],
    ] as const)("logs %s for the focused revision", async (key, state) => {
      const user = userEvent.setup();
      const view = renderRevisions();
      await user.click(await screen.findByRole("button", { name: /^Rev 2\s*PLA draft/ }));
      await user.keyboard(key);
      expect(view.onLogPrint).toHaveBeenCalledExactlyOnceWith(21, state);
    });

    it("preserves native keyboard editing in the revision label draft", async () => {
      const user = userEvent.setup();
      const view = renderRevisions();
      await user.click((await screen.findAllByRole("button", { name: "Edit revision" }))[0]);
      const label = await screen.findByPlaceholderText("Revision label");
      await user.clear(label);
      await user.type(label, "12{ArrowLeft}");
      expect(label).toHaveValue("12");
      expect(label).toHaveFocus();
      expect(view.onLogPrint).not.toHaveBeenCalled();
    });
  });

  describe("comparison outcome ownership", () => {
    const recorded: ArtifactOutcomeRead = {
      file_id: 20,
      print_count: 7,
      completed_count: 7,
      failed_count: 0,
      cancelled_count: 0,
      success_rate: 1,
      average_duration_s: null,
      total_filament_g: null,
      total_cost: null,
    };

    it("reads the resolved pair when a second file arrives", async () => {
      const first = aRevision();
      const second = aRevision({ id: 21, version: 2, gcode_revision_number: 2 });
      const view = renderRevisions({
        revisions: [first],
        startComparing: true,
        routes: { "GET /api/v1/models/1/artifact-outcomes": json([recorded]) },
      });
      view.rerenderRevisions([first, second]);

      expect(
        await within(await screen.findByRole("row", { name: /^Print count/ })).findByText("7"),
      ).toBeVisible();
      expect(
        view
          .requests()
          .filter(({ url }) => url.includes("artifact-outcomes"))
          .map(({ url }) => new URL(url, "http://test").searchParams.getAll("file_id")),
      ).toEqual([["20", "21"]]);
    });

    it("offers to read print results again after they fail to load", async () => {
      const user = userEvent.setup();
      let broken = true;
      renderRevisions({
        startComparing: true,
        routes: {
          "GET /api/v1/models/1/artifact-outcomes": () =>
            broken ? json({ detail: "boom" }, 500) : json([recorded]),
        },
      });

      expect(await screen.findByText("Failed to load print jobs.")).toBeVisible();
      expect(screen.queryByRole("row", { name: /^Print count/ })).not.toBeInTheDocument();
      expect(screen.getByRole("row", { name: /^File size/ })).toBeVisible();

      broken = false;
      await user.click(screen.getByRole("button", { name: "Retry" }));

      expect(
        await within(await screen.findByRole("row", { name: /^Print count/ })).findByText("7"),
      ).toBeVisible();
      expect(screen.queryByText("Failed to load print jobs.")).not.toBeInTheDocument();
    });

    it("ignores an outcome response for a removed selection", async () => {
      const first = aRevision();
      const second = aRevision({ id: 21, version: 2, gcode_revision_number: 2 });
      const third = aRevision({ id: 22, version: 3, gcode_revision_number: 3 });
      let release!: (response: Response) => void;
      const pending = new Promise<Response>((resolve) => {
        release = resolve;
      });
      const view = renderRevisions({
        revisions: [first, second],
        startComparing: true,
        routes: {
          "GET /api/v1/models/1/artifact-outcomes": (url) =>
            new URL(url, "http://test").searchParams.getAll("file_id").includes("21")
              ? pending
              : json([{ ...recorded, print_count: 3 }]),
        },
      });
      await waitFor(() =>
        expect(view.requests().some(({ url }) => url.includes("artifact-outcomes"))).toBe(true),
      );
      view.rerenderRevisions([first, third]);
      expect(
        await within(await screen.findByRole("row", { name: /^Print count/ })).findByText("3"),
      ).toBeVisible();

      await act(async () => {
        release(json([{ ...recorded, print_count: 99 }]));
        await pending;
      });

      const count = within(screen.getByRole("row", { name: /^Print count/ }));
      expect(count.getByText("3")).toBeVisible();
      expect(count.queryByText("99")).not.toBeInTheDocument();
    });

    it("ignores an outcome response after session retirement", async () => {
      let release!: (response: Response) => void;
      const pending = new Promise<Response>((resolve) => {
        release = resolve;
      });
      const view = renderRevisions({
        startComparing: true,
        routes: { "GET /api/v1/models/1/artifact-outcomes": () => pending },
      });
      await waitFor(() =>
        expect(view.requests().some(({ url }) => url.includes("artifact-outcomes"))).toBe(true),
      );

      await act(async () => {
        clearLogin();
        release(json([recorded]));
        await pending;
      });

      const count = within(screen.getByRole("row", { name: /^Print count/ }));
      expect(count.getAllByText("Not recorded")).toHaveLength(2);
      expect(count.queryByText("7")).not.toBeInTheDocument();
      expect(view.requests().filter(({ url }) => url.includes("artifact-outcomes"))).toHaveLength(
        1,
      );
    });

    it("keeps comparison modes available when the chosen scope is empty", async () => {
      const user = userEvent.setup();
      renderRevisions({ startComparing: true });
      await user.click(
        within(screen.getByRole("group", { name: "Comparison type" })).getByRole("button", {
          name: "Source files",
        }),
      );
      expect(screen.getByText("Add a second file to compare recorded information.")).toBeVisible();

      await user.click(
        within(screen.getByRole("group", { name: "Comparison type" })).getByRole("button", {
          name: "G-code revisions",
        }),
      );

      expect(screen.getByRole("heading", { name: "Compare revisions" })).toBeVisible();
      expect(screen.getAllByRole("table")).not.toHaveLength(0);
    });
  });

  describe("listing revisions", () => {
    it("lists every revision", async () => {
      renderRevisions();

      expect(await screen.findAllByText(/part_0\.2mm\.gcode/)).not.toHaveLength(0);
    });

    it.each([
      ["running", "Reading file…"],
      ["ready", "Not in the file"],
    ])("explains a missing estimate when the reading is %s", async (state, text) => {
      renderRevisions({
        revisions: [aRevision()],
        routes: {
          "GET /api/v1/files/20/derivatives": json([{ kind: "metadata", state }]),
        },
      });

      expect(await screen.findAllByText(text)).toHaveLength(2);
    });

    it("shows technical details on demand for the selected revision", async () => {
      const user = userEvent.setup();
      renderRevisions({
        revisions: [
          aRevision({ revision_label: "Draft", revision_notes: "Check the fit." }),
          aRevision({
            id: 21,
            version: 2,
            design_version_id: 1,
            gcode_revision_number: 2,
            revision_label: "Final",
            revision_notes: "Fit confirmed.",
          }),
        ],
      });
      expect(
        within(screen.getByRole("list", { name: "Revisions" })).getAllByRole("listitem"),
      ).toHaveLength(2);

      await user.click(screen.getByRole("button", { name: /^Rev 1\s*Draft/ }));
      expect(screen.getByText("Check the fit.")).toBeVisible();
      expect(screen.queryByText("Fit confirmed.")).not.toBeInTheDocument();

      await user.click(screen.getByRole("button", { name: /^Rev 2\s*Final/ }));
      expect(screen.getByText("Fit confirmed.")).toBeVisible();
      expect(screen.queryByText("Check the fit.")).not.toBeInTheDocument();
    });

    it("shows a revision's label", async () => {
      renderRevisions();

      expect(await screen.findAllByText("PLA draft")).not.toHaveLength(0);
    });

    it("offers to add another", async () => {
      const user = userEvent.setup();
      const { onAddRevision } = renderRevisions();

      await user.click(await screen.findByRole("button", { name: "Add revision" }));

      expect(onAddRevision).toHaveBeenCalledTimes(1);
    });
  });

  describe("editing a revision", () => {
    it("opens the edit form for one row", async () => {
      const user = userEvent.setup();
      renderRevisions();

      await user.click((await screen.findAllByRole("button", { name: "Edit revision" }))[0]);

      expect(await screen.findByPlaceholderText("Revision label")).toBeInTheDocument();
    });

    it.each([true, false])(
      "leaves the recommendation out of an ordinary edit (recommended: %s)",
      async (recommended) => {
        const user = userEvent.setup();
        const view = renderRevisions({
          revisions: [aRevision({ is_recommended: recommended })],
          routes: { "PATCH /api/v1/models/1/files/20/revision": json(aModel()) },
        });
        await user.click(await screen.findByRole("button", { name: "Edit revision" }));
        const keep = screen.getByRole("radio", { name: "Keep current recommendation" });
        expect(keep).toBeChecked();
        await user.click(screen.getByRole("radio", { name: "Failed" }));
        await user.click(screen.getByRole("button", { name: "Save Revision" }));

        await waitFor(() => expect(view.onModel).toHaveBeenCalledOnce());
        const patch = JSON.parse(view.requestsWithMethod("PATCH")[0].body ?? "{}");
        expect(patch.revision_status).toBe("failed");
        expect(patch).not.toHaveProperty("is_recommended");
      },
    );

    it("leaves an automatic status automatic when only the notes change", async () => {
      const user = userEvent.setup();
      const view = renderRevisions({
        revisions: [aRevision({ revision_status: "known_good", revision_status_automatic: true })],
        routes: { "PATCH /api/v1/models/1/files/20/revision": json({ id: 1 }) },
      });
      expect(screen.getByText(/^Marked automatically from a print result/)).toBeVisible();
      await user.click((await screen.findAllByRole("button", { name: "Edit revision" }))[0]);
      await user.type(screen.getByLabelText("Notes"), "Dry run");
      await user.click(screen.getByRole("button", { name: "Save Revision" }));

      await waitFor(() => expect(view.requestsWithMethod("PATCH")).toHaveLength(1));
      const patch = JSON.parse(view.requestsWithMethod("PATCH")[0].body ?? "{}");
      expect(patch.revision_notes).toBe("Dry run");
      expect(patch).not.toHaveProperty("revision_status");
    });

    it("PATCHes what the user typed", async () => {
      // The status is how a failed slice is recorded, so sending back the value
      // that was loaded silently discards the correction.
      const user = userEvent.setup();
      const { requestsWithMethod } = renderRevisions({
        routes: { "PATCH /api/v1/models/1/files/20/revision": json({ id: 1 }) },
      });
      await user.click((await screen.findAllByRole("button", { name: "Edit revision" }))[0]);
      const label = await screen.findByPlaceholderText("Revision label");
      await user.clear(label);
      await user.type(label, "PETG fast");

      await user.click(screen.getByRole("button", { name: "Save Revision" }));

      await waitFor(() =>
        expect(JSON.parse(requestsWithMethod("PATCH").at(-1)?.body ?? "{}")).toMatchObject({
          revision_label: "PETG fast",
        }),
      );
    });

    it("localizes a successful revision update", async () => {
      const user = userEvent.setup();
      renderRevisions({
        locale: "es",
        routes: { "PATCH /api/v1/models/1/files/20/revision": json(aModel()) },
      });
      await user.click((await screen.findAllByRole("button", { name: "Editar revisión" }))[0]);

      await user.click(screen.getByRole("button", { name: "Guardar revisión" }));

      expect(await screen.findByText("Revisión actualizada")).toBeInTheDocument();
    });
  });

  it.each([
    ["Archive revision", { revision_status: "archived" }],
    ["Set as recommended", { is_recommended: true }],
  ])("applies %s to the selected revision", async (action, patch) => {
    const user = userEvent.setup();
    const view = renderRevisions({
      routes: { "PATCH /api/v1/models/1/files/20/revision": json(aModel()) },
    });

    await user.click(await screen.findByRole("button", { name: "More actions for Rev 1" }));
    await user.click(screen.getByRole("menuitem", { name: action }));

    await waitFor(() => expect(view.onModel).toHaveBeenCalledOnce());
    expect(JSON.parse(view.requestsWithMethod("PATCH")[0].body ?? "{}")).toEqual(patch);
  });

  describe("the project a slicer sent", () => {
    it("downloads the one kept with the revision", async () => {
      const user = userEvent.setup();
      const saved = vi.fn<(filename: string) => void>();
      vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(
        function (this: HTMLAnchorElement) {
          saved(this.download);
        },
      );
      vi.stubGlobal(
        "URL",
        Object.assign(URL, { createObjectURL: () => "blob:project", revokeObjectURL: () => {} }),
      );
      renderRevisions({
        revisions: [aRevision({ project: { size_bytes: 7, created_at: FROZEN_NOW } })],
        routes: {
          "GET /api/v1/files/20/project": new Response("project", {
            headers: { "content-disposition": 'attachment; filename="part_0.2mm.3mf"' },
          }),
        },
      });

      await user.click(await screen.findByRole("button", { name: "More actions for Rev 1" }));
      await user.click(screen.getByRole("menuitem", { name: "Download 3MF project" }));

      await waitFor(() => expect(saved).toHaveBeenCalledExactlyOnceWith("part_0.2mm.3mf"));
    });

    it("offers nothing for a revision without one", async () => {
      const user = userEvent.setup();
      renderRevisions();

      await user.click(await screen.findByRole("button", { name: "More actions for Rev 1" }));

      expect(screen.queryByRole("menuitem", { name: "Download 3MF project" })).toBeNull();
    });
  });

  describe("deleting a revision", () => {
    it("asks before deleting", async () => {
      // A revision is bytes nobody can re-slice from memory.
      const user = userEvent.setup();
      renderRevisions();

      await user.click(await screen.findByRole("button", { name: "More actions for Rev 1" }));
      await user.click(screen.getByRole("menuitem", { name: "Move to trash" }));

      expect(await screen.findByRole("dialog")).toBeInTheDocument();
    });

    it("deletes once the user confirms", async () => {
      const user = userEvent.setup();
      const { requestsWithMethod } = renderRevisions({
        routes: { "DELETE /api/v1/models/1/files/20/revision": json({ id: 1 }) },
      });
      await user.click(await screen.findByRole("button", { name: "More actions for Rev 1" }));
      await user.click(screen.getByRole("menuitem", { name: "Move to trash" }));

      const dialog = await screen.findByRole("dialog");
      await user.click(within(dialog).getByRole("button", { name: /Delete/ }));

      await waitFor(() =>
        expect(requestsWithMethod("DELETE").some((call) => call.url.includes("/revision"))).toBe(
          true,
        ),
      );
    });

    it("deletes nothing when the user backs out", async () => {
      const user = userEvent.setup();
      const { requestsWithMethod } = renderRevisions();
      await user.click(await screen.findByRole("button", { name: "More actions for Rev 1" }));
      await user.click(screen.getByRole("menuitem", { name: "Move to trash" }));

      const dialog = await screen.findByRole("dialog");
      await user.click(within(dialog).getByRole("button", { name: /Cancel|Keep/ }));

      expect(requestsWithMethod("DELETE")).toHaveLength(0);
    });
  });

  describe("labelling several at once", () => {
    it("offers a selection mode", async () => {
      const user = userEvent.setup();
      renderRevisions();

      await user.click(await screen.findByRole("button", { name: "More actions for Rev 1" }));
      await user.click(await screen.findByRole("menuitem", { name: "Edit labels" }));

      expect(await screen.findByRole("button", { name: "Cancel selection" })).toBeInTheDocument();
    });

    it("leaves selection mode on request", async () => {
      const user = userEvent.setup();
      renderRevisions();
      await user.click(await screen.findByRole("button", { name: "More actions for Rev 1" }));
      await user.click(await screen.findByRole("menuitem", { name: "Edit labels" }));

      await user.click(screen.getByRole("button", { name: "Cancel selection" }));

      expect(screen.getByRole("button", { name: "More actions for Rev 1" })).toBeInTheDocument();
    });
  });

  describe("with nothing to show", () => {
    it("says so rather than rendering an empty list", async () => {
      renderRevisions({ revisions: [] });

      await waitFor(() =>
        expect(screen.queryAllByRole("button", { name: "Edit revision" })).toHaveLength(0),
      );
    });
  });
  describe("applying one label to several revisions", () => {
    /** Enter selection mode and tick the first revision. */
    async function selectFirst(user: ReturnType<typeof userEvent.setup>) {
      await user.click(await screen.findByRole("button", { name: "More actions for Rev 1" }));
      await user.click(await screen.findByRole("menuitem", { name: "Edit labels" }));
      await user.click(await screen.findByRole("checkbox", { name: "Select revision 1" }));
    }

    it("cannot apply a label with nothing selected", async () => {
      // A batch over an empty selection is a request that changes nothing and
      // reports success.
      const user = userEvent.setup();
      renderRevisions();

      await user.click(await screen.findByRole("button", { name: "More actions for Rev 1" }));
      await user.click(await screen.findByRole("menuitem", { name: "Edit labels" }));

      expect(screen.getByRole("button", { name: /Apply label/ })).toBeDisabled();
    });

    it("counts what is selected", async () => {
      const user = userEvent.setup();
      renderRevisions();

      await selectFirst(user);

      expect(screen.getByText("1 selected")).toBeInTheDocument();
    });

    it("labels the revisions the user ticked", async () => {
      const user = userEvent.setup();
      const { requestsWithMethod } = renderRevisions({
        routes: {
          "PATCH /api/v1/models/batch/revision-labels": json({ updated: 1 }),
          "GET /api/v1/models/1": json(aModel()),
        },
      });
      await selectFirst(user);
      await user.type(screen.getByPlaceholderText("Label (blank clears)"), "PETG tested");

      await user.click(screen.getByRole("button", { name: /Apply label/ }));

      await waitFor(() =>
        expect(JSON.parse(requestsWithMethod("PATCH").at(-1)?.body ?? "{}")).toMatchObject({
          file_ids: [20],
          revision_label: "PETG tested",
        }),
      );
    });

    it("clears the label when the field is left blank", async () => {
      // Blank has to mean "remove", or there is no way back from a label
      // applied by mistake across a dozen revisions.
      const user = userEvent.setup();
      const { requestsWithMethod } = renderRevisions({
        routes: {
          "PATCH /api/v1/models/batch/revision-labels": json({ updated: 1 }),
          "GET /api/v1/models/1": json(aModel()),
        },
      });
      await selectFirst(user);

      await user.click(screen.getByRole("button", { name: /Apply label/ }));

      await waitFor(() =>
        expect(JSON.parse(requestsWithMethod("PATCH").at(-1)?.body ?? "{}")).toMatchObject({
          revision_label: "",
        }),
      );
    });

    it("re-reads the model so the new labels are on screen", async () => {
      const user = userEvent.setup();
      const { onModel } = renderRevisions({
        routes: {
          "PATCH /api/v1/models/batch/revision-labels": json({ updated: 1 }),
          "GET /api/v1/models/1": json(aModel()),
        },
      });
      await selectFirst(user);

      await user.click(screen.getByRole("button", { name: /Apply label/ }));

      await waitFor(() => expect(onModel).toHaveBeenCalled());
    });

    it("leaves selection mode once the batch lands", async () => {
      const user = userEvent.setup();
      renderRevisions({
        routes: {
          "PATCH /api/v1/models/batch/revision-labels": json({ updated: 1 }),
          "GET /api/v1/models/1": json(aModel()),
        },
      });
      await selectFirst(user);

      await user.click(screen.getByRole("button", { name: /Apply label/ }));

      expect(
        await screen.findByRole("button", { name: "More actions for Rev 1" }),
      ).toBeInTheDocument();
    });

    it("stays in selection mode when the batch is refused", async () => {
      // Dropping the selection on failure means ticking a dozen rows again.
      const user = userEvent.setup();
      renderRevisions({
        routes: {
          "PATCH /api/v1/models/batch/revision-labels": json({ detail: "forbidden" }, 403),
        },
      });
      await selectFirst(user);

      await user.click(screen.getByRole("button", { name: /Apply label/ }));

      expect(await screen.findByRole("button", { name: "Cancel selection" })).toBeInTheDocument();
    });

    it("unticks a revision the user changed their mind about", async () => {
      const user = userEvent.setup();
      renderRevisions();
      await selectFirst(user);

      await user.click(screen.getByRole("checkbox", { name: "Select revision 1" }));

      expect(screen.getByText("0 selected")).toBeInTheDocument();
    });
  });
});
