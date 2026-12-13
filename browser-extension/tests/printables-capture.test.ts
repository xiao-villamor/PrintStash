import { afterEach, describe, expect, it, vi } from "vitest";

import { CaptureFailure } from "../capture-failure.ts";
import {
  downloadPrintablesCandidate,
  PRINTABLES_LINK_MUTATION,
  PRINTABLES_METADATA_FIXTURE_VERSION,
  PRINTABLES_METADATA_QUERY,
  parsePrintablesMetadataResponse,
  printablesLinksFromPage,
  readBoundedPrintablesResponse,
  requestPrintablesMetadataInExtensionContext,
  requestPrintablesLinksInMainWorld,
  requestPrintablesMetadataInMainWorld,
  selectedGroups,
  validatePrintablesResolvedLinks,
  validatePrintablesMetadataDto,
  type PrintablesSelectedFile,
} from "../printables-capture.ts";

const sourceItemId = "3161";

function metadataPayload() {
  return {
    data: {
      print: {
        id: sourceItemId,
        name: "3DBenchy",
        description: "<p>A bounded <strong>description</strong>.</p><script>drop()</script>",
        summary: "A short summary that should not replace the description",
        datePublished: "2026-08-20T10:20:30Z",
        modified: "2026-08-21T11:22:33Z",
        user: {
          id: "ada-7",
          publicUsername: "Ada Maker",
          handle: "ada-maker",
        },
        tags: [{ name: " Calibration " }, { name: "boat" }, { name: "boat" }],
        license: {
          name: "CC-BY-4.0",
        },
        stls: [{ id: "stl-1", name: "benchy.stl", fileSize: 42 }],
        gcodes: [{ id: "gcode-1", name: "benchy.gcode", fileSize: "43" }],
        slas: [{ id: "sla-1", name: "benchy.sla" }],
        otherFiles: [
          { id: "mesh-3mf", name: "船体.3mf", fileSize: 44 },
          { id: "notes", name: "README.txt", fileSize: null },
        ],
      },
    },
  };
}

function response(body: unknown, status = 200) {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

const selected: PrintablesSelectedFile[] = [
  { id: "stl-1", filename: "benchy.stl", fileType: "stl", sizeBytes: 42 },
  { id: "mesh-3mf", filename: "船体.3mf", fileType: "other", sizeBytes: 44 },
  { id: "gcode-1", filename: "benchy.gcode", fileType: "gcode", sizeBytes: 43 },
];

afterEach(() => {
  vi.unstubAllGlobals();
  document.title = "";
});

describe("Printables metadata contract", () => {
  it("maps a streamed metadata body over the supplied cap to response_too_large", async () => {
    const fetchImpl = vi.fn(
      async () =>
        new Response(
          new ReadableStream<Uint8Array>({
            start(controller) {
              controller.enqueue(new TextEncoder().encode('{"data":'));
              controller.enqueue(new Uint8Array(64));
              controller.close();
            },
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        ),
    );
    await expect(
      requestPrintablesMetadataInExtensionContext({
        fetchImpl,
        endpoint: "https://api.printables.com/graphql/",
        query: PRINTABLES_METADATA_QUERY,
        sourceItemId,
        fixtureVersion: PRINTABLES_METADATA_FIXTURE_VERSION,
        maxResponseBytes: 16,
      }),
    ).resolves.toMatchObject({ ok: false, code: "response_too_large" });
  });

  it("normalizes every provider file bucket, Unicode names, and source allowlist", () => {
    const result = parsePrintablesMetadataResponse(metadataPayload(), sourceItemId);
    expect(result).toEqual({
      fixtureVersion: PRINTABLES_METADATA_FIXTURE_VERSION,
      sourceItemId,
      source: {
        title: "3DBenchy",
        description: "A bounded description.",
        creatorName: "Ada Maker",
        creatorId: "ada-7",
        creatorUrl: "https://www.printables.com/@ada-maker",
        licenseCode: "CC-BY-4.0",
        tags: ["calibration", "boat"],
        publishedAt: "2026-08-20T10:20:30Z",
        updatedAt: "2026-08-21T11:22:33Z",
      },
      files: [
        { id: "stl-1", filename: "benchy.stl", fileType: "stl", sizeBytes: 42 },
        { id: "gcode-1", filename: "benchy.gcode", fileType: "gcode", sizeBytes: 43 },
        { id: "sla-1", filename: "benchy.sla", fileType: "sla" },
        { id: "mesh-3mf", filename: "船体.3mf", fileType: "other", sizeBytes: 44 },
        { id: "notes", filename: "README.txt", fileType: "other" },
      ],
    });
    expect(JSON.stringify(result)).not.toContain("tracking=discarded");
    expect(JSON.stringify(result)).not.toMatch(/signed|download|link/i);
  });

  it("keeps the metadata operation aligned with the verified Printables schema", () => {
    expect(PRINTABLES_METADATA_QUERY.replace(/\s+/g, " ").trim()).toBe(
      "query ($id: ID!) { print(id: $id) { id name description summary datePublished modified user { id publicUsername handle } tags { name } license { name } stls { id name fileSize } gcodes { id name fileSize } slas { id name fileSize } otherFiles { id name fileSize } downloadPacks { id fileType fileSize } } }",
    );
  });

  it("sends the verified ModelFiles GraphQL envelope", async () => {
    const fetchImpl = vi.fn(async (_input: URL | RequestInfo, _init?: RequestInit) =>
      response(metadataPayload()),
    );
    await expect(
      requestPrintablesMetadataInExtensionContext({
        fetchImpl,
        endpoint: "https://api.printables.com/graphql/",
        query: PRINTABLES_METADATA_QUERY,
        sourceItemId,
        fixtureVersion: PRINTABLES_METADATA_FIXTURE_VERSION,
        maxResponseBytes: 512 * 1024,
      }),
    ).resolves.toMatchObject({ ok: true });
    const request = JSON.parse(String(fetchImpl.mock.calls[0]?.[1]?.body));
    expect(request).toEqual({
      query: PRINTABLES_METADATA_QUERY,
      variables: { id: sourceItemId },
    });
  });

  it("sends the exact confirmation mutation variables with the tab's session", async () => {
    expect(PRINTABLES_LINK_MUTATION).not.toContain("fileId");
    const fetchImpl = vi.fn(async (_input: URL | RequestInfo, _init?: RequestInit) =>
      response({
        data: {
          getDownloadLink: {
            ok: true,
            output: {
              files: selected.map((file) => ({
                id: file.id,
                link: `https://media.printables.com/${file.id}?signature=secret`,
              })),
            },
          },
        },
      }),
    );
    vi.stubGlobal("fetch", fetchImpl);
    await expect(
      requestPrintablesLinksInMainWorld({
        endpoint: "https://api.printables.com/graphql/",
        query: PRINTABLES_LINK_MUTATION,
        sourceItemId,
        groups: selectedGroups(selected),
        maxResponseBytes: 512 * 1024,
      }),
    ).resolves.toMatchObject({ ok: true });
    const init = fetchImpl.mock.calls[0]?.[1];
    // Printables checks the session for automatic downloads (#767).
    expect(init?.credentials).toBe("include");
    expect(JSON.parse(String(init?.body))).toEqual({
      query: PRINTABLES_LINK_MUTATION,
      variables: {
        printId: sourceItemId,
        source: "model_detail",
        files: selectedGroups(selected),
      },
    });
    expect(JSON.stringify(init?.headers)).not.toMatch(/authorization|cookie/i);
  });

  it("maps verified creator, tags, dates, and sanitized description without page JSON-LD", () => {
    const result = parsePrintablesMetadataResponse(
      {
        data: {
          print: {
            id: sourceItemId,
            name: "Live Printables model",
            description:
              "<p>Visible <em>description</em></p><p>Second paragraph</p><style>.x{}</style>",
            summary: "Summary fallback",
            datePublished: "2026-08-20",
            modified: "2026-08-21",
            user: { id: "user-7", publicUsername: "Maker", handle: "maker" },
            tags: [{ name: "speedboat" }, { name: "calibration" }],
            license: { name: "CC BY 4.0" },
            stls: [{ id: "live-stl", name: "live.stl", fileSize: 7 }],
          },
        },
      },
      sourceItemId,
    );

    expect(result.source).toEqual({
      title: "Live Printables model",
      description: "Visible description\nSecond paragraph",
      creatorName: "Maker",
      creatorId: "user-7",
      creatorUrl: "https://www.printables.com/@maker",
      tags: ["speedboat", "calibration"],
      publishedAt: "2026-08-20",
      updatedAt: "2026-08-21",
      licenseCode: "CC BY 4.0",
    });
  });

  it("rejects oversized or unsafe HTML instead of persisting provider markup", () => {
    const result = parsePrintablesMetadataResponse(
      {
        data: {
          print: {
            id: sourceItemId,
            name: "Safe model",
            description: `<p>${"x".repeat(65 * 1024)}</p>`,
            summary: "Safe summary",
            user: { id: "user-7", publicUsername: "Maker", handle: "maker" },
            tags: [{ name: "<script>bad</script>" }],
            license: { name: "CC BY 4.0" },
            stls: [{ id: "live-stl", name: "live.stl", fileSize: 7 }],
          },
        },
      },
      sourceItemId,
    );

    expect(result.source.description).toBe("Safe summary");
    expect(result.source.tags).toBeUndefined();
    expect(JSON.stringify(result)).not.toMatch(/<script>|drop\(\)/i);
  });

  it("drops unclosed script and style blocks after preserving safe paragraphs", () => {
    const parse = (description: string) =>
      parsePrintablesMetadataResponse(
        {
          data: {
            print: {
              id: sourceItemId,
              name: "Safe model",
              description,
              license: { name: "CC BY 4.0" },
              stls: [{ id: "live-stl", name: "live.stl", fileSize: 7 }],
            },
          },
        },
        sourceItemId,
      ).source.description;

    expect(parse("<p>First paragraph</p><p>Second paragraph</p><script>leaked()")).toBe(
      "First paragraph\nSecond paragraph",
    );
    expect(
      parse("<p>First paragraph</p><p>Second paragraph</p><style>.secret { color: red; }"),
    ).toBe("First paragraph\nSecond paragraph");
  });

  it("fails closed for changed, oversized, deep, duplicate, and invalid-size responses", () => {
    expect(() => parsePrintablesMetadataResponse({ data: {} }, sourceItemId)).toThrow();
    expect(() =>
      parsePrintablesMetadataResponse(
        {
          data: {
            print: {
              id: sourceItemId,
              stls: Array.from({ length: 5001 }, (_, index) => ({
                id: String(index),
                name: `${index}.stl`,
              })),
            },
          },
        },
        sourceItemId,
      ),
    ).toThrow();
    const deep: Record<string, unknown> = {};
    let cursor = deep;
    for (let index = 0; index < 20; index += 1) {
      cursor.child = {};
      cursor = cursor.child as Record<string, unknown>;
    }
    expect(() => parsePrintablesMetadataResponse(deep, sourceItemId)).toThrow();
    expect(() =>
      parsePrintablesMetadataResponse(
        {
          data: {
            print: {
              id: sourceItemId,
              stls: [{ id: "same", name: "a.stl" }],
              gcodes: [{ id: "same", name: "b.gcode" }],
            },
          },
        },
        sourceItemId,
      ),
    ).toThrow();
    expect(() =>
      parsePrintablesMetadataResponse(
        {
          data: {
            print: { id: sourceItemId, stls: [{ id: "a", name: "a.stl", fileSize: 2 ** 40 }] },
          },
        },
        sourceItemId,
      ),
    ).toThrow();
  });

  /** A set the size of "1300 Miniature People": too many files to send one by one. */
  const largeModel = (stls: number, downloadPacks: unknown[] = []) => ({
    data: {
      print: {
        id: sourceItemId,
        name: "Miniature people",
        stls: Array.from({ length: stls }, (_, index) => ({
          id: String(index + 1),
          name: `${index}.stl`,
          fileSize: 10,
        })),
        downloadPacks,
      },
    },
  });
  const packs = [
    { id: "802", fileType: "OTHER_FILES", fileSize: 4096 },
    { id: "801", fileType: "MODEL_FILES", fileSize: 94_029_306 },
  ];
  const modelPack = {
    id: "pack:801",
    filename: "Model files.zip",
    fileType: "pack",
    listedBytes: 94_029_306,
  };

  it("offers individually searchable files beside large model archives", () => {
    const { files } = parsePrintablesMetadataResponse(largeModel(1286, packs), sourceItemId);

    expect(files.slice(0, 2)).toEqual([
      modelPack,
      { id: "pack:802", filename: "Other files.zip", fileType: "pack", listedBytes: 4096 },
    ]);
    expect(files).toHaveLength(1288);
    expect(files.at(-1)?.filename).toBe("1285.stl");
  });

  it("leaves out a ZIP larger than the extension can transfer", () => {
    const { files } = parsePrintablesMetadataResponse(
      largeModel(1286, [{ id: "802", fileType: "OTHER_FILES", fileSize: 686_125_558 }, packs[1]]),
      sourceItemId,
    );

    expect(files.filter((file) => file.fileType === "pack")).toEqual([modelPack]);
  });

  it("offers the ZIPs beside the files once one import cannot take them all", () => {
    const { files } = parsePrintablesMetadataResponse(largeModel(65, packs), sourceItemId);

    expect(files).toHaveLength(67);
    expect(files[0]).toEqual(modelPack);
  });

  it("lists only the files when one import can take them all", () => {
    const { files } = parsePrintablesMetadataResponse(largeModel(64, packs), sourceItemId);

    expect(files.map((file) => file.fileType)).toEqual(Array(64).fill("stl"));
  });

  it("lists large models without packs", async () => {
    const result = await requestPrintablesMetadataInExtensionContext({
      fetchImpl: async () => response(largeModel(1286)),
      endpoint: "https://api.printables.com/graphql/",
      query: PRINTABLES_METADATA_QUERY,
      sourceItemId,
      fixtureVersion: PRINTABLES_METADATA_FIXTURE_VERSION,
      maxResponseBytes: 512 * 1024,
    });

    expect(result.ok && result.metadata?.files).toHaveLength(1286);
  });

  it("accepts a bounded 4588-part Printables collection", () => {
    const metadata = parsePrintablesMetadataResponse(largeModel(4588, packs), sourceItemId);
    const files = validatePrintablesMetadataDto(metadata, sourceItemId).files;
    expect(files).toHaveLength(4590);
    expect(files.at(-1)?.filename).toBe("4587.stl");
  });

  it("bounds unrelated arrays independent of published file counts", () => {
    const { print } = largeModel(1).data;
    expect(() =>
      parsePrintablesMetadataResponse(
        { data: { print: { ...print, tags: Array(4097).fill({ name: "tag" }) } } },
        sourceItemId,
      ),
    ).toThrow("too deep");
  });

  it("enforces the file total across Printables buckets", () => {
    const { print } = largeModel(5000).data;
    expect(() =>
      parsePrintablesMetadataResponse(
        { data: { print: { ...print, gcodes: [{ id: "g1", name: "one.gcode" }] } } },
        sourceItemId,
      ),
    ).toThrow("too many Printables files");
  });

  it("asks Printables for a ZIP by its pack id and takes the answered link", async () => {
    const fetchImpl = vi.fn(async (_input: URL | RequestInfo, _init?: RequestInit) =>
      response({
        data: {
          getDownloadLink: {
            ok: true,
            output: { link: "https://files.printables.com/pack.zip?signature=secret", files: null },
          },
        },
      }),
    );
    vi.stubGlobal("fetch", fetchImpl);
    const page = await requestPrintablesLinksInMainWorld({
      endpoint: "https://api.printables.com/graphql/",
      query: PRINTABLES_LINK_MUTATION,
      sourceItemId,
      packId: "801",
      maxResponseBytes: 512 * 1024,
    });

    const links = printablesLinksFromPage(
      [{ id: "pack:801", filename: "Model files.zip", fileType: "pack" }],
      page,
    );

    expect(JSON.parse(String(fetchImpl.mock.calls[0]?.[1]?.body)).variables).toEqual({
      printId: sourceItemId,
      source: "model_detail",
      fileType: "pack",
      id: "801",
    });
    expect(links).toEqual([
      { id: "pack:801", url: "https://files.printables.com/pack.zip?signature=secret" },
    ]);
  });

  it("refuses a ZIP link outside Printables", () => {
    expect(() =>
      printablesLinksFromPage([{ id: "pack:801", filename: "Model files.zip", fileType: "pack" }], {
        ok: true,
        payload: {
          data: {
            getDownloadLink: { ok: true, output: { link: "https://attacker.example/a.zip" } },
          },
        },
      }),
    ).toThrow(CaptureFailure);
  });

  it("downloads a ZIP whose listed size is only a guide", async () => {
    const file = await downloadPrintablesCandidate(
      { ...modelPack, fileType: "pack" },
      "https://files.printables.com/pack.zip",
      { signal: new AbortController().signal, progress: () => {} },
      async () => new Response(new Uint8Array(7)),
    );

    expect([file.filename, file.mediaType, file.file.size]).toEqual([
      "Model files.zip",
      "application/zip",
      7,
    ]);
  });

  it("groups confirmation IDs by provider file type in first-selection order", () => {
    expect(selectedGroups(selected)).toEqual([
      { fileType: "stl", ids: ["stl-1"] },
      { fileType: "other", ids: ["mesh-3mf"] },
      { fileType: "gcode", ids: ["gcode-1"] },
    ]);
  });

  it("rejects unsafe, missing, extra, duplicate, and malformed signed-link mappings", () => {
    const links = selected.map((file) => ({
      id: file.id,
      link: `https://media.printables.com/${file.id}`,
    }));
    expect(validatePrintablesResolvedLinks(selected, links).map((item) => item.id)).toEqual(
      selected.map((file) => file.id),
    );
    expect(() => validatePrintablesResolvedLinks(selected, links.slice(1))).toThrow();
    expect(() =>
      validatePrintablesResolvedLinks(selected, [...links, { id: "extra", link: links[0].link }]),
    ).toThrow();
    expect(() =>
      validatePrintablesResolvedLinks(selected, [links[0], links[0], links[2]]),
    ).toThrow();
    expect(() =>
      validatePrintablesResolvedLinks(
        selected,
        selected.map((file) => ({ id: file.id, link: "https://evil.example/file" })),
      ),
    ).toThrow();
  });

  it("validates the typed DTO again after the MAIN-world boundary", () => {
    const dto = {
      fixtureVersion: PRINTABLES_METADATA_FIXTURE_VERSION,
      sourceItemId,
      source: { title: "3DBenchy" },
      files: [{ id: "stl-1", filename: "benchy.stl", fileType: "stl", sizeBytes: 42 }],
    };
    expect(validatePrintablesMetadataDto(dto, sourceItemId)).toEqual({
      ...dto,
      source: { title: "3DBenchy" },
    });
  });
});

describe("Printables MAIN-world request seams", () => {
  it("returns only typed metadata and checks the active tab challenge before fetch", async () => {
    document.title = "Verify you are human";
    const fetchImpl = vi.fn();
    vi.stubGlobal("fetch", fetchImpl);
    await expect(
      requestPrintablesMetadataInMainWorld({
        endpoint: "https://api.printables.com/graphql/",
        query: PRINTABLES_METADATA_QUERY,
        sourceItemId,
        fixtureVersion: PRINTABLES_METADATA_FIXTURE_VERSION,
        maxResponseBytes: 512 * 1024,
      }),
    ).resolves.toMatchObject({ ok: false, code: "challenge" });
    expect(fetchImpl).not.toHaveBeenCalled();
  });

  it("is executable without module closures and never returns raw metadata payload", async () => {
    document.title = "3DBenchy";
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => response(metadataPayload())),
    );
    const isolated = new Function(
      `return (${requestPrintablesMetadataInMainWorld.toString()})`,
    )() as typeof requestPrintablesMetadataInMainWorld;
    const result = await isolated({
      endpoint: "https://api.printables.com/graphql/",
      query: PRINTABLES_METADATA_QUERY,
      sourceItemId,
      fixtureVersion: PRINTABLES_METADATA_FIXTURE_VERSION,
      maxResponseBytes: 512 * 1024,
    });
    expect(result.ok).toBe(true);
    expect(JSON.stringify(result)).not.toContain('"print"');
    expect(JSON.stringify(result)).not.toMatch(/signed|download|tracking=discarded/i);
  });

  it("resolves grouped links only through the confirmation mutation seam", async () => {
    const fetchImpl = vi.fn(async (_input: RequestInfo, _init?: RequestInit) =>
      response({
        data: {
          getDownloadLink: {
            ok: true,
            output: {
              files: [
                { fileId: "stl-1", link: "https://media.printables.com/stl-1?signature=secret" },
                { id: "mesh-3mf", link: "https://media.printables.com/mesh-3mf?signature=secret" },
                { id: "gcode-1", link: "https://media.printables.com/gcode-1?signature=secret" },
              ],
            },
          },
        },
      }),
    );
    vi.stubGlobal("fetch", fetchImpl);
    const page = await requestPrintablesLinksInMainWorld({
      endpoint: "https://api.printables.com/graphql/",
      query: PRINTABLES_LINK_MUTATION,
      sourceItemId,
      groups: selectedGroups(selected),
      maxResponseBytes: 512 * 1024,
    });
    expect(printablesLinksFromPage(selected, page).map((link) => link.id)).toEqual([
      "stl-1",
      "mesh-3mf",
      "gcode-1",
    ]);
    const request = JSON.parse(String(fetchImpl.mock.calls[0]?.[1]?.body));
    expect(request.variables.files).toEqual(selectedGroups(selected));
    expect(JSON.stringify(request)).not.toContain("signature");
  });

  it("executes the signed-link seam without module closures", async () => {
    const payload = {
      data: {
        getDownloadLink: {
          output: {
            files: [{ id: "stl-1", link: "https://media.printables.com/stl-1?signature=secret" }],
          },
        },
      },
    };
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => response(payload)),
    );
    const isolated = new Function(
      `return (${requestPrintablesLinksInMainWorld.toString()})`,
    )() as typeof requestPrintablesLinksInMainWorld;
    const result = await isolated({
      endpoint: "https://api.printables.com/graphql/",
      query: PRINTABLES_LINK_MUTATION,
      sourceItemId,
      groups: [{ fileType: "stl", ids: ["stl-1"] }],
      maxResponseBytes: 512 * 1024,
    });
    expect(result).toEqual({ ok: true, payload });
  });

  it.each([
    [401, "auth_required"],
    [403, "auth_required"],
    [500, "request_failed"],
  ] as const)("reports HTTP %i from the link request as %s", async (status, code) => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => response({}, status)),
    );
    await expect(
      requestPrintablesLinksInMainWorld({
        endpoint: "https://api.printables.com/graphql/",
        query: PRINTABLES_LINK_MUTATION,
        sourceItemId,
        groups: [{ fileType: "stl", ids: ["stl-1"] }],
        maxResponseBytes: 512 * 1024,
      }),
    ).resolves.toEqual({ ok: false, code });
  });

  it("caps streamed downloads with or without Content-Length", async () => {
    const expected = new Response(new Uint8Array([1, 2, 3]), {
      headers: { "Content-Length": "4" },
    });
    await expect(readBoundedPrintablesResponse(expected, 4)).rejects.toThrow(/file changed/);
    let chunks = 0;
    const oversized = new Response(
      new ReadableStream({
        pull(controller) {
          if (chunks > 512) {
            controller.close();
            return;
          }
          chunks += 1;
          controller.enqueue(new Uint8Array(1024 * 1024));
        },
      }),
    );
    await expect(readBoundedPrintablesResponse(oversized)).rejects.toThrow(/too large/);
  });
});

describe("Printables links from the page", () => {
  const stl = selected.slice(0, 1);

  function failureOf(result: unknown): CaptureFailure {
    try {
      printablesLinksFromPage(stl, result);
    } catch (error) {
      if (error instanceof CaptureFailure) return error;
      throw error;
    }
    throw new Error("Expected a capture failure");
  }

  it("asks the user to sign in when Printables refuses the links", () => {
    // Signed out, Printables answers 200 with ok:false instead of an error (#767).
    const failure = failureOf({
      ok: true,
      payload: { data: { getDownloadLink: { ok: false, errors: [], output: null } } },
    });
    expect(failure).toMatchObject({ providerCode: "auth_required", recovery: "sign_in" });
    expect(failure.message).toBe(
      "Use Download on the Printables Files tab, then choose the file here. Or sign in to Printables and check again.",
    );
    expect(failure.message).not.toMatch(/changed its file response/);
  });

  it.each(["auth_required", "cors_failure", "response_too_large", "request_failed"] as const)(
    "keeps the page's %s category",
    (code) => {
      expect(failureOf({ ok: false, code }).providerCode).toBe(code);
    },
  );

  it.each([
    ["an unknown page category", { ok: false, code: "<script>" }, "request_failed"],
    ["a non-object result", "links", "contract_changed"],
    ["a payload of another shape", { ok: true, payload: { data: {} } }, "contract_changed"],
  ])("treats %s as untrusted", (_label, result, code) => {
    expect(failureOf(result).providerCode).toBe(code);
  });

  it("refuses a link to a host outside Printables", () => {
    const failure = failureOf({
      ok: true,
      payload: {
        data: {
          getDownloadLink: {
            ok: true,
            output: { files: [{ id: "stl-1", link: "https://attacker.example/stl-1" }] },
          },
        },
      },
    });
    expect(failure).toMatchObject({ providerCode: "contract_changed", recovery: "attach_file" });
  });

  it("refuses a link for a file that was not selected", () => {
    const failure = failureOf({
      ok: true,
      payload: {
        data: {
          getDownloadLink: {
            ok: true,
            output: { files: [{ id: "other", link: "https://media.printables.com/other" }] },
          },
        },
      },
    });
    expect(failure.providerCode).toBe("contract_changed");
  });
});
