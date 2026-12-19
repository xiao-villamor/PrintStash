import { geometryDiffEngine } from "@/lib/geometry-diff-engine";
import type { GeometryDiffRequest } from "@/lib/geometry-diff-protocol";

// A dedicated Worker: the engine answers every request, refusals included.
const handle = geometryDiffEngine((message, transfer = []) =>
  self.postMessage(message, { transfer }),
);
self.onmessage = (event: MessageEvent<GeometryDiffRequest>) => handle(event.data);
