/**
 * A prepared ZIP stays available for review after its upload dialog closes.
 * This picker preserves choices across folders, submits only supported files,
 * and keeps the chosen destination while allowing the user to change it.
 */
import "@testing-library/jest-dom/vitest";
import { act, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";

import { ArchiveReviewDialog } from "@/components/archive-review";
import { collectionTreeRoutes } from "@/test-support/collection-tree";
import { clearCompletedTasks, createTask, listTasks, updateTask } from "@/lib/task-center";
import { aCollection, aJob } from "@/test-support/factories";
import { json, renderApp, type RouteAnswer } from "@/test-support/render";
import { setLocale, translate } from "@/lib/locale";
import { storeLogin } from "@/lib/auth-store";
import type { ArchiveEntry, ExpandedArchive, SkippedArchive } from "@/types";

const entries: ArchiveEntry[] = [
  { name: "Animals/cat.stl", size_bytes: 12, file_type: "stl", is_image: false },
  { name: "Animals/dog.stl", size_bytes: 12, file_type: "stl", is_image: false },
  { name: "Vehicles/car.stl", size_bytes: 12, file_type: "stl", is_image: false },
  { name: "notes.txt", size_bytes: 8, file_type: null, is_image: false },
];

let sequence = 0;
function openReview(
  options: {
    broken?: boolean;
    entries?: ArchiveEntry[];
    expanded?: ExpandedArchive[];
    skipped?: SkippedArchive[];
    collection?: string | null;
    readJob?: RouteAnswer;
    select?: RouteAnswer;
    trashed?: string[];
  } = {},
) {
  const jobId = `review-${++sequence}`;
  const taskId = createTask({
    title: "Prepare parts.zip",
    status: "completed",
    jobId,
    jobKind: "ingestion.archive_inspect",
    archiveCollection: options.collection ?? null,
    archiveTags: ["favorite"],
  });
  const onClose = vi.fn<() => void>();
  const result = renderApp(<ArchiveReviewDialog jobId={jobId} onClose={onClose} />, {
    routes: {
      [`GET /api/v1/jobs/${jobId}`]:
        options.readJob ??
        json(
          aJob({
            job_id: jobId,
            kind: "ingestion.archive_inspect",
            state: "completed",
            result: options.broken
              ? null
              : {
                  kind: "archive_manifest",
                  archive_id: "archive-1",
                  archive_name: "parts.zip",
                  entries: options.entries ?? entries,
                  ...(options.expanded && { expanded_archives: options.expanded }),
                  ...(options.skipped && { skipped_archives: options.skipped }),
                },
          }),
        ),
      "GET /api/v1/ingest/archive/archive-1/trashed-files": json({
        matches: (options.trashed ?? []).map((entry_name, index) => ({
          entry_name,
          sha256: String(index).repeat(64),
          state: "model_trashed",
          model_id: 70 + index,
          model_name: `Trashed ${index}`,
          collection_label: "Animals",
          original_filename: entry_name,
        })),
      }),
      "POST /api/v1/ingest/archive/archive-1/select":
        options.select ?? json({ job_id: `import-${jobId}`, state: "queued" }, 202),
      ...collectionTreeRoutes([
        aCollection({ name: "My Parts", path: "My Parts", effective_role: "admin" }),
      ]),
    },
  });
  return { ...result, onClose, taskId, jobId };
}

afterEach(() => {
  setLocale("en");
  for (const task of listTasks())
    updateTask(task.id, { archiveReviewDone: true, status: "completed" });
  clearCompletedTasks();
  vi.unstubAllGlobals();
});

describe("ArchiveReviewDialog", () => {
  it.each([403, 404])("removes a refused cached ZIP manifest (%s)", async (status) => {
    const app = openReview();
    await userEvent.click(await screen.findByRole("button", { name: "Select all 3 ZIP files" }));
    app.route({ [`GET /api/v1/jobs/${app.jobId}`]: json({ detail: "forbidden" }, status) });

    await act(async () => app.client.invalidateQueries({ queryKey: ["archive-manifest"] }));

    expect(await screen.findByRole("alert")).toBeVisible();
    expect(screen.queryByRole("button", { name: "Import 3 selected" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Open folder Animals" })).not.toBeInTheDocument();
  });

  it("preserves ZIP selection through a temporary read failure", async () => {
    const app = openReview();
    await userEvent.click(await screen.findByRole("button", { name: "Select all 3 ZIP files" }));
    app.route({ [`GET /api/v1/jobs/${app.jobId}`]: json({ detail: "unavailable" }, 503) });

    await act(async () => app.client.invalidateQueries({ queryKey: ["archive-manifest"] }));

    expect(screen.getByRole("button", { name: "Import 3 selected" })).toBeEnabled();
    expect(await screen.findByRole("button", { name: "Retry" })).toBeVisible();
  });

  it("retries an unavailable ZIP manifest", async () => {
    const app = openReview({ readJob: json({ detail: "unavailable" }, 503) });
    await screen.findByRole("alert");
    app.route({
      [`GET /api/v1/jobs/${app.jobId}`]: json(
        aJob({
          job_id: app.jobId,
          kind: "ingestion.archive_inspect",
          state: "completed",
          result: {
            kind: "archive_manifest",
            archive_id: "archive-1",
            archive_name: "parts.zip",
            entries,
          },
        }),
      ),
    });

    await userEvent.click(screen.getByRole("button", { name: "Retry" }));

    expect(await screen.findByRole("button", { name: "Open folder Animals" })).toBeVisible();
  });

  it("cancels an abandoned ZIP manifest read", async () => {
    const pending = Promise.withResolvers<Response>();
    let signal: AbortSignal | null | undefined;
    const app = openReview({
      readJob: (_url, init) => {
        signal = init?.signal;
        return pending.promise;
      },
    });
    await waitFor(() =>
      expect(app.requestsWithMethod("GET").some((r) => r.url.includes("/jobs/"))).toBe(true),
    );

    app.unmount();

    expect(signal?.aborted).toBe(true);
    pending.resolve(json({ detail: "gone" }, 404));
  });

  it("retires the previous ZIP draft when the Job changes", async () => {
    const app = openReview();
    await userEvent.click(await screen.findByRole("button", { name: "Select all 3 ZIP files" }));
    const pending = Promise.withResolvers<Response>();
    app.route({ "GET /api/v1/jobs/replacement": () => pending.promise });

    app.rerender(<ArchiveReviewDialog jobId="replacement" onClose={app.onClose} />);

    expect(screen.queryByRole("button", { name: "Import 3 selected" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Open folder Animals" })).not.toBeInTheDocument();
    await act(async () =>
      pending.resolve(
        json(
          aJob({
            job_id: "replacement",
            kind: "ingestion.archive_inspect",
            state: "completed",
            result: {
              kind: "archive_manifest",
              archive_id: "archive-2",
              archive_name: "replacement.zip",
              entries: [entries[2]],
            },
          }),
        ),
      ),
    );
    expect(await screen.findByRole("button", { name: "Open folder Vehicles" })).toBeVisible();
    expect(screen.getByRole("status")).toHaveTextContent("0 of 1 files selected");
  });

  it("shares a completed ZIP manifest read", async () => {
    const app = openReview();
    await screen.findByRole("button", { name: "Open folder Animals" });

    app.rerender(
      <>
        <ArchiveReviewDialog jobId={app.jobId} onClose={app.onClose} />
        <ArchiveReviewDialog jobId={app.jobId} onClose={app.onClose} />
      </>,
    );

    await waitFor(() =>
      expect(screen.getAllByRole("button", { name: "Open folder Animals" })).toHaveLength(2),
    );
    expect(app.requestsWithMethod("GET").filter((r) => r.url.includes("/jobs/"))).toHaveLength(1);
  });

  it("rejects a ZIP gesture from a retired session", async () => {
    const app = openReview();
    await userEvent.click(await screen.findByRole("button", { name: "Select all 3 ZIP files" }));
    const gesture = screen.getByRole("button", { name: "Import 3 selected" });
    act(() => storeLogin("", { id: 9, username: "replacement", email: null, is_superuser: true }));

    await userEvent.click(gesture);

    expect(app.requestsWithMethod("POST")).toEqual([]);
    expect(screen.queryByRole("button", { name: "Open folder Animals" })).not.toBeInTheDocument();
  });

  it("ignores a ZIP receipt after its review closes", async () => {
    const pending = Promise.withResolvers<Response>();
    const app = openReview({ select: () => pending.promise });
    await userEvent.click(await screen.findByRole("button", { name: "Select all 3 ZIP files" }));
    await userEvent.click(screen.getByRole("button", { name: "Import 3 selected" }));
    app.rerender(<p>Replacement review</p>);

    await act(async () => pending.resolve(json({ job_id: "late-import", state: "queued" }, 202)));

    expect(app.onClose).not.toHaveBeenCalled();
    expect(screen.getByText("Replacement review")).toBeVisible();
  });

  it("lists files by name within a folder", async () => {
    const user = userEvent.setup();
    openReview({ entries: [entries[1], entries[0]] });

    await user.click(await screen.findByRole("button", { name: "Open folder Animals" }));
    expect(
      within(screen.getByRole("list", { name: "ZIP contents" }))
        .getAllByRole("button")
        .map((button) => button.getAttribute("aria-label")),
    ).toEqual(["Animals/cat.stl", "Animals/dog.stl"]);
  });

  it("browses folders without losing a selected file", async () => {
    const user = userEvent.setup();
    openReview();

    await user.click(await screen.findByRole("button", { name: "Open folder Animals" }));
    await user.click(screen.getByRole("button", { name: "Animals/cat.stl" }));
    await user.click(screen.getByRole("button", { name: "ZIP root" }));
    await user.click(screen.getByRole("button", { name: "Open folder Vehicles" }));
    await user.click(screen.getByRole("button", { name: "Vehicles/car.stl" }));

    expect(screen.getByRole("status")).toHaveTextContent("2 of 3 files selected");
    expect(screen.queryByRole("button", { name: "Animals/cat.stl" })).not.toBeInTheDocument();
  });

  it("submits only chosen archive names with the saved destination", async () => {
    const user = userEvent.setup();
    const { requestsWithMethod, onClose, taskId } = openReview({ collection: "My Parts" });

    await user.click(await screen.findByRole("button", { name: "Open folder Animals" }));
    await user.click(screen.getByRole("button", { name: "Animals/dog.stl" }));
    await user.click(screen.getByRole("button", { name: "Import 1 selected" }));

    await waitFor(() => expect(onClose).toHaveBeenCalledOnce());
    const selection = requestsWithMethod("POST").find((request) => request.url.endsWith("/select"));
    expect(JSON.parse(selection?.body ?? "{}")).toEqual({
      names: ["Animals/dog.stl"],
      intake: { mode: "separate", documents: [] },
      collection: "My Parts",
      tags: "favorite",
    });
    expect(listTasks().find((task) => task.id === taskId)?.archiveReviewDone).toBe(true);
  });

  it("allows the vault root after a saved collection was chosen", async () => {
    const user = userEvent.setup();
    const { requestsWithMethod } = openReview({ collection: "My Parts" });

    await user.click(await screen.findByRole("button", { name: "Open folder Animals" }));
    await user.click(screen.getByRole("button", { name: "Animals/cat.stl" }));
    await user.click(screen.getByRole("button", { name: "My Parts" }));
    expect(await screen.findByRole("textbox", { name: "Find destination" })).toHaveFocus();
    await user.click(await screen.findByRole("option", { name: "Vault root" }));
    await user.click(screen.getByRole("button", { name: "Import 1 selected" }));

    await waitFor(() => expect(requestsWithMethod("POST")).toHaveLength(1));
    expect(JSON.parse(requestsWithMethod("POST")[0].body)).not.toHaveProperty("collection");
  });

  it("does not offer unsupported entries for import", async () => {
    openReview();

    await screen.findByRole("button", { name: "Open folder Animals" });
    expect(screen.queryByRole("button", { name: "notes.txt" })).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Import 0 selected" })).toBeDisabled();
  });

  it("disables bulk selection when no files are importable", async () => {
    openReview({ entries: [entries[3]] });

    expect(await screen.findByRole("button", { name: "Select all 0 ZIP files" })).toBeDisabled();
    expect(screen.getByRole("status")).toHaveTextContent("0 of 0 files selected");
  });

  it("shows a recoverable error when the completed Job has no manifest", async () => {
    openReview({ broken: true });

    expect(await screen.findByRole("alert")).toHaveTextContent("not ready for review");
    expect(screen.queryByRole("button", { name: /Import \d+ selected/ })).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Cancel" })).toBeInTheDocument();
  });

  it("relocalizes the cached ZIP review error", async () => {
    const { requestsWithMethod } = openReview({ broken: true });
    expect(await screen.findByRole("alert")).toHaveTextContent("not ready for review");

    act(() => setLocale("zh-CN"));

    expect(screen.getByRole("alert")).toHaveTextContent(
      translate("zh-CN", "This ZIP is not ready for review."),
    );
    expect(
      requestsWithMethod("GET").filter((request) => request.url.includes("/jobs/")),
    ).toHaveLength(1);
  });

  it("selects a folder's nested files without opening it", async () => {
    const user = userEvent.setup();
    openReview({
      entries: [
        ...entries,
        { name: "Animals/Small/fox.stl", size_bytes: 12, file_type: "stl", is_image: false },
      ],
    });

    await user.click(await screen.findByRole("button", { name: "Select folder Animals" }));

    expect(screen.getByRole("status")).toHaveTextContent("3 of 4 files selected");
    expect(screen.getByRole("button", { name: "Deselect folder Animals" })).toHaveAttribute(
      "aria-pressed",
      "true",
    );
    expect(screen.getByRole("button", { name: "Open folder Animals" })).toBeVisible();
  });

  it("completes a partially selected folder", async () => {
    const user = userEvent.setup();
    openReview();

    await user.click(await screen.findByRole("button", { name: "Open folder Animals" }));
    await user.click(screen.getByRole("button", { name: "Animals/cat.stl" }));
    await user.click(screen.getByRole("button", { name: "ZIP root" }));
    expect(screen.getByRole("button", { name: "Select folder Animals" })).toHaveAttribute(
      "aria-pressed",
      "false",
    );
    await user.click(screen.getByRole("button", { name: "Select folder Animals" }));

    expect(screen.getByRole("status")).toHaveTextContent("2 of 3 files selected");
  });

  it("deselects a folder without changing another folder", async () => {
    const user = userEvent.setup();
    openReview();

    await user.click(await screen.findByRole("button", { name: "Select all 3 ZIP files" }));
    await user.click(screen.getByRole("button", { name: "Deselect folder Animals" }));

    expect(screen.getByRole("status")).toHaveTextContent("1 of 3 files selected");
    expect(screen.getByRole("button", { name: "Deselect folder Vehicles" })).toHaveAttribute(
      "aria-pressed",
      "true",
    );
  });

  it("selects all importable files across folders while search is active", async () => {
    const user = userEvent.setup();
    openReview();

    await user.type(await screen.findByRole("textbox", { name: "Search ZIP files" }), "cat");
    await user.click(screen.getByRole("button", { name: "Select all 3 ZIP files" }));

    expect(screen.getByRole("status")).toHaveTextContent("3 of 3 files selected");
    expect(screen.queryByRole("button", { name: "notes.txt" })).not.toBeInTheDocument();
  });

  it("clears a bulk selection", async () => {
    const user = userEvent.setup();
    openReview();

    await user.click(await screen.findByRole("button", { name: "Select all 3 ZIP files" }));
    await user.click(screen.getByRole("button", { name: "Clear selection" }));

    expect(screen.getByRole("status")).toHaveTextContent("0 of 3 files selected");
    expect(screen.getByRole("button", { name: "Import 0 selected" })).toBeDisabled();
  });

  it("submits a selection of 500 files", async () => {
    const user = userEvent.setup();
    const manyFiles = Array.from({ length: 500 }, (_, index) => ({
      name: `Batch/item-${String(index).padStart(3, "0")}.stl`,
      size_bytes: 12,
      file_type: "stl" as const,
      is_image: false,
    }));
    const { requestsWithMethod } = openReview({ entries: manyFiles });

    await user.click(await screen.findByRole("button", { name: "Select all 500 ZIP files" }));
    expect(screen.getByRole("status")).toHaveTextContent("500 of 500 files selected");
    await user.click(screen.getByRole("button", { name: "Import 500 selected" }));

    await waitFor(() => expect(requestsWithMethod("POST")).toHaveLength(1));
    expect(JSON.parse(requestsWithMethod("POST")[0].body)).toEqual({
      names: manyFiles.map((entry) => entry.name),
      intake: { mode: "separate", documents: [] },
      tags: "favorite",
    });
  });
});

describe("Archive auxiliary preview", () => {
  it("separates selectable Documents from omitted files", async () => {
    openReview({
      entries: [
        entries[0],
        { name: "photo.jpg", size_bytes: 10, file_type: null, is_image: true },
        { name: "manual.pdf", size_bytes: 20, file_type: null, is_image: false, is_document: true },
        { name: "unknown.exe", size_bytes: 30, file_type: null, is_image: false },
      ],
    });
    const documents = await screen.findByRole("button", { name: /^Documents/ });
    const omitted = screen.getByRole("button", { name: /^Omitted files/ });
    expect(documents).toHaveAttribute("aria-expanded", "false");
    expect(omitted).toHaveAttribute("aria-expanded", "false");
    await userEvent.click(documents);
    expect(screen.getByText("photo.jpg")).toBeVisible();
    expect(screen.getByText("manual.pdf")).toBeVisible();
    expect(screen.getByRole("checkbox", { name: /manual.pdf/ })).not.toBeChecked();
    await userEvent.click(omitted);
    expect(documents).toHaveAttribute("aria-expanded", "false");
    expect(screen.getByText("unknown.exe")).toBeVisible();
    expect(screen.queryByRole("checkbox", { name: /unknown.exe/ })).toBeNull();
  });
});

describe("Archive grouping", () => {
  it("submits the explicitly selected Multipart cover", async () => {
    const app = openReview({
      entries: [entries[0], { name: "photo.png", size_bytes: 82, file_type: null, is_image: true }],
    });
    await userEvent.click(await screen.findByRole("button", { name: "Select all 1 ZIP files" }));
    await userEvent.click(screen.getByRole("radio", { name: "Multipart Model" }));
    await userEvent.selectOptions(
      screen.getByRole("combobox", { name: "Multipart cover" }),
      "photo.png",
    );
    await userEvent.click(screen.getByRole("button", { name: "Import 1 selected" }));
    await waitFor(() => expect(app.onClose).toHaveBeenCalledOnce());
    expect(JSON.parse(app.requestsWithMethod("POST")[0].body).intake.cover).toBe("photo.png");
  });
  it("submits reviewed piece names with selected guides", async () => {
    const app = openReview({
      entries: [
        entries[0],
        entries[1],
        { name: "manual.pdf", size_bytes: 20, file_type: null, is_image: false, is_document: true },
      ],
    });
    await userEvent.click(await screen.findByRole("button", { name: "Select all 2 ZIP files" }));
    await userEvent.click(screen.getByRole("radio", { name: "Multipart Model" }));
    await userEvent.clear(screen.getByLabelText("Multipart name"));
    await userEvent.type(screen.getByLabelText("Multipart name"), "Animal set");
    await userEvent.clear(screen.getByLabelText("Piece name: Animals/cat.stl"));
    await userEvent.type(screen.getByLabelText("Piece name: Animals/cat.stl"), "Cat body");
    const documents = screen.getByRole("button", { name: /^Documents/ });
    await userEvent.click(documents);
    await userEvent.click(screen.getByRole("checkbox", { name: "manual.pdf" }));
    await userEvent.click(documents);
    expect(documents).toHaveAccessibleName("Documents 1 of 1 selected");
    await userEvent.click(screen.getByRole("button", { name: "Import 2 selected" }));
    await waitFor(() => expect(app.onClose).toHaveBeenCalledOnce());
    expect(JSON.parse(app.requestsWithMethod("POST")[0].body).intake).toEqual({
      mode: "multipart",
      cover: null,
      name: "Animal set",
      documents: ["manual.pdf"],
      parts: [
        { entry_name: "Animals/cat.stl", name: "Cat body" },
        { entry_name: "Animals/dog.stl", name: "dog" },
      ],
    });
  });
  it("requires a nonblank Multipart name", async () => {
    openReview();
    await userEvent.click(await screen.findByRole("button", { name: "Select all 3 ZIP files" }));
    await userEvent.click(screen.getByRole("radio", { name: "Multipart Model" }));
    await userEvent.clear(screen.getByLabelText("Multipart name"));
    expect(screen.getByRole("button", { name: "Import 3 selected" })).toBeDisabled();
    expect(screen.getByRole("alert")).toBeVisible();
  });
  it("retains edited piece names when browsing folders", async () => {
    openReview();
    await userEvent.click(await screen.findByRole("button", { name: "Select folder Animals" }));
    await userEvent.click(screen.getByRole("radio", { name: "Multipart Model" }));
    await userEvent.clear(screen.getByLabelText("Piece name: Animals/cat.stl"));
    await userEvent.type(screen.getByLabelText("Piece name: Animals/cat.stl"), "Edited cat");
    await userEvent.click(screen.getByRole("button", { name: "Open folder Animals" }));
    expect(screen.getByLabelText("Piece name: Animals/cat.stl")).toHaveValue("Edited cat");
  });

  describe("archives inside the upload", () => {
    const nested: ArchiveEntry[] = [
      { name: "top.stl", size_bytes: 12, file_type: "stl", is_image: false },
      { name: "parts/arm.rar/arm.stl", size_bytes: 12, file_type: "stl", is_image: false },
      {
        name: "parts/arm.rar/hand.7z/hand.stl",
        size_bytes: 12,
        file_type: "stl",
        is_image: false,
      },
    ];
    const opened: ExpandedArchive[] = [
      { path: "parts/arm.rar", layer: 2 },
      { path: "parts/arm.rar/hand.7z", layer: 3 },
    ];

    it("marks an opened inner archive as an archive folder", async () => {
      openReview({ entries: nested, expanded: opened });
      await userEvent.click(await screen.findByRole("button", { name: "Open folder parts" }));

      expect(screen.getByText("Archive · 0 of 2 files selected")).toBeVisible();
    });

    it("shows a nested entry's path through its archives in search results", async () => {
      openReview({ entries: nested, expanded: opened });
      await userEvent.type(
        await screen.findByRole("textbox", { name: "Search ZIP files" }),
        "hand",
      );

      expect(await screen.findByText("parts/arm.rar › hand.7z › hand.stl")).toBeVisible();
    });

    it("imports a nested entry by its full path", async () => {
      const app = openReview({ entries: nested, expanded: opened });
      await userEvent.click(await screen.findByRole("button", { name: "Open folder parts" }));
      await userEvent.click(screen.getByRole("button", { name: "Select folder arm.rar" }));
      await userEvent.click(screen.getByRole("button", { name: "Import 2 selected" }));

      await waitFor(() => expect(app.requestsWithMethod("POST")).toHaveLength(1));
      expect(JSON.parse(app.requestsWithMethod("POST")[0].body).names).toEqual([
        "parts/arm.rar/arm.stl",
        "parts/arm.rar/hand.7z/hand.stl",
      ]);
    });

    it("lists a skipped inner archive with its reason", async () => {
      openReview({
        entries: nested,
        expanded: opened,
        skipped: [{ path: "locked.7z", layer: 2, size_bytes: 2048, reason: "encrypted" }],
      });
      await userEvent.click(await screen.findByRole("button", { name: /Archives not opened/ }));

      const section = screen.getByRole("region", { name: "Archives not opened" });
      expect(within(section).getByText("locked.7z")).toBeVisible();
      expect(within(section).getByText("Password-protected")).toBeVisible();
    });

    it("hides the skipped-archive list when every inner archive opened", async () => {
      openReview({ entries: nested, expanded: opened, skipped: [] });
      await screen.findByRole("button", { name: "Open folder parts" });

      expect(screen.queryByRole("button", { name: /Archives not opened/ })).not.toBeInTheDocument();
    });

    it("keeps a plain folder named like an archive a plain folder", async () => {
      openReview({
        entries: [
          { name: "renders.zip/front.stl", size_bytes: 12, file_type: "stl", is_image: false },
        ],
      });

      await screen.findByRole("button", { name: "Open folder renders.zip" });

      expect(screen.queryByText(/^Archive ·/)).not.toBeInTheDocument();
    });
  });
});

describe("Archive pieces that share a name", () => {
  const twins: ArchiveEntry[] = [
    { name: "Left/bracket.stl", size_bytes: 12, file_type: "stl", is_image: false },
    { name: "Right/bracket.stl", size_bytes: 13, file_type: "stl", is_image: false },
    { name: "lid.stl", size_bytes: 14, file_type: "stl", is_image: false },
  ];

  async function chooseAsSet(options: Parameters<typeof openReview>[0] = {}) {
    const app = openReview({ entries: twins, ...options });
    await userEvent.click(await screen.findByRole("button", { name: "Select all 3 ZIP files" }));
    await userEvent.click(screen.getByRole("radio", { name: "Multipart Model" }));
    return app;
  }

  it("tells pieces of one name apart by their folder", async () => {
    await chooseAsSet();

    expect(screen.getByLabelText("Piece name: Left/bracket.stl")).toHaveValue("bracket (Left)");
    expect(screen.getByLabelText("Piece name: Right/bracket.stl")).toHaveValue("bracket (Right)");
    expect(screen.getByLabelText("Piece name: lid.stl")).toHaveValue("lid");
    expect(screen.getByRole("button", { name: "Import 3 selected" })).toBeEnabled();
  });

  it("refuses a repeated piece name before importing", async () => {
    const app = await chooseAsSet();
    const right = screen.getByLabelText("Piece name: Right/bracket.stl");
    await userEvent.clear(right);
    await userEvent.type(right, " LID ");

    expect(screen.getByText("Another part already has this name.")).toBeVisible();
    expect(screen.getByRole("button", { name: "Import 3 selected" })).toBeDisabled();
    expect(app.requestsWithMethod("POST")).toEqual([]);
  });

  it("accepts the name once it is different", async () => {
    await chooseAsSet();
    const right = screen.getByLabelText("Piece name: Right/bracket.stl");
    await userEvent.clear(right);
    await userEvent.type(right, "lid");

    await userEvent.type(right, " two");

    expect(screen.queryByText("Another part already has this name.")).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Import 3 selected" })).toBeEnabled();
  });
});

describe("Archive review reopened", () => {
  const guide: ArchiveEntry = {
    name: "manual.pdf",
    size_bytes: 20,
    file_type: null,
    is_image: false,
    is_document: true,
  };

  it("keeps every choice of the review", async () => {
    const app = openReview({ entries: [...entries, guide] });
    await userEvent.click(await screen.findByRole("button", { name: "Open folder Animals" }));
    await userEvent.click(screen.getByRole("button", { name: "Animals/cat.stl" }));
    await userEvent.click(screen.getByRole("radio", { name: "Multipart Model" }));
    await userEvent.clear(screen.getByLabelText("Multipart name"));
    await userEvent.type(screen.getByLabelText("Multipart name"), "Pets");
    await userEvent.type(screen.getByLabelText("Piece name: Animals/cat.stl"), " body");
    await userEvent.click(screen.getByRole("button", { name: /^Documents/ }));
    await userEvent.click(screen.getByRole("checkbox", { name: "manual.pdf" }));

    app.rerender(<p>Elsewhere</p>);
    app.rerender(<ArchiveReviewDialog jobId={app.jobId} onClose={app.onClose} />);

    expect(await screen.findByRole("status")).toHaveTextContent("1 of 3 files selected");
    expect(screen.getByRole("radio", { name: "Multipart Model" })).toBeChecked();
    expect(screen.getByLabelText("Multipart name")).toHaveValue("Pets");
    expect(screen.getByLabelText("Piece name: Animals/cat.stl")).toHaveValue("cat body");
    expect(screen.getByRole("button", { name: /^Documents/ })).toHaveAccessibleName(
      "Documents 1 of 1 selected",
    );
  });

  it("keeps the destination picked", async () => {
    const app = openReview({ collection: "My Parts" });
    await userEvent.click(await screen.findByRole("button", { name: "Select all 3 ZIP files" }));
    await userEvent.click(screen.getByRole("button", { name: "My Parts" }));
    await userEvent.click(await screen.findByRole("option", { name: "Vault root" }));

    app.rerender(<p>Elsewhere</p>);
    app.rerender(<ArchiveReviewDialog jobId={app.jobId} onClose={app.onClose} />);
    await userEvent.click(await screen.findByRole("button", { name: "Import 3 selected" }));

    await waitFor(() => expect(app.requestsWithMethod("POST")).toHaveLength(1));
    expect(JSON.parse(app.requestsWithMethod("POST")[0].body)).not.toHaveProperty("collection");
  });

  it("explains that the ZIP is no longer kept", async () => {
    openReview({ select: json({ detail: "archive_expired" }, 410) });
    await userEvent.click(await screen.findByRole("button", { name: "Select all 3 ZIP files" }));

    await userEvent.click(screen.getByRole("button", { name: "Import 3 selected" }));

    expect(await screen.findByRole("alert")).toHaveTextContent(
      "PrintStash no longer keeps this ZIP. Upload it again to import its files.",
    );
    expect(screen.getByRole("status")).toHaveTextContent("3 of 3 files selected");
  });

  it("explains a review whose Job is gone", async () => {
    openReview({ readJob: json({ detail: "job_not_found" }, 404) });

    expect(await screen.findByRole("alert")).toHaveTextContent(
      "PrintStash no longer keeps this ZIP. Upload it again to import its files.",
    );
  });
});

describe("Archive with guides and no models", () => {
  const guides: ArchiveEntry[] = [
    { name: "guide.md", size_bytes: 8, file_type: null, is_image: false, is_document: true },
    { name: "manual.pdf", size_bytes: 20, file_type: null, is_image: false, is_document: true },
  ];

  it("explains the ZIP above its guides", async () => {
    openReview({ entries: guides });

    expect(
      await screen.findByText(
        "This ZIP has no 3D files. You can import its guides and images as Documents.",
      ),
    ).toBeVisible();
    expect(screen.getByRole("checkbox", { name: "guide.md" })).toBeVisible();
    expect(screen.queryByRole("radio", { name: "Multipart Model" })).not.toBeInTheDocument();
  });

  it("imports only the chosen guides", async () => {
    const app = openReview({ entries: guides });
    await userEvent.click(await screen.findByRole("checkbox", { name: "guide.md" }));

    await userEvent.click(screen.getByRole("button", { name: "Import 1 Document" }));

    await waitFor(() => expect(app.onClose).toHaveBeenCalledOnce());
    expect(JSON.parse(app.requestsWithMethod("POST")[0].body)).toMatchObject({
      names: [],
      intake: { mode: "separate", documents: ["guide.md"] },
    });
  });

  it("offers no 3D file browser", async () => {
    openReview({ entries: guides });

    await userEvent.click(await screen.findByRole("checkbox", { name: "guide.md" }));

    expect(screen.getByRole("status")).toHaveTextContent("1 of 2 selected");
    expect(screen.queryByRole("searchbox", { name: "Search ZIP files" })).not.toBeInTheDocument();
    expect(screen.queryByText("No importable 3D files in this archive.")).not.toBeInTheDocument();
  });

  it("waits for a guide to be chosen", async () => {
    openReview({ entries: guides });

    await screen.findByRole("checkbox", { name: "guide.md" });

    expect(screen.getByRole("button", { name: "Import 0 Documents" })).toBeDisabled();
  });
});

describe("Archive destinations", () => {
  it("shows the full path of every folder the import fills", async () => {
    openReview({ collection: "My Parts" });

    await userEvent.click(await screen.findByRole("button", { name: "Select all 3 ZIP files" }));

    const destinations = await screen.findByRole("list", { name: "Where files will be saved" });
    expect(
      within(destinations)
        .getAllByRole("listitem")
        .map((item) => item.textContent),
    ).toEqual(["My Parts / parts / Animals2 files", "My Parts / parts / Vehicles1 file"]);
  });

  it("does not repeat a folder named like the one that holds it", async () => {
    openReview({
      collection: "My Parts",
      entries: [{ name: "parts/arm.stl", size_bytes: 12, file_type: "stl", is_image: false }],
    });

    await userEvent.click(await screen.findByRole("button", { name: "Select all 1 ZIP files" }));

    expect(
      await screen.findByRole("list", { name: "Where files will be saved" }),
    ).toHaveTextContent("My Parts / parts1 file");
  });
});

describe("Archive pieces in the Trash", () => {
  const importButton = () => screen.getByRole("button", { name: "Import 2 selected" });

  async function chooseAll() {
    const user = userEvent.setup();
    const view = openReview({
      entries: entries.slice(0, 2),
      trashed: ["Animals/cat.stl"],
      collection: "My Parts",
    });
    await user.click(await screen.findByRole("button", { name: "Select all 2 ZIP files" }));
    return { user, ...view };
  }

  it("asks before importing a chosen piece that is in the Trash", async () => {
    await chooseAll();

    const warning = await screen.findByRole("region", {
      name: "1 selected file is in the Trash",
    });
    expect(within(warning).getByText("Trashed 0 · Animals")).toBeVisible();
    expect(
      within(screen.getByRole("list", { name: "Where files will be saved" })).getByText("1 file"),
    ).toBeVisible();
    expect(importButton()).toBeDisabled();
  });

  it("restores the piece only once it is agreed", async () => {
    const { user, requestsWithMethod } = await chooseAll();

    await user.click(
      await screen.findByRole("checkbox", { name: "Restore from the Trash with this import" }),
    );
    await user.click(importButton());

    await waitFor(() =>
      expect(JSON.parse(requestsWithMethod("POST")[0]?.body ?? "{}")).toMatchObject({
        names: ["Animals/cat.stl", "Animals/dog.stl"],
        restore: [{ entry_name: "Animals/cat.stl", model_id: 70 }],
      }),
    );
  });

  it("leaves the piece out of the import", async () => {
    const { user } = await chooseAll();

    await user.click(await screen.findByRole("button", { name: "Leave out" }));

    expect(screen.queryByRole("region", { name: /in the Trash/ })).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Import 1 selected" })).toBeEnabled();
  });

  it("says nothing about a piece that was not chosen", async () => {
    openReview({ entries: entries.slice(0, 2), trashed: ["Animals/cat.stl"] });

    await screen.findByRole("button", { name: "Select all 2 ZIP files" });

    expect(screen.queryByRole("region", { name: /in the Trash/ })).not.toBeInTheDocument();
  });
});
