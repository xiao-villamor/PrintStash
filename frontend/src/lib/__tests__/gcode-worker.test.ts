/** The disposable parser worker transfers geometry or a bounded, recognizable failure. */
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { isToolpathWorkerReply, type ToolpathWorkerReply } from "../gcode-worker-protocol";
import type { HeightRamp } from "../gcode";
import { TEST_HEIGHT_RAMP } from "@/test-support/toolpath";

interface WorkerScope {
  onmessage: ((event: MessageEvent<{ text: string; heightRamp: HeightRamp }>) => void) | null;
  postMessage: ReturnType<
    typeof vi.fn<(message: ToolpathWorkerReply, transfer: Transferable[]) => void>
  >;
}

const boundary: WorkerScope = {
  onmessage: null,
  postMessage: vi.fn<(message: ToolpathWorkerReply, transfer: Transferable[]) => void>(),
};

beforeEach(async () => {
  vi.resetModules();
  boundary.onmessage = null;
  boundary.postMessage.mockReset();
  vi.stubGlobal("self", boundary);
  await import("../gcode-worker");
});
afterEach(() => vi.unstubAllGlobals());

describe("toolpath worker", () => {
  it("transfers all parsed geometry buffers", () => {
    boundary.onmessage?.(
      new MessageEvent("message", { data: { text: "G1 X10 E1", heightRamp: TEST_HEIGHT_RAMP } }),
    );

    const [reply, transfer] = boundary.postMessage.mock.calls[0];
    expect(reply.kind).toBe("ready");
    expect(transfer).toHaveLength(5);
    expect(transfer.every((buffer) => buffer instanceof ArrayBuffer)).toBe(true);
    expect(transfer).toContain(reply.kind === "ready" && reply.data.extrudeFeatures.buffer);
    expect(reply).toMatchObject({ data: { bounds: { sizeX: 10 } } });
  });
  it("reports segment refusal without transferring partial geometry", () => {
    boundary.onmessage?.(
      new MessageEvent("message", {
        data: {
          text: "G1 X1000000000000\nG2 I-1000000000000 E1",
          heightRamp: TEST_HEIGHT_RAMP,
        },
      }),
    );

    expect(boundary.postMessage.mock.calls).toEqual([[{ kind: "error", code: "limit" }, []]]);
  });
  it("reports malformed geometry without transferring buffers", () => {
    boundary.onmessage?.(
      new MessageEvent("message", {
        data: { text: "G1 X10\nG2 X-10 R1 E1", heightRamp: TEST_HEIGHT_RAMP },
      }),
    );

    expect(boundary.postMessage.mock.calls).toEqual([[{ kind: "error", code: "invalid" }, []]]);
  });
  it.each([
    { label: "geometry", text: "G1 X10 E1" },
    { label: "segment refusal", text: "G1 X1000000000000\nG2 I-1000000000000 E1" },
    { label: "malformed geometry", text: "G1 X10\nG2 X-10 R1 E1" },
  ])("replies with $label in the shape the client accepts", ({ text }) => {
    boundary.onmessage?.(
      new MessageEvent("message", { data: { text, heightRamp: TEST_HEIGHT_RAMP } }),
    );

    const [reply] = boundary.postMessage.mock.calls[0];
    expect(isToolpathWorkerReply(new MessageEvent("message", { data: reply }))).toBe(true);
  });
});
