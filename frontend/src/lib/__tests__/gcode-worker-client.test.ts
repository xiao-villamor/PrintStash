/** A preview owns one worker and releases it on result, failure or cancellation. */
import { beforeEach, describe, expect, it, vi } from "vitest";
import {
  parseGcodeInWorker,
  ToolpathParseError,
  type ToolpathWorker,
  type ToolpathWorkerReply,
} from "../gcode-worker-client";
import { parseGcode } from "../gcode";
import { TEST_HEIGHT_RAMP } from "@/test-support/toolpath";

function workerBoundary() {
  const worker: ToolpathWorker = {
    onmessage: null,
    onmessageerror: null,
    onerror: null,
    postMessage: vi.fn<ToolpathWorker["postMessage"]>(),
    terminate: vi.fn<ToolpathWorker["terminate"]>(),
  };
  const send = (data: ToolpathWorkerReply) =>
    worker.onmessage?.(new MessageEvent("message", { data }));
  return { worker, send, create: () => worker };
}

beforeEach(() => {
  // The page's stylesheet resolves these roles; the worker cannot read CSS.
  document.documentElement.style.setProperty("--scene-height-low", TEST_HEIGHT_RAMP[0]);
  document.documentElement.style.setProperty("--scene-height-high", TEST_HEIGHT_RAMP[1]);
});

describe("Cancelable toolpath parsing", () => {
  it("requests filament tracking through the worker", async () => {
    const boundary = workerBoundary();
    const text = "M83\nT1\nG1 X10 E1";
    const result = parseGcodeInWorker(text, new AbortController().signal, boundary.create, true);
    expect(boundary.worker.postMessage).toHaveBeenCalledWith({
      text,
      heightRamp: TEST_HEIGHT_RAMP,
      trackFilaments: true,
    });
    boundary.send({ kind: "ready", data: parseGcode(text, TEST_HEIGHT_RAMP, undefined, true) });
    expect((await result).filaments?.slots).toEqual(new Uint8Array([1]));
    expect(boundary.worker.terminate).toHaveBeenCalledTimes(1);
  });
  it("resolves geometry through the worker", async () => {
    const boundary = workerBoundary();
    const signal = new AbortController().signal;
    const result = parseGcodeInWorker("G1 X10 E1", signal, boundary.create);
    expect(boundary.worker.postMessage).toHaveBeenCalledWith({
      text: "G1 X10 E1",
      heightRamp: TEST_HEIGHT_RAMP,
    });
    boundary.send({ kind: "ready", data: parseGcode("G1 X10 E1", TEST_HEIGHT_RAMP) });
    expect((await result).bounds.sizeX).toBe(10);
    expect(boundary.worker.terminate).toHaveBeenCalledTimes(1);
  });
  it("terminates a busy parser when the user leaves the preview", async () => {
    const boundary = workerBoundary();
    const controller = new AbortController();
    const result = parseGcodeInWorker("G1 X10 E1", controller.signal, boundary.create);
    controller.abort();
    await expect(result).rejects.toMatchObject({ name: "AbortError" });
    expect(boundary.worker.terminate).toHaveBeenCalledTimes(1);
  });
  it("does not create a worker for an already canceled request", async () => {
    const create = vi.fn<() => ToolpathWorker>();
    const controller = new AbortController();
    controller.abort();
    await expect(parseGcodeInWorker("", controller.signal, create)).rejects.toMatchObject({
      name: "AbortError",
    });
    expect(create).not.toHaveBeenCalled();
  });
  it("returns a recognizable segment-limit error", async () => {
    const boundary = workerBoundary();
    const result = parseGcodeInWorker("", new AbortController().signal, boundary.create);
    boundary.send({ kind: "error", code: "limit" });
    await expect(result).rejects.toMatchObject({ code: "limit" });
    expect(boundary.worker.terminate).toHaveBeenCalledTimes(1);
  });
  it("reports invalid input after worker cleanup", async () => {
    const boundary = workerBoundary();
    const result = parseGcodeInWorker("bad input", new AbortController().signal, boundary.create);
    boundary.send({ kind: "error", code: "invalid" });
    await expect(result).rejects.toMatchObject({ code: "invalid" });
    expect(boundary.worker.terminate).toHaveBeenCalledTimes(1);
  });
  it.each([
    { label: "an empty message", data: null },
    { label: "an unknown reply kind", data: { kind: "progress", percent: 50 } },
    { label: "an unknown error code", data: { kind: "error", code: "out_of_memory" } },
    {
      label: "missing dimensions",
      data: {
        kind: "ready",
        data: { ...parseGcode("G1 X10 E1", TEST_HEIGHT_RAMP), bounds: { maxDim: 10 } },
      },
    },
    {
      label: "truncated colours",
      data: {
        kind: "ready",
        data: { ...parseGcode("G1 X10 E1", TEST_HEIGHT_RAMP), extrudeColors: new Uint8Array(0) },
      },
    },
    {
      label: "inconsistent layers",
      data: { kind: "ready", data: { ...parseGcode("", TEST_HEIGHT_RAMP), totalLayers: -1 } },
    },
    { label: "empty geometry", data: { kind: "ready", data: {} } },
    { label: "geometry without data", data: { kind: "ready" } },
  ])("rejects $label as a worker failure", async ({ data }) => {
    const boundary = workerBoundary();
    const result = parseGcodeInWorker("G1 X10 E1", new AbortController().signal, boundary.create);
    boundary.worker.onmessage?.(new MessageEvent<unknown>("message", { data }));

    const failure = await result.catch((cause: unknown) => cause);
    expect(failure).not.toBeInstanceOf(ToolpathParseError);
    expect(failure).toMatchObject({ message: "toolpath_worker_reply_invalid" });
    expect(boundary.worker.terminate).toHaveBeenCalledTimes(1);
  });
  it("retires the worker when the reply cannot be deserialized", async () => {
    const boundary = workerBoundary();
    const controller = new AbortController();
    const result = parseGcodeInWorker("", controller.signal, boundary.create);
    boundary.worker.onmessageerror?.(new MessageEvent("messageerror"));
    controller.abort();

    await expect(result).rejects.toThrow("toolpath_worker_reply_invalid");
    expect(boundary.worker.terminate).toHaveBeenCalledTimes(1);
  });
  it("retires a crashed worker", async () => {
    const boundary = workerBoundary();
    const controller = new AbortController();
    const result = parseGcodeInWorker("G1 X10 E1", controller.signal, boundary.create);
    boundary.worker.onerror?.(new ErrorEvent("error"));

    await expect(result).rejects.toThrow("toolpath_worker_failed");
    controller.abort();
    expect(boundary.worker.terminate).toHaveBeenCalledTimes(1);
  });
  it("retires the worker after dispatch failure", async () => {
    const boundary = workerBoundary();
    const controller = new AbortController();
    const failure = new DOMException("Cannot clone input", "DataCloneError");
    boundary.worker.postMessage = () => {
      throw failure;
    };

    await expect(parseGcodeInWorker("G1 X10 E1", controller.signal, boundary.create)).rejects.toBe(
      failure,
    );
    controller.abort();
    expect(boundary.worker.terminate).toHaveBeenCalledTimes(1);
  });
  it("removes its abort listener after completion", async () => {
    const boundary = workerBoundary();
    const controller = new AbortController();
    const result = parseGcodeInWorker("", controller.signal, boundary.create);
    boundary.send({ kind: "ready", data: parseGcode("", TEST_HEIGHT_RAMP) });
    await result;
    controller.abort();
    expect(boundary.worker.terminate).toHaveBeenCalledTimes(1);
  });
});
