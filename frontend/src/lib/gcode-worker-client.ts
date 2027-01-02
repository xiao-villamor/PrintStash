/** Canceling a preview terminates its parser, including an in-progress long arc. */
import type { ToolpathData } from "./gcode";
import { readHeightRamp } from "./theme-tokens";
import {
  isToolpathWorkerReply,
  type ToolpathErrorCode,
  type ToolpathWorkerRequest,
} from "./gcode-worker-protocol";

export type { ToolpathWorkerReply } from "./gcode-worker-protocol";
/** The parser refused the G-code; a malformed reply is a worker failure instead. */
export class ToolpathParseError extends Error {
  constructor(public readonly code: ToolpathErrorCode) {
    super(`toolpath_${code}`);
  }
}
export interface ToolpathWorker {
  onmessage: ((event: MessageEvent<unknown>) => void) | null;
  onmessageerror: ((event: MessageEvent<unknown>) => void) | null;
  onerror: ((event: ErrorEvent) => void) | null;
  postMessage(message: ToolpathWorkerRequest): void;
  terminate(): void;
}
export function createToolpathWorker(): ToolpathWorker {
  return new Worker(new URL("./gcode-worker.ts", import.meta.url), { type: "module" });
}

export function parseGcodeInWorker(
  text: string,
  signal: AbortSignal,
  createWorker = createToolpathWorker,
  trackFilaments = false,
): Promise<ToolpathData> {
  return new Promise((resolve, reject) => {
    if (signal.aborted) {
      reject(new DOMException("Preview cancelled", "AbortError"));
      return;
    }
    const worker = createWorker();
    const clean = () => {
      worker.terminate();
      signal.removeEventListener("abort", abort);
    };
    const abort = () => {
      clean();
      reject(new DOMException("Preview cancelled", "AbortError"));
    };
    worker.onmessage = (event) => {
      clean();
      if (!isToolpathWorkerReply(event)) reject(new Error("toolpath_worker_reply_invalid"));
      else if (event.data.kind === "ready") resolve(event.data.data);
      else reject(new ToolpathParseError(event.data.code));
    };
    worker.onmessageerror = () => {
      clean();
      reject(new Error("toolpath_worker_reply_invalid"));
    };
    worker.onerror = () => {
      clean();
      reject(new Error("toolpath_worker_failed"));
    };
    signal.addEventListener("abort", abort, { once: true });
    try {
      const request = { text, heightRamp: readHeightRamp() };
      worker.postMessage(trackFilaments ? { ...request, trackFilaments: true } : request);
    } catch (error) {
      clean();
      reject(error);
    }
  });
}
