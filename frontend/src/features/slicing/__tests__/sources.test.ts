/** Reject oversized or untrusted triangle headers before the geometry loader allocates any mesh. */
// @vitest-environment node
import { describe, expect, it, vi, afterEach } from "vitest";
import { aSlice, sliceFile } from "@/test-support/slicing";
import { boxSoup } from "@/test-support/meshes";
import { atPose, origin } from "../placement";
import { inspectSource, loadPlate, plateLimit, projectFits, restoreLayouts } from "../sources";

afterEach(() => vi.unstubAllGlobals());

describe("inspectSource", () => {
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
