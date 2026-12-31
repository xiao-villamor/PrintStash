/**
 * The anonymous share page against the response the backend publishes for it.
 *
 * `GET /api/v1/share/{token}` is read by somebody with no account, so a field the
 * backend drops or retypes surfaces as a broken page for a recipient nobody hears
 * from. The backend snapshot (`backend/tests/repo/test_openapi_contract.py`) keeps
 * `backend/tests/fixtures/openapi_contract.json` equal to the running app, but a
 * snapshot cannot say whether this consumer still fits it. Two halves do:
 *
 * - **Run time.** `PUBLISHED` must equal what the committed snapshot publishes for
 *   the route, normalized to required, nullable and value type per field. A
 *   regenerated snapshot that moves any of them fails here, and the fix is to
 *   update `PUBLISHED` deliberately, which re-runs the type half.
 * - **Type time** (`pnpm typecheck`). The TypeScript shape derived from
 *   `PUBLISHED` must be assignable to the consumer's `PublicModelRead`, and every
 *   field the consumer declares must be published. The consumer may read less
 *   than the contract offers (the page ignores `previews`), never more.
 *
 * Mutation tests require an incompatible contract to evaluate to false.
 * A missing optional field must still be accepted.
 */
import fs from "node:fs";
import path from "node:path";
import { describe, expect, expectTypeOf, it } from "vitest";

import type {
  createModelShare,
  getSharedModel,
  listModelShares,
  revokeShare,
} from "@/lib/api/share";
import type { PublicFileRead, PublicModelRead } from "@/types";

const CONTRACT_PATH = path.resolve(
  __dirname,
  "../../../backend/tests/fixtures/openapi_contract.json",
);
const SHARED_MODEL_ROUTE = "/api/v1/share/{token}";
const MODEL_SHARES_ROUTE = "/api/v1/models/{model_id}/shares";

type Scalar = "string" | "integer" | "number" | "boolean";
type Value =
  | { readonly type: Scalar }
  | { readonly ref: string }
  | { readonly items: string }
  | { readonly scalarItems: Scalar }
  | { readonly oneOf: readonly string[] };
type Field = Value & { readonly required: boolean; readonly nullable: boolean };

/** The published share contract, normalized; must equal the snapshot below. */
const PUBLISHED = {
  PublicModelRead: {
    name: { required: true, nullable: false, type: "string" },
    description: { required: true, nullable: true, type: "string" },
    previews: {
      required: true,
      nullable: false,
      oneOf: ["NoPreviewSubject", "ArtifactPreviews"],
    },
    has_thumbnail: { required: true, nullable: false, type: "boolean" },
    allow_download: { required: true, nullable: false, type: "boolean" },
    files: { required: true, nullable: false, items: "PublicFileRead" },
    preview_look: { required: true, nullable: false, ref: "PreviewLook" },
  },
  PublicFileRead: {
    id: { required: true, nullable: false, type: "integer" },
    original_filename: { required: true, nullable: false, type: "string" },
    file_type: { required: true, nullable: false, type: "string" },
    size_bytes: { required: true, nullable: false, type: "integer" },
    version: { required: true, nullable: false, type: "integer" },
    gcode_revision_number: { required: true, nullable: true, type: "integer" },
    revision_label: { required: true, nullable: true, type: "string" },
    revision_status: { required: true, nullable: true, ref: "FileRevisionStatus" },
    revision_notes: { required: true, nullable: true, type: "string" },
    is_recommended: { required: true, nullable: false, type: "boolean" },
    bbox_x_mm: { required: true, nullable: true, type: "number" },
    bbox_y_mm: { required: true, nullable: true, type: "number" },
    bbox_z_mm: { required: true, nullable: true, type: "number" },
    triangle_count: { required: true, nullable: true, type: "integer" },
    slicer_name: { required: true, nullable: true, type: "string" },
    slicer_version: { required: true, nullable: true, type: "string" },
    printer_model: { required: true, nullable: true, type: "string" },
    nozzle_diameter_mm: { required: true, nullable: true, type: "number" },
    layer_height_mm: { required: true, nullable: true, type: "number" },
    first_layer_height_mm: { required: true, nullable: true, type: "number" },
    infill_percent: { required: true, nullable: true, type: "number" },
    wall_loops: { required: true, nullable: true, type: "integer" },
    support_material: { required: true, nullable: true, type: "boolean" },
    nozzle_temperature_c: { required: true, nullable: true, type: "number" },
    bed_temperature_c: { required: true, nullable: true, type: "number" },
    estimated_time_s: { required: true, nullable: true, type: "integer" },
    filament_weight_g: { required: true, nullable: true, type: "number" },
    filament_length_mm: { required: true, nullable: true, type: "number" },
    filament_cost: { required: true, nullable: true, type: "number" },
    material_type: { required: true, nullable: true, type: "string" },
    material_brand: { required: true, nullable: true, type: "string" },
    // Omitted from the response until the compact mesh exists.
    viewer_mesh_url: { required: false, nullable: true, type: "string" },
  },
  PreviewLook: ["sky", "printstash_blue", "slate", "graphite", "sand", "sage", "clay", "plum"],
  FileRevisionStatus: ["known_good", "needs_test", "failed", "archived"],
} as const satisfies {
  PublicModelRead: Record<string, Field>;
  PublicFileRead: Record<string, Field>;
  PreviewLook: readonly string[];
  FileRevisionStatus: readonly string[];
};

// ---------------------------------------------------------------------------
// Run-time half: normalize the committed OpenAPI snapshot.
// ---------------------------------------------------------------------------

interface JsonSchema {
  type?: string;
  $ref?: string;
  anyOf?: JsonSchema[];
  oneOf?: JsonSchema[];
  items?: JsonSchema;
  enum?: unknown[];
  properties?: Record<string, JsonSchema>;
  required?: string[];
}

interface OpenApiResponse {
  content?: Record<string, { schema: JsonSchema }>;
}

interface OpenApiDocument {
  paths: Record<string, Record<string, { responses: Record<string, OpenApiResponse> }>>;
  components: { schemas: Record<string, JsonSchema> };
}

const SCALARS: readonly Scalar[] = ["string", "integer", "number", "boolean"];

function isScalar(type: string): type is Scalar {
  return SCALARS.some((scalar) => scalar === type);
}

function readContract(): OpenApiDocument {
  // SAFETY: FastAPI writes this snapshot; every field read below is checked
  // where it is used, and an unexpected shape throws or fails an expectation.
  return JSON.parse(fs.readFileSync(CONTRACT_PATH, "utf8")) as OpenApiDocument;
}

const snapshot = readContract();

function refName(schema: JsonSchema): string {
  const match = /^#\/components\/schemas\/(\w+)$/.exec(schema.$ref ?? "");
  if (!match) throw new Error(`expected a component $ref, got ${JSON.stringify(schema)}`);
  return match[1];
}

/** A shape this check cannot compare is refused, never skipped. */
function describeValue(schema: JsonSchema): Value {
  if (schema.$ref !== undefined) return { ref: refName(schema) };
  if (schema.oneOf !== undefined) return { oneOf: schema.oneOf.map(refName) };
  if (schema.type === "array" && schema.items !== undefined) {
    if (schema.items.type !== undefined && isScalar(schema.items.type)) {
      return { scalarItems: schema.items.type };
    }
    return { items: refName(schema.items) };
  }
  if (schema.type !== undefined && isScalar(schema.type)) return { type: schema.type };
  throw new Error(`unsupported schema ${JSON.stringify(schema)}`);
}

function describeField(schema: JsonSchema, required: boolean): Field {
  const branches = schema.anyOf ?? [schema];
  const values = branches.filter((branch) => branch.type !== "null");
  if (values.length !== 1) throw new Error(`ambiguous schema ${JSON.stringify(schema)}`);
  return { required, nullable: values.length < branches.length, ...describeValue(values[0]) };
}

function describeObject(schema: JsonSchema): Record<string, Field> {
  const required = new Set(schema.required ?? []);
  return Object.fromEntries(
    Object.entries(schema.properties ?? {}).map(([name, property]) => [
      name,
      describeField(property, required.has(name)),
    ]),
  );
}

function component(document: OpenApiDocument, name: string): JsonSchema {
  const schema = document.components.schemas[name];
  if (schema === undefined) throw new Error(`the snapshot publishes no ${name}`);
  return schema;
}

// ---------------------------------------------------------------------------
// Type-time half: the TypeScript shape `PUBLISHED` promises.
// ---------------------------------------------------------------------------

type ScalarType<S> = S extends "string"
  ? string
  : S extends "integer" | "number"
    ? number
    : S extends "boolean"
      ? boolean
      : never;

/** An unmapped name reads as `unknown`, which no declared consumer type accepts. */
type Named<N, R> = N extends keyof R ? R[N] : unknown;

type ValueType<F, R> = F extends { readonly ref: infer N }
  ? Named<N, R>
  : F extends { readonly scalarItems: infer S }
    ? ScalarType<S>[]
    : F extends { readonly items: infer N }
      ? Named<N, R>[]
      : F extends { readonly oneOf: readonly (infer N)[] }
        ? Named<N, R>
        : F extends { readonly type: infer S }
          ? ScalarType<S>
          : never;

type FieldType<F, R> = F extends { readonly nullable: true }
  ? ValueType<F, R> | null
  : ValueType<F, R>;

type RequiredKeys<D> = {
  [K in keyof D]: D[K] extends { readonly required: true } ? K : never;
}[keyof D];

type Simplify<T> = { [K in keyof T]: T[K] } & {};

type ContractOf<D, R> = Simplify<
  { -readonly [K in RequiredKeys<D>]: FieldType<D[K], R> } & {
    -readonly [K in Exclude<keyof D, RequiredKeys<D>>]?: FieldType<D[K], R>;
  }
>;

/** True when every value the contract can send fits the consumer's declaration. */
type Reads<Contract, Consumer> = [Contract] extends [Consumer]
  ? [Exclude<keyof Consumer, keyof Contract>] extends [never]
    ? true
    : false
  : false;

type Mutate<D, K extends keyof D, F> = Omit<D, K> & { readonly [P in K]: F };

type ModelFields = typeof PUBLISHED.PublicModelRead;
type FileFields = typeof PUBLISHED.PublicFileRead;
type Enums = {
  PreviewLook: (typeof PUBLISHED.PreviewLook)[number];
  FileRevisionStatus: (typeof PUBLISHED.FileRevisionStatus)[number];
};
type FileOf<D> = ContractOf<D, Enums>;
type ModelOf<D, F = FileOf<FileFields>, E = Enums> = ContractOf<
  D,
  E & { PublicFileRead: F; NoPreviewSubject: unknown; ArtifactPreviews: unknown }
>;
type ContractFile = FileOf<FileFields>;
type ContractModel = ModelOf<ModelFields>;

// ---------------------------------------------------------------------------

function mutated(
  name: "PublicModelRead" | "PublicFileRead",
  mutate: (schema: JsonSchema) => void,
): Record<string, Field> {
  const schema = structuredClone(component(snapshot, name));
  mutate(schema);
  return describeObject(schema);
}

function dropProperty(schema: JsonSchema, field: string): void {
  delete schema.properties?.[field];
  schema.required = schema.required?.filter((name) => name !== field);
}

describe("share link management", () => {
  const link = {
    id: { required: true, nullable: false, type: "integer" },
    model_id: { required: true, nullable: false, type: "integer" },
    expires_at: { required: true, nullable: false, type: "string" },
    revoked_at: { required: false, nullable: true, type: "string" },
    allow_download: { required: true, nullable: false, type: "boolean" },
    revision_file_ids: { required: false, nullable: true, scalarItems: "integer" },
    design_version_id: { required: false, nullable: true, type: "integer" },
    access_count: { required: true, nullable: false, type: "integer" },
    created_at: { required: true, nullable: false, type: "string" },
    is_active: { required: true, nullable: false, type: "boolean" },
  } as const satisfies Record<string, Field>;
  const created = {
    ...link,
    token: { required: true, nullable: false, type: "string" },
    url: { required: true, nullable: false, type: "string" },
  } as const satisfies Record<string, Field>;
  type ReadLink = ContractOf<typeof link, never>;

  it("only exposes the token in the creation response", () => {
    const operation = snapshot.paths[MODEL_SHARES_ROUTE].post;
    expect(operation.responses["200"].content?.["application/json"].schema).toEqual({
      $ref: "#/components/schemas/ShareLinkCreated",
    });
    expect(describeObject(component(snapshot, "ShareLinkCreated"))).toEqual(created);
    expectTypeOf<Awaited<ReturnType<typeof createModelShare>>>().toEqualTypeOf<
      ContractOf<typeof created, never>
    >();
  });

  it("reads every link the server can list or revoke", () => {
    const list = snapshot.paths[MODEL_SHARES_ROUTE].get;
    const revoke = snapshot.paths["/api/v1/shares/{share_id}"].delete;
    const ref = { $ref: "#/components/schemas/ShareLinkRead" };
    expect(list.responses["200"].content?.["application/json"].schema).toMatchObject({
      type: "array",
      items: ref,
    });
    expect(revoke.responses["200"].content?.["application/json"].schema).toEqual(ref);
    expect(describeObject(component(snapshot, "ShareLinkRead"))).toEqual(link);
    expectTypeOf<Awaited<ReturnType<typeof listModelShares>>>().toEqualTypeOf<ReadLink[]>();
    expectTypeOf<Awaited<ReturnType<typeof revokeShare>>>().toEqualTypeOf<ReadLink>();
  });
});

describe("the published shared-model contract", () => {
  it("names the public projection as the route's response", () => {
    const operation = snapshot.paths[SHARED_MODEL_ROUTE]?.get;

    expect(operation?.responses["200"]).toMatchObject({
      content: {
        "application/json": { schema: { $ref: "#/components/schemas/PublicModelRead" } },
      },
    });
  });

  it.each(["PreviewLook", "FileRevisionStatus"] as const)(
    "mirrors the snapshot's %s values",
    (name) => {
      expect(component(snapshot, name).enum).toEqual(PUBLISHED[name]);
    },
  );

  it("refuses a schema shape it cannot compare", () => {
    expect(() =>
      mutated("PublicFileRead", (schema) => {
        schema.properties = {
          ...schema.properties,
          size_bytes: { anyOf: [{ type: "integer" }, { type: "string" }] },
        };
      }),
    ).toThrow(/ambiguous schema/);
  });
});

/*
 * Each row pairs its two halves: the run-time expectation ties `PUBLISHED` to the
 * snapshot (or shows the mirror failing on a mutated snapshot), and the
 * `expectTypeOf` line is checked by `pnpm typecheck`.
 */
describe("the share page's reading of the contract", () => {
  it("reads every model value the share client can return", () => {
    expect(describeObject(component(snapshot, "PublicModelRead"))).toEqual(
      PUBLISHED.PublicModelRead,
    );
    expectTypeOf<
      Reads<ContractModel, Awaited<ReturnType<typeof getSharedModel>>>
    >().toEqualTypeOf<true>();
  });

  it("reads every published file value", () => {
    expect(describeObject(component(snapshot, "PublicFileRead"))).toEqual(PUBLISHED.PublicFileRead);
    expectTypeOf<Reads<ContractFile, PublicFileRead>>().toEqualTypeOf<true>();
  });

  it("reads a file whose optional mesh URL is omitted", () => {
    expect(component(snapshot, "PublicFileRead").required).not.toContain("viewer_mesh_url");
    expectTypeOf<Omit<ContractFile, "viewer_mesh_url">>().toExtend<PublicFileRead>();
  });

  it("fails a contract that drops a model field the page reads", () => {
    const fields = mutated("PublicModelRead", (schema) => dropProperty(schema, "name"));

    expect(fields).not.toEqual(PUBLISHED.PublicModelRead);
    type Dropped = ModelOf<Omit<ModelFields, "name">>;
    expectTypeOf<Reads<Dropped, PublicModelRead>>().toEqualTypeOf<false>();
  });

  it("fails a contract that drops a file field the page reads", () => {
    const fields = mutated("PublicFileRead", (schema) => dropProperty(schema, "size_bytes"));

    expect(fields).not.toEqual(PUBLISHED.PublicFileRead);
    type Dropped = FileOf<Omit<FileFields, "size_bytes">>;
    expectTypeOf<Reads<Dropped, PublicFileRead>>().toEqualTypeOf<false>();
  });

  it("fails a contract that retypes a required field", () => {
    const fields = mutated("PublicFileRead", (schema) => {
      schema.properties = { ...schema.properties, size_bytes: { type: "string" } };
    });

    expect(fields).not.toEqual(PUBLISHED.PublicFileRead);
    type Retyped = FileOf<
      Mutate<FileFields, "size_bytes", { required: true; nullable: false; type: "string" }>
    >;
    expectTypeOf<Reads<Retyped, PublicFileRead>>().toEqualTypeOf<false>();
  });

  it("fails a contract that stops requiring a field the page relies on", () => {
    const fields = mutated("PublicModelRead", (schema) => {
      schema.required = schema.required?.filter((name) => name !== "allow_download");
    });

    expect(fields).not.toEqual(PUBLISHED.PublicModelRead);
    type Loosened = ModelOf<
      Mutate<ModelFields, "allow_download", { required: false; nullable: false; type: "boolean" }>
    >;
    expectTypeOf<Reads<Loosened, PublicModelRead>>().toEqualTypeOf<false>();
  });

  it("fails a contract that makes a required field nullable", () => {
    const fields = mutated("PublicModelRead", (schema) => {
      schema.properties = {
        ...schema.properties,
        name: { anyOf: [{ type: "string" }, { type: "null" }] },
      };
    });

    expect(fields).not.toEqual(PUBLISHED.PublicModelRead);
    type Nullable = ModelOf<
      Mutate<ModelFields, "name", { required: true; nullable: true; type: "string" }>
    >;
    expectTypeOf<Reads<Nullable, PublicModelRead>>().toEqualTypeOf<false>();
  });

  it("fails a contract that widens a closed set", () => {
    const looks = [...(component(snapshot, "PreviewLook").enum ?? []), "neon"];

    expect(looks).not.toEqual(PUBLISHED.PreviewLook);
    type Widened = ModelOf<
      ModelFields,
      FileOf<FileFields>,
      Omit<Enums, "PreviewLook"> & { PreviewLook: Enums["PreviewLook"] | "neon" }
    >;
    expectTypeOf<Reads<Widened, PublicModelRead>>().toEqualTypeOf<false>();
  });

  it("fails a consumer that expects a field the share never publishes", () => {
    expect(describeObject(component(snapshot, "PublicFileRead"))).not.toHaveProperty("owner");
    expectTypeOf<Reads<ContractFile, PublicFileRead & { owner?: string }>>().toEqualTypeOf<false>();
  });
});
