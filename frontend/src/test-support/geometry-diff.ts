/** The geometry comparison engine behind the worker interface, in-process for tests, and what React would see of its results. */
import type { GeometryDiffViewerProps } from "@/components/model-detail/design-versions/geometry-diff-viewer";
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

/**
 * Every typed array React's prop logging would list from the scene's props:
 * it walks own enumerable values three levels down.
 */
export function buffersReactWouldList(props: GeometryDiffViewerProps): string[] {
  return listedBuffers(Object.entries(props), 1);
}

function listedBuffers(entries: [string, unknown][], depth: number): string[] {
  const found: string[] = [];
  for (const [key, value] of entries) {
    if (key.startsWith("_")) continue;
    if (ArrayBuffer.isView(value)) found.push(`${key} at depth ${depth}`);
    else if (value instanceof Object && depth < 3)
      found.push(...listedBuffers(Object.entries(value), depth + 1));
  }
  return found;
}
