/** Upload progress belongs to the task and follows the language in which it is read. */
import { waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import type { ArtifactUploadCreate, ArtifactUploadStatus } from "@/lib/api/artifact-uploads";
import { isTaskUploadRunning, pauseArtifactUpload } from "@/lib/upload-activity";
import { setLocale, translate, type MessageKey } from "@/lib/locale";
import { cancelModelUpload, runBulkModelUpload, runModelUpload } from "@/lib/model-upload-workflow";
import {
  createTask,
  listTasks,
  resetTasksForNewSetup,
  setJobSource,
  subscribeTasks,
  taskDetail,
  type TaskItem,
} from "@/lib/task-center";
import { clearLogin, storeLogin } from "@/lib/auth-store";
import { queryClient, queryKeys } from "@/lib/query-client";
import { aJob, aModel } from "@/test-support/factories";
import type { IngestJobResult } from "@/types";
import { json, renderApp, type RouteAnswer } from "@/test-support/render";
import { UploadServer } from "@/test-support/upload-server";

const path = "/api/v1/artifact-uploads";
const now = "2026-01-01T00:00:00Z";
const session: ArtifactUploadStatus = {
  id: "language-parity-upload",
  purpose: "gcode",
  target_role: "new_model",
  target_id: null,
  filename: "Backups.gcode",
  media_type: "application/octet-stream",
  size_bytes: 3,
  state: "uploading",
  mode: "api_chunks",
  received_bytes: 0,
  verified_size: null,
  verified_sha256: null,
  job_id: null,
  retryable: false,
  error_code: null,
  created_at: now,
  updated_at: now,
  expires_at: now,
  parts: [],
};

const plan = {
  session_id: session.id,
  mode: "api_chunks",
  chunk_size: 64,
  max_parallel: 1,
  upload_path: `${path}/${session.id}/chunks/{index}`,
  uploaded_parts: [],
  expires_at: now,
};

function startUpload(readPlan: RouteAnswer, finalState: "completed" | "ingesting" = "ingesting") {
  renderApp(<p>Upload</p>, {
    routes: {
      [`POST ${path}`]: json(session),
      [`GET ${path}/${session.id}/plan`]: readPlan,
      [`PUT ${path}/${session.id}/chunks/0`]: json({ session }),
      [`POST ${path}/${session.id}/finalize`]: json({
        ...session,
        state: finalState,
        job_id: "localized-upload-job",
      }),
    },
  });
  setJobSource(async () => [
    aJob({ job_id: "localized-upload-job", kind: "ingestion.artifact_upload", state: "completed" }),
  ]);
  const taskId = createTask({ title: "Test upload" });
  return runModelUpload(
    {
      taskId,
      mesh: null,
      gcode: new File(["G28"], session.filename),
      name: "Backups",
      collection: "",
      tagsForUpload: [],
      libraryId: "",
    },
    async () => {},
  );
}

afterEach(() => {
  setLocale("en");
  resetTasksForNewSetup();
  setJobSource(async () => []);
  vi.unstubAllGlobals();
});

describe("model upload task details", () => {
  it.each([
    { finalState: "ingesting", phase: "Processing upload" },
    { finalState: "completed", phase: "Upload processed" },
  ] as const)(
    "relocalizes recorded upload stages when finalization returns $finalState",
    async ({ finalState, phase }) => {
      const snapshots = new Map<string, TaskItem>();
      const stop = subscribeTasks(() => {
        const current = listTasks()[0];
        if (current?.detail && !snapshots.has(current.detail))
          snapshots.set(current.detail, current);
      });
      try {
        await startUpload(json(plan), finalState);
      } finally {
        stop();
      }

      setLocale("de");

      const stages = [
        "Hashing file",
        "Transferring file",
        "Verifying upload",
        phase,
      ] satisfies MessageKey[];
      const displayedStages = new Map(
        [...snapshots].map(([stage, snapshot]) => [stage, taskDetail(snapshot)]),
      );
      expect(stages.map((stage) => displayedStages.get(stage))).toEqual(
        stages.map((stage) => translate("de", stage)),
      );
      expect(taskDetail(listTasks()[0])).toBe(translate("de", "Upload processed"));
    },
  );

  it("relocalizes the transition from a processed mesh to its G-code", async () => {
    const meshSession = {
      ...session,
      id: "language-parity-mesh",
      purpose: "model",
      filename: "Backups.stl",
    } satisfies ArtifactUploadStatus;
    const meshPlan = { ...plan, session_id: meshSession.id };
    const readModel = Promise.withResolvers<Response>();
    renderApp(<p>Upload</p>, {
      routes: {
        [`POST ${path}`]: (_url, init) =>
          json(String(init?.body).includes(meshSession.filename) ? meshSession : session),
        [`GET ${path}/${meshSession.id}/plan`]: json(meshPlan),
        [`PUT ${path}/${meshSession.id}/chunks/0`]: json({ session: meshSession }),
        [`POST ${path}/${meshSession.id}/finalize`]: json({
          ...meshSession,
          state: "ingesting",
          job_id: "localized-mesh-job",
        }),
        "GET /api/v1/models/1": () => readModel.promise,
        [`GET ${path}/${session.id}/plan`]: json(plan),
        [`PUT ${path}/${session.id}/chunks/0`]: json({ session }),
        [`POST ${path}/${session.id}/finalize`]: json({
          ...session,
          state: "ingesting",
          job_id: "localized-gcode-job",
        }),
      },
    });
    setJobSource(async (ids) =>
      ids.map((job_id) => aJob({ job_id, kind: "ingestion.artifact_upload", state: "completed" })),
    );
    const run = runModelUpload(
      {
        taskId: createTask({ title: "Test upload" }),
        mesh: new File(["STL"], meshSession.filename),
        gcode: new File(["G28"], session.filename),
        name: "Backups",
        collection: "",
        tagsForUpload: [],
        libraryId: "",
      },
      async () => {},
    );

    try {
      const phase = "Mesh processed; linking G-code";
      await waitFor(() => expect(taskDetail(listTasks()[0])).toBe(phase));

      setLocale("es");

      expect(taskDetail(listTasks()[0])).toBe(translate("es", phase));
    } finally {
      readModel.resolve(json(aModel({ id: 1 })));
      await run;
    }
  });

  it("relocalizes a paused upload without resuming it", async () => {
    const readPlan = Promise.withResolvers<Response>();
    const upload = startUpload(() => readPlan.promise);
    await waitFor(() => expect(listTasks()[0].uploadSessionId).toBe(session.id));
    expect(pauseArtifactUpload(session.id)).toBe(true);
    readPlan.resolve(json(plan));
    await upload;

    setLocale("zh-CN");

    expect(taskDetail(listTasks()[0])).toBe(translate("zh-CN", "Paused"));
    expect(listTasks()[0].uploadPaused).toBe(true);
  });
});

describe("model upload and the library", () => {
  it("refreshes the Library tree by itself when ingestion finishes", async () => {
    queryClient.setQueryData(queryKeys.outliner, []);

    await startUpload(json(plan));

    expect(queryClient.getQueryData(queryKeys.outliner)).toBeUndefined();
  });
});

describe("model upload without a connection", () => {
  const target = { collection: "", tagsForUpload: [], libraryId: "" } as const;
  const stl = (name: string) => new File([`solid ${name}`], `${name}.stl`);
  const reconnect = () => window.dispatchEvent(new Event("online"));
  const waitingTask = () => listTasks().find((task) => task.uploadWaiting);

  function connect(server: UploadServer) {
    storeLogin("", { id: 1, username: "maker", email: null, is_superuser: true });
    const files: typeof fetch = async (input, init) =>
      String(input).includes("/api/v1/models/")
        ? Response.json(aModel({ id: 1 }))
        : server.fetch(input, init);
    vi.stubGlobal("fetch", files);
    setJobSource(async () =>
      [...server.sessions.values()].flatMap((upload) =>
        upload.job_id === null
          ? []
          : [
              aJob({
                job_id: upload.job_id,
                kind: "ingestion.artifact_upload",
                state: "completed",
              }),
            ],
      ),
    );
  }

  const upload = (name = "bracket") => {
    const taskId = createTask({ title: `Upload ${name}` });
    const done = runModelUpload(
      { taskId, mesh: stl(name), gcode: null, name, ...target, tagsForUpload: [] },
      async () => {},
    );
    return { taskId, done };
  };

  const bulk = (names: string[]) =>
    runBulkModelUpload(
      {
        files: names.map((name) => ({ file: stl(name), relPath: "" })),
        ...target,
        tagsForUpload: [],
      },
      async () => {},
    );

  it("pauses a bulk queue for the connection instead of failing its files", async () => {
    const server = new UploadServer(64).lose("chunk", "request", { at: 2, refusals: 1_000 });
    connect(server);
    const names = Array.from({ length: 12 }, (_, index) => `part-${index}`);
    const queue = bulk(names);
    await waitFor(() => expect(waitingTask()?.title).toBe("Upload part-1.stl"));

    const rest = listTasks().filter((task) => /part-([2-9]|1[01])\.stl/.test(task.title));
    expect(rest.map((task) => [task.status, task.detail])).toEqual(
      rest.map(() => ["pending", "Queued"]),
    );
    expect(rest).toHaveLength(10);
    expect(server.sessions.size).toBe(2);
    server.restore();
    reconnect();
    await queue;

    expect(server.models).toEqual(names.map((name) => `${name}.stl`));
    expect(listTasks().map((task) => task.status)).toEqual(names.map(() => "completed"));
    expect(waitingTask()).toBeUndefined();
  });

  it("explains the wait on the task until the transfer continues", async () => {
    const server = new UploadServer(64).lose("create", "answer", { refusals: 1_000 });
    connect(server);
    const { done } = upload();
    await waitFor(() => expect(waitingTask()).toBeDefined());

    setLocale("es");
    expect(taskDetail(listTasks()[0])).toBe(translate("es", "uploads.waitingForConnection"));
    server.restore();
    reconnect();
    await done;

    expect(listTasks()[0]).toMatchObject({ status: "completed", uploadWaiting: false });
    expect(server.models).toEqual(["bracket.stl"]);
  });

  it("cancels a waiting upload before the server can be told", async () => {
    const server = new UploadServer(64).lose("chunk", "request", { refusals: 1_000 });
    connect(server);
    const { taskId, done } = upload();
    await waitFor(() => expect(waitingTask()?.uploadSessionId).toBe("upload-1"));

    const cancelled = cancelModelUpload(listTasks()[0]);
    await done;
    await waitFor(() =>
      expect(listTasks()[0]).toMatchObject({
        status: "failed",
        detail: "Upload cancelled",
        retryable: false,
        uploadSessionId: undefined,
      }),
    );
    expect(isTaskUploadRunning(taskId)).toBe(false);
    server.restore();
    reconnect();
    await cancelled;

    expect(server.sessions.get("upload-1")?.state).toBe("aborted");
    expect(server.models).toEqual([]);
    expect(listTasks()[0].detail).toBe("Upload cancelled");
  });

  it("cancels an upload that never reached the server", async () => {
    const server = new UploadServer(64).lose("create", "request", { refusals: 1_000 });
    connect(server);
    const { done } = upload();
    await waitFor(() => expect(waitingTask()).toBeDefined());

    await cancelModelUpload(listTasks()[0]);
    await done;

    expect(listTasks()[0]).toMatchObject({ status: "failed", detail: "Upload cancelled" });
    expect(server.count("abort")).toBe(0);
  });

  it("follows the import when the cancelled upload had already been accepted", async () => {
    const server = new UploadServer(64).lose("finalize", "answer", { refusals: 1_000 });
    connect(server);
    const { done } = upload();
    await waitFor(() => expect(waitingTask()).toBeDefined());

    const cancelled = cancelModelUpload(listTasks()[0]);
    await waitFor(() => expect(listTasks()[0].detail).toBe("Upload cancelled"));
    server.restore();
    reconnect();
    await Promise.all([cancelled, done]);

    expect(listTasks()[0]).toMatchObject({ status: "running", jobIds: ["job-upload-1"] });
  });

  it("skips a queued file cancelled while the queue waits", async () => {
    const server = new UploadServer(64).lose("create", "request", { refusals: 1_000 });
    connect(server);
    const queue = bulk(["first", "second", "third"]);
    await waitFor(() => expect(waitingTask()).toBeDefined());
    const second = listTasks().find((task) => task.title === "Upload second.stl");
    if (!second) throw new Error("Missing queued upload");

    await cancelModelUpload(second);
    server.restore();
    reconnect();
    await queue;

    expect(server.models).toEqual(["first.stl", "third.stl"]);
    expect(listTasks().find((task) => task.id === second.id)?.detail).toBe("Upload cancelled");
  });

  it("stops the whole queue when the user signs out during the wait", async () => {
    const server = new UploadServer(64).lose("create", "request", { refusals: 1_000 });
    connect(server);
    const queue = bulk(["first", "second"]);
    await waitFor(() => expect(waitingTask()).toBeDefined());
    const sent = server.steps.length;

    clearLogin();
    server.restore();
    reconnect();
    await queue;

    expect(server.steps).toHaveLength(sent);
    expect(server.models).toEqual([]);
  });

  it("offers a new upload once the interrupted one expired", async () => {
    const server = new UploadServer(64).answerOnce(
      "plan",
      410,
      JSON.stringify({ detail: "artifact_upload_expired" }),
    );
    connect(server);

    await upload().done;

    expect(taskDetail(listTasks()[0])).toBe("This upload expired. Start it again.");
    expect(listTasks()[0]).toMatchObject({
      status: "failed",
      retryable: false,
      uploadSessionId: undefined,
    });
  });

  it("keeps the G-code of an upload whose connection drops after the mesh", async () => {
    const server = new UploadServer(64);
    connect(server);
    const online = globalThis.fetch;
    let lostReads = 0;
    vi.stubGlobal("fetch", (async (input, init) => {
      if (String(input).includes("/api/v1/models/") && lostReads === 0) {
        lostReads += 1;
        throw new TypeError("Failed to fetch");
      }
      return online(input, init);
    }) satisfies typeof fetch);
    const done = runModelUpload(
      {
        taskId: createTask({ title: "Upload pair", expectedJobCount: 2 }),
        mesh: stl("pair"),
        gcode: new File(["G28"], "pair.gcode"),
        name: "pair",
        ...target,
        tagsForUpload: [],
      },
      async () => {},
    );
    await waitFor(() => expect(waitingTask()).toBeDefined());

    reconnect();
    await done;

    expect(server.models).toEqual(["pair.stl", "pair.gcode"]);
    expect(listTasks()[0].status).toBe("completed");
  });
});

describe("model upload of bytes a Model already holds", () => {
  const target = { name: "pair", collection: "", tagsForUpload: [], libraryId: "" } as const;
  const mesh = new File(["solid pair"], "pair.stl");
  const gcode = new File(["G28"], "pair.gcode");

  function connect(result: IngestJobResult) {
    const server = new UploadServer(64);
    const requests: ArtifactUploadCreate[] = [];
    storeLogin("", { id: 1, username: "maker", email: null, is_superuser: true });
    const answer: typeof fetch = async (input, init) => {
      const url = String(input);
      if (url.endsWith("/artifact-uploads")) requests.push(JSON.parse(String(init?.body)));
      return url.includes("/api/v1/models/")
        ? Response.json(aModel({ id: 1, hash: "a".repeat(64) }))
        : server.fetch(input, init);
    };
    vi.stubGlobal("fetch", answer);
    setJobSource(async (ids) =>
      ids.map((job_id) =>
        aJob({
          job_id,
          kind: "ingestion.artifact_upload",
          state: "completed",
          model_id: 1,
          result,
        }),
      ),
    );
    return requests;
  }

  it("adds no G-code to a Model nobody confirmed", async () => {
    const requests = connect({ created: false, deduplicated: true });

    await runModelUpload(
      {
        taskId: createTask({ title: "Upload pair", expectedJobCount: 2 }),
        mesh,
        gcode,
        ...target,
        tagsForUpload: [],
      },
      async () => {},
    );

    expect(requests.map((request) => request.filename)).toEqual(["pair.stl"]);
    expect(listTasks()[0]).toMatchObject({
      status: "failed",
      detail: "upload_destination_changed",
    });
  });

  it("adds the G-code to the Model that was confirmed", async () => {
    const requests = connect({ created: false, deduplicated: true });

    await runModelUpload(
      {
        taskId: createTask({ title: "Upload pair", expectedJobCount: 2 }),
        mesh,
        gcode,
        ...target,
        tagsForUpload: [],
        confirmed: new Map([[mesh, { existing_model_id: 1, restore_existing: false }]]),
      },
      async () => {},
    );

    expect(requests.map((request) => request.source_hash)).toEqual([undefined, "a".repeat(64)]);
    expect(listTasks()[0].status).toBe("completed");
  });

  it("sends no second copy of a G-code the confirmed Model already has", async () => {
    const requests = connect({ created: false, deduplicated: true });
    const known = { existing_model_id: 1, restore_existing: false };

    await runModelUpload(
      {
        taskId: createTask({ title: "Upload pair", expectedJobCount: 2 }),
        mesh,
        gcode,
        ...target,
        tagsForUpload: [],
        confirmed: new Map([
          [mesh, known],
          [gcode, known],
        ]),
      },
      async () => {},
    );

    expect(requests[1]).toMatchObject(known);
    expect(requests[1].source_hash).toBeUndefined();
  });

  it("says that nothing was added", async () => {
    connect({ created: false, deduplicated: true });

    await runModelUpload(
      {
        taskId: createTask({ title: "Upload pair" }),
        mesh,
        gcode: null,
        ...target,
        tagsForUpload: [],
      },
      async () => {},
    );

    expect(taskDetail(listTasks()[0])).toBe(
      "This file was already in the Library. No copy was added.",
    );
  });
});
