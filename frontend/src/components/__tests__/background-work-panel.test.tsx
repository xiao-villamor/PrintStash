/**
 * Settings → Background work, the administrator's view of every Job-running
 * process.
 *
 * The destructive actions are the ones that matter: cancelling a definition's
 * queue withdraws work other users asked for, and regenerating a derivative
 * kind re-renders the whole library. Both ask first. A lane override is sent
 * as the number typed, and a reset sends `null` explicitly, because omitting
 * the field would leave the override in place. A Job change reported on the
 * events socket refreshes the page, since a worker in another process moved it.
 */
import { focusManager } from "@tanstack/react-query";
import { memberSession, adminSession } from "@/test-support/render";
import { act, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { BackgroundWorkPanel, type BackgroundWorkApi } from "@/components/background-work-panel";
import { setEventSocketFactory, type EventSocket } from "@/lib/events";
import { retirePrivateSessionScope } from "@/lib/auth-store";
import type { meshWorkersApi } from "@/lib/api/mesh-workers";
import { ApiError } from "@/lib/errors";
import { setLocale, translate } from "@/lib/locale";
import { aJob, aMeshWorkers, aWorkOverview } from "@/test-support/factories";
import { renderApp } from "@/test-support/render";
import type { JobStatus, WorkOverview } from "@/types";

class FakeSocket implements EventSocket {
  onopen: (() => void) | null = null;
  onclose: (() => void) | null = null;
  onmessage: ((event: { data: string }) => void) | null = null;
  send = vi.fn<(data: string) => void>();
  close = vi.fn<() => void>();
}

let socket: FakeSocket;

function stubApi(overview: WorkOverview = aWorkOverview(), over: Partial<BackgroundWorkApi> = {}) {
  return {
    overview: vi.fn<BackgroundWorkApi["overview"]>().mockResolvedValue(overview),
    setPolicy: vi.fn<BackgroundWorkApi["setPolicy"]>().mockResolvedValue(undefined),
    jobs: vi.fn<BackgroundWorkApi["jobs"]>().mockResolvedValue([]),
    cancelJob: vi
      .fn<BackgroundWorkApi["cancelJob"]>()
      .mockImplementation(async (jobId): Promise<JobStatus> =>
        aJob({ job_id: jobId, state: "cancelled" }),
      ),
    setLane: vi.fn<BackgroundWorkApi["setLane"]>().mockResolvedValue(overview),
    cancelQueued: vi.fn<BackgroundWorkApi["cancelQueued"]>().mockResolvedValue({ cancelled: 2 }),
    regenerate: vi
      .fn<BackgroundWorkApi["regenerate"]>()
      .mockImplementation(async (kind, mode) => ({ kind, mode })),
    retry: vi
      .fn<BackgroundWorkApi["retry"]>()
      .mockImplementation(async (jobId): Promise<JobStatus> => aJob({ job_id: jobId })),
    ...over,
  } satisfies BackgroundWorkApi;
}

const meshApi = {
  read: vi.fn<typeof meshWorkersApi.read>().mockResolvedValue(aMeshWorkers()),
  save: vi.fn<typeof meshWorkersApi.save>().mockResolvedValue(aMeshWorkers({ edit_version: 2 })),
  reset: vi.fn<typeof meshWorkersApi.reset>().mockResolvedValue(aMeshWorkers({ edit_version: 2 })),
} satisfies typeof meshWorkersApi;

function renderPanel(api: BackgroundWorkApi) {
  return renderApp(<BackgroundWorkPanel api={api} meshApi={meshApi} />);
}

async function openAdvanced(user: ReturnType<typeof userEvent.setup>) {
  await user.click(await screen.findByText("Advanced controls"));
}

/** An overview with a queue to cancel and a failure to retry. */
function busyOverview(): WorkOverview {
  const base = aWorkOverview();
  return {
    ...base,
    definitions: [{ ...base.definitions[0], queued: 4, running: 1, failed: 1 }],
    failed_jobs: [
      aJob({
        job_id: "failed-1",
        kind: "derivatives.mesh",
        label: "Mesh derivatives",
        state: "failed",
        error: "backup_blob_missing",
        retryable: true,
      }),
    ],
    failed_derivatives: 3,
  };
}

beforeEach(() => {
  socket = new FakeSocket();
  setEventSocketFactory(async () => socket);
});

afterEach(() => {
  vi.useRealTimers();
  setLocale("en");
});

function brokenLibrary(): WorkOverview {
  return aWorkOverview({
    failed_derivatives: 27,
    failed_files: 9,
    failed_file_details: Array.from({ length: 9 }, (_, index) => ({
      file_id: index + 1,
      model_id: index + 101,
      model_name: `Broken ${index + 1}`,
      filename: `broken-${index + 1}.stl`,
      operations: [
        { kind: "metadata", reason: "invalid_source" },
        { kind: "thumbnail", reason: "invalid_source" },
        { kind: "viewer_mesh", reason: "timeout" },
      ],
    })),
  });
}

describe("BackgroundWorkPanel files with something missing", () => {
  it("never says nothing failed above the files that did", async () => {
    renderPanel(stubApi(brokenLibrary()));

    expect(await screen.findByText("Show the files")).toBeVisible();

    expect(screen.queryByText("No recent failures.")).not.toBeInTheDocument();
  });

  it("counts files apart from the operations that failed", async () => {
    renderPanel(stubApi(brokenLibrary()));

    const label = await screen.findByText("Files with something missing", { selector: "span" });
    const figure = label.closest("[data-work-figure]");
    if (!(figure instanceof HTMLElement)) throw new Error("The figure must hold its label");

    expect(within(figure).getByText("9")).toBeVisible();
    expect(within(figure).getByText("Failed operations: 27")).toBeVisible();
  });

  it("lists what each file is missing", async () => {
    const user = userEvent.setup();
    renderPanel(stubApi(brokenLibrary()));

    await user.click(await screen.findByText("Show the files"));
    const row = screen.getByRole("link", { name: "Broken 1" }).closest("li");
    if (!row) throw new Error("A file must belong to its row");

    expect(within(row).getByText("broken-1.stl")).toBeVisible();
    expect(within(row).getByText("Metadata, Preview")).toBeVisible();
    expect(within(row).getByText("Compact 3D mesh")).toBeVisible();
  });

  it("links each file to its Model", async () => {
    const user = userEvent.setup();
    renderPanel(stubApi(brokenLibrary()));

    await user.click(await screen.findByText("Show the files"));

    expect(screen.getByRole("link", { name: "Broken 3" })).toHaveAttribute(
      "href",
      "/models/103?tab=files",
    );
  });

  it("says how many files the list leaves out", async () => {
    const user = userEvent.setup();
    renderPanel(stubApi({ ...brokenLibrary(), failed_files: 60 }));

    await user.click(await screen.findByText("Show the files"));

    expect(screen.getByText("Showing 9 of 60 files.")).toBeVisible();
  });

  it("offers no list when every file is complete", async () => {
    renderPanel(stubApi());

    await screen.findByText("Files with something missing");

    expect(screen.queryByText("Show the files")).not.toBeInTheDocument();
  });
});

describe("BackgroundWorkPanel", () => {
  it("identifies a failed model artifact", async () => {
    const overview = busyOverview();
    renderPanel(
      stubApi({
        ...overview,
        failed_jobs: [
          {
            ...overview.failed_jobs[0],
            artifact: { model_id: 35, model_name: "Bracket", filename: "bracket.stl" },
          },
        ],
      }),
    );

    expect(await screen.findByRole("link", { name: "Bracket" })).toHaveAttribute(
      "href",
      "/models/35?tab=files",
    );
    expect(screen.getByText("bracket.stl")).toBeVisible();
    expect(screen.getByRole("button", { name: "Retry Bracket · bracket.stl" })).toBeVisible();
  });

  it("reveals older failures on request", async () => {
    const overview = busyOverview();
    const user = userEvent.setup();
    renderPanel(
      stubApi({
        ...overview,
        failed_jobs: Array.from({ length: 6 }, (_, index) =>
          aJob({
            job_id: `failed-${index}`,
            label: `Mesh failure ${index}`,
            state: "failed",
          }),
        ),
      }),
    );
    const more = await screen.findByRole("button", { name: "Show more failures" });
    expect(screen.queryByText("Mesh failure 5")).not.toBeInTheDocument();
    await user.click(more);
    expect(screen.getByText("Mesh failure 5")).toBeVisible();
  });

  it("shows each active job's progress", async () => {
    const job = aJob({
      job_id: "preview-1",
      label: "Model images",
      state: "running",
      stage: "inspecting",
      progress: 45,
      processed: 2,
      total: 4,
    });
    renderPanel(
      stubApi(aWorkOverview(), {
        jobs: vi.fn<BackgroundWorkApi["jobs"]>().mockResolvedValue([job]),
      }),
    );

    expect(await screen.findByRole("progressbar", { name: "Model images" })).toBeVisible();
    expect(screen.getByText(/2 \/ 4 · 45%/)).toBeVisible();
    expect(screen.getByRole("progressbar", { name: "Model images" })).toHaveAttribute(
      "aria-valuenow",
      "45",
    );
  });

  it("relocalizes the active backup title", async () => {
    renderPanel(
      stubApi(aWorkOverview(), {
        jobs: vi
          .fn<BackgroundWorkApi["jobs"]>()
          .mockResolvedValue([aJob({ kind: "backups.create", state: "running" })]),
      }),
    );
    expect(await screen.findByText("Backups")).toBeVisible();

    act(() => setLocale("zh-CN"));

    expect(screen.getByText(translate("zh-CN", "Backups"))).toBeVisible();
  });

  it.each([
    { kind: "ingestion.upload", label: "persisting" },
    { kind: "search.generation", label: "verify_failed" },
  ] as const)("relocalizes the $label Job status label", async ({ kind, label }) => {
    renderPanel(
      stubApi(aWorkOverview(), {
        jobs: vi
          .fn<BackgroundWorkApi["jobs"]>()
          .mockResolvedValue([aJob({ kind, label, state: "running" })]),
      }),
    );
    expect(await screen.findByText(translate("en", label))).toBeVisible();

    act(() => setLocale("zh-CN"));

    expect(screen.getByText(translate("zh-CN", label))).toBeVisible();
  });

  it("relocalizes the backup progressbar name", async () => {
    renderPanel(
      stubApi(aWorkOverview(), {
        jobs: vi
          .fn<BackgroundWorkApi["jobs"]>()
          .mockResolvedValue([
            aJob({ kind: "backups.create", label: "Backups", state: "running", progress: 50 }),
          ]),
      }),
    );
    await screen.findByRole("progressbar", { name: "Backups" });

    act(() => setLocale("zh-CN"));

    expect(
      screen.getByRole("progressbar", { name: translate("zh-CN", "Backups") }),
    ).toHaveAttribute("aria-valuenow", "50");
  });

  it("relocalizes the active backup cancellation confirmation", async () => {
    const user = userEvent.setup();
    renderPanel(
      stubApi(aWorkOverview(), {
        jobs: vi
          .fn<BackgroundWorkApi["jobs"]>()
          .mockResolvedValue([
            aJob({ kind: "backups.create", label: "Backups", state: "running" }),
          ]),
      }),
    );
    await user.click(await screen.findByRole("button", { name: "Cancel job" }));
    expect(screen.getByRole("dialog", { name: "Cancel Backups?" })).toBeVisible();

    act(() => setLocale("zh-CN"));

    expect(
      screen.getByRole("dialog", {
        name: translate("zh-CN", "Cancel {label}?", {
          label: translate("zh-CN", "Backups"),
        }),
      }),
    ).toBeVisible();
  });

  it("relocalizes queue names in the work type list", async () => {
    const user = userEvent.setup();
    const overview = busyOverview();
    renderPanel(
      stubApi({
        ...overview,
        definitions: [{ ...overview.definitions[0], name: "backups.create", label: "Backups" }],
      }),
    );
    await openAdvanced(user);
    expect(await screen.findByText("Backups")).toBeVisible();

    act(() => setLocale("zh-CN"));

    expect(screen.getByText(translate("zh-CN", "Backups"))).toBeVisible();
  });

  it("relocalizes the queued backup cancellation confirmation", async () => {
    const user = userEvent.setup();
    const overview = busyOverview();
    renderPanel(
      stubApi({
        ...overview,
        definitions: [{ ...overview.definitions[0], name: "backups.create", label: "Backups" }],
      }),
    );
    await openAdvanced(user);
    await user.click(await screen.findByRole("button", { name: "Cancel queued" }));

    act(() => setLocale("zh-CN"));

    expect(
      screen.getByRole("dialog", {
        name: translate("zh-CN", "Cancel queued {label} Jobs?", {
          label: translate("zh-CN", "Backups"),
        }),
      }),
    ).toBeVisible();
  });

  it("relocalizes a concurrency control's lane name", async () => {
    const user = userEvent.setup();
    renderPanel(stubApi());
    await openAdvanced(user);
    await user.click(await screen.findByText("Speed"));
    await screen.findByLabelText("Concurrency for 3D file processing");

    act(() => setLocale("de"));

    expect(
      screen.getByLabelText(
        translate("de", "Concurrency for {lane}", {
          lane: translate("de", "work.lane.derive.native"),
        }),
      ),
    ).toBeVisible();
  });

  it("preserves a backup destination named like a catalog message", async () => {
    renderPanel(
      stubApi(aWorkOverview(), {
        jobs: vi.fn<BackgroundWorkApi["jobs"]>().mockResolvedValue([
          aJob({
            kind: "backups.create",
            state: "running",
            stage: "publishing",
            current_item: "Backups",
          }),
        ]),
      }),
    );
    await screen.findByText(/publishing.* · Backups/);

    act(() => setLocale("zh-CN"));

    expect(screen.getByText(/ · Backups$/)).toBeVisible();
  });

  it("shows the backup archive file count in background work", async () => {
    renderPanel(
      stubApi(aWorkOverview(), {
        jobs: vi.fn<BackgroundWorkApi["jobs"]>().mockResolvedValue([
          aJob({
            job_id: "backup-archive",
            kind: "backups.automatic",
            state: "running",
            stage: "archiving",
            processed: 4,
            total: 10,
          }),
        ]),
      }),
    );

    expect(await screen.findByText("archiving files · 4 / 10")).toBeVisible();
  });

  it("links a preview job to its model", async () => {
    renderPanel(
      stubApi(aWorkOverview(), {
        jobs: vi.fn<BackgroundWorkApi["jobs"]>().mockResolvedValue([
          aJob({
            job_id: "preview-model",
            label: "Model images",
            state: "running",
            model_id: 17,
          }),
        ]),
      }),
    );

    expect(await screen.findByRole("link", { name: "Open model" })).toHaveAttribute(
      "href",
      "/models/17",
    );
  });

  it("cancels the selected active job after confirmation", async () => {
    const user = userEvent.setup();
    const job = aJob({ job_id: "preview-2", label: "Model images", state: "running" });
    const api = stubApi(aWorkOverview(), {
      jobs: vi.fn<BackgroundWorkApi["jobs"]>().mockResolvedValue([job]),
    });
    renderPanel(api);

    await user.click(await screen.findByRole("button", { name: "Cancel job" }));
    expect(api.cancelJob).not.toHaveBeenCalled();
    await user.click(
      within(screen.getByRole("dialog")).getByRole("button", { name: "Cancel job" }),
    );
    await waitFor(() =>
      expect(api.cancelJob).toHaveBeenCalledWith(
        "preview-2",
        expect.objectContaining({ signal: expect.any(AbortSignal) }),
      ),
    );
  });

  it("leads to a model's preview status", async () => {
    renderPanel(stubApi());

    expect(
      await screen.findByRole("heading", { name: "What PrintStash prepares for your files" }),
    ).toBeVisible();
    expect(screen.getByRole("heading", { name: "Looking for one Model?" })).toBeVisible();
    expect(screen.getByText(/Open the model and look in Files/)).toBeVisible();
    expect(screen.getByRole("link", { name: "Browse models" })).toHaveAttribute(
      "href",
      "/?type=all",
    );
  });

  it("explains the preview path in Spanish", async () => {
    renderApp(<BackgroundWorkPanel api={stubApi()} meshApi={meshApi} />, { locale: "es" });

    expect(
      await screen.findByRole("heading", { name: "¿Buscas un Modelo concreto?" }),
    ).toBeVisible();
    expect(screen.getByRole("link", { name: "Explorar modelos" })).toHaveAttribute(
      "href",
      "/?type=all",
    );
  });

  it("explains when nothing is in progress", async () => {
    renderPanel(stubApi());

    expect(await screen.findByText("Nothing is running or waiting right now.")).toBeVisible();
  });

  it("shows advanced controls as a visible section, not a disclosure", async () => {
    renderPanel(stubApi());

    expect(await screen.findByText("Advanced controls")).toBeVisible();
    expect(screen.getByText("Advanced controls").closest("details")).toBeNull();
    expect(screen.queryByLabelText("Concurrency for 3D file processing")).not.toBeInTheDocument();
  });

  it("explains when no work has failed", async () => {
    renderPanel(stubApi());

    expect(await screen.findByText("No recent failures.")).toBeVisible();
  });

  it("shows running work before the technical controls", async () => {
    renderPanel(
      stubApi(busyOverview(), {
        jobs: vi
          .fn<BackgroundWorkApi["jobs"]>()
          .mockResolvedValue([
            aJob({ job_id: "active-preview", label: "Preparing model image", state: "running" }),
            aJob({ job_id: "waiting-scan", label: "Scanning library", state: "queued" }),
          ]),
      }),
    );

    expect(await screen.findByText("Preparing model image")).toBeVisible();
    expect(screen.getByText("Scanning library")).toBeVisible();
    expect(screen.getByRole("heading", { name: "In progress" })).toBeVisible();
  });

  it("flags a process that stopped heartbeating", async () => {
    const user = userEvent.setup();
    const overview = aWorkOverview();
    overview.executors = [{ ...overview.executors[0], stale: true }];

    renderPanel(stubApi(overview));

    expect(await screen.findByRole("alert")).toHaveTextContent("Workers not responding: 1.");
    await user.click(screen.getByRole("button", { name: "View workers" }));
    expect(screen.getByText("Not responding")).toBeVisible();
  });

  it("keeps worker controls in their own view", async () => {
    const user = userEvent.setup();
    renderPanel(stubApi());

    await openAdvanced(user);
    await user.click(await screen.findByRole("tab", { name: "Speed" }));

    expect(screen.getByLabelText("Concurrency for 3D file processing")).toHaveValue(1);
    expect(screen.getByText("host")).toBeVisible();
    expect(screen.getByText("Healthy")).toBeVisible();
    expect(screen.queryByRole("button", { name: "Create missing" })).not.toBeInTheDocument();
  });

  it("offers the mesh job count among the worker settings", async () => {
    const user = userEvent.setup();
    renderPanel(stubApi());

    await openAdvanced(user);
    await user.click(await screen.findByRole("tab", { name: "Speed" }));

    expect(await screen.findByRole("heading", { name: "3D files" })).toBeVisible();
    expect(await screen.findByLabelText("Models processed at once")).toHaveValue(3);
  });

  it("reports an overview it cannot load", async () => {
    renderPanel(
      stubApi(aWorkOverview(), {
        overview: vi.fn<BackgroundWorkApi["overview"]>().mockRejectedValue(new Error("offline")),
      }),
    );

    expect(await screen.findByRole("alert")).toBeVisible();
  });

  describe("lanes", () => {
    it("sets a lane's concurrency to the number typed", async () => {
      const user = userEvent.setup();
      const api = stubApi();
      renderPanel(api);
      await openAdvanced(user);
      await user.click(await screen.findByRole("tab", { name: "Speed" }));
      const input = screen.getByLabelText("Concurrency for 3D file processing");

      await user.clear(input);
      await user.type(input, "3");
      await user.click(screen.getByRole("button", { name: "Save" }));

      await waitFor(() =>
        expect(api.setLane).toHaveBeenCalledWith(
          "derive.native",
          3,
          expect.objectContaining({ signal: expect.any(AbortSignal) }),
        ),
      );
    });

    it("returns an overridden lane to its default", async () => {
      const user = userEvent.setup();
      const overview = aWorkOverview();
      overview.lanes = [{ ...overview.lanes[0], concurrency: 4, overridden: true }];
      const api = stubApi(overview);
      renderPanel(api);

      await openAdvanced(user);
      await user.click(await screen.findByRole("tab", { name: "Speed" }));
      await user.click(screen.getByRole("button", { name: "Reset" }));

      await waitFor(() =>
        expect(api.setLane).toHaveBeenCalledWith(
          "derive.native",
          null,
          expect.objectContaining({ signal: expect.any(AbortSignal) }),
        ),
      );
    });

    it.each([
      { label: "zero", value: "0" },
      { label: "more than 64", value: "65" },
      { label: "a fraction", value: "1.5" },
    ])("refuses $label", async ({ value }) => {
      const user = userEvent.setup();
      renderPanel(stubApi());
      await openAdvanced(user);
      await user.click(await screen.findByRole("tab", { name: "Speed" }));
      const input = screen.getByLabelText("Concurrency for 3D file processing");

      await user.clear(input);
      await user.type(input, value);

      expect(screen.getByRole("button", { name: "Save" })).toBeDisabled();
    });
  });

  describe("queues", () => {
    it("cancels a definition's queued Jobs only after confirmation", async () => {
      const user = userEvent.setup();
      const api = stubApi(busyOverview());
      renderPanel(api);

      await openAdvanced(user);
      await user.click(await screen.findByRole("button", { name: "Cancel queued" }));
      expect(api.cancelQueued).not.toHaveBeenCalled();
      const dialog = await screen.findByRole("dialog");
      await user.click(within(dialog).getByRole("button", { name: "Cancel queued" }));

      await waitFor(() =>
        expect(api.cancelQueued).toHaveBeenCalledWith(
          "derivatives.mesh",
          expect.objectContaining({ signal: expect.any(AbortSignal) }),
        ),
      );
    });

    it("offers no cancel for a definition with nothing queued", async () => {
      const user = userEvent.setup();
      renderPanel(stubApi());

      await openAdvanced(user);

      expect(screen.queryByRole("button", { name: "Cancel queued" })).not.toBeInTheDocument();
    });
  });

  describe("derivatives", () => {
    it("derives only what is missing without asking", async () => {
      const user = userEvent.setup();
      const api = stubApi();
      renderPanel(api);

      await openAdvanced(user);
      const row = (await screen.findAllByText("thumbnail"))[0].closest("li")!;
      await user.click(within(row).getByRole("button", { name: "Create missing" }));

      await waitFor(() =>
        expect(api.regenerate).toHaveBeenCalledWith(
          "thumbnail",
          "missing",
          expect.objectContaining({ signal: expect.any(AbortSignal) }),
        ),
      );
    });

    it("regenerates every Artifact only after confirmation", async () => {
      const user = userEvent.setup();
      const api = stubApi();
      renderPanel(api);

      await openAdvanced(user);
      const row = (await screen.findAllByText("thumbnail"))[0].closest("li")!;
      await user.click(within(row).getByRole("button", { name: "Create all again" }));
      expect(api.regenerate).not.toHaveBeenCalled();
      await user.click(
        within(await screen.findByRole("dialog")).getByRole("button", { name: "Create all again" }),
      );

      await waitFor(() =>
        expect(api.regenerate).toHaveBeenCalledWith(
          "thumbnail",
          "all",
          expect.objectContaining({ signal: expect.any(AbortSignal) }),
        ),
      );
    });
  });

  describe("failures", () => {
    it("explains why a Job failed", async () => {
      renderPanel(stubApi(busyOverview()));

      expect(
        await screen.findByText(
          "A file needed for the backup is missing. Check the storage and try again.",
        ),
      ).toBeVisible();
    });

    it("retries a failed Job", async () => {
      const user = userEvent.setup();
      const api = stubApi(busyOverview());
      renderPanel(api);

      await user.click(await screen.findByRole("button", { name: "Retry Mesh derivatives" }));

      await waitFor(() =>
        expect(api.retry).toHaveBeenCalledWith(
          "failed-1",
          expect.objectContaining({ signal: expect.any(AbortSignal) }),
        ),
      );
    });

    it("counts failed derivatives across the library", async () => {
      renderPanel(stubApi(busyOverview()));

      expect(await screen.findByText(/could not be made in the whole library: 3/)).toBeVisible();
    });
  });

  describe("freshness", () => {
    it("refreshes administrator maintenance independently", async () => {
      const api = stubApi();
      renderPanel(api);
      await screen.findByRole("heading", { name: "What PrintStash prepares for your files" });
      await waitFor(() => expect(socket.onmessage).not.toBeNull());

      socket.onmessage?.({
        data: JSON.stringify({
          type: "job",
          job_id: "j",
          kind: "derivatives.mesh",
          state: "completed",
          task_visible: false,
        }),
      });

      await waitFor(() => expect(api.overview).toHaveBeenCalledTimes(2));
    });

    it("stops listening when it leaves the page", async () => {
      const api = stubApi();
      const { unmount } = renderPanel(api);
      await screen.findByRole("heading", { name: "What PrintStash prepares for your files" });
      await waitFor(() => expect(socket.onmessage).not.toBeNull());

      unmount();
      const reads = vi.mocked(api.overview).mock.calls.length;
      socket.onmessage?.({
        data: JSON.stringify({
          type: "job",
          job_id: "j",
          kind: "derivatives.mesh",
          state: "completed",
          task_visible: false,
        }),
      });
      await Promise.resolve();

      expect(api.overview).toHaveBeenCalledTimes(reads);
    });
  });
});

describe("derivative controls", () => {
  it("saves one group's server-confirmed value", async () => {
    const user = userEvent.setup();
    const overview = aWorkOverview();
    const saved = {
      ...overview,
      definitions: overview.definitions.map((definition) => ({
        ...definition,
        enabled: false,
        overridden: true,
      })),
    };
    const overviewReader = vi
      .fn<BackgroundWorkApi["overview"]>()
      .mockResolvedValueOnce(overview)
      .mockResolvedValue(saved);
    const api = stubApi(overview, { overview: overviewReader });
    renderPanel(api);
    await user.click(
      await screen.findByRole("switch", {
        name: "3D files",
        checked: true,
      }),
    );
    await waitFor(() =>
      expect(api.setPolicy).toHaveBeenCalledWith(
        { derivatives_mesh_enabled: false },
        expect.objectContaining({ signal: expect.any(AbortSignal) }),
      ),
    );
    await waitFor(() =>
      expect(
        screen.getByRole("switch", {
          name: "3D files",
          checked: false,
        }),
      ).toBeVisible(),
    );
    expect(screen.getByRole("button", { name: "Use the server's default" })).toBeVisible();
    await user.click(screen.getByRole("button", { name: "Use the server's default" }));
    await waitFor(() =>
      expect(api.setPolicy).toHaveBeenCalledWith(
        { derivatives_mesh_enabled: null },
        expect.objectContaining({ signal: expect.any(AbortSignal) }),
      ),
    );
  });

  it("offers one switch for all the work that shares a setting", async () => {
    const overview = aWorkOverview();
    const [mesh] = overview.definitions;
    renderPanel(
      stubApi({
        ...overview,
        definitions: [mesh, { ...mesh, name: "derivatives.viewer_mesh" }],
      }),
    );

    expect(await screen.findAllByRole("switch")).toHaveLength(1);
    expect(screen.getByRole("switch", { name: "3D files" })).toHaveAccessibleDescription(
      /the 3D view of STL, 3MF, STEP/,
    );
  });

  it("turns everything off with a single request", async () => {
    const user = userEvent.setup();
    const overview = aWorkOverview();
    const [mesh] = overview.definitions;
    const api = stubApi({
      ...overview,
      definitions: [mesh, { ...mesh, name: "derivatives.gcode" }],
    });
    renderPanel(api);

    await user.click(await screen.findByRole("button", { name: "Turn all off" }));

    await waitFor(() =>
      expect(api.setPolicy).toHaveBeenCalledExactlyOnceWith(
        { derivatives_mesh_enabled: false, derivatives_gcode_enabled: false },
        expect.objectContaining({ signal: expect.any(AbortSignal) }),
      ),
    );
  });

  it("controls multi-angle previews apart from mesh covers", async () => {
    const user = userEvent.setup();
    const overview = aWorkOverview();
    const [mesh] = overview.definitions;
    const withPreviews = {
      ...overview,
      definitions: [
        mesh,
        {
          ...mesh,
          name: "derivatives.previews" as const,
          label: "Multi-angle previews",
          derivative_kinds: ["previews" as const],
        },
      ],
    };
    const api = stubApi(withPreviews);
    renderPanel(api);
    await user.click(
      await screen.findByRole("switch", {
        name: "Extra angles on Model cards",
        checked: true,
      }),
    );
    await waitFor(() =>
      expect(api.setPolicy).toHaveBeenCalledWith(
        { derivatives_previews_enabled: false },
        expect.objectContaining({ signal: expect.any(AbortSignal) }),
      ),
    );
    expect(
      screen.getByRole("switch", {
        name: "3D files",
        checked: true,
      }),
    ).toBeEnabled();
  });

  it("restores the server value after a failed save", async () => {
    const user = userEvent.setup();
    const api = stubApi(aWorkOverview(), {
      setPolicy: vi
        .fn<BackgroundWorkApi["setPolicy"]>()
        .mockRejectedValue(new Error("save rejected")),
    });
    renderPanel(api);
    await user.click(
      await screen.findByRole("switch", {
        name: "3D files",
        checked: true,
      }),
    );
    await waitFor(() => expect(api.setPolicy).toHaveBeenCalled());
    await waitFor(() =>
      expect(
        screen.getByRole("switch", {
          name: "3D files",
          checked: true,
        }),
      ).toBeVisible(),
    );
    expect(api.overview).toHaveBeenCalledTimes(1);
  });

  it("refreshes on a policy notice", async () => {
    const api = stubApi();
    renderPanel(api);
    await screen.findByRole("switch", {
      name: "3D files",
      checked: true,
    });
    await waitFor(() => expect(socket.onmessage).not.toBeNull());
    const calls = vi.mocked(api.overview).mock.calls.length;
    socket.onmessage?.({ data: JSON.stringify({ type: "derivative_policy" }) });
    await waitFor(() => expect(api.overview).toHaveBeenCalledTimes(calls + 1));
  });
});

describe("work query ownership", () => {
  it("shares work snapshots between mounted panels", async () => {
    const api = stubApi();
    renderApp(
      <>
        <BackgroundWorkPanel api={api} meshApi={meshApi} />
        <BackgroundWorkPanel api={api} meshApi={meshApi} />
      </>,
    );
    expect(
      await screen.findAllByRole("heading", { name: "What PrintStash prepares for your files" }),
    ).toHaveLength(2);
    expect(api.overview).toHaveBeenCalledTimes(1);
    expect(api.jobs).toHaveBeenCalledTimes(1);
  });

  it("coalesces work notices during pending reads", async () => {
    let deliver: (value: WorkOverview) => void = () => {};
    const api = stubApi(aWorkOverview(), {
      overview: vi.fn<BackgroundWorkApi["overview"]>().mockImplementationOnce(
        () =>
          new Promise((resolve) => {
            deliver = resolve;
          }),
      ),
    });
    renderPanel(api);
    await waitFor(() => expect(socket.onmessage).not.toBeNull());
    act(() => {
      for (const type of ["resync", "job", "derivative_policy"])
        socket.onmessage?.({
          data: JSON.stringify({ type, job_id: "changed", state: "completed" }),
        });
    });
    expect(api.overview).toHaveBeenCalledTimes(1);
    act(() => deliver(aWorkOverview()));
    expect(
      await screen.findByRole("heading", { name: "What PrintStash prepares for your files" }),
    ).toBeVisible();
  });

  it("shows overview when Jobs reading fails", async () => {
    const api = stubApi(aWorkOverview(), {
      jobs: vi.fn<BackgroundWorkApi["jobs"]>().mockRejectedValue(new Error("jobs offline")),
    });
    renderPanel(api);
    expect(
      await screen.findByRole("heading", { name: "What PrintStash prepares for your files" }),
    ).toBeVisible();
    expect(screen.getByRole("alert")).toBeVisible();
  });

  it("shows active Jobs when overview reading fails", async () => {
    const api = stubApi(aWorkOverview(), {
      overview: vi
        .fn<BackgroundWorkApi["overview"]>()
        .mockRejectedValue(new Error("overview offline")),
      jobs: vi
        .fn<BackgroundWorkApi["jobs"]>()
        .mockResolvedValue([aJob({ label: "Live work", state: "running" })]),
    });
    renderPanel(api);
    expect(await screen.findByText("Live work")).toBeVisible();
    expect(screen.getByRole("alert")).toBeVisible();
  });

  it("preserves lane drafts on background refresh", async () => {
    const user = userEvent.setup();
    const api = stubApi();
    renderPanel(api);
    await openAdvanced(user);
    await user.click(await screen.findByRole("tab", { name: "Speed" }));
    const input = screen.getByLabelText("Concurrency for 3D file processing");
    await user.clear(input);
    await user.type(input, "7");
    const updated = aWorkOverview();
    updated.lanes = updated.lanes.map((lane) => ({ ...lane, concurrency: 4 }));
    vi.mocked(api.overview).mockResolvedValue(updated);
    await user.click(screen.getByRole("button", { name: "Refresh" }));
    await waitFor(() => expect(api.overview).toHaveBeenCalledTimes(2));
    expect(screen.getByLabelText("Concurrency for 3D file processing")).toHaveValue(7);
  });

  it("retires work presentation on account scope change", async () => {
    let deliver: (value: WorkOverview) => void = () => {};
    const overview = busyOverview();
    const api = stubApi(overview, {
      overview: vi
        .fn<BackgroundWorkApi["overview"]>()
        .mockResolvedValueOnce(overview)
        .mockImplementation(
          () =>
            new Promise((resolve) => {
              deliver = resolve;
            }),
        ),
    });
    renderPanel(api);
    expect(await screen.findByText(/could not be made in the whole library: 3/)).toBeVisible();
    act(() => retirePrivateSessionScope());
    expect(screen.queryByText(/could not be made in the whole library: 3/)).not.toBeInTheDocument();
    act(() => deliver(aWorkOverview()));
  });
});

describe("work lifetime", () => {
  it("aborts work reads when the last panel leaves", async () => {
    let signal: AbortSignal | undefined;
    const api = stubApi(aWorkOverview(), {
      overview: vi.fn<BackgroundWorkApi["overview"]>().mockImplementation((options) => {
        signal = options?.signal;
        return new Promise(() => {});
      }),
    });
    const view = renderPanel(api);
    await waitFor(() => expect(api.overview).toHaveBeenCalledTimes(1));
    view.unmount();
    expect(signal?.aborted).toBe(true);
  });

  it("suppresses a late work acknowledgement after retirement", async () => {
    const user = userEvent.setup();
    let deliver: (overview: WorkOverview) => void = () => {};
    const api = stubApi(aWorkOverview(), {
      overview: vi
        .fn<BackgroundWorkApi["overview"]>()
        .mockResolvedValueOnce(aWorkOverview())
        .mockImplementation(() => new Promise(() => {})),
      setLane: vi.fn<BackgroundWorkApi["setLane"]>().mockImplementation(
        () =>
          new Promise((resolve) => {
            deliver = resolve;
          }),
      ),
    });
    renderPanel(api);
    await openAdvanced(user);
    await user.click(screen.getByRole("tab", { name: "Speed" }));
    const input = screen.getByLabelText("Concurrency for 3D file processing");
    await user.clear(input);
    await user.type(input, "3");
    await user.click(screen.getByRole("button", { name: "Save" }));
    act(() => retirePrivateSessionScope());
    await act(async () => {
      deliver(busyOverview());
    });
    expect(screen.queryByText(/could not be made in the whole library: 3/)).not.toBeInTheDocument();
    expect(screen.queryByText("Lane 3D file processing updated")).not.toBeInTheDocument();
  });

  it("aborts work mutation when its view leaves", async () => {
    const user = userEvent.setup();
    let signal: AbortSignal | undefined;
    let deliver: (overview: WorkOverview) => void = () => {};
    const api = stubApi(aWorkOverview(), {
      setLane: vi
        .fn<BackgroundWorkApi["setLane"]>()
        .mockImplementation((_lane, _value, options) => {
          signal = options?.signal;
          return new Promise((resolve) => {
            deliver = resolve;
          });
        }),
    });
    const view = renderPanel(api);
    await openAdvanced(user);
    await user.click(screen.getByRole("tab", { name: "Speed" }));
    const input = screen.getByLabelText("Concurrency for 3D file processing");
    await user.clear(input);
    await user.type(input, "3");
    await user.click(screen.getByRole("button", { name: "Save" }));
    view.unmount();
    expect(signal?.aborted).toBe(true);
    await act(async () => {
      deliver(aWorkOverview());
    });
    expect(screen.queryByText("Lane 3D file processing updated")).not.toBeInTheDocument();
  });

  it("keeps work data after denied writes", async () => {
    const user = userEvent.setup();
    const api = stubApi(busyOverview(), {
      retry: vi
        .fn<BackgroundWorkApi["retry"]>()
        .mockRejectedValue(new ApiError(403, "forbidden", "forbidden")),
    });
    renderPanel(api);
    await user.click(await screen.findByRole("button", { name: "Retry Mesh derivatives" }));
    await waitFor(() => expect(api.retry).toHaveBeenCalledTimes(1));
    expect(screen.getByText(/could not be made in the whole library: 3/)).toBeVisible();
  });
});

describe("work drafts", () => {
  it("clears acknowledged lane drafts after saving", async () => {
    const user = userEvent.setup();
    const saved = aWorkOverview();
    saved.lanes = saved.lanes.map((lane) => ({ ...lane, concurrency: 3 }));
    const api = stubApi(aWorkOverview(), {
      setLane: vi.fn<BackgroundWorkApi["setLane"]>().mockImplementation(async () => {
        vi.mocked(api.overview).mockResolvedValue(saved);
        return saved;
      }),
    });
    renderPanel(api);
    await openAdvanced(user);
    await user.click(screen.getByRole("tab", { name: "Speed" }));
    const input = screen.getByLabelText("Concurrency for 3D file processing");
    await user.clear(input);
    await user.type(input, "3");
    await user.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(screen.getByRole("button", { name: "Save" })).toBeDisabled());
    const later = aWorkOverview();
    later.lanes = later.lanes.map((lane) => ({ ...lane, concurrency: 4 }));
    vi.mocked(api.overview).mockResolvedValue(later);
    await user.click(screen.getByRole("button", { name: "Refresh" }));
    await waitFor(() =>
      expect(screen.getByLabelText("Concurrency for 3D file processing")).toHaveValue(4),
    );
  });

  it("preserves a changed draft while saving", async () => {
    const user = userEvent.setup();
    let deliver: (overview: WorkOverview) => void = () => {};
    const saved = aWorkOverview();
    saved.lanes = saved.lanes.map((lane) => ({ ...lane, concurrency: 3 }));
    const api = stubApi(aWorkOverview(), {
      setLane: vi.fn<BackgroundWorkApi["setLane"]>().mockImplementation(
        () =>
          new Promise((resolve) => {
            deliver = resolve;
          }),
      ),
    });
    renderPanel(api);
    await openAdvanced(user);
    await user.click(screen.getByRole("tab", { name: "Speed" }));
    const input = screen.getByLabelText("Concurrency for 3D file processing");
    await user.clear(input);
    await user.type(input, "3");
    await user.click(screen.getByRole("button", { name: "Save" }));
    await user.clear(input);
    await user.type(input, "7");
    vi.mocked(api.overview).mockResolvedValue(saved);
    await act(async () => {
      deliver(saved);
    });
    await waitFor(() => expect(screen.getByRole("button", { name: "Save" })).toBeEnabled());
    expect(screen.getByLabelText("Concurrency for 3D file processing")).toHaveValue(7);
  });

  it.each(["anonymous", "member"])("does not read administrator work for %s", async (role) => {
    const api = stubApi();
    renderApp(<BackgroundWorkPanel api={api} meshApi={meshApi} />, {
      auth: role === "member" ? memberSession() : adminSession({ user: null }),
    });
    await act(async () => {});
    expect(api.overview).not.toHaveBeenCalled();
    expect(api.jobs).not.toHaveBeenCalled();
    expect(
      screen.queryByRole("heading", { name: "What PrintStash prepares for your files" }),
    ).not.toBeInTheDocument();
  });

  it("polls work only in a visible active view", async () => {
    vi.useFakeTimers();
    focusManager.setFocused(true);
    const api = stubApi();
    const view = renderPanel(api);
    try {
      await act(async () => {
        await vi.advanceTimersByTimeAsync(100);
      });
      expect(api.overview).toHaveBeenCalledTimes(1);
      await act(async () => {
        await vi.advanceTimersByTimeAsync(10_000);
      });
      expect(api.overview).toHaveBeenCalledTimes(2);
      focusManager.setFocused(false);
      await act(async () => {
        await vi.advanceTimersByTimeAsync(20_000);
      });
      expect(api.overview).toHaveBeenCalledTimes(2);
      focusManager.setFocused(true);
      await act(async () => {
        await vi.advanceTimersByTimeAsync(100);
      });
      expect(api.overview).toHaveBeenCalledTimes(3);
      view.unmount();
      await act(async () => {
        await vi.advanceTimersByTimeAsync(20_000);
      });
      expect(api.overview).toHaveBeenCalledTimes(3);
    } finally {
      view.unmount();
      focusManager.setFocused(undefined);
      vi.useRealTimers();
    }
  });
});

describe("work recovery authority", () => {
  it.each([
    { source: "overview" as const, status: 403 },
    { source: "overview" as const, status: 404 },
    { source: "jobs" as const, status: 403 },
    { source: "jobs" as const, status: 404 },
  ])(
    "hides cached administrator work after $source returns $status",
    async ({ source, status }) => {
      const user = userEvent.setup();
      const api = stubApi(aWorkOverview(), {
        jobs: vi
          .fn<BackgroundWorkApi["jobs"]>()
          .mockResolvedValue([aJob({ label: "Private admin job", state: "running" })]),
      });
      renderPanel(api);
      expect(await screen.findByText("Private admin job")).toBeVisible();
      vi.mocked(api[source]).mockRejectedValue(new ApiError(status, "forbidden", "forbidden"));

      await user.click(screen.getByRole("button", { name: "Refresh" }));

      expect(await screen.findByRole("alert")).toBeVisible();
      expect(screen.queryByText("Private admin job")).not.toBeInTheDocument();
      expect(
        screen.queryByRole("heading", { name: "What PrintStash prepares for your files" }),
      ).not.toBeInTheDocument();
    },
  );

  it.each(["overview", "jobs"] as const)(
    "retains cached work after transient %s failure",
    async (source) => {
      const user = userEvent.setup();
      const api = stubApi(aWorkOverview(), {
        jobs: vi
          .fn<BackgroundWorkApi["jobs"]>()
          .mockResolvedValue([aJob({ label: "Private admin job", state: "running" })]),
      });
      renderPanel(api);
      expect(await screen.findByText("Private admin job")).toBeVisible();
      vi.mocked(api[source]).mockRejectedValue(new ApiError(503, "offline", "offline"));

      await user.click(screen.getByRole("button", { name: "Refresh" }));

      expect(await screen.findByRole("alert")).toBeVisible();
      expect(screen.getByText("Private admin job")).toBeVisible();
      expect(
        screen.getByRole("heading", { name: "What PrintStash prepares for your files" }),
      ).toBeVisible();
    },
  );

  it("distinguishes unavailable Jobs from an empty queue", async () => {
    const api = stubApi(aWorkOverview(), {
      jobs: vi
        .fn<BackgroundWorkApi["jobs"]>()
        .mockRejectedValue(new ApiError(503, "offline", "offline")),
    });

    renderPanel(api);

    expect(
      await screen.findByRole("heading", { name: "What PrintStash prepares for your files" }),
    ).toBeVisible();
    expect(await screen.findByText("Could not load this list.")).toBeVisible();
    expect(screen.queryByText("Nothing is running or waiting right now.")).not.toBeInTheDocument();
  });

  it("distinguishes pending Jobs from an empty queue", async () => {
    const api = stubApi(aWorkOverview(), {
      jobs: vi.fn<BackgroundWorkApi["jobs"]>().mockImplementation(() => new Promise(() => {})),
    });

    renderPanel(api);

    expect(
      await screen.findByRole("heading", { name: "What PrintStash prepares for your files" }),
    ).toBeVisible();
    expect(screen.getByText("Loading…")).toBeVisible();
    expect(screen.queryByText("Nothing is running or waiting right now.")).not.toBeInTheDocument();
  });
});

describe("work authority recovery", () => {
  it("hides a private work confirmation after read denial", async () => {
    const user = userEvent.setup();
    const api = stubApi(aWorkOverview(), {
      jobs: vi
        .fn<BackgroundWorkApi["jobs"]>()
        .mockResolvedValue([aJob({ label: "Private admin job", state: "running" })]),
    });
    renderPanel(api);
    await screen.findByText("Private admin job");
    await user.click(screen.getByRole("button", { name: "Cancel job" }));
    expect(await screen.findByRole("dialog")).toBeVisible();
    vi.mocked(api.overview).mockRejectedValue(new ApiError(403, "forbidden", "forbidden"));

    await user.click(screen.getByRole("button", { name: "Refresh" }));

    await screen.findByRole("alert");
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    expect(screen.queryByText("Cancel Private admin job?")).not.toBeInTheDocument();
  });

  it("restores work after both administrative readers recover", async () => {
    const user = userEvent.setup();
    const api = stubApi(aWorkOverview(), {
      jobs: vi
        .fn<BackgroundWorkApi["jobs"]>()
        .mockResolvedValue([aJob({ label: "Current admin job", state: "running" })]),
      overview: vi
        .fn<BackgroundWorkApi["overview"]>()
        .mockRejectedValue(new ApiError(403, "forbidden", "forbidden")),
    });
    renderPanel(api);
    await screen.findByRole("alert");
    vi.mocked(api.overview).mockResolvedValue(aWorkOverview());

    await user.click(screen.getByRole("button", { name: "Refresh" }));

    expect(await screen.findByText("Current admin job")).toBeVisible();
    expect(
      screen.getByRole("heading", { name: "What PrintStash prepares for your files" }),
    ).toBeVisible();
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  });
});
