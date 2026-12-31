/**
 * TaskList keeps long-running work understandable after a locale change.
 * It translates controlled task state, recovery copy, and message descriptors while
 * preserving filenames and other user-owned values exactly as they were supplied.
 */
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { TestRouter } from "@/test-support/router";
import { afterEach, beforeAll, describe, expect, it, vi } from "vitest";

import { TaskList } from "@/components/task-list";
import { taskRow } from "@/components/task-row-loader";
import { AuthContext, type AuthState } from "@/lib/auth-context";
import { setLocale, uiMessage } from "@/lib/locale";
import { clearCompletedTasks, createTask, listTasks, type TaskItem } from "@/lib/task-center";
import { aJob } from "@/test-support/factories";
import { watchDownloads } from "@/test-support/downloads";
import { json, renderApp, type RouteTable } from "@/test-support/render";

function task(overrides: Partial<TaskItem> = {}): TaskItem {
  return {
    id: "task-1",
    title: "Custom task",
    status: "pending",
    progress: 0,
    createdAt: 1,
    updatedAt: 1,
    ...overrides,
  };
}

function renderTaskList(tasks: TaskItem[], user: AuthState["user"] = null) {
  render(
    <TestRouter>
      <AuthContext.Provider
        value={{
          user,
          loading: false,
          login: async () => {},
          establishVerifiedSession: () => {},
          logout: async () => {},
          refresh: async () => {},
        }}
      >
        <TaskList tasks={tasks} onClear={vi.fn<() => void>()} />
      </AuthContext.Provider>
    </TestRouter>,
  );
}

beforeAll(() => taskRow.load());
afterEach(() => act(() => setLocale("en")));

describe("TaskList", () => {
  it("opens the committed Multipart from an archive import", () => {
    renderTaskList([task({ status: "completed", multipartModelId: 12 })]);
    expect(screen.getByRole("link", { name: "Open Multipart Model" })).toHaveAttribute(
      "href",
      "/multipart-models/12",
    );
  });
  it("keeps a saved guide accessible after a partial import", () => {
    renderTaskList([
      task({ status: "failed", importedDocuments: [{ document_id: 9, name: "Assembly.pdf" }] }),
    ]);
    expect(screen.getByRole("link", { name: "Assembly.pdf" })).toHaveAttribute(
      "href",
      "/documents/9",
    );
  });
  it.each(["pending", "running"] as const)(
    "warns that a %s browser upload needs its tab",
    (status) => {
      renderTaskList([task({ title: "Upload holder.stl", status })]);

      expect(
        screen.getByText("Keep this browser tab open until this task finishes."),
      ).toBeVisible();
      expect(screen.queryByText("Discovering total… Safe to close this view.")).toBeNull();
    },
  );

  it.each([
    { label: "direct", jobId: "server-job" },
    { label: "grouped", jobIds: ["server-job"] },
  ])("keeps the background hint for a $label server job", ({ label: _label, ...link }) => {
    renderTaskList([task({ status: "running", ...link })]);

    expect(screen.getByText("Discovering total… Safe to close this view.")).toBeVisible();
    expect(screen.queryByText("Keep this browser tab open until this task finishes.")).toBeNull();
  });

  it("offers clearing an interrupted local upload", () => {
    renderTaskList([
      task({
        title: "Upload holder.stl",
        status: "failed",
        detail: "Task interrupted. Start it again.",
        detailMessage: uiMessage("Task interrupted. Start it again."),
        retryable: false,
      }),
    ]);

    expect(screen.getByText("Task interrupted. Start it again.")).toBeVisible();
    expect(screen.getByRole("button", { name: "Clear done" })).toBeVisible();
    expect(screen.queryByRole("button", { name: "Review and retry" })).toBeNull();
  });

  it("offers recovery controls for an interrupted upload session", () => {
    renderTaskList([
      task({
        status: "failed",
        uploadSessionId: "recoverable-upload",
        uploadPaused: true,
        retryable: true,
      }),
    ]);

    expect(screen.getByText("Resume upload")).toBeVisible();
    expect(screen.getByRole("button", { name: "Cancel upload" })).toBeVisible();
  });

  it("links a similarity task to its analysis", () => {
    renderTaskList([
      task({
        similarityRunId: 1,
        title: "Similar model analysis",
        detail: "2 Artifacts · 1 comparisons",
        status: "running",
      }),
    ]);

    expect(screen.getByRole("link", { name: "View analysis" })).toHaveAttribute(
      "href",
      "/library/similar",
    );
  });

  it("omits the unknown-total hint from a similarity task", () => {
    renderTaskList([task({ similarityRunId: 1, status: "running" })]);

    expect(screen.queryByText("Discovering total… Safe to close this view.")).toBeNull();
  });

  it("omits a misleading percentage for an active similarity run", () => {
    renderTaskList([task({ similarityRunId: 1, status: "running", progress: 0 })]);

    expect(screen.queryByRole("progressbar")).toBeNull();
  });

  it("shows backup stage details instead of the unknown-total hint", () => {
    renderTaskList([
      task({
        title: "Backup",
        status: "running",
        jobKind: "backups.create",
        jobId: "backup-1",
        stage: "snapshotting",
      }),
    ]);

    expect(screen.getByText("Snapshotting database · continues in background")).toBeVisible();
    expect(screen.queryByText("Discovering total… Safe to close this view.")).toBeNull();
    expect(screen.queryByRole("progressbar")).toBeNull();
  });

  it("names the step of an export instead of a made-up percentage", () => {
    renderTaskList([
      task({
        status: "running",
        jobKind: "library.multipart_export",
        jobId: "export-1",
        stage: "archiving",
      }),
    ]);

    expect(screen.getByText("Writing the 3MF…")).toBeVisible();
    expect(screen.queryByText("Discovering total… Safe to close this view.")).toBeNull();
    expect(screen.queryByRole("progressbar")).toBeNull();
  });

  describe("a finished 3MF export", () => {
    const finished = task({
      status: "completed",
      jobKind: "library.multipart_export",
      multipartExport: { id: "abc", filename: "Rover.3mf", sizeBytes: 2048, leftOut: [] },
    });

    afterEach(() => {
      vi.restoreAllMocks();
      vi.unstubAllGlobals();
    });

    function download(answer: Response) {
      renderApp(<TaskList tasks={[finished]} onClear={() => {}} />, {
        routes: { "GET /api/v1/multipart-exports/abc/file": answer },
      });
      return userEvent.click(screen.getByRole("button", { name: "Download Rover.3mf" }));
    }

    it("downloads from the list", async () => {
      const saved = watchDownloads();
      await download(new Response("3mf"));

      await waitFor(() => expect(saved.map(({ name }) => name)).toEqual(["Rover.3mf"]));
    });

    it("says when the file is no longer kept", async () => {
      await download(json({ detail: "multipart_export_expired" }, 410));

      expect(
        await screen.findByText("This export is no longer kept. Export the set again."),
      ).toBeInTheDocument();
      expect(screen.getByRole("button", { name: "Download Rover.3mf" })).toBeEnabled();
    });
  });

  it("exposes the ZIP import percentage on its progress bar", () => {
    renderTaskList([
      task({
        title: "Import parts.zip",
        status: "running",
        jobKind: "ingestion.archive_selection",
        progress: 50,
      }),
    ]);

    expect(screen.getByRole("progressbar", { name: "Progress" })).toHaveAttribute(
      "aria-valuenow",
      "50",
    );
  });

  it("shows ZIP upload metrics", () => {
    renderTaskList([
      task({
        title: "Prepare large.zip",
        status: "running",
        progress: 45,
        archiveUploading: true,
        archiveSizeBytes: 1024,
        archiveTransferredBytes: 512,
        archiveSpeedBytesPerSecond: 256,
        archiveEtaSeconds: 2,
      }),
    ]);

    expect(screen.getByText("Uploaded 512 B of 1 KB (50%)")).toBeVisible();
    expect(screen.getByText("256 B/s · about 2s remaining")).toBeVisible();
    expect(screen.getByText("Keep this browser tab open during upload.")).toBeVisible();
  });

  it("does not invent a speed or ETA before transfer data arrives", () => {
    renderTaskList([
      task({
        status: "running",
        archiveUploading: true,
        archiveSizeBytes: 1024,
      }),
    ]);

    expect(screen.getByText("Uploading 1 KB. Keep this browser tab open.")).toBeVisible();
    expect(screen.queryByText(/remaining/)).toBeNull();
  });

  it("labels completed browser transfer as awaiting server receipt", () => {
    renderTaskList([
      task({
        title: "Prepare large.zip",
        status: "running",
        progress: 95,
        archiveUploading: true,
        archiveSizeBytes: 1024,
        archiveTransferredBytes: 1024,
        detail: "Finishing transfer to PrintStash. ZIP preparation starts next.",
      }),
    ]);

    expect(screen.getByText("Sent 1 KB from this browser (100%)")).toBeVisible();
    expect(
      screen.getByText("Finishing transfer to PrintStash. ZIP preparation starts next."),
    ).toBeVisible();
  });

  it("links an administrator from a completed library import to preview activity", () => {
    renderTaskList([task({ status: "completed", jobKind: "ingestion.library_import" })], {
      id: 1,
      username: "admin",
      email: null,
      is_superuser: true,
    });

    expect(screen.getByRole("link", { name: "View preview activity" })).toHaveAttribute(
      "href",
      "/settings?section=work",
    );
  });

  it("does not offer administrator job details to a member", () => {
    renderTaskList([task({ status: "completed", jobKind: "ingestion.library_import" })], {
      id: 2,
      username: "member",
      email: null,
      is_superuser: false,
    });

    expect(screen.queryByRole("link", { name: "View preview activity" })).toBeNull();
  });

  it("updates empty-state copy after a language change", () => {
    renderTaskList([]);
    expect(screen.getByText("No active tasks")).toBeVisible();

    act(() => setLocale("es"));

    expect(screen.getByText("No hay tareas activas")).toBeVisible();
  });

  it("localizes completed task summaries", () => {
    setLocale("es");
    renderTaskList([
      task({
        titleMessage: uiMessage("Upload {value1}", { value1: "Cube {count}" }),
        detail: "Queued",
        detailMessage: uiMessage("Queued"),
        status: "completed",
        progress: 100,
      }),
    ]);

    expect(screen.getByText("Subir Cube {count}")).toBeVisible();
    expect(screen.getByText("En cola")).toBeVisible();
    expect(screen.getByText("Completado")).toBeVisible();
    expect(screen.getByRole("button", { name: "Borrar completadas" })).toBeVisible();
  });

  it("localizes failed task recovery controls", async () => {
    setLocale("es");
    renderTaskList([
      task({
        status: "failed",
        jobId: "capture",
        jobKind: "ingestion.inbox_import",
        progress: 100,
        retryable: true,
        failedItems: [
          { name: "Dragon {count}.stl", reason: "backup_blob_missing", retryable: true },
        ],
      }),
    ]);

    expect(screen.getByText("Fallido")).toBeVisible();
    await userEvent.click(screen.getByText("Detalles del elemento fallido"));
    expect(
      screen.getByText(/Falta un archivo necesario para la copia de seguridad\./),
    ).toBeVisible();
    expect(screen.getByRole("link", { name: "Revisar y reintentar" })).toHaveAttribute(
      "href",
      "/inbox",
    );
  });

  it("retains failed item names literally", async () => {
    setLocale("es");
    renderTaskList([
      task({
        status: "failed",
        progress: 100,
        failedItems: [
          { name: "Files {count} $&.stl", reason: "backup_blob_missing", retryable: false },
        ],
      }),
    ]);

    await userEvent.click(screen.getByText("Detalles del elemento fallido"));
    expect(screen.getByText("Files {count} $&.stl")).toBeVisible();
  });

  it("localizes indefinite active progress copy", () => {
    setLocale("es");
    renderTaskList([
      task({ status: "running", jobId: "indefinite-server-job", progress: 25, total: null }),
    ]);

    expect(screen.getByText("En curso")).toBeVisible();
    expect(
      screen.getByText("Calculando el total… Puedes cerrar esta vista sin problema."),
    ).toBeVisible();
  });

  it("offers paused durable upload controls", () => {
    renderTaskList([
      task({
        status: "running",
        progress: 40,
        retryable: true,
        uploadSessionId: "opaque-session-id",
        uploadPaused: true,
      }),
    ]);

    expect(screen.getByText("Paused")).toBeVisible();
    expect(screen.getByText("Resume upload")).toBeVisible();
    expect(screen.getByRole("button", { name: "Cancel upload" })).toBeVisible();
    expect(screen.queryByRole("button", { name: "Review and retry" })).toBeNull();
  });

  it("shows that an upload waits for the connection", () => {
    renderTaskList([
      task({
        status: "running",
        progress: 38,
        uploadWaiting: true,
        detail: "Waiting",
        detailMessage: uiMessage("uploads.waitingForConnection"),
      }),
    ]);

    expect(screen.getByText("Waiting")).toBeVisible();
    expect(
      screen.getByText("Waiting for the connection. The upload continues by itself."),
    ).toBeVisible();
    expect(screen.getByRole("progressbar")).toHaveAttribute("aria-valuenow", "38");
    expect(screen.queryByText("Running")).toBeNull();
  });

  it("offers no upload controls while the server imports the file", () => {
    renderTaskList([
      task({ status: "running", jobIds: ["job-1"], uploadSessionId: "finished-transfer" }),
    ]);

    expect(screen.queryByText("Resume upload")).toBeNull();
    expect(screen.queryByRole("button", { name: "Cancel upload" })).toBeNull();
  });

  it("clears an empty resume selection", () => {
    renderTaskList([
      task({
        status: "running",
        progress: 40,
        retryable: true,
        uploadSessionId: "opaque-session-id",
        uploadPaused: true,
      }),
    ]);
    const input = screen.getByLabelText("Resume upload");

    fireEvent.change(input, { target: { files: [] } });

    expect(input).toHaveValue("");
  });
});

describe("policy-cancelled Tasks", () => {
  it("shows a neutral terminal entry", () => {
    renderTaskList([
      task({
        status: "completed",
        jobState: "cancelled",
        jobReason: "derivative_group_disabled",
        progress: 0,
        retryable: false,
      }),
    ]);
    expect(screen.getByText("Processing disabled")).toBeVisible();
    expect(screen.queryByText("Completed")).toBeNull();
    expect(screen.queryByText("Failed")).toBeNull();
    expect(screen.queryByRole("progressbar")).toBeNull();
  });
});

describe("interrupted upload controls", () => {
  const sessionId = "resumable-test-upload";
  const uploadPath = `/api/v1/artifact-uploads/${sessionId}`;

  function renderInterruptedUpload(routes: RouteTable) {
    const id = createTask({
      title: "Upload bracket.stl",
      status: "failed",
      uploadPaused: true,
      uploadSessionId: sessionId,
      retryable: true,
    });
    const savedTask = () => listTasks().find((item) => item.id === id);
    const initial = savedTask();
    if (!initial) throw new Error("Missing interrupted upload task");
    const view = renderApp(<TaskList tasks={[initial]} onClear={clearCompletedTasks} />, {
      routes,
    });
    return { savedTask, view };
  }

  afterEach(clearCompletedTasks);

  it("clears the resumable session after cancellation succeeds", async () => {
    const user = userEvent.setup();
    const { savedTask, view } = renderInterruptedUpload({
      [`DELETE ${uploadPath}`]: json({ id: sessionId, state: "aborted" }),
    });
    await user.click(screen.getByRole("button", { name: "Cancel upload" }));

    await waitFor(() => {
      expect(savedTask()).toMatchObject({
        status: "failed",
        retryable: false,
        uploadPaused: false,
      });
      expect(savedTask()?.uploadSessionId).toBeUndefined();
    });
    expect(view.requestsWithMethod("DELETE")).toEqual([
      { method: "DELETE", url: uploadPath, body: "" },
    ]);
  });

  it("keeps the session recoverable when cancellation fails", async () => {
    const user = userEvent.setup();
    const { savedTask } = renderInterruptedUpload({
      [`DELETE ${uploadPath}`]: json({ detail: "temporarily_unavailable" }, 503),
    });
    await user.click(screen.getByRole("button", { name: "Cancel upload" }));

    await waitFor(() =>
      expect(savedTask()).toMatchObject({
        status: "failed",
        detail: "temporarily_unavailable",
        retryable: true,
        uploadSessionId: sessionId,
      }),
    );
  });
});

describe("a refused print from a slicer", () => {
  const retryPath = "/api/v1/jobs/slicer-print/retry";

  function renderRefusedPrint(retry: Response) {
    const id = createTask({
      title: "Print of bracket.gcode",
      status: "failed",
      jobId: "slicer-print",
      jobKind: "printing.slicer_queue",
      retryable: true,
    });
    const savedTask = () => listTasks().find((item) => item.id === id);
    const initial = savedTask();
    if (!initial) throw new Error("Missing refused print task");
    renderApp(<TaskList tasks={[initial]} onClear={clearCompletedTasks} />, {
      routes: { [`POST ${retryPath}`]: retry },
    });
    return savedTask;
  }

  afterEach(clearCompletedTasks);

  it("retries in place", async () => {
    const savedTask = renderRefusedPrint(
      json(aJob({ job_id: "slicer-print", kind: "printing.slicer_queue", state: "queued" })),
    );
    expect(screen.queryByRole("link", { name: "Review and retry" })).toBeNull();

    await userEvent.click(screen.getByRole("button", { name: "Retry" }));

    await waitFor(() => expect(savedTask()?.status).toBe("pending"));
  });

  it("stays refused when the server cannot retry it", async () => {
    const savedTask = renderRefusedPrint(json({ detail: "job_subject_gone" }, 410));

    await userEvent.click(screen.getByRole("button", { name: "Retry" }));

    expect(await screen.findByRole("alert")).toHaveTextContent(
      "This request could not be completed",
    );
    expect(savedTask()?.status).toBe("failed");
  });
});

describe("upload outcomes", () => {
  it.each([true, false])("explains completed new and existing Model uploads (%s)", (created) => {
    renderTaskList([task({ status: "completed", uploadedModel: { id: 42, created } })]);
    expect(
      screen.getByText(
        created
          ? "Created a new Model."
          : "Saved to an existing Model. Open it to review files and revisions.",
      ),
    ).toBeVisible();
    expect(screen.getByRole("link", { name: "Open Model" })).toHaveAttribute("href", "/models/42");
    act(() => setLocale("es"));
    expect(
      screen.getByText(
        created
          ? "Se ha creado un nuevo Modelo."
          : "Se ha guardado en un Modelo existente. Ábrelo para revisar los archivos y las revisiones.",
      ),
    ).toBeVisible();
  });
  it.each(["running", "failed"] as const)("hides unconfirmed upload results (%s)", (status) => {
    renderTaskList([task({ status, uploadedModel: { id: 42, created: true } })]);
    expect(screen.queryByRole("link", { name: "Open Model" })).not.toBeInTheDocument();
    expect(screen.queryByText("Created a new Model.")).not.toBeInTheDocument();
  });
});

describe("retrying unfinished work", () => {
  const failedImport = {
    title: "Import parts.zip",
    jobId: "zip-import",
    jobKind: "ingestion.archive_selection",
    status: "completed",
    completion: "partial",
    succeeded: 4,
    failed: 1,
    retryable: true,
    failedItems: [{ name: "Drawer", reason: "multipart_part_name_duplicate", retryable: true }],
  } satisfies Partial<TaskItem>;

  function renderSaved(overrides: Partial<TaskItem>, retry: Response = json(aJob())) {
    const { id: _id, createdAt: _created, updatedAt: _updated, ...rest } = task(overrides);
    const id = createTask(rest);
    const saved = () => listTasks().find((item) => item.id === id);
    const initial = saved();
    if (!initial) throw new Error("Missing saved task");
    const view = renderApp(<TaskList tasks={[initial]} onClear={clearCompletedTasks} />, {
      routes: { "POST /api/v1/jobs/zip-import/retry": retry },
    });
    return { ...view, saved };
  }

  afterEach(clearCompletedTasks);

  it("calls a partly finished import partial, with what failed", () => {
    renderTaskList([task(failedImport)]);

    expect(screen.getByText("Partially completed")).toBeVisible();
    expect(screen.queryByText("Completed")).not.toBeInTheDocument();
    expect(screen.getByText("Drawer")).toBeVisible();
  });

  it("offers another file for a piece that fails every time", () => {
    renderTaskList([
      task({
        ...failedImport,
        retryable: false,
        archiveCollection: "workshop/doors",
        failedItems: [{ name: "empty.stl", reason: "empty_file", retryable: false }],
      }),
    ]);

    expect(screen.getByRole("link", { name: "Upload a replacement" })).toHaveAttribute(
      "href",
      "/?c=workshop%2Fdoors&upload=1",
    );
    expect(screen.queryByRole("button", { name: "Retry" })).not.toBeInTheDocument();
  });

  it("offers no other file for a failure that a retry can fix", () => {
    renderTaskList([task(failedImport)]);

    expect(screen.queryByRole("link", { name: "Upload a replacement" })).not.toBeInTheDocument();
  });

  it("explains the set that is missing a piece", () => {
    renderTaskList([
      task({
        ...failedImport,
        failedItems: [{ name: "Doors", reason: "archive_set_incomplete", retryable: false }],
      }),
    ]);

    expect(
      screen.getByText(/not created because one of its pieces could not be imported/),
    ).toBeVisible();
    expect(screen.queryByRole("link", { name: "Upload a replacement" })).not.toBeInTheDocument();
  });

  it.each([
    { reader: "an administrator", superuser: true, links: 1 },
    { reader: "an editor", superuser: false, links: 0 },
  ])("shows $reader $links ways to the Trash", ({ superuser, links }) => {
    renderTaskList(
      [
        task({
          ...failedImport,
          failedItems: [{ name: "lid.stl", reason: "upload_in_trash", retryable: true }],
        }),
      ],
      { id: 1, username: "reader", email: null, is_superuser: superuser },
    );

    expect(screen.queryAllByRole("link", { name: "Open Trash" })).toHaveLength(links);
  });

  it("retries the same import instead of asking for the ZIP again", async () => {
    const { saved, requestsWithMethod } = renderSaved(
      failedImport,
      json(aJob({ job_id: "zip-import", kind: "ingestion.archive_selection", state: "queued" })),
    );

    await userEvent.click(screen.getByRole("button", { name: "Retry" }));

    await waitFor(() => expect(saved()?.status).toBe("pending"));
    expect(saved()?.failedItems).toBeUndefined();
    expect(requestsWithMethod("POST").map(({ url }) => url)).toEqual([
      "/api/v1/jobs/zip-import/retry",
    ]);
  });

  it("opens Pending Imports for work that is reviewed there", () => {
    renderTaskList([
      task({ status: "failed", jobId: "x", jobKind: "ingestion.inbox_import", retryable: true }),
    ]);

    expect(screen.getByRole("link", { name: "Review and retry" })).toHaveAttribute(
      "href",
      "/inbox",
    );
    expect(screen.queryByRole("button", { name: "Retry" })).not.toBeInTheDocument();
  });

  it.each([
    { label: "a correct upload", overrides: { status: "completed", retryable: true } },
    {
      label: "a complete import",
      overrides: {
        status: "completed",
        jobId: "x",
        jobKind: "ingestion.archive_selection",
        completion: "complete",
        failed: 0,
        retryable: true,
      },
    },
    { label: "work with nothing to resume", overrides: { status: "failed", retryable: true } },
  ] satisfies { label: string; overrides: Partial<TaskItem> }[])(
    "offers no retry for $label",
    ({ overrides }) => {
      renderTaskList([task(overrides)]);

      expect(screen.queryByRole("link", { name: "Review and retry" })).not.toBeInTheDocument();
      expect(screen.queryByRole("button", { name: "Retry" })).not.toBeInTheDocument();
    },
  );
});

describe("guides saved by an import", () => {
  const guides = {
    status: "completed",
    importedDocuments: [{ document_id: 9, name: "Assembly.pdf" }],
    documentsHome: { collection_id: 4, path: "parts/drawer", label: "Parts/Drawer" },
  } satisfies Partial<TaskItem>;

  it("says which folder has them", () => {
    renderTaskList([task(guides)]);

    expect(screen.getByText("Guides saved in the folder:")).toBeVisible();
    expect(screen.getByRole("link", { name: "Parts/Drawer" })).toHaveAttribute(
      "href",
      "/?v=docs&c=parts%2Fdrawer&cid=4",
    );
  });

  it("says that a Multipart Model has them too", () => {
    renderTaskList([task({ ...guides, multipartModelId: 12 })]);

    expect(
      screen.getByText("Guides attached to the Multipart Model, saved in the folder:"),
    ).toBeVisible();
  });
});
