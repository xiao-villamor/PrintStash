/** Thingiverse file selection is bound to one publication and preserves original download bytes. */
import { afterEach, describe, expect, it, vi } from "vitest";
import {
  THINGIVERSE_MAX_FILE_SIZE_BYTES,
  THINGIVERSE_MAX_METADATA_RESPONSE_BYTES,
  downloadThingiverseCandidate,
  requestThingiverseFilesInMainWorld,
  thingiverseCaptureFromPage,
  thingiverseFailureMessage,
  validateThingiverseFiles,
} from "../thingiverse-capture.ts";

afterEach(() => {
  vi.unstubAllGlobals();
  document.body.replaceChildren();
  localStorage.clear();
});

describe("Thingiverse browser capture", () => {
  it("reads the public Files view when the file APIs are challenged", async () => {
    vi.stubGlobal("location", { href: "https://www.thingiverse.com/thing:100" });
    vi.stubGlobal("fetch", async () => new Response(null, { status: 429 }));
    const filesView = document.implementation.createHTMLDocument("Thingiverse files");
    const url = "https://www.thingiverse.com/thing:100/files";
    Object.defineProperty(filesView, "URL", { value: url });
    filesView.body.innerHTML =
      '<a href="https://www.thingiverse.com/download:200" download="cube.stl">Download</a>';
    const frame = document.createElement("iframe");
    Object.defineProperty(frame, "contentDocument", { get: () => filesView });
    const create = vi.spyOn(document, "createElement").mockReturnValue(frame);
    try {
      const result = await requestThingiverseFilesInMainWorld({
        sourceItemId: "100",
        endpoint: "https://www.thingiverse.com/api/v2/things/100/complete",
        maxResponseBytes: 1024,
      });
      expect(frame.src).toBe(url);
      expect(frame.isConnected).toBe(false);
      expect(result).toEqual({
        ok: true,
        files: [
          {
            id: "200",
            filename: "cube.stl",
            fileType: "stl",
            url: "https://www.thingiverse.com/download:200",
          },
        ],
      });
    } finally {
      create.mockRestore();
    }
  });

  it("reports a slow Files view as a timeout, not a block", async () => {
    vi.useFakeTimers();
    vi.stubGlobal("location", { href: "https://www.thingiverse.com/thing:100" });
    vi.stubGlobal(
      "fetch",
      async () =>
        new Response('{"code":401}', {
          status: 401,
          headers: { "Content-Type": "application/json" },
        }),
    );
    const filesView = document.implementation.createHTMLDocument("Thingiverse files");
    Object.defineProperty(filesView, "URL", {
      value: "https://www.thingiverse.com/thing:100/files",
    });
    const frame = document.createElement("iframe");
    Object.defineProperty(frame, "contentDocument", { get: () => filesView });
    const create = vi.spyOn(document, "createElement").mockReturnValue(frame);
    try {
      const pending = requestThingiverseFilesInMainWorld({
        sourceItemId: "100",
        endpoint: "https://www.thingiverse.com/api/v2/things/100/complete",
        maxResponseBytes: 1024,
      });
      // Still waiting after the former 10s budget: busy pages render the list later.
      await vi.advanceTimersByTimeAsync(12_000);
      expect(frame.isConnected).toBe(true);
      await vi.advanceTimersByTimeAsync(14_000);
      expect(await pending).toEqual({ ok: false, code: "timeout" });
      expect(frame.isConnected).toBe(false);
      expect(thingiverseFailureMessage("timeout")).toMatch(/took too long/);
    } finally {
      create.mockRestore();
      vi.useRealTimers();
    }
  });

  it("reads publication-bound native file props", async () => {
    vi.stubGlobal("fetch", async () => {
      throw Error("Native file list must not require another request");
    });
    vi.stubGlobal("location", { href: "https://www.thingiverse.com/thing:100/files" });
    document.body.innerHTML = '<button aria-label="Download cube.stl">Download</button>';
    Object.defineProperty(document.querySelector("button"), "__reactFiber$test", {
      enumerable: true,
      value: {
        memoizedProps: {},
        return: {
          memoizedProps: {
            thing: {
              id: 100,
              files: [
                {
                  id: 200,
                  name: "cube.stl",
                  direct_url:
                    "https://api.thingiverse.com/files/200/download?access_token=never-export",
                },
              ],
            },
          },
          return: null,
        },
      },
    });
    const result = await requestThingiverseFilesInMainWorld({
      sourceItemId: "100",
      endpoint: "https://www.thingiverse.com/api/v2/things/100/complete",
      maxResponseBytes: 1024,
    });
    expect(result).toEqual({
      ok: true,
      files: [
        {
          id: "200",
          filename: "cube.stl",
          fileType: "stl",
          url: "https://www.thingiverse.com/download:200",
        },
      ],
    });
  });
  it.each([
    {
      label: "keeps supported files beside a Blender project",
      extras: [{ id: 201, name: "Gyroid_Sphere.stl" }],
      expected: [
        {
          id: "201",
          filename: "Gyroid_Sphere.stl",
          fileType: "stl",
          url: "https://www.thingiverse.com/download:201",
        },
      ],
    },
    { label: "offers manual capture when nothing is supported", extras: [], expected: [] },
  ])("$label", async ({ extras, expected }) => {
    vi.stubGlobal("location", { href: "https://www.thingiverse.com/thing:100/files" });
    document.body.innerHTML = '<button aria-label="Download Gyroid_Sphere.blend">Download</button>';
    const files = [{ id: 200, name: "Gyroid_Sphere.blend" }, ...extras];
    Object.defineProperty(document.querySelector("button"), "__reactFiber$test", {
      enumerable: true,
      value: { memoizedProps: { thing: { id: 100, files } }, return: null },
    });
    expect(
      await requestThingiverseFilesInMainWorld({
        sourceItemId: "100",
        endpoint: "https://www.thingiverse.com/api/v2/things/100/complete",
        maxResponseBytes: 1024,
      }),
    ).toEqual({ ok: true, files: expected });
  });
  it.each([
    {
      label: "too many files",
      files: Array.from({ length: 257 }, (_, index) => ({
        id: index + 1,
        name: `cube${index}.stl`,
      })),
    },
    {
      label: "duplicate identity across formats",
      files: [
        { id: 200, name: "cube.blend" },
        { id: 200, name: "cube.stl" },
      ],
    },
    {
      label: "unsafe sidecars",
      files: [
        { id: 201, name: "../cube.blend" },
        { id: 200, name: "cube.stl" },
      ],
    },
    { label: "unsafe filename", files: [{ id: 200, name: "../cube.stl" }] },
    {
      label: "duplicate identity",
      files: [
        { id: 200, name: "cube.stl" },
        { id: 200, name: "other.stl" },
      ],
    },
  ])("rejects native $label", async ({ files }) => {
    vi.stubGlobal("location", { href: "https://www.thingiverse.com/thing:100/files" });
    document.body.innerHTML = '<button aria-label="Download cube.stl">Download</button>';
    Object.defineProperty(document.querySelector("button"), "__reactFiber$test", {
      enumerable: true,
      value: { memoizedProps: { thing: { id: 100, files } }, return: null },
    });
    expect(
      await requestThingiverseFilesInMainWorld({
        sourceItemId: "100",
        endpoint: "https://www.thingiverse.com/api/v2/things/100/complete",
        maxResponseBytes: 1024,
      }),
    ).toEqual({ ok: false, code: "contract_changed" });
  });
  it("rejects stale native publication props", async () => {
    vi.stubGlobal("location", { href: "https://www.thingiverse.com/thing:100/files" });
    document.body.innerHTML = '<button aria-label="Download cube.stl">Download</button>';
    Object.defineProperty(document.querySelector("button"), "__reactFiber$test", {
      enumerable: true,
      value: {
        memoizedProps: { thing: { id: 101, files: [{ id: 200, name: "cube.stl" }] } },
        return: null,
      },
    });
    vi.stubGlobal("fetch", async () => new Response("offline", { status: 503 }));
    expect(
      await requestThingiverseFilesInMainWorld({
        sourceItemId: "100",
        endpoint: "https://www.thingiverse.com/api/v2/things/100/complete",
        maxResponseBytes: 1024,
      }),
    ).toEqual({ ok: false, code: "request_failed" });
  });

  it("uses the current same-origin file service when complete omits files", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn<typeof fetch>(async (input) => {
        const path = new URL(String(input)).pathname;
        return new Response(
          JSON.stringify(
            path === "/api/things/7433325/files"
              ? [
                  {
                    id: 16461811,
                    name: "SantaHatFidget_colored.3mf",
                    public_url: "https://www.thingiverse.com/download:16461811",
                  },
                ]
              : { id: 7433325 },
          ),
          { headers: { "Content-Type": "application/json" } },
        );
      }),
    );
    const result = await requestThingiverseFilesInMainWorld({
      sourceItemId: "7433325",
      endpoint: "https://www.thingiverse.com/api/v2/things/7433325/complete",
      maxResponseBytes: THINGIVERSE_MAX_METADATA_RESPONSE_BYTES,
    });
    expect(result).toEqual({
      ok: true,
      files: [
        {
          id: "16461811",
          filename: "SantaHatFidget_colored.3mf",
          fileType: "other",
          url: "https://www.thingiverse.com/download:16461811",
        },
      ],
    });
  });

  it("lists individual files from the current page API without rendered links", async () => {
    document.body.innerHTML = `<button aria-label="Download Cable Mount.stl">Download</button>`;
    vi.stubGlobal(
      "fetch",
      vi.fn(
        async () =>
          new Response(
            JSON.stringify({
              files: [
                {
                  id: 991001,
                  name: "Cable Mount.stl",
                  public_url: "https://www.thingiverse.com/download:991001",
                },
                {
                  id: 991002,
                  name: "Bracket.3mf",
                  public_url: "https://www.thingiverse.com/download:991002",
                },
              ],
            }),
            { headers: { "Content-Type": "application/json" } },
          ),
      ),
    );
    const isolated = new Function(
      `return (${requestThingiverseFilesInMainWorld.toString()})`,
    )() as typeof requestThingiverseFilesInMainWorld;

    await expect(
      isolated({
        sourceItemId: "7401604",
        endpoint: "https://www.thingiverse.com/api/v2/things/7401604/complete",
        maxResponseBytes: THINGIVERSE_MAX_METADATA_RESPONSE_BYTES,
      }),
    ).resolves.toEqual({
      ok: true,
      files: [
        {
          id: "991001",
          filename: "Cable Mount.stl",
          fileType: "stl",
          url: "https://www.thingiverse.com/download:991001",
        },
        {
          id: "991002",
          filename: "Bracket.3mf",
          fileType: "other",
          url: "https://www.thingiverse.com/download:991002",
        },
      ],
    });
  });

  it("accepts the current Thingiverse CDN download URL", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(
        async () =>
          new Response(
            JSON.stringify({
              files: [
                {
                  id: 991001,
                  name: "ChestView-Main.stl",
                  direct_url:
                    "https://cdn.thingiverse.com/assets/01/23/45/67/89/ChestView-Main.stl",
                },
              ],
            }),
            { headers: { "Content-Type": "application/json" } },
          ),
      ),
    );

    const result = await requestThingiverseFilesInMainWorld({
      sourceItemId: "7398551",
      endpoint: "https://www.thingiverse.com/api/v2/things/7398551/complete",
      maxResponseBytes: THINGIVERSE_MAX_METADATA_RESPONSE_BYTES,
    });

    expect(result).toEqual({
      ok: true,
      files: [
        {
          id: "991001",
          filename: "ChestView-Main.stl",
          fileType: "stl",
          url: "https://cdn.thingiverse.com/assets/01/23/45/67/89/ChestView-Main.stl",
        },
      ],
    });
  });

  it("chooses a usable Thingiverse download field", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(
        async () =>
          new Response(
            JSON.stringify({
              files: [
                {
                  id: 991001,
                  name: "ChestView-Main.stl",
                  public_url: "https://api.thingiverse.com/files/991001",
                  download_url: "https://api.thingiverse.com/files/991001/download",
                },
              ],
            }),
            { headers: { "Content-Type": "application/json" } },
          ),
      ),
    );

    const result = await requestThingiverseFilesInMainWorld({
      sourceItemId: "7398551",
      endpoint: "https://www.thingiverse.com/api/v2/things/7398551/complete",
      maxResponseBytes: THINGIVERSE_MAX_METADATA_RESPONSE_BYTES,
    });

    expect(result).toEqual({
      ok: true,
      files: [
        {
          id: "991001",
          filename: "ChestView-Main.stl",
          fileType: "stl",
          url: "https://api.thingiverse.com/files/991001/download",
        },
      ],
    });
  });

  it("accepts a root Thingiverse file array", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(
        async () =>
          new Response(
            JSON.stringify([
              {
                id: 991001,
                name: "ChestView-Main.stl",
                public_url: "https://www.thingiverse.com/download:991001",
              },
            ]),
            { headers: { "Content-Type": "application/json" } },
          ),
      ),
    );

    const result = await requestThingiverseFilesInMainWorld({
      sourceItemId: "7398551",
      endpoint: "https://www.thingiverse.com/api/v2/things/7398551/complete",
      maxResponseBytes: THINGIVERSE_MAX_METADATA_RESPONSE_BYTES,
    });

    expect(result).toEqual({
      ok: true,
      files: [
        {
          id: "991001",
          filename: "ChestView-Main.stl",
          fileType: "stl",
          url: "https://www.thingiverse.com/download:991001",
        },
      ],
    });
  });

  it("falls back to the dedicated Thingiverse files endpoint", async () => {
    const viewToken = "eyJhbGciOiJIUzI1NiJ9.active-session.signature";
    localStorage.setItem("tv_access_token", JSON.stringify({ data: viewToken }));
    const fetchImpl = vi.fn(async (url: string, options: RequestInit = {}) => {
      expect(new Headers(options.headers).get("Authorization")).toBe(`Bearer ${viewToken}`);
      return url.endsWith("/complete")
        ? new Response(JSON.stringify({ id: 7398551, name: "ChestView" }), {
            headers: { "Content-Type": "application/json" },
          })
        : new Response(
            JSON.stringify([
              {
                id: 991001,
                name: "ChestView-Main.stl",
                download_url: "https://api.thingiverse.com/files/991001/download",
              },
            ]),
            { headers: { "Content-Type": "application/json" } },
          );
    });
    vi.stubGlobal("fetch", fetchImpl);

    const result = await requestThingiverseFilesInMainWorld({
      sourceItemId: "7398551",
      endpoint: "https://www.thingiverse.com/api/v2/things/7398551/complete",
      maxResponseBytes: THINGIVERSE_MAX_METADATA_RESPONSE_BYTES,
    });
    expect(result).toEqual({
      ok: true,
      files: [
        {
          id: "991001",
          filename: "ChestView-Main.stl",
          fileType: "stl",
          url: "https://api.thingiverse.com/files/991001/download",
        },
      ],
    });
    expect(fetchImpl.mock.calls.map(([url]) => url)).toEqual([
      "https://www.thingiverse.com/api/v2/things/7398551/complete",
      "https://www.thingiverse.com/api/things/7398551/files",
    ]);
    expect(JSON.stringify(result)).not.toContain(viewToken);
  });

  it("reports when neither Thingiverse endpoint exposes a file list", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(
        async () =>
          new Response(JSON.stringify({ id: 7398551 }), {
            headers: { "Content-Type": "application/json" },
          }),
      ),
    );

    await expect(
      requestThingiverseFilesInMainWorld({
        sourceItemId: "7398551",
        endpoint: "https://www.thingiverse.com/api/v2/things/7398551/complete",
        maxResponseBytes: THINGIVERSE_MAX_METADATA_RESPONSE_BYTES,
      }),
    ).resolves.toEqual({ ok: false, code: "contract_changed", reason: "files_missing" });
  });

  it("keeps safe Thingiverse files when another entry is irrelevant", async () => {
    const fetchImpl = vi.fn(
      async () =>
        new Response(
          JSON.stringify({
            files: [
              { id: 991000, name: "preview.png", public_url: "https://example.com/preview.png" },
              {
                id: 991001,
                name: "ChestView-Main.stl",
                download_url: "https://api.thingiverse.com/files/991001/download",
              },
            ],
          }),
          { headers: { "Content-Type": "application/json" } },
        ),
    );
    vi.stubGlobal("fetch", fetchImpl);

    await expect(
      requestThingiverseFilesInMainWorld({
        sourceItemId: "7398551",
        endpoint: "https://www.thingiverse.com/api/v2/things/7398551/complete",
        maxResponseBytes: THINGIVERSE_MAX_METADATA_RESPONSE_BYTES,
      }),
    ).resolves.toEqual({
      ok: true,
      files: [
        {
          id: "991001",
          filename: "ChestView-Main.stl",
          fileType: "stl",
          url: "https://api.thingiverse.com/files/991001/download",
        },
      ],
    });
    expect(fetchImpl).toHaveBeenCalledTimes(1);
  });

  it("uses the dedicated file endpoint when complete entries are unusable", async () => {
    const fetchImpl = vi.fn(
      async (url: string) =>
        new Response(
          JSON.stringify(
            url.endsWith("/complete")
              ? {
                  files: [
                    {
                      id: 991000,
                      name: "preview.png",
                      public_url: "https://example.com/preview.png",
                    },
                  ],
                }
              : [
                  {
                    id: 991001,
                    name: "ChestView-Main.stl",
                    download_url: "https://api.thingiverse.com/files/991001/download",
                  },
                ],
          ),
          { headers: { "Content-Type": "application/json" } },
        ),
    );
    vi.stubGlobal("fetch", fetchImpl);

    const result = await requestThingiverseFilesInMainWorld({
      sourceItemId: "7398551",
      endpoint: "https://www.thingiverse.com/api/v2/things/7398551/complete",
      maxResponseBytes: THINGIVERSE_MAX_METADATA_RESPONSE_BYTES,
    });

    expect(result).toMatchObject({
      ok: true,
      files: [{ id: "991001", filename: "ChestView-Main.stl" }],
    });
    expect(fetchImpl.mock.calls.map(([url]) => url)).toEqual([
      "https://www.thingiverse.com/api/v2/things/7398551/complete",
      "https://www.thingiverse.com/api/things/7398551/files",
    ]);
  });

  it("derives canonical downloads when Thingiverse omits file URLs", async () => {
    const fetchImpl = vi
      .fn<(url: string) => Promise<Response>>()
      .mockResolvedValueOnce(
        new Response(
          JSON.stringify({
            files: [
              { id: 991001, name: "LightFront.stl" },
              { id: 991002, name: "LightBack.stl" },
              { id: 991003, name: "BlackParts.stl" },
              { id: 991004, name: "Stand.stl" },
            ],
          }),
          { headers: { "Content-Type": "application/json" } },
        ),
      )
      .mockRejectedValueOnce(new TypeError("Failed to fetch"));
    vi.stubGlobal("fetch", fetchImpl);

    const result = await requestThingiverseFilesInMainWorld({
      sourceItemId: "7398551",
      endpoint: "https://www.thingiverse.com/api/v2/things/7398551/complete",
      maxResponseBytes: THINGIVERSE_MAX_METADATA_RESPONSE_BYTES,
    });

    expect(result).toEqual({
      ok: true,
      files: [
        {
          id: "991001",
          filename: "LightFront.stl",
          fileType: "stl",
          url: "https://www.thingiverse.com/download:991001",
        },
        {
          id: "991002",
          filename: "LightBack.stl",
          fileType: "stl",
          url: "https://www.thingiverse.com/download:991002",
        },
        {
          id: "991003",
          filename: "BlackParts.stl",
          fileType: "stl",
          url: "https://www.thingiverse.com/download:991003",
        },
        {
          id: "991004",
          filename: "Stand.stl",
          fileType: "stl",
          url: "https://www.thingiverse.com/download:991004",
        },
      ],
    });
    expect(fetchImpl).toHaveBeenCalledTimes(1);
  });

  it("derives canonical downloads from non-download Thingiverse URLs", async () => {
    const fetchImpl = vi.fn(
      async () =>
        new Response(
          JSON.stringify({
            files: [
              {
                id: 991001,
                name: "LightFront.stl",
                public_url: "https://api.thingiverse.com/files/991001",
              },
            ],
          }),
          { headers: { "Content-Type": "application/json" } },
        ),
    );
    vi.stubGlobal("fetch", fetchImpl);

    await expect(
      requestThingiverseFilesInMainWorld({
        sourceItemId: "7398551",
        endpoint: "https://www.thingiverse.com/api/v2/things/7398551/complete",
        maxResponseBytes: THINGIVERSE_MAX_METADATA_RESPONSE_BYTES,
      }),
    ).resolves.toEqual({
      ok: true,
      files: [
        {
          id: "991001",
          filename: "LightFront.stl",
          fileType: "stl",
          url: "https://www.thingiverse.com/download:991001",
        },
      ],
    });
    expect(fetchImpl).toHaveBeenCalledTimes(1);
  });

  it("reports unusable Thingiverse file entries without exposing their contents", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(
        async () =>
          new Response(
            JSON.stringify({
              files: [
                {
                  id: 991000,
                  name: "private-model.stl",
                  download_url: "https://attacker.example/private-model.stl?token=secret",
                },
              ],
            }),
            { headers: { "Content-Type": "application/json" } },
          ),
      ),
    );

    const result = await requestThingiverseFilesInMainWorld({
      sourceItemId: "7398551",
      endpoint: "https://www.thingiverse.com/api/v2/things/7398551/complete",
      maxResponseBytes: THINGIVERSE_MAX_METADATA_RESPONSE_BYTES,
    });

    expect(result).toEqual({ ok: false, code: "contract_changed", reason: "invalid_file_data" });
    expect(JSON.stringify(result)).not.toContain("private-model");
    expect(JSON.stringify(result)).not.toContain("secret");
  });

  it("retries the current Thingiverse API with its public view token", async () => {
    document.body.innerHTML = `
      <button aria-label="Download LightFront.stl">Download</button>
      <button aria-label="Download LightBack.stl">Download</button>
      <button aria-label="Download BlackParts.stl">Download</button>
      <button aria-label="Download Stand.stl">Download</button>
    `;
    const viewToken = "eyJhbGciOiJIUzI1NiJ9.public.signature";
    const apiFiles = [
      {
        id: 991001,
        name: "LightFront.stl",
        public_url: "https://www.thingiverse.com/download:991001",
      },
      {
        id: 991002,
        name: "LightBack.stl",
        public_url: "https://www.thingiverse.com/download:991002",
      },
      {
        id: 991003,
        name: "BlackParts.stl",
        public_url: "https://www.thingiverse.com/download:991003",
      },
      { id: 991004, name: "Stand.stl", public_url: "https://www.thingiverse.com/download:991004" },
    ];
    const fetchImpl = vi.fn(async (url: string, options: RequestInit = {}) => {
      if (url.endsWith("/api/v2/auth/view")) {
        return new Response(JSON.stringify({ access: viewToken }), {
          headers: { "Content-Type": "application/json" },
        });
      }
      if (new Headers(options.headers).get("Authorization") === `Bearer ${viewToken}`) {
        return new Response(JSON.stringify({ files: apiFiles }), {
          headers: { "Content-Type": "application/json" },
        });
      }
      return new Response("Forbidden", { status: 403 });
    });
    vi.stubGlobal("fetch", fetchImpl);
    const isolated = new Function(
      `return (${requestThingiverseFilesInMainWorld.toString()})`,
    )() as typeof requestThingiverseFilesInMainWorld;

    const result = await isolated({
      sourceItemId: "7398551",
      endpoint: "https://www.thingiverse.com/api/v2/things/7398551/complete",
      maxResponseBytes: THINGIVERSE_MAX_METADATA_RESPONSE_BYTES,
    });

    expect(result).toEqual({
      ok: true,
      files: [
        {
          id: "991001",
          filename: "LightFront.stl",
          fileType: "stl",
          url: "https://www.thingiverse.com/download:991001",
        },
        {
          id: "991002",
          filename: "LightBack.stl",
          fileType: "stl",
          url: "https://www.thingiverse.com/download:991002",
        },
        {
          id: "991003",
          filename: "BlackParts.stl",
          fileType: "stl",
          url: "https://www.thingiverse.com/download:991003",
        },
        {
          id: "991004",
          filename: "Stand.stl",
          fileType: "stl",
          url: "https://www.thingiverse.com/download:991004",
        },
      ],
    });
    expect(fetchImpl).toHaveBeenCalledTimes(3);
    expect(fetchImpl.mock.calls[1]?.[0]).toBe("https://www.thingiverse.com/api/v2/auth/view");
    expect(JSON.stringify(result)).not.toContain(viewToken);
  });

  it("uses the verified tab's bounded Thingiverse view token without exposing it", async () => {
    const viewToken = "eyJhbGciOiJIUzI1NiJ9.active-session.signature";
    localStorage.setItem(
      "tv_access_token",
      JSON.stringify({ data: viewToken, expires: "2099-01-01T00:00:00.000Z" }),
    );
    const fetchImpl = vi.fn(async (_url: string, options: RequestInit = {}) => {
      if (new Headers(options.headers).get("Authorization") !== `Bearer ${viewToken}`) {
        return new Response("Forbidden", { status: 403 });
      }
      return new Response(
        JSON.stringify({
          files: [
            {
              id: 991001,
              name: "LightFront.stl",
              public_url: "https://www.thingiverse.com/download:991001",
            },
          ],
        }),
        { headers: { "Content-Type": "application/json" } },
      );
    });
    vi.stubGlobal("fetch", fetchImpl);
    const isolated = new Function(
      `return (${requestThingiverseFilesInMainWorld.toString()})`,
    )() as typeof requestThingiverseFilesInMainWorld;

    const result = await isolated({
      sourceItemId: "7398551",
      endpoint: "https://www.thingiverse.com/api/v2/things/7398551/complete",
      maxResponseBytes: THINGIVERSE_MAX_METADATA_RESPONSE_BYTES,
    });

    expect(result).toEqual({
      ok: true,
      files: [
        {
          id: "991001",
          filename: "LightFront.stl",
          fileType: "stl",
          url: "https://www.thingiverse.com/download:991001",
        },
      ],
    });
    expect(fetchImpl).toHaveBeenCalledTimes(1);
    expect(JSON.stringify(result)).not.toContain(viewToken);
  });

  it("rejects a malformed Thingiverse public view token", async () => {
    const fetchImpl = vi
      .fn()
      .mockResolvedValueOnce(new Response("Forbidden", { status: 403 }))
      .mockResolvedValueOnce(
        new Response(JSON.stringify({ access: "not a bearer token" }), {
          headers: { "Content-Type": "application/json" },
        }),
      );
    vi.stubGlobal("fetch", fetchImpl);

    await expect(
      requestThingiverseFilesInMainWorld({
        sourceItemId: "7398551",
        endpoint: "https://www.thingiverse.com/api/v2/things/7398551/complete",
        maxResponseBytes: THINGIVERSE_MAX_METADATA_RESPONSE_BYTES,
      }),
    ).resolves.toEqual({ ok: false, code: "contract_changed" });
  });

  it("deduplicates legacy rendered download controls", async () => {
    document.body.innerHTML = `
      <section><h3>Cable Mount.stl</h3><a href="/download:991001">Download</a></section>
      <section><a href="https://www.thingiverse.com/download:991001" title="Cable Mount.stl">Download again</a></section>
      <section><h3>Bracket.stl</h3><a href="https://www.thingiverse.com/download:991002" title="Bracket.stl">Download</a></section>
      <a href="https://evil.example/download:991003" download="bad.stl">Bad</a>
      <a href="/thing:7401604/zip">Download all</a>
    `;
    const isolated = new Function(
      `return (${requestThingiverseFilesInMainWorld.toString()})`,
    )() as typeof requestThingiverseFilesInMainWorld;

    await expect(
      isolated({
        sourceItemId: "7401604",
        endpoint: "https://www.thingiverse.com/api/v2/things/7401604/complete",
        maxResponseBytes: THINGIVERSE_MAX_METADATA_RESPONSE_BYTES,
      }),
    ).resolves.toEqual({
      ok: true,
      files: [
        {
          id: "991001",
          filename: "Cable Mount.stl",
          fileType: "stl",
          url: "https://www.thingiverse.com/download:991001",
        },
        {
          id: "991002",
          filename: "Bracket.stl",
          fileType: "stl",
          url: "https://www.thingiverse.com/download:991002",
        },
      ],
    });
  });

  it("builds selectable candidates without retaining download URLs", () => {
    const files = validateThingiverseFiles({
      ok: true,
      files: [
        {
          id: "991001",
          filename: "Cable Mount.stl",
          fileType: "stl",
          url: "https://www.thingiverse.com/download:991001",
        },
      ],
    });
    const capture = thingiverseCaptureFromPage({
      pageUrl: "https://www.thingiverse.com/thing:7401604/files",
      pageTitle: "Cable Mount - Screwable or Glueable",
      jsonLd: [],
      files,
    });

    expect(capture).toMatchObject({
      state: "ready",
      source: { provider: "thingiverse", source_item_id: "7401604" },
      candidates: [
        {
          id: "thingiverse:7401604:file:991001",
          filename: "Cable Mount.stl",
          fileType: "stl",
        },
      ],
    });
    expect(JSON.stringify(capture)).not.toContain("/download:991001");
  });

  it("validates a current Thingiverse CDN file DTO", () => {
    const files = validateThingiverseFiles({
      ok: true,
      files: [
        {
          id: "991001",
          filename: "ChestView-Main.stl",
          fileType: "stl",
          url: "https://cdn.thingiverse.com/assets/01/23/45/67/89/ChestView-Main.stl",
        },
      ],
    });

    expect(files).toEqual([
      {
        id: "991001",
        filename: "ChestView-Main.stl",
        fileType: "stl",
        url: "https://cdn.thingiverse.com/assets/01/23/45/67/89/ChestView-Main.stl",
      },
    ]);
  });

  it("discovers a later individual download control", async () => {
    document.body.innerHTML = `<a href="https://www.thingiverse.com/download:991002" title="Bracket.stl">Download</a>`;
    await expect(
      requestThingiverseFilesInMainWorld({
        sourceItemId: "7401604",
        endpoint: "https://www.thingiverse.com/api/v2/things/7401604/complete",
        maxResponseBytes: THINGIVERSE_MAX_METADATA_RESPONSE_BYTES,
      }),
    ).resolves.toEqual({
      ok: true,
      files: [
        {
          id: "991002",
          filename: "Bracket.stl",
          fileType: "stl",
          url: "https://www.thingiverse.com/download:991002",
        },
      ],
    });
  });

  it("rejects an oversized Thingiverse metadata response", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(
        async () =>
          new Response("{}", {
            headers: { "Content-Length": String(THINGIVERSE_MAX_METADATA_RESPONSE_BYTES + 1) },
          }),
      ),
    );

    await expect(
      requestThingiverseFilesInMainWorld({
        sourceItemId: "7401604",
        endpoint: "https://www.thingiverse.com/api/v2/things/7401604/complete",
        maxResponseBytes: THINGIVERSE_MAX_METADATA_RESPONSE_BYTES,
      }),
    ).resolves.toEqual({ ok: false, code: "response_too_large" });
  });

  it("reports a Thingiverse page API challenge", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => new Response("<html>Just a moment...</html>", { status: 403 })),
    );

    await expect(
      requestThingiverseFilesInMainWorld({
        sourceItemId: "7401604",
        endpoint: "https://www.thingiverse.com/api/v2/things/7401604/complete",
        maxResponseBytes: THINGIVERSE_MAX_METADATA_RESPONSE_BYTES,
      }),
    ).resolves.toEqual({ ok: false, code: "challenge" });
  });

  it("rejects a malformed current Thingiverse file response", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(
        async () =>
          new Response(
            JSON.stringify({
              files: [
                {
                  id: 991001,
                  name: "../Cable Mount.stl",
                  public_url: "https://www.thingiverse.com/download:991001",
                },
              ],
            }),
            { headers: { "Content-Type": "application/json" } },
          ),
      ),
    );

    await expect(
      requestThingiverseFilesInMainWorld({
        sourceItemId: "7401604",
        endpoint: "https://www.thingiverse.com/api/v2/things/7401604/complete",
        maxResponseBytes: THINGIVERSE_MAX_METADATA_RESPONSE_BYTES,
      }),
    ).resolves.toEqual({
      ok: false,
      code: "contract_changed",
      reason: "invalid_file_data",
    });
  });

  it("rejects an unsafe file DTO", () => {
    expect(() =>
      validateThingiverseFiles({
        ok: true,
        files: [
          {
            id: "991001",
            filename: "../Cable Mount.stl",
            fileType: "stl",
            url: "https://evil.example/download:991001",
          },
        ],
      }),
    ).toThrow(/contract changed/);
  });

  it("downloads one bounded selected file", async () => {
    const response = new Response("solid mesh", {
      status: 200,
      headers: { "Content-Length": "10", "Content-Type": "model/stl" },
    });
    Object.defineProperty(response, "url", {
      configurable: true,
      value: "https://cdn.thingiverse.com/assets/991001/Cable_Mount.stl",
    });
    const fetchImpl = vi.fn(async () => response);
    const granted: string[][] = [];

    const downloaded = await downloadThingiverseCandidate({
      candidate: {
        id: "thingiverse:7401604:file:991001",
        filename: "Cable Mount.stl",
        fileType: "stl",
      },
      link: "https://www.thingiverse.com/download:991001",
      fetchImpl,
      ensureOriginPermissions: async (origins) => {
        granted.push(origins);
      },
    });

    expect(fetchImpl).toHaveBeenCalledWith(
      "https://www.thingiverse.com/download:991001",
      expect.objectContaining({ credentials: "include", cache: "no-store" }),
    );
    expect(downloaded).toMatchObject({
      id: "thingiverse:7401604:file:991001",
      filename: "Cable Mount.stl",
      mediaType: "model/stl",
    });
    expect(downloaded.file.size).toBe(10);
    expect(granted).toEqual([
      [
        "https://thingiverse.com/*",
        "https://www.thingiverse.com/*",
        "https://cdn.thingiverse.com/*",
        "https://api.thingiverse.com/*",
      ],
    ]);
  });

  it("rejects an HTML browser challenge instead of treating it as a model file", async () => {
    const candidate = {
      id: "thingiverse:7401604:file:991001",
      filename: "Cable Mount.stl",
      fileType: "stl" as const,
    };
    const challenge = new Response("<html>Just a moment...</html>", {
      headers: { "Content-Type": "text/html" },
    });
    Object.defineProperty(challenge, "url", {
      configurable: true,
      value: "https://www.thingiverse.com/download:991001",
    });
    await expect(
      downloadThingiverseCandidate({
        candidate,
        link: "https://www.thingiverse.com/download:991001",
        fetchImpl: vi.fn(async () => challenge),
      }),
    ).rejects.toThrow(/browser check/);
  });

  it("rejects an oversized selected model file", async () => {
    const candidate = {
      id: "thingiverse:7401604:file:991001",
      filename: "Cable Mount.stl",
      fileType: "stl" as const,
    };
    const oversized = new Response("mesh", {
      headers: { "Content-Length": String(THINGIVERSE_MAX_FILE_SIZE_BYTES + 1) },
    });
    Object.defineProperty(oversized, "url", {
      configurable: true,
      value: "https://cdn.thingiverse.com/file.stl",
    });
    await expect(
      downloadThingiverseCandidate({
        candidate,
        link: "https://www.thingiverse.com/download:991001",
        fetchImpl: vi.fn(async () => oversized),
      }),
    ).rejects.toThrow(/too large/);
  });

  it("rejects a selected model file redirected outside official hosts", async () => {
    const candidate = {
      id: "thingiverse:7401604:file:991001",
      filename: "Cable Mount.stl",
      fileType: "stl" as const,
    };
    const unsafe = new Response("mesh");
    Object.defineProperty(unsafe, "url", {
      configurable: true,
      value: "https://evil.example/file.stl",
    });
    await expect(
      downloadThingiverseCandidate({
        candidate,
        link: "https://www.thingiverse.com/download:991001",
        fetchImpl: vi.fn(async () => unsafe),
      }),
    ).rejects.toThrow(/unsafe host/);
  });
});
