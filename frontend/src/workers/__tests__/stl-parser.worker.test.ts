/** The STL worker must refuse invalid geometry before it reaches the viewer. */
// @vitest-environment node
import { afterAll, beforeAll, beforeEach, describe, expect, it, vi } from "vitest";
import type { StlParseReply, StlParseRequest } from "@/lib/stl-parser-types";

const postMessage = vi.fn<(reply: StlParseReply, options?: StructuredSerializeOptions) => void>();
interface WorkerScope {
  onmessage: ((event: MessageEvent<StlParseRequest>) => Promise<void>) | null;
  postMessage: typeof postMessage;
}
const worker: WorkerScope = { onmessage: null, postMessage };

function binaryStl(...faces: number[][]) {
  const view = new DataView(new ArrayBuffer(84 + faces.length * 50));
  view.setUint32(80, faces.length, true);
  faces.forEach((face, index) => {
    face.forEach((value, i) => view.setFloat32(84 + index * 50 + i * 4, value, true));
  });
  return new MessageEvent<StlParseRequest>("message", {
    data: { format: "stl", buffer: view.buffer },
  });
}

const triangle = [0, 0, 1, -1, 0, 0, 1, 0, 0, 0, 1, 0];

describe("STL parser worker", () => {
  beforeAll(async () => {
    vi.stubGlobal("self", worker);
    await import("../stl-parser.worker");
  });
  beforeEach(() => {
    postMessage.mockClear();
  });
  afterAll(() => vi.unstubAllGlobals());

  it("returns finite triangle data unchanged", async () => {
    const event = binaryStl(triangle);

    await worker.onmessage?.(event);

    expect(postMessage.mock.calls[0][0]).toEqual({
      state: "parsed",
      positions: new Float32Array([-1, 0, 0, 1, 0, 0, 0, 1, 0]),
      normals: new Float32Array([0, 0, 1, 0, 0, 1, 0, 0, 1]),
    });
  });

  it("refuses an empty mesh", async () => {
    const event = binaryStl();

    await worker.onmessage?.(event);

    expect(postMessage.mock.calls).toEqual([[{ state: "failed", reason: "stl_geometry_invalid" }]]);
  });

  it.each([NaN, Infinity, -Infinity])("refuses a non-finite final position (%s)", async (value) => {
    const event = binaryStl(triangle, triangle.with(-1, value));

    await worker.onmessage?.(event);

    expect(postMessage.mock.calls).toEqual([[{ state: "failed", reason: "stl_geometry_invalid" }]]);
  });

  it.each([NaN, Infinity, -Infinity])(
    "refuses a non-finite final face normal (%s)",
    async (value) => {
      const event = binaryStl(triangle, triangle.with(2, value));

      await worker.onmessage?.(event);

      expect(postMessage.mock.calls).toEqual([
        [{ state: "failed", reason: "stl_geometry_invalid" }],
      ]);
    },
  );
});
