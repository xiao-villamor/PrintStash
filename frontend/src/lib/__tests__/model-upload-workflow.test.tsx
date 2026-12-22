/** Upload progress belongs to the task and follows the language in which it is read. */
import { waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import type { ArtifactUploadStatus } from "@/lib/api/artifact-uploads";
import { pauseArtifactUpload } from "@/lib/artifact-upload";
import { setLocale, translate, type MessageKey } from "@/lib/locale";
import { runModelUpload } from "@/lib/model-upload-workflow";
import {
  createTask,
  listTasks,
  resetTasksForNewSetup,
  setJobSource,
  subscribeTasks,
  taskDetail,
  type TaskItem,
} from "@/lib/task-center";
import { queryClient, queryKeys } from "@/lib/query-client";
import { aJob, aModel } from "@/test-support/factories";
import { json, renderApp, type RouteAnswer } from "@/test-support/render";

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
