/** Reject oversized or untrusted triangle headers before the geometry loader allocates any mesh. */
// @vitest-environment node
import { describe, expect, it, vi, afterEach } from "vitest";
import { sha256Blob } from "@/lib/artifact-upload";
import { aSlice, sliceFile } from "@/test-support/slicing";
import { boxSoup } from "@/test-support/meshes";
import { atPose, origin } from "../placement";
import {
  inspectSource,
  loadPlate,
  plateLimit,
  projectFits,
  readProjectArchive,
  restoreLayouts,
} from "../sources";

afterEach(() => vi.unstubAllGlobals());

describe("inspectSource", () => {
  function mesh() {
    const count = 65537;
    const bytes = new Uint8Array(84 + count * 50);
    new DataView(bytes.buffer).setUint32(80, count, true);
    return bytes;
  }

  it.each([
    { offset: 1, data: new TextEncoder().encode("cOlOr=") },
    { offset: 71, data: new TextEncoder().encode("mATERIAL=") },
    { offset: -2, data: new Uint8Array([0x01]) },
    { offset: -1, data: new Uint8Array([0x80]) },
  ])("rejects a material-bearing STL before mesh conversion", async ({ offset, data }) => {
    const bytes = mesh();
    bytes.set(data, offset < 0 ? bytes.length + offset : offset);
    await expect(inspectSource(new Blob([bytes]), bytes.length)).rejects.toMatchObject({
      code: "slicing_unsupported_color",
    });
  });
  it("accepts an attribute-free binary STL across chunk boundaries", async () => {
    const bytes = mesh();
    bytes.set(new TextEncoder().encode("solid cyan"));
    bytes[bytes.length - 3] = 0xff;
    await expect(inspectSource(new Blob([bytes]), bytes.length)).resolves.toBeUndefined();
  });
  it("rejects forged binary triangle counts", async () => {
    const bytes = new ArrayBuffer(134);
    new DataView(bytes).setUint32(80, 0xffffffff, true);
    await expect(inspectSource(new Blob([bytes]), 134)).rejects.toMatchObject({
      code: "slicing_invalid_source",
    });
  });
  it("rejects ambiguous ASCII headers", async () => {
    const bytes = new Blob(["     solid body".padEnd(134, " ")]);
    await expect(inspectSource(bytes, 134)).rejects.toMatchObject({
      code: "slicing_invalid_source",
    });
  });
  it("allows bounded ASCII geometry", async () => {
    const text =
      "solid body\nfacet normal 0 0 1\nouter loop\n vertex 0 0 0\n vertex 1 0 0\n vertex 0 1 0\nendloop\nendfacet\nendsolid body";
    await expect(inspectSource(new Blob([text]), text.length)).resolves.toBeUndefined();
  });
});
describe("loadPlate", () => {
  it("rejects a replacement artifact before reading bytes", async () => {
    const fetch = vi.fn<typeof globalThis.fetch>();
    vi.stubGlobal("fetch", fetch);
    await expect(
      loadPlate({ ...sliceFile, sha256: "0".repeat(64) }, aSlice(), new AbortController().signal),
    ).rejects.toMatchObject({ code: "slicing_stale" });
    expect(fetch).not.toHaveBeenCalled();
  });

  it("refuses a misbound plan", async () => {
    const fetch = vi.fn<typeof globalThis.fetch>();
    vi.stubGlobal("fetch", fetch);
    const replay = aSlice();
    replay.plan.design_version_id++;
    await expect(loadPlate(sliceFile, replay, new AbortController().signal)).rejects.toMatchObject({
      code: "slicing_stale",
    });
    expect(fetch).not.toHaveBeenCalled();
  });

  it("limits the exact plate input size", async () => {
    const fetch = vi.fn<typeof globalThis.fetch>();
    vi.stubGlobal("fetch", fetch);
    const replay = aSlice();
    replay.plan.extras = [
      {
        filename: "fixture.stl",
        size_bytes: 52_428_800,
        sha256: "c".repeat(64),
        token: "b".repeat(32),
      },
    ];
    replay.plan.configuration.objects.push({ ...replay.plan.configuration.objects[0], source: 1 });
    await expect(
      loadPlate({ ...sliceFile, size_bytes: 52_428_800 }, replay, new AbortController().signal),
    ).rejects.toMatchObject({ code: "slicing_invalid_source" });
    expect(fetch).not.toHaveBeenCalled();
  });
});

describe("Project geometry", () => {
  const block = { name: "block.stl", positions: boxSoup([1, 2, 3], [11, 22, 33]), file: null };
  const item = atPose(block, origin);
  const local = () => ({ ...item, source: { ...block, file: new File(["abc"], "clip.stl") } });
  const first = { source: 0, ...origin };
  it("counts shared file bytes once across every plate", () => {
    const clip = local();
    const plates = [
      [item, clip, clip],
      [item, clip],
    ];
    expect(projectFits(plates, plateLimit - 3)).toBe(true);
    expect(projectFits(plates, plateLimit - 2)).toBe(false);
  });
  it("refuses a seventeenth source across two otherwise valid plates", () => {
    const a = [item, ...Array.from({ length: 8 }, local)];
    const b = [item, ...Array.from({ length: 8 }, local)];
    expect(projectFits([a, b], 700)).toBe(false);
    expect(projectFits([a, b.slice(0, -1)], 700)).toBe(true);
  });
  it("reuses measured geometry across translated copies", () => {
    const [a, b] = restoreLayouts(
      [
        { number: 4, objects: [first] },
        {
          number: 7,
          objects: [
            { ...first, x: 36 },
            { ...first, x: -36, rx: 90 },
          ],
        },
      ],
      [block],
    );
    expect(a.number).toBe(4);
    expect(b.number).toBe(7);
    expect(a.items[0].center).toBe(b.items[0].center);
    expect(a.items[0].pose.x).toBe(0);
    expect(b.items.map((i) => i.pose.x)).toEqual([36, -36]);
    expect(b.items[1].height).toBeCloseTo(20);
    expect(a.items[0].height).toBeCloseTo(30);
  });
  it("rejects an invalid translation even on a previously measured mesh", () => {
    expect(() =>
      restoreLayouts([{ number: 1, objects: [first, { ...first, x: 1234 }] }], [block]),
    ).toThrow("slicing_invalid_source");
  });
});

describe("readProjectArchive", () => {
  const artifact = { ...sliceFile, file_type: "3mf" as const, sha256: "5".repeat(64) };
  const signal = new AbortController().signal;
  async function archive(issue = "") {
    const mesh = new Uint8Array(134);
    new DataView(mesh.buffer).setUint32(80, 1, true);
    const hash = await sha256Blob(new Blob([mesh]));
    const part = {
      name: "Part",
      size_bytes: 134,
      sha256: hash,
      triangles: 1,
      width: 1,
      height: 1,
      depth: 1,
    };
    const contents = {
      manifest: {
        source_sha256: issue === "source" ? "3".repeat(64) : artifact.sha256,
        format: "3mf",
        parts: [part, { ...part, size_bytes: issue === "size" ? 133 : 134 }],
        plates: [
          { number: 1, objects: [{ source: 0, ...origin }] },
          { number: 2, objects: [{ source: 1, ...origin }] },
        ],
      },
      project: {
        format: issue === "format" ? "step" : "3mf",
        manifest_sha256: "e".repeat(64),
        acknowledged: false,
        parts: issue === "count" ? [hash] : [hash, issue === "digest" ? "b".repeat(64) : hash],
      },
    };
    const header = new TextEncoder().encode(
      issue === "json" ? "{broken" : JSON.stringify(contents),
    );
    const prefix = new ArrayBuffer(4);
    new DataView(prefix).setUint32(0, issue === "oversize" ? 2_000_000 : header.length, true);
    if (issue === "short") return new Blob([new Uint8Array(2)]);
    if (issue === "corrupt") mesh[12] = 4;
    return new Blob([prefix, header, mesh, mesh, issue === "extra" ? "x" : ""]);
  }

  it("checks the received mesh identities", async () => {
    const result = await readProjectArchive(await archive(), artifact, null, signal);
    expect(result.parts.map((blob) => blob.size)).toEqual([134, 134]);
    expect(result.manifest.plates[1].objects[0].source).toBe(1);
    expect(result.project.acknowledged).toBe(false);
  });

  it.each([
    "short",
    "oversize",
    "json",
    "extra",
    "corrupt",
    "source",
    "digest",
    "count",
    "size",
    "format",
  ])("rejects a corrupt project response", async (reason) => {
    await expect(
      readProjectArchive(await archive(reason), artifact, null, signal),
    ).rejects.toMatchObject({ code: "slicing_invalid_source" });
  });

  it("refuses a stale replay", async () => {
    const replay = aSlice();
    replay.plan.project = {
      format: "3mf",
      manifest_sha256: "1".repeat(64),
      parts: [],
      acknowledged: true,
    };
    await expect(
      readProjectArchive(await archive(), artifact, replay, signal),
    ).rejects.toMatchObject({ code: "slicing_stale" });
  });
});
