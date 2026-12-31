import { afterEach, describe, expect, it, vi } from "vitest";
import {
  MAKERWORLD_ALLOWED_DOWNLOAD_HOSTS,
  MAKERWORLD_CHINA,
  MAKERWORLD_METADATA_ADAPTER_VERSION,
  MAKERWORLD_METADATA_FIXTURE_VERSION,
  MAKERWORLD_MAX_FILES,
  MAKERWORLD_MAX_RESPONSE_BYTES,
  downloadMakerWorldCandidate,
  isAllowedMakerWorldDownloadUrl,
  makerWorldCaptureFromMetadata,
  makerWorldFailureMessage,
  makerWorldProvider,
  parseMakerWorldMetadataResponse,
  requestMakerWorldLinksInMainWorld,
  requestMakerWorldMetadataInExtensionContext,
  requestMakerWorldMetadataInMainWorld,
  readBoundedMakerWorldResponse,
  selectMakerWorldCandidates,
  validateMakerWorldMetadataDto,
  validateMakerWorldResolvedLinks,
} from "../makerworld-capture.ts";
import { createProviderPage } from "../provider-adapter.ts";

const MAKERWORLD_DESIGN_SERVICE_V1_FIXTURE = {
  data: {
    id: "1234",
    defaultInstanceId: "instance-default",
    instances: [
      { id: "instance-default", name: "cube—高.3mf", fileSize: 12 },
      { id: "instance-alt", name: "cube-alt.3mf", fileSize: 24 },
    ],
  },
};

const MAKERWORLD_ROOT_DESIGN_FIXTURE = {
  id: "1574312",
  title: "Root design",
  designCreator: "Hiro Maker",
  license: "CC BY-NC 4.0",
  defaultInstanceId: "instance-1",
  instances: [
    { id: "instance-1", title: "First package" },
    { id: "instance-2", title: "Second package" },
    { id: "instance-3", title: "Third package" },
    { id: "instance-4", title: "Fourth package" },
  ],
};

function liveRootDesignWithUnrelatedPayload() {
  const unrelatedDepth: Record<string, unknown> = {};
  let cursor = unrelatedDepth;
  for (let index = 0; index < 9; index += 1) {
    cursor.next = {};
    cursor = cursor.next as Record<string, unknown>;
  }
  const wide = Array.from({ length: 29 }, () =>
    Array.from({ length: 29 }, () => ({ first: 1, second: 2, third: 3 })),
  );
  return {
    id: "1574312",
    title: "Root design",
    designCreator: { uid: "8901", name: "Hiro Maker", handle: "hiro-maker" },
    license: "CC BY-NC 4.0",
    instances: [
      { id: "instance-1", title: "First package" },
      { id: "instance-2", title: "Second package" },
      { id: "instance-3", title: "Third package" },
      { id: "instance-4", title: "Fourth package" },
    ],
    unrelated: {
      deep: unrelatedDepth,
      wide,
      extra: Array.from({ length: 29 }, (_, index) => index),
      padding: Array.from({ length: 11 }, () => 0),
    },
  };
}

function payloadMetrics(value: unknown) {
  const queue: Array<{ value: unknown; depth: number }> = [{ value, depth: 0 }];
  let nodes = 0;
  let maxDepth = 0;
  let maxArrayLength = 0;
  while (queue.length > 0) {
    const current = queue.shift();
    if (!current) throw new Error("Missing payload node");
    nodes += 1;
    maxDepth = Math.max(maxDepth, current.depth);
    if (Array.isArray(current.value)) {
      maxArrayLength = Math.max(maxArrayLength, current.value.length);
      for (const child of current.value) queue.push({ value: child, depth: current.depth + 1 });
    } else if (current.value !== null && typeof current.value === "object") {
      for (const child of Object.values(current.value))
        queue.push({ value: child, depth: current.depth + 1 });
    }
  }
  return { nodes, maxDepth, maxArrayLength };
}

function response(body: unknown, status = 200) {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("MakerWorld bounded capture", () => {
  it("maps a streamed metadata body over the supplied cap to response_too_large", async () => {
    const fetchImpl = vi.fn(
      async () =>
        new Response(
          new ReadableStream<Uint8Array>({
            start(controller) {
              controller.enqueue(new TextEncoder().encode('{"id":"1234"'));
              controller.enqueue(new Uint8Array(64));
              controller.close();
            },
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        ),
    );
    await expect(
      requestMakerWorldMetadataInExtensionContext({
        fetchImpl,
        endpoint: "https://makerworld.com/api/v1/design-service/design/1234",
        sourceItemId: "1234",
        fixtureVersion: MAKERWORLD_METADATA_FIXTURE_VERSION,
        maxResponseBytes: 16,
      }),
    ).resolves.toMatchObject({ ok: false, code: "response_too_large" });
  });

  it("enumerates shaped instances without choosing the default package", () => {
    const metadata = parseMakerWorldMetadataResponse(MAKERWORLD_DESIGN_SERVICE_V1_FIXTURE, "1234");

    expect(metadata.fixtureVersion).toBe(MAKERWORLD_METADATA_FIXTURE_VERSION);
    expect(metadata.files.map(({ id }) => id)).toEqual(["instance-default", "instance-alt"]);
    expect(selectMakerWorldCandidates(metadata.files, [])).toEqual([]);
    expect(selectMakerWorldCandidates(metadata.files, ["instance-alt"])).toEqual([
      metadata.files[1],
    ]);
    expect(JSON.stringify(metadata)).not.toContain("downloadUrl");
  });

  it("accepts the live root design shape and enumerates every package without preselection", () => {
    const metadata = parseMakerWorldMetadataResponse(MAKERWORLD_ROOT_DESIGN_FIXTURE, "1574312");

    expect(metadata.source).toMatchObject({
      title: "Root design",
      creatorName: "Hiro Maker",
      licenseCode: "CC BY-NC 4.0",
    });
    expect(metadata.files.map(({ id }) => id)).toEqual([
      "instance-1",
      "instance-2",
      "instance-3",
      "instance-4",
    ]);
    expect(metadata.files.map(({ filename }) => filename)).toEqual([
      "First package.3mf",
      "Second package.3mf",
      "Third package.3mf",
      "Fourth package.3mf",
    ]);
    expect(selectMakerWorldCandidates(metadata.files, [])).toEqual([]);
  });

  it("projects consumed live fields while ignoring an unrelated deep and wide payload", async () => {
    const fixture = liveRootDesignWithUnrelatedPayload();
    const metrics = payloadMetrics(fixture);
    expect(metrics.maxArrayLength).toBe(29);
    expect(metrics.maxDepth).toBe(11);
    expect(metrics.nodes).toBeGreaterThanOrEqual(3467);
    expect(metrics.nodes).toBeLessThan(3500);
    expect(JSON.stringify(fixture).length).toBeLessThan(512 * 1024);

    const metadata = parseMakerWorldMetadataResponse(fixture, "1574312");
    expect(metadata.source).toMatchObject({
      creatorId: "8901",
      creatorName: "Hiro Maker",
      licenseCode: "CC BY-NC 4.0",
    });
    expect(metadata.files).toHaveLength(4);
    expect(metadata.files.map(({ filename }) => filename)).toEqual([
      "First package.3mf",
      "Second package.3mf",
      "Third package.3mf",
      "Fourth package.3mf",
    ]);
    expect(JSON.stringify(metadata)).not.toContain("unrelated");

    vi.stubGlobal(
      "fetch",
      vi.fn(async () => response(fixture)),
    );
    const isolated = new Function(
      `return (${requestMakerWorldMetadataInMainWorld.toString()})`,
    )() as typeof requestMakerWorldMetadataInMainWorld;
    const result = await isolated({
      endpoint: "https://makerworld.com/api/v1/design-service/design/1574312",
      sourceItemId: "1574312",
      fixtureVersion: MAKERWORLD_METADATA_FIXTURE_VERSION,
      maxResponseBytes: MAKERWORLD_MAX_RESPONSE_BYTES,
    });
    expect(result).toMatchObject({
      ok: true,
      metadata: {
        source: { creatorId: "8901", creatorName: "Hiro Maker" },
        files: [
          { id: "instance-1", filename: "First package.3mf" },
          { id: "instance-2", filename: "Second package.3mf" },
          { id: "instance-3", filename: "Third package.3mf" },
          { id: "instance-4", filename: "Fourth package.3mf" },
        ],
      },
    });
    expect(JSON.stringify(result)).not.toContain("unrelated");
  });

  async function metadataOf(design: Record<string, unknown>) {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => response(design)),
    );
    const isolated = new Function(
      `return (${requestMakerWorldMetadataInMainWorld.toString()})`,
    )() as typeof requestMakerWorldMetadataInMainWorld;
    const result = await isolated({
      endpoint: "https://makerworld.com/api/v1/design-service/design/1574312",
      sourceItemId: "1574312",
      fixtureVersion: MAKERWORLD_METADATA_FIXTURE_VERSION,
      maxResponseBytes: MAKERWORLD_MAX_RESPONSE_BYTES,
    });
    expect(result.code).toBeUndefined();
    return validateMakerWorldMetadataDto(result.metadata, "1574312");
  }

  const profilesOf = async (design: Record<string, unknown>) => (await metadataOf(design)).files;

  it.each([
    ["Bambu P1/X1 w/ logo", "Bambu P1-X1 w- logo.3mf"],
    ["Back\\slash", "Back-slash.3mf"],
    ["sturdier grip v2.1", "sturdier grip v2.1.3mf"],
    ["Holder.Logo.12x36", "Holder.Logo.12x36.3mf"],
    ["only 3.5g", "only 3.5g.3mf"],
    ["cube.3MF", "cube.3MF"],
    [undefined, "1.3mf"],
  ])("downloads the profile titled %j as %j", async (title, filename) => {
    const design = { id: "1574312", instances: [{ id: "instance-1", title }] };
    expect((await profilesOf(design))[0]?.filename).toBe(filename);
    expect(parseMakerWorldMetadataResponse(design, "1574312").files[0]?.filename).toBe(filename);
  });

  it("reads a profile whose title, author or printer uses an angle bracket", async () => {
    const [file] = await profilesOf({
      id: "1574312",
      instances: [
        {
          id: "instance-1",
          title: "Prints in <3 hours",
          instanceCreator: { name: "Ana <3" },
          extention: { modelInfo: { compatibility: { devProductName: "<A1>" } } },
          instanceFilaments: [{ type: "PLA <matte>" }],
        },
      ],
    });
    expect(file).toMatchObject({
      filename: "Prints in -3 hours.3mf",
      profile: {
        name: "Prints in ‹3 hours",
        author: "Ana ‹3",
        printer: "‹A1>",
        materials: ["PLA ‹matte›"],
      },
    });
  });

  describe("a design MakerWorld translates", () => {
    const design = {
      id: "1574312",
      title: "褶皱丝绸大花瓶",
      titleTranslated: "Crinkled Silk Large Vase",
      summary: "<p>非常美丽的花瓶</p>",
      summaryTranslated: "<p>A very beautiful vase</p>",
      instances: [
        { id: "instance-1", title: "大 138mm", titleTranslated: "Large 138mm" },
        { id: "instance-2", title: "Small", titleTranslated: "" },
      ],
    };

    it("is captured in the language the page shows", async () => {
      vi.stubGlobal("document", { title: "Crinkled Silk Large Vase - MakerWorld" });
      const { source, files } = await metadataOf(design);
      expect(source).toMatchObject({
        title: "Crinkled Silk Large Vase",
        description: "A very beautiful vase",
      });
      expect(files).toMatchObject([
        { filename: "Large 138mm.3mf", profile: { name: "Large 138mm" } },
        { filename: "Small.3mf", profile: { name: "Small" } },
      ]);
    });

    it("keeps the original when the page shows the original", async () => {
      vi.stubGlobal("document", { title: "褶皱丝绸大花瓶 - MakerWorld" });
      const { source, files } = await metadataOf(design);
      expect(source).toMatchObject({ title: "褶皱丝绸大花瓶", description: "非常美丽的花瓶" });
      expect(files[0]).toMatchObject({ filename: "大 138mm.3mf", profile: { name: "大 138mm" } });
    });
  });

  it("captures the design's description as text without MakerWorld's boost box", async () => {
    const { source } = await metadataOf({
      id: "1574312",
      summary:
        "<boostme><boosttitle>Boost Me</boosttitle></boostme><h2>Assembly</h2><ul><li>4 &#34;M3&#34; screws</li><li>Glue</li></ul>",
      instances: [{ id: "instance-1" }],
    });
    expect(source.description).toBe('Assembly\n4 "M3" screws\nGlue');
  });

  it("captures the files of a design whose description is too long to keep", async () => {
    const { source, files } = await metadataOf({
      id: "1574312",
      summary: "x".repeat(1024 * 1024 + 1),
      instances: [{ id: "instance-1" }],
    });
    expect(source.description).toBeUndefined();
    expect(files).toHaveLength(1);
  });

  it("lists more profiles than one import takes", async () => {
    const instances = Array.from({ length: 95 }, (_, index) => ({
      id: `instance-${index}`,
      title: "0.2mm layer, 3 walls, 15% infill",
    }));
    expect(await profilesOf({ id: "1574312", instances })).toHaveLength(95);
  });

  it("reads the multi-megabyte listing of a popular design", async () => {
    const files = await profilesOf({
      id: "1574312",
      instances: [{ id: "instance-1", title: "First", extention: "x".repeat(4 * 1024 * 1024) }],
    });
    expect(files).toMatchObject([{ id: "instance-1", filename: "First.3mf" }]);
  });

  it.each(["filename", "fileName"])(
    "rejects a malicious explicit %s in both pure and serialized projections",
    async (field) => {
      const fixture = {
        id: "1574312",
        instances: [{ id: "instance-1", [field]: "\u0000escape.3mf" }],
      };
      expect(() => parseMakerWorldMetadataResponse(fixture, "1574312")).toThrow(/filename changed/);

      vi.stubGlobal(
        "fetch",
        vi.fn(async () => response(fixture)),
      );
      const isolated = new Function(
        `return (${requestMakerWorldMetadataInMainWorld.toString()})`,
      )() as typeof requestMakerWorldMetadataInMainWorld;
      await expect(
        isolated({
          endpoint: "https://makerworld.com/api/v1/design-service/design/1574312",
          sourceItemId: "1574312",
          fixtureVersion: MAKERWORLD_METADATA_FIXTURE_VERSION,
          maxResponseBytes: MAKERWORLD_MAX_RESPONSE_BYTES,
        }),
      ).resolves.toMatchObject({ ok: false, code: "contract_changed" });
    },
  );

  it("fails closed for changed, oversized, deep, duplicate, and invalid-size fixtures", () => {
    expect(() => parseMakerWorldMetadataResponse({ data: {} }, "1234")).toThrow();
    expect(() =>
      parseMakerWorldMetadataResponse(
        {
          data: {
            id: "1234",
            instances: Array.from({ length: MAKERWORLD_MAX_FILES + 1 }, (_, index) => ({
              id: `instance-${index}`,
              name: `${index}.3mf`,
            })),
          },
        },
        "1234",
      ),
    ).toThrow();
    const deep: Record<string, unknown> = {};
    let cursor = deep;
    for (let index = 0; index < 20; index += 1) {
      cursor.child = {};
      cursor = cursor.child as Record<string, unknown>;
    }
    expect(() => parseMakerWorldMetadataResponse(deep, "1234")).toThrow();
    expect(() =>
      parseMakerWorldMetadataResponse(
        {
          data: {
            id: "1234",
            instances: [
              { id: "same", name: "a.3mf" },
              { id: "same", name: "b.3mf" },
            ],
          },
        },
        "1234",
      ),
    ).toThrow();
    expect(() =>
      parseMakerWorldMetadataResponse(
        {
          data: {
            id: "1234",
            instances: [{ id: "large", name: "a.3mf", fileSize: 2 ** 40 }],
          },
        },
        "1234",
      ),
    ).toThrow();
  });

  it("revalidates the versioned DTO and exact selected link identity", () => {
    const dto = {
      fixtureVersion: MAKERWORLD_METADATA_FIXTURE_VERSION,
      sourceItemId: "1234",
      source: { title: "Cube" },
      files: [{ id: "instance-1", filename: "cube.3mf", fileType: "other" as const }],
    };
    expect(validateMakerWorldMetadataDto(dto, "1234")).toEqual(dto);
    const selected = dto.files;
    const links = [{ id: "instance-1", url: "https://makerworld.bblmw.com/cube.3mf?sig=x" }];
    expect(validateMakerWorldResolvedLinks(selected, links)).toEqual(links);
    expect(() => validateMakerWorldResolvedLinks(selected, [])).toThrow();
    expect(() =>
      validateMakerWorldResolvedLinks(selected, [...links, { id: "extra", url: links[0].url }]),
    ).toThrow();
    expect(() =>
      validateMakerWorldResolvedLinks(selected, [
        { id: "instance-1", url: "https://evil.example/cube.3mf" },
      ]),
    ).toThrow();
    expect(isAllowedMakerWorldDownloadUrl("http://makerworld.bblmw.com/file")).toBe(false);
    expect(isAllowedMakerWorldDownloadUrl("https://makerworld.bblmw.com/file")).toBe(true);
    expect(isAllowedMakerWorldDownloadUrl("https://evil.makerworld.com/file")).toBe(false);
  });

  it("builds only normalized source metadata and keeps the adapter version explicit", () => {
    const capture = makerWorldCaptureFromMetadata(
      {
        fixtureVersion: MAKERWORLD_METADATA_FIXTURE_VERSION,
        sourceItemId: "1234",
        source: { title: "Cube", creatorName: "Maker" },
        files: [{ id: "instance-1", filename: "cube—高.3mf", fileType: "other" }],
      },
      "https://makerworld.com/en/models/1234-cube",
      "Cube",
    );
    expect(capture.source.adapter_version).toBe(MAKERWORLD_METADATA_ADAPTER_VERSION);
    expect(capture.candidates[0]?.filename).toBe("cube—高.3mf");
    expect(JSON.stringify(capture)).not.toContain("downloadUrl");
  });
});

describe("MakerWorld MAIN-world seams", () => {
  it("returns a normalized fixture without exposing the provider payload", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () =>
        response({
          data: {
            ...MAKERWORLD_DESIGN_SERVICE_V1_FIXTURE.data,
            defaultInstanceId: "instance-default",
            instances: [{ id: "instance-default", name: "cube.3mf", fileSize: 4 }],
          },
        }),
      ),
    );
    const isolated = new Function(
      `return (${requestMakerWorldMetadataInMainWorld.toString()})`,
    )() as typeof requestMakerWorldMetadataInMainWorld;
    const result = await isolated({
      endpoint: "https://makerworld.com/api/v1/design-service/design/1234",
      sourceItemId: "1234",
      fixtureVersion: MAKERWORLD_METADATA_FIXTURE_VERSION,
      maxResponseBytes: 512 * 1024,
    });
    expect(result.ok).toBe(true);
    expect(JSON.stringify(result)).not.toContain('"instances"');
    expect(JSON.stringify(result)).not.toContain('"defaultInstanceId"');
  });

  it("parses the serialized MAIN-world seam when the design is returned at the JSON root", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => response(MAKERWORLD_ROOT_DESIGN_FIXTURE)),
    );
    const isolated = new Function(
      `return (${requestMakerWorldMetadataInMainWorld.toString()})`,
    )() as typeof requestMakerWorldMetadataInMainWorld;

    const result = await isolated({
      endpoint: "https://makerworld.com/api/v1/design-service/design/1574312",
      sourceItemId: "1574312",
      fixtureVersion: MAKERWORLD_METADATA_FIXTURE_VERSION,
      maxResponseBytes: MAKERWORLD_MAX_RESPONSE_BYTES,
    });

    expect(result).toMatchObject({
      ok: true,
      metadata: {
        sourceItemId: "1574312",
        source: {
          title: "Root design",
          creatorName: "Hiro Maker",
          licenseCode: "CC BY-NC 4.0",
        },
        files: [
          { id: "instance-1" },
          { id: "instance-2" },
          { id: "instance-3" },
          { id: "instance-4" },
        ],
      },
    });
  });

  it("keeps all packages when a profile name starts with a greater-than comparison", async () => {
    const sourceItemId = "2764687";
    const name = ">14h, 460g, Variable Schichthöhe";
    vi.stubGlobal(
      "fetch",
      vi.fn(async () =>
        response({
          id: 2764687,
          defaultInstanceId: 3069924,
          instances: [
            { id: 3069924, title: "Pick your size" },
            { id: 4221296, title: name },
          ],
        }),
      ),
    );
    const result = await requestMakerWorldMetadataInMainWorld({
      endpoint: "https://makerworld.com/api/v1/design-service/design/2764687",
      sourceItemId,
      fixtureVersion: MAKERWORLD_METADATA_FIXTURE_VERSION,
      maxResponseBytes: MAKERWORLD_MAX_RESPONSE_BYTES,
    });

    expect(validateMakerWorldMetadataDto(result.metadata, sourceItemId).files).toMatchObject([
      { id: "3069924" },
      { id: "4221296", profile: { name } },
    ]);
  });

  it("rejects an actual streamed metadata body above the response limit", async () => {
    const chunk = new Uint8Array(MAKERWORLD_MAX_RESPONSE_BYTES);
    const fetchImpl = vi.fn(
      async () =>
        new Response(
          new ReadableStream({
            start(controller) {
              controller.enqueue(chunk);
              controller.enqueue(new Uint8Array([0]));
              controller.close();
            },
          }),
        ),
    );
    vi.stubGlobal("fetch", fetchImpl);
    const isolated = new Function(
      `return (${requestMakerWorldMetadataInMainWorld.toString()})`,
    )() as typeof requestMakerWorldMetadataInMainWorld;
    await expect(
      isolated({
        endpoint: "https://makerworld.com/api/v1/design-service/design/1234",
        sourceItemId: "1234",
        fixtureVersion: MAKERWORLD_METADATA_FIXTURE_VERSION,
        maxResponseBytes: MAKERWORLD_MAX_RESPONSE_BYTES,
      }),
    ).resolves.toMatchObject({ ok: false, code: "response_too_large" });
    expect(fetchImpl).toHaveBeenCalledTimes(1);
  });

  it("resolves only selected links and rejects an unsafe final URL", async () => {
    const fetchImpl = vi.fn(async () =>
      response({ url: "https://evil.example/cube.3mf?signature=secret" }),
    );
    vi.stubGlobal("fetch", fetchImpl);
    const isolated = new Function(
      `return (${requestMakerWorldLinksInMainWorld.toString()})`,
    )() as typeof requestMakerWorldLinksInMainWorld;
    const result = await isolated({
      endpoint: "https://makerworld.com/api/v1/design-service/instance",
      selectedIds: ["instance-1"],
      downloadHosts: MAKERWORLD_ALLOWED_DOWNLOAD_HOSTS,
      maxResponseBytes: 512 * 1024,
    });
    expect(result).toMatchObject({ ok: false, code: "contract_changed" });
    expect(fetchImpl).toHaveBeenCalledTimes(1);
  });

  it("resolves an exact selected subset using the known data.url response shape", async () => {
    const requested: string[] = [];
    const requestOptions: RequestInit[] = [];
    const fetchImpl = vi.fn(async (input: RequestInfo | URL, options?: RequestInit) => {
      const url = String(input);
      requested.push(url);
      requestOptions.push(options ?? {});
      const id = url.includes("instance-alt") ? "instance-alt" : "instance-default";
      return response({
        data: { url: `https://makerworld.bblmw.com/${id}.3mf?signature=ephemeral` },
      });
    });
    vi.stubGlobal("fetch", fetchImpl);
    const isolated = new Function(
      `return (${requestMakerWorldLinksInMainWorld.toString()})`,
    )() as typeof requestMakerWorldLinksInMainWorld;
    const result = await isolated({
      endpoint: "https://makerworld.com/api/v1/design-service/instance",
      selectedIds: ["instance-alt", "instance-default"],
      downloadHosts: MAKERWORLD_ALLOWED_DOWNLOAD_HOSTS,
      maxResponseBytes: MAKERWORLD_MAX_RESPONSE_BYTES,
    });
    expect(result).toMatchObject({
      ok: true,
      links: [
        { id: "instance-alt", url: expect.stringContaining("signature=ephemeral") },
        { id: "instance-default", url: expect.stringContaining("signature=ephemeral") },
      ],
    });
    expect(requested).toEqual([
      "https://makerworld.com/api/v1/design-service/instance/instance-alt/f3mf?type=download",
      "https://makerworld.com/api/v1/design-service/instance/instance-default/f3mf?type=download",
    ]);
    expect(requestOptions[0]?.headers).toMatchObject({
      Accept: "*/*",
      "Content-Type": "application/json",
      "X-BBL-App-Source": "makerworld",
      "X-BBL-Client-Name": "MakerWorld",
      "X-BBL-Client-Type": "web",
      "X-BBL-Client-Version": "00.00.00.01",
    });
    expect(JSON.stringify(result)).toContain("signature=ephemeral");
  });

  it("directs a challenged MakerWorld download to manual recovery", () => {
    expect(makerWorldFailureMessage("challenge")).toContain("asking you to confirm you are human");
    expect(makerWorldFailureMessage("challenge")).toContain("Download the selected 3MF");
    expect(makerWorldFailureMessage("challenge")).toContain("attach it below");
  });

  it.each(["response_too_large", "response_too_deep", "too_many_files"] as const)(
    "blames the size of the listing for %s",
    (code) => {
      expect(makerWorldFailureMessage(code)).toBe(
        "This model's listing is too large for PrintStash to read. Download the 3MF from MakerWorld, then attach it here.",
      );
    },
  );

  it("accepts the current root-level url response shape", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () =>
        response({
          url: "https://makerworld.bblmw.com/1656140.3mf?signature=ephemeral",
        }),
      ),
    );
    const isolated = new Function(
      `return (${requestMakerWorldLinksInMainWorld.toString()})`,
    )() as typeof requestMakerWorldLinksInMainWorld;

    await expect(
      isolated({
        endpoint: "https://makerworld.com/api/v1/design-service/instance",
        selectedIds: ["1656140"],
        downloadHosts: MAKERWORLD_ALLOWED_DOWNLOAD_HOSTS,
        maxResponseBytes: MAKERWORLD_MAX_RESPONSE_BYTES,
      }),
    ).resolves.toEqual({
      ok: true,
      links: [
        {
          id: "1656140",
          url: "https://makerworld.bblmw.com/1656140.3mf?signature=ephemeral",
        },
      ],
    });
  });

  it("classifies MakerWorld HTTP 418 as a browser challenge", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => response({}, 418)),
    );
    const isolated = new Function(
      `return (${requestMakerWorldLinksInMainWorld.toString()})`,
    )() as typeof requestMakerWorldLinksInMainWorld;

    await expect(
      isolated({
        endpoint: "https://makerworld.com/api/v1/design-service/instance",
        selectedIds: ["1656140"],
        downloadHosts: MAKERWORLD_ALLOWED_DOWNLOAD_HOSTS,
        maxResponseBytes: MAKERWORLD_MAX_RESPONSE_BYTES,
      }),
    ).resolves.toMatchObject({ ok: false, code: "challenge" });
  });

  it("rejects an unsafe final redirect and accepts a bounded allowlisted stream", async () => {
    const candidate = {
      id: "instance-alt",
      filename: "cube-alt.3mf",
      fileType: "other" as const,
      sizeBytes: 4,
    };
    const unsafeResponse = new Response("mesh", {
      headers: { "Content-Length": "4" },
    });
    Object.defineProperty(unsafeResponse, "url", {
      configurable: true,
      value: "https://evil.example/cube-alt.3mf",
    });
    await expect(
      downloadMakerWorldCandidate({
        candidate,
        link: "https://makerworld.bblmw.com/cube-alt.3mf?signature=ephemeral",
        fetchImpl: vi.fn(async () => unsafeResponse),
      }),
    ).rejects.toThrow(/unsafe host/);

    const allowedResponse = new Response("mesh", {
      headers: { "Content-Length": "4", "Content-Type": "model/3mf" },
    });
    Object.defineProperty(allowedResponse, "url", {
      configurable: true,
      value: "https://makerworld.bblmw.com/cube-alt.3mf",
    });
    const granted: string[] = [];
    const downloaded = await downloadMakerWorldCandidate({
      candidate,
      link: "https://makerworld.bblmw.com/cube-alt.3mf?signature=ephemeral",
      fetchImpl: vi.fn(async () => allowedResponse),
      ensureOriginPermission: async (origin) => {
        granted.push(origin);
      },
    });
    expect(downloaded.file.size).toBe(4);
    expect(granted).toEqual(["https://makerworld.bblmw.com/*"]);
  });

  it("aborts a provider download on timeout before bytes arrive", async () => {
    const controller = new AbortController();
    const fetchImpl = vi.fn(
      async (_input: URL | RequestInfo, init?: RequestInit): Promise<Response> => {
        const signal = init?.signal;
        if (!signal) throw new Error("missing abort signal");
        return new Promise<Response>((_resolve, reject) => {
          if (signal.aborted) {
            reject(new DOMException("The operation was aborted.", "AbortError"));
            return;
          }
          signal.addEventListener(
            "abort",
            () => reject(new DOMException("The operation was aborted.", "AbortError")),
            { once: true },
          );
        });
      },
    );
    const pending = downloadMakerWorldCandidate({
      candidate: {
        id: "instance-alt",
        filename: "cube-alt.3mf",
        fileType: "other",
        sizeBytes: 4,
      },
      link: "https://makerworld.bblmw.com/cube-alt.3mf?signature=ephemeral",
      fetchImpl,
      signal: controller.signal,
      ensureOriginPermission: async () => {},
    });
    setTimeout(() => controller.abort(), 0);
    await expect(pending).rejects.toThrow("aborted");
    expect(fetchImpl).toHaveBeenCalledTimes(1);
    expect(fetchImpl.mock.calls[0]?.[1]?.signal?.aborted).toBe(true);
  });

  it("caps streamed package bytes and detects changed declared sizes", async () => {
    const changed = new Response(new Uint8Array([1, 2, 3]), {
      headers: { "Content-Length": "4" },
    });
    await expect(readBoundedMakerWorldResponse(changed, 4)).rejects.toThrow(/size changed/);
    const oversized = new Response(
      new ReadableStream({
        start(controller) {
          controller.enqueue(new Uint8Array(512 * 1024 * 1024 + 1));
          controller.close();
        },
      }),
    );
    await expect(readBoundedMakerWorldResponse(oversized)).rejects.toThrow(/too large/);
  });
});

describe("MakerWorld China", () => {
  const url = "https://makerworld.com.cn/zh/models/1234-cube";
  const visible = { pageTitle: "鞋架 - MakerWorld", challengeDetected: false, jsonLd: [] };

  function chinaPage(link: string) {
    const requested: string[] = [];
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL) => {
        requested.push(String(input));
        return String(input).includes("/instance/")
          ? response({ url: link })
          : response(MAKERWORLD_DESIGN_SERVICE_V1_FIXTURE);
      }),
    );
    const page = createProviderPage({
      browser: {
        scripting: {
          executeScript: async ({ func, args }: { func: Function; args: unknown[] }) => [
            { frameId: 0, result: await func(...args) },
          ],
        },
        permissions: { contains: async () => true, request: async () => true },
      } as never,
      tabId: 7,
      url,
      title: visible.pageTitle,
      signal: new AbortController().signal,
    });
    return { page, requested };
  }

  it("captures a design as its own provider", async () => {
    const { page } = chinaPage("");

    const draft = await makerWorldProvider(MAKERWORLD_CHINA).discover(page, visible);

    expect(draft.source).toMatchObject({
      provider: "makerworld_cn",
      canonical_url: url,
      source_item_id: "1234",
    });
    expect(draft.candidates.map((file) => file.id)).toEqual(["instance-default", "instance-alt"]);
  });

  it("asks only its own site for the selected package", async () => {
    const link = "https://makerworld.bblmw.cn/cube.3mf?signature=ephemeral";
    const { page, requested } = chinaPage(link);
    const provider = makerWorldProvider(MAKERWORLD_CHINA);
    const draft = await provider.discover(page, visible);

    const links = await provider.resolve(page, draft, [draft.candidates[0]]);

    expect([...links]).toEqual([["instance-default", link]]);
    expect(requested).toEqual([
      "https://makerworld.com.cn/api/v1/design-service/design/1234",
      "https://makerworld.com.cn/api/v1/design-service/instance/instance-default/f3mf?type=download",
    ]);
  });

  it("downloads the package from its own file host", async () => {
    const link = "https://makerworld.bblmw.cn/cube.3mf?signature=ephemeral";

    const downloaded = await downloadMakerWorldCandidate({
      candidate: { id: "1", filename: "cube.3mf", fileType: "other" },
      link,
      site: MAKERWORLD_CHINA,
      fetchImpl: vi.fn(async () => new Response("mesh")),
    });

    expect(downloaded).toMatchObject({ id: "1", filename: "cube.3mf", mediaType: "model/3mf" });
  });

  it("asks for a manual file when the page checks for a person", async () => {
    const { page, requested } = chinaPage("");

    const draft = await makerWorldProvider(MAKERWORLD_CHINA).discover(page, {
      ...visible,
      challengeDetected: true,
    });

    expect(draft).toMatchObject({
      state: "manual_file_required",
      source: { provider: "makerworld_cn" },
    });
    expect(requested).toEqual([]);
  });

  it("refuses a package link outside its own hosts", async () => {
    const { page } = chinaPage("https://files.example/cube.3mf");
    const provider = makerWorldProvider(MAKERWORLD_CHINA);
    const draft = await provider.discover(page, visible);

    await expect(provider.resolve(page, draft, [draft.candidates[0]])).rejects.toMatchObject({
      providerCode: "contract_changed",
      recovery: "attach_file",
    });
  });
});
