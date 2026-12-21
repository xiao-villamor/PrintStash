/** Similarity clients preserve scopes, review identity, cursor and every privacy-sensitive filter. */
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import {
  cancelSimilarityRun,
  decideSimilarity,
  findModelSimilar,
  getSimilarityCandidate,
  getSimilarityRun,
  getSimilarityStatus,
  listSimilarityCandidates,
  listSimilarityRuns,
  saveSimilaritySettings,
  startSimilarityRun,
  searchSimilarModels,
  previewSimilaritySelection,
} from "@/lib/api/similarity";
import { aSimilarityCandidate, aSimilarityRun } from "@/test-support/similarity";
import type { SimilarityCandidateDetail, SimilarityQueryResult } from "@/types/similarity";
import { expectRequest, fetchMock, lastBody, lastCall, respondWith } from "./_wire";

beforeEach(() => {
  vi.stubGlobal("fetch", fetchMock);
  fetchMock.mockReset();

  respondWith({});
});
afterEach(() => {
  vi.unstubAllGlobals();
});

describe("listSimilarityCandidates", () => {
  it("keeps the cursor opaque when reading summaries", async () => {
    const candidate = aSimilarityCandidate({ observations: undefined, summary: {} });
    fetchMock.mockResolvedValueOnce(Response.json({ items: [candidate], next_cursor: "[1,7]" }));

    const page = await listSimilarityCandidates({ limit: 1 });

    expectRequest("/api/v1/similarity/candidates?limit=1");
    expect(page.next_cursor).toBe("[1,7]");
    expect(page.items[0].model_a.name).toBe(candidate.model_a.name);
    expect(page.items[0].summary).toEqual({});
    expect(page.items[0]).not.toHaveProperty("observations");
  });

  it("retains all candidate filters", async () => {
    await listSimilarityCandidates({
      collection_id: 3,
      file_type: "3mf",
      source: "external",
      known_good: false,
      review_state: "later",
      freshness: "stale",
      evidence_class: "repaired",
      minimum_confidence: 0,
      model_id: 8,
      cursor: "[0.9,12]",
      limit: 25,
    });
    const params = new URL(lastCall().url, "http://test").searchParams;
    expect(Object.fromEntries(params)).toEqual({
      collection_id: "3",
      file_type: "3mf",
      source: "external",
      known_good: "false",
      review_state: "later",
      freshness: "stale",
      evidence_class: "repaired",
      minimum_confidence: "0",
      model_id: "8",
      cursor: "[0.9,12]",
      limit: "25",
    });
  });
});
describe("getSimilarityCandidate", () => {
  it("preserves comparison evidence when a source has disappeared", async () => {
    const transform = [
      [1, 0, 0, 2],
      [0, 1, 0, 3],
      [0, 0, 1, 4],
      [0, 0, 0, 1],
    ];
    const candidate = {
      ...aSimilarityCandidate({
        primary_lineage_key: "original",
        freshness: "stale",
        allowed_actions: ["reject", "later", "reopen"],
        summary: { transform, voxel_iou: null },
      }),
      observations: [
        {
          id: 12,
          lineage_key: "original",
          kind: "whole",
          fingerprint_a_id: null,
          fingerprint_b_id: 7,
          source_a: null,
          source_b: {
            file_id: 9,
            component_index: 0,
            surface_area: null,
            volume: 12,
            face_count: 30,
            watertight: false,
          },
          input_hash_a: "a".repeat(64),
          input_hash_b: "b".repeat(64),
          multiplicity_a: 1,
          multiplicity_b: 1,
          evidence: { transform, voxel_iou: null },
        },
      ],
      observations_truncated: false,
    } satisfies SimilarityCandidateDetail;
    fetchMock.mockResolvedValueOnce(Response.json(candidate));

    const detail = await getSimilarityCandidate(candidate.id);
    const primary = detail.observations.find(
      (item) => item.lineage_key === detail.primary_lineage_key,
    );

    expectRequest(`/api/v1/similarity/candidates/${candidate.id}`);
    expect(primary?.source_a).toBeNull();
    expect(primary?.source_b?.watertight).toBe(false);
    expect(primary?.evidence.transform).toEqual(transform);
    expect(detail.summary.transform).toEqual(transform);
    expect(detail.summary.voxel_iou).toBeNull();
    expect(detail.summary).not.toHaveProperty("scale_factor");
    expect(detail.observations_truncated).toBe(false);
  });
});

describe("findModelSimilar", () => {
  it("returns the page together with the run to follow", async () => {
    const candidate = aSimilarityCandidate({ observations: undefined, summary: {} });
    const answer = {
      items: [candidate],
      next_cursor: "[1,7]",
      run: {
        ...aSimilarityRun({ id: 9, scope: "models", scope_ids: [3], counters: { ready: 1 } }),
        checkpoint: {},
      },
    } satisfies SimilarityQueryResult;
    fetchMock.mockResolvedValueOnce(Response.json(answer));

    const result = await findModelSimilar(3);

    expectRequest("/api/v1/models/3/similar/query", "POST");
    expect(result.next_cursor).toBe("[1,7]");
    expect(result.items[0].model_a.name).toBe(candidate.model_a.name);
    expect(result.run).toEqual(answer.run);
    expect(result.run.counters.verified).toBeUndefined();
    expect(result.run.checkpoint.embedding_failure_code).toBeUndefined();
  });

  it("reports an empty page while its run is queued", async () => {
    const run = { ...aSimilarityRun({ scope: "models", scope_ids: [3] }), checkpoint: {} };
    fetchMock.mockResolvedValueOnce(Response.json({ items: [], next_cursor: null, run }));

    const result = await findModelSimilar(3);

    expect(result.items).toEqual([]);
    expect(result.next_cursor).toBeNull();
    expect(result.run.state).toBe("queued");
    expect(result.run.finished_at).toBeNull();
  });

  it("surfaces an unavailable Model", async () => {
    fetchMock.mockResolvedValueOnce(
      Response.json({ detail: "similarity_scope_unavailable" }, { status: 404 }),
    );

    await expect(findModelSimilar(3)).rejects.toMatchObject({ status: 404 });
  });
});

describe("similarity reads", () => {
  it.each([
    { label: "status", load: () => getSimilarityStatus(), path: "/api/v1/similarity/status" },
    {
      label: "candidate",
      load: () => getSimilarityCandidate(7),
      path: "/api/v1/similarity/candidates/7",
    },
    { label: "run", load: () => getSimilarityRun(8), path: "/api/v1/similarity/runs/8" },
    { label: "history", load: () => listSimilarityRuns(), path: "/api/v1/similarity/runs" },
    {
      label: "older history",
      load: () => listSimilarityRuns(4),
      path: "/api/v1/similarity/runs?before_id=4",
    },
  ])("reads $label fresh", async ({ load, path }) => {
    await load();
    expectRequest(path);
    expect(lastCall().init.cache).toBe("no-store");
  });
});
describe("similarity commands", () => {
  it("starts the selected Model scope", async () => {
    await startSimilarityRun("models", [2, 4]);
    expectRequest("/api/v1/similarity/runs", "POST");
    expect(lastBody()).toEqual({ scope: "models", ids: [2, 4] });
  });
  it("starts a whole-library scan", async () => {
    await startSimilarityRun("library");
    expect(lastBody()).toEqual({ scope: "library", ids: [] });
  });
  it("requests cancellation", async () => {
    await cancelSimilarityRun(8);
    expectRequest("/api/v1/similarity/runs/8/cancel", "POST");
  });
  it("patches only changed settings", async () => {
    await saveSimilaritySettings({ enabled: false });
    expectRequest("/api/v1/similarity/settings", "PATCH");
    expect(lastBody()).toEqual({ enabled: false });
  });
  it("preserves decision replay identity", async () => {
    await decideSimilarity(7, { action: "confirm_evidence", request_id: "intent-1", version: 4 });
    expectRequest("/api/v1/similarity/candidates/7/decision", "POST");
    expect(lastBody()).toEqual({ action: "confirm_evidence", request_id: "intent-1", version: 4 });
  });
});

describe("similarity reader lifetime", () => {
  it.each([
    { label: "status", read: (signal: AbortSignal) => getSimilarityStatus({ signal }) },
    { label: "candidate", read: (signal: AbortSignal) => getSimilarityCandidate(1, { signal }) },
    { label: "queue", read: (signal: AbortSignal) => listSimilarityCandidates({}, { signal }) },
    { label: "run", read: (signal: AbortSignal) => getSimilarityRun(1, { signal }) },
    { label: "history", read: (signal: AbortSignal) => listSimilarityRuns(undefined, { signal }) },
    {
      label: "semantic neighbors",
      read: (signal: AbortSignal) => searchSimilarModels({ model_id: 1 }, { signal }),
    },
    {
      label: "selection preview",
      read: (signal: AbortSignal) =>
        previewSimilaritySelection({ minimum_confidence: 0.9, class_overrides: {} }, { signal }),
    },
  ])("aborts an active $label read", async ({ read }) => {
    const controller = new AbortController();
    fetchMock.mockImplementation(
      (_url, options) =>
        new Promise((_resolve, reject) => {
          const signal = options?.signal;
          if (!signal) throw new Error("Signal required");
          signal.addEventListener("abort", () => reject(signal.reason), { once: true });
        }),
    );
    const outcome = read(controller.signal).catch((error: Error) => error);
    controller.abort();
    await expect(outcome).resolves.toMatchObject({ name: "AbortError" });
  });
});
