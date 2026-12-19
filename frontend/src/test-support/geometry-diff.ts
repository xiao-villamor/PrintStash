/** The geometry comparison engine behind the worker interface, in-process for tests. */
import type { GeometryDiffWorker, GeometryDiffWorkerFactory } from "@/lib/geometry-diff-client";
import { geometryDiffEngine } from "@/lib/geometry-diff-engine";
import type { GeometryDiffReply, GeometryDiffRequest } from "@/lib/geometry-diff-protocol";

/** The real engine behind the worker interface, answering asynchronously like a worker. */
export function inProcessWorkers(log: GeometryDiffRequest["type"][] = []) {
  let terminated = 0;
  const factory: GeometryDiffWorkerFactory = () => {
    const worker: GeometryDiffWorker = {
      onmessage: null,
      onerror: null,
      postMessage(message) {
        log.push(message.type);
        handle(message);
      },
      terminate() {
        terminated += 1;
      },
    };
    const handle = geometryDiffEngine((reply: GeometryDiffReply) =>
      queueMicrotask(() => worker.onmessage?.(new MessageEvent("message", { data: reply }))),
    );
    return worker;
  };
  return { factory, terminated: () => terminated };
}
