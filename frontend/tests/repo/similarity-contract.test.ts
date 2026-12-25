/**
 * Like public-share-contract, compare the snapshot at runtime and check its
 * promised values against the actual clients during typecheck. Only describe
 * fields the clients read. Evidence, counters and checkpoints can omit any key.
 */
// @vitest-environment node
import { describe, expect, expectTypeOf, it } from "vitest";
import snapshot from "../../../backend/tests/fixtures/openapi_contract.json";
import type {
  cancelSimilarityRun,
  decideSimilarity,
  findModelSimilar,
  getSimilarityCandidate,
  getSimilarityRun,
  getSimilarityStatus,
  listSimilarityCandidates,
  listSimilarityRuns,
  previewSimilaritySelection,
  saveSimilaritySettings,
  searchSimilarModels,
  startSimilarityRun,
} from "@/lib/api/similarity";
import { EVIDENCE_CLASSES } from "@/types/similarity";

const integer = { type: "integer" } as const;
const numeric = { type: "number" } as const;
const text = { type: "string" } as const;
const flag = { type: "boolean" } as const;
const ref = <const N extends string>(name: N) =>
  ({ $ref: `#/components/schemas/${name}` }) as const;
const nullable = <const S>(schema: S) => ({ anyOf: [schema, { type: "null" }] }) as const;
const array = <const S>(items: S) => ({ type: "array", items }) as const;
const four = <const S>(items: S) => ({ ...array(items), minItems: 4, maxItems: 4 }) as const;
const choices = <const T extends readonly string[]>(values: T) =>
  ({ ...text, enum: values }) as const;
const only = <const T extends string>(value: T) => ({ ...text, const: value }) as const;
const perClass = <const S>(schema: S) =>
  ({
    type: "object",
    additionalProperties: schema,
    propertyNames: { enum: EVIDENCE_CLASSES },
  }) as const;

const candidate = {
  id: integer,
  model_a_id: integer,
  model_b_id: integer,
  model_a: ref("SimilarityModelRef"),
  model_b: ref("SimilarityModelRef"),
  algorithm_version: text,
  evidence_class: choices(EVIDENCE_CLASSES),
  confidence: numeric,
  exact_equivalence: flag,
  primary_lineage_key: nullable(text),
  review_state: choices(["open", "confirmed", "rejected", "later"]),
  freshness: choices(["current", "stale"]),
  resolution_kind: nullable(choices(["evidence_only", "multipart"])),
  reconsidered_candidate_id: nullable(integer),
  version: integer,
  summary: ref("SimilarityEvidence"),
  allowed_actions: array(
    choices(["confirm_evidence", "create_multipart", "reject", "later", "reopen"]),
  ),
};

const page = {
  items: array(ref("SimilarityCandidateRead")),
  next_cursor: nullable(text),
};

const selection = { minimum_confidence: numeric, class_overrides: perClass(numeric) };

const fields = {
  SimilarityStatusRead: {
    enabled: flag,
    embeddings_enabled: flag,
    algorithm_version: text,
    pending_fingerprints: integer,
    capabilities: ref("SimilarityCapabilities"),
    selection: ref("SimilaritySelectionRead"),
    settings: nullable(ref("SimilaritySettingsRead")),
  },
  SimilarityCapabilities: {
    multipart_resolution: flag,
    step: flag,
    local_embeddings: flag,
    ["text_to_shape"]: flag,
    embedding_reason: nullable(text),
  },
  SimilaritySelectionRead: selection,
  SimilaritySettingsRead: {
    ...selection,
    enabled: flag,
    fingerprint_on_ingest: flag,
    triangle_cap: integer,
    sample_points: integer,
    voxel_resolution: { type: "integer", const: 64 } as const,
    max_candidates: integer,
    page_size: integer,
    schedule_hours: integer,
    embeddings_enabled: flag,
  },
  SimilaritySelectionPreview: { total: integer, by_class: perClass(integer) },
  SimilarityRunPage: {
    items: array(ref("SimilarityRunRead")),
    next_cursor: nullable(integer),
  },
  SimilarityDecisionResult: {
    decision_id: integer,
    resolution_kind: nullable(choices(["evidence_only", "multipart"])),
    target_id: nullable(integer),
    candidate: ref("SimilarityCandidateDetail"),
  },
  SemanticNeighbors: {
    items: array(ref("SemanticNeighbor")),
    evidence_kind: only("semantic"),
    space_id: integer,
    index_state: choices(["ready", "empty", "missing_model_vectors"]),
    scanned: integer,
    truncated: flag,
  },
  SemanticNeighbor: {
    model: ref("SimilarityModelRef"),
    score: numeric,
    evidence_kind: only("semantic"),
  },
  SimilarityCandidatePage: page,
  SimilarityQueryResult: { ...page, run: ref("SimilarityRunRead") },
  SimilarityRunRead: {
    id: integer,
    scope: choices(["library", "collections", "models", "sources"]),
    scope_ids: array(integer),
    state: choices(["queued", "running", "cancelling", "cancelled", "completed", "failed"]),
    phase: choices(["fingerprint", "embeddings", "candidates"]),
    checkpoint: ref("SimilarityCheckpoint"),
    counters: ref("SimilarityCounters"),
    failure_code: nullable(text),
    created_at: { ...text, format: "date-time" },
    finished_at: nullable({ ...text, format: "date-time" }),
  },
  SimilarityCheckpoint: { embedding_failure_code: text },
  SimilarityCounters: {
    ready: integer,
    partial: integer,
    unsupported: integer,
    failed: integer,
    cached: integer,
    stale: integer,
    artifacts_processed: integer,
    shortlisted: integer,
    skipped_by_budget: integer,
    verified: integer,
    verification_failed: integer,
    candidates: integer,
    embedded: integer,
    embedding_cached: integer,
  },
  SimilarityCandidateRead: candidate,
  SimilarityCandidateDetail: {
    ...candidate,
    observations: array(ref("SimilarityObservation")),
    observations_truncated: flag,
  },
  SimilarityModelRef: { id: integer, name: text, slug: text, thumbnail_file_id: nullable(integer) },
  SimilarityObservation: {
    id: integer,
    lineage_key: text,
    input_hash_a: text,
    input_hash_b: text,
    fingerprint_a_id: nullable(integer),
    fingerprint_b_id: nullable(integer),
    source_a: nullable(ref("SimilaritySource")),
    source_b: nullable(ref("SimilaritySource")),
    multiplicity_a: integer,
    multiplicity_b: integer,
    kind: choices(["whole", "component_match"]),
    evidence: ref("SimilarityEvidence"),
  },
  SimilaritySource: {
    file_id: integer,
    component_index: integer,
    surface_area: nullable(numeric),
    volume: nullable(numeric),
    face_count: nullable(integer),
    watertight: nullable(flag),
  },
  SimilarityPart: { model_id: integer, quantity: integer },
  SimilarityEvidence: {
    transform: four(four(numeric)),
    scale_factor: numeric,
    mirrored: flag,
    mirror_ambiguous: flag,
    sampled_hausdorff_mm: numeric,
    sampled_chamfer_mm: numeric,
    voxel_iou: nullable(numeric),
    sample_points: integer,
    evaluation_seeds: array(integer),
    tolerance_relative: numeric,
    convergence_error: numeric,
    unavailable: array({ type: "array", prefixItems: [text, text], minItems: 2, maxItems: 2 }),
    contained_side: choices(["a", "b"]),
    copies: integer,
    composition: array(ref("SimilarityPart")),
    unmatched_components: integer,
  },
};

type Fields = typeof fields;
type Value<S> = S extends { $ref: `#/components/schemas/${infer N extends keyof Fields}` }
  ? Published<N>
  : S extends { anyOf: readonly [infer T, { type: "null" }] }
    ? Value<T> | null
    : S extends { enum: readonly (infer T)[] } | { const: infer T }
      ? T
      : S extends {
            additionalProperties: infer V;
            propertyNames: { enum: readonly (infer K extends string)[] };
          }
        ? Partial<Record<K, Value<V>>>
        : S extends { items: infer T }
          ? Value<T>[]
          : S extends { prefixItems: readonly [infer A, infer B] }
            ? [Value<A>, Value<B>]
            : S extends typeof integer | typeof numeric
              ? number
              : S extends typeof text
                ? string
                : S extends typeof flag
                  ? boolean
                  : unknown;
type ObjectOf<F> = { [K in keyof F]: Value<F[K]> };
const sparse = ["SimilarityEvidence", "SimilarityCounters", "SimilarityCheckpoint"] as const;
type Sparse = (typeof sparse)[number];
type Published<N extends keyof Fields> = N extends Sparse
  ? Partial<ObjectOf<Fields[N]>>
  : ObjectOf<Fields[N]>;

type Page = Awaited<ReturnType<typeof listSimilarityCandidates>>;
type Detail = Awaited<ReturnType<typeof getSimilarityCandidate>>;
type Query = Awaited<ReturnType<typeof findModelSimilar>>;
type Status = Awaited<ReturnType<typeof getSimilarityStatus>>;
type Settings = Awaited<ReturnType<typeof saveSimilaritySettings>>;
type Preview = Awaited<ReturnType<typeof previewSimilaritySelection>>;
type Run = Awaited<ReturnType<typeof getSimilarityRun>>;
type History = Awaited<ReturnType<typeof listSimilarityRuns>>;
type Decision = Awaited<ReturnType<typeof decideSimilarity>>;
type Neighbors = Awaited<ReturnType<typeof searchSimilarModels>>;
const schemas = snapshot.components.schemas;
const route = "/api/v1/similarity/candidates";

describe("similarity candidate responses", () => {
  it("binds the queue to the summary projection", () => {
    expect(snapshot.paths[route].get.responses[200].content["application/json"].schema).toEqual(
      ref("SimilarityCandidatePage"),
    );
    expectTypeOf<Published<"SimilarityCandidatePage">>().toEqualTypeOf<Page>();
  });

  it("binds comparison to detail with required observations", () => {
    expect(
      snapshot.paths[`${route}/{candidate_id}`].get.responses[200].content["application/json"]
        .schema,
    ).toEqual(ref("SimilarityCandidateDetail"));
    expectTypeOf<Published<"SimilarityCandidateDetail">>().toEqualTypeOf<Detail>();
  });

  it("binds the Model query to its page with a run", () => {
    expect(
      snapshot.paths["/api/v1/models/{model_id}/similar/query"].post.responses[200].content[
        "application/json"
      ].schema,
    ).toEqual(ref("SimilarityQueryResult"));
    expectTypeOf<Published<"SimilarityQueryResult">>().toEqualTypeOf<Query>();
  });

  it("continues the Model query on the same page shape", () => {
    expect(
      snapshot.paths["/api/v1/models/{model_id}/similar"].get.responses[200].content[
        "application/json"
      ].schema,
    ).toEqual(ref("SimilarityCandidatePage"));
    expectTypeOf<Query>().toExtend<Page>();
  });

  // SAFETY: fields is a closed object literal local to this test.
  const names = Object.keys(fields) as (keyof Fields)[];
  const isSparse = (name: keyof Fields) => sparse.some((item) => item === name);
  it.each(names.filter((name) => !isSparse(name)))("requires the consumed %s fields", (name) => {
    expect(schemas[name]).toMatchObject({
      type: "object",
      properties: fields[name],
      required: expect.arrayContaining(Object.keys(fields[name])),
    });
  });

  it.each(sparse)("allows %s to omit any key", (name) => {
    expect(schemas[name]).toMatchObject({ type: "object", properties: fields[name] });
    expect(schemas[name]).not.toHaveProperty("required");
    expectTypeOf<{}>().toExtend<Detail["summary"]>();
    expectTypeOf<{}>().toExtend<Query["run"]["counters"]>();
    expectTypeOf<{}>().toExtend<Query["run"]["checkpoint"]>();
  });

  it("detects a flattened viewer transform", () => {
    const flat = array(numeric);
    const changed = { ...schemas.SimilarityEvidence.properties, transform: flat };
    expect(changed).not.toMatchObject(fields.SimilarityEvidence);
    expectTypeOf<Value<typeof flat>>().not.toExtend<Detail["summary"]["transform"]>();
  });

  it("detects a missing observation source even though null is valid", () => {
    const schema = schemas.SimilarityObservation;
    const required = schema.required.filter((name) => name !== "source_a");
    expect(required).not.toEqual(expect.arrayContaining(Object.keys(fields.SimilarityObservation)));
    type Missing = Omit<Published<"SimilarityObservation">, "source_a">;
    expectTypeOf<Missing>().not.toExtend<Detail["observations"][number]>();
  });

  it("detects a dropped query cursor", () => {
    const required = schemas.SimilarityQueryResult.required.filter(
      (name) => name !== "next_cursor",
    );
    expect(required).not.toEqual(expect.arrayContaining(Object.keys(fields.SimilarityQueryResult)));
    type Missing = Omit<Published<"SimilarityQueryResult">, "next_cursor">;
    expectTypeOf<Missing>().not.toExtend<Query>();
  });

  it("detects a run in an unknown state", () => {
    const state = choices(["queued", "paused"]);
    const changed = { ...schemas.SimilarityRunRead.properties, state };
    expect(changed).not.toMatchObject(fields.SimilarityRunRead);
    expectTypeOf<Value<typeof state>>().not.toExtend<Query["run"]["state"]>();
  });
});

describe("similarity administration responses", () => {
  it("binds status to the installation state", () => {
    expect(
      snapshot.paths["/api/v1/similarity/status"].get.responses[200].content["application/json"]
        .schema,
    ).toEqual(ref("SimilarityStatusRead"));
    expectTypeOf<Published<"SimilarityStatusRead">>().toEqualTypeOf<Status>();
  });

  it("binds a settings change to every setting", () => {
    expect(
      snapshot.paths["/api/v1/similarity/settings"].patch.responses[200].content["application/json"]
        .schema,
    ).toEqual(ref("SimilaritySettingsRead"));
    expectTypeOf<Published<"SimilaritySettingsRead">>().toEqualTypeOf<Settings>();
  });

  it("binds the threshold preview to its counts", () => {
    expect(
      snapshot.paths["/api/v1/similarity/selection-preview"].post.responses[200].content[
        "application/json"
      ].schema,
    ).toEqual(ref("SimilaritySelectionPreview"));
    expectTypeOf<Published<"SimilaritySelectionPreview">>().toEqualTypeOf<Preview>();
  });

  it("detects settings that are no longer withheld with null", () => {
    const settings = ref("SimilaritySettingsRead");
    const changed = { ...schemas.SimilarityStatusRead.properties, settings };
    expect(changed).not.toMatchObject(fields.SimilarityStatusRead);
    expectTypeOf<Value<typeof settings>>().not.toEqualTypeOf<Status["settings"]>();
  });

  it("detects a missing setting", () => {
    const required = schemas.SimilaritySettingsRead.required.filter(
      (name) => name !== "schedule_hours",
    );
    expect(required).not.toEqual(
      expect.arrayContaining(Object.keys(fields.SimilaritySettingsRead)),
    );
    type Missing = Omit<Published<"SimilaritySettingsRead">, "schedule_hours">;
    expectTypeOf<Missing>().not.toExtend<Settings>();
  });

  it("detects counts that are no longer numbers", () => {
    const counts = perClass(text);
    const changed = { ...schemas.SimilaritySelectionPreview.properties, by_class: counts };
    expect(changed).not.toMatchObject(fields.SimilaritySelectionPreview);
    expectTypeOf<Value<typeof counts>>().not.toExtend<Preview["by_class"]>();
  });
});

describe("similarity run responses", () => {
  it("binds an accepted run to the run projection", () => {
    expect(
      snapshot.paths["/api/v1/similarity/runs"].post.responses[202].content["application/json"]
        .schema,
    ).toEqual(ref("SimilarityRunRead"));
    expectTypeOf<Published<"SimilarityRunRead">>().toEqualTypeOf<
      Awaited<ReturnType<typeof startSimilarityRun>>
    >();
  });

  it("binds one run to the run projection", () => {
    expect(
      snapshot.paths["/api/v1/similarity/runs/{run_id}"].get.responses[200].content[
        "application/json"
      ].schema,
    ).toEqual(ref("SimilarityRunRead"));
    expectTypeOf<Published<"SimilarityRunRead">>().toEqualTypeOf<Run>();
  });

  it("binds a cancellation to the run projection", () => {
    expect(
      snapshot.paths["/api/v1/similarity/runs/{run_id}/cancel"].post.responses[200].content[
        "application/json"
      ].schema,
    ).toEqual(ref("SimilarityRunRead"));
    expectTypeOf<Published<"SimilarityRunRead">>().toEqualTypeOf<
      Awaited<ReturnType<typeof cancelSimilarityRun>>
    >();
  });

  it("binds the history to its page", () => {
    expect(
      snapshot.paths["/api/v1/similarity/runs"].get.responses[200].content["application/json"]
        .schema,
    ).toEqual(ref("SimilarityRunPage"));
    expectTypeOf<Published<"SimilarityRunPage">>().toEqualTypeOf<History>();
  });

  it("detects a history cursor of another kind", () => {
    const cursor = nullable(text);
    const changed = { ...schemas.SimilarityRunPage.properties, next_cursor: cursor };
    expect(changed).not.toMatchObject(fields.SimilarityRunPage);
    expectTypeOf<Value<typeof cursor>>().not.toExtend<History["next_cursor"]>();
  });

  it("detects a run without its checkpoint", () => {
    const required = schemas.SimilarityRunRead.required.filter((name) => name !== "checkpoint");
    expect(required).not.toEqual(expect.arrayContaining(Object.keys(fields.SimilarityRunRead)));
    expectTypeOf<Omit<Published<"SimilarityRunRead">, "checkpoint">>().not.toExtend<Run>();
  });
});

describe("similarity decision response", () => {
  it("binds a decision to its reviewed comparison", () => {
    expect(
      snapshot.paths[`${route}/{candidate_id}/decision`].post.responses[200].content[
        "application/json"
      ].schema,
    ).toEqual(ref("SimilarityDecisionResult"));
    expectTypeOf<Published<"SimilarityDecisionResult">>().toEqualTypeOf<Decision>();
  });

  it("detects a decision that answers with a summary", () => {
    const summary = ref("SimilarityCandidateRead");
    const changed = { ...schemas.SimilarityDecisionResult.properties, candidate: summary };
    expect(changed).not.toMatchObject(fields.SimilarityDecisionResult);
    expectTypeOf<Value<typeof summary>>().not.toExtend<Decision["candidate"]>();
  });
});

describe("semantic search response", () => {
  it("binds the search to its neighbors", () => {
    expect(
      snapshot.paths["/api/v1/similarity/search"].post.responses[200].content["application/json"]
        .schema,
    ).toEqual(ref("SemanticNeighbors"));
    expectTypeOf<Published<"SemanticNeighbors">>().toEqualTypeOf<Neighbors>();
  });

  it("detects an unknown index state", () => {
    const state = choices(["ready", "rebuilding"]);
    const changed = { ...schemas.SemanticNeighbors.properties, index_state: state };
    expect(changed).not.toMatchObject(fields.SemanticNeighbors);
    expectTypeOf<Value<typeof state>>().not.toExtend<Neighbors["index_state"]>();
  });
});
