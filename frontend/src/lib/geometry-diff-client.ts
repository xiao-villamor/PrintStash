import { Matrix4 } from "three";
import type { GeometryDiffReply, GeometryDiffRequest } from "./geometry-diff-protocol";
import type { MeasuredPair, MeshDeviations } from "./geometry-diff-summary";
import { MeasuredMesh, MeshReadings } from "./measured-mesh";

export interface GeometryDiffWorker {
  onmessage: ((event: MessageEvent<GeometryDiffReply>) => void) | null;
  onerror: ((event: ErrorEvent) => void) | null;
  postMessage(message: GeometryDiffRequest, transfer?: Transferable[]): void;
  terminate(): void;
}

export type GeometryDiffWorkerFactory = () => GeometryDiffWorker;

export const createGeometryDiffWorker: GeometryDiffWorkerFactory = () =>
  new Worker(new URL("../workers/geometry-diff.worker.ts", import.meta.url), { type: "module" });

export interface GeometryDiffSession {
  prepared: Promise<MeasuredPair>;
  align(): Promise<{ matrix: number[]; residual: number }>;
  measure(
    matrix: number[] | null,
    onProgress?: (fraction: number) => void,
  ): Promise<MeshDeviations>;
  dispose(): void;
}

type Terminal = Exclude<GeometryDiffReply, { type: "progress" }>;

function channel(worker: GeometryDiffWorker, onProgress: (done: number, total: number) => void) {
  const waiting: { resolve: (reply: Terminal) => void; reject: (error: Error) => void }[] = [];
  let failure: Error | null = null;
  const fail = (error: Error) => {
    failure = error;
    for (const pending of waiting.splice(0)) pending.reject(error);
  };
  worker.onmessage = ({ data }) => {
    if (data.type === "progress") {
      onProgress(data.done, data.total);
      return;
    }
    const pending = waiting.shift();
    if (!pending) return;
    if (data.type === "failed") pending.reject(new Error(data.reason));
    else pending.resolve(data);
  };
  worker.onerror = () => fail(new Error("geometry_diff_worker_failed"));
  return {
    request(message: GeometryDiffRequest): Promise<Terminal> {
      if (failure) return Promise.reject(failure);
      return new Promise((resolve, reject) => {
        waiting.push({ resolve, reject });
        try {
          worker.postMessage(message);
        } catch (error) {
          waiting.pop();
          reject(error instanceof Error ? error : new Error("geometry_diff_post_failed"));
        }
      });
    },
    close() {
      fail(new DOMException("Geometry comparison closed", "AbortError"));
      worker.onmessage = null;
      worker.onerror = null;
      worker.terminate();
    },
  };
}

function unexpected(reply: Terminal): never {
  throw new Error(`geometry_diff_unexpected_${reply.type}`);
}
function capOf(reply: Terminal) {
  return reply.type === "prepared" ? reply.cap : unexpected(reply);
}
function asAligned(reply: Terminal) {
  return reply.type === "aligned" ? reply : unexpected(reply);
}
function asMesh(reply: Terminal) {
  if (reply.type !== "prepared") unexpected(reply);
  const { soup, bounds, area, volume } = reply;
  return new MeasuredMesh(soup, { bounds, area, volume });
}
function asReadings(reply: Terminal) {
  if (reply.type !== "measured") unexpected(reply);
  const { distances, outside, furthestOutside, furthestInside, levels } = reply;
  return new MeshReadings(distances, outside, { furthestOutside, furthestInside, levels });
}

export function openGeometryDiff(
  reference: Float32Array<ArrayBuffer>,
  compare: Float32Array<ArrayBuffer>,
  createWorker: GeometryDiffWorkerFactory = createGeometryDiffWorker,
): GeometryDiffSession {
  const progress = { forward: [0, 0], backward: [0, 0] };
  let listener: ((fraction: number) => void) | undefined;
  const report = () => {
    const done = progress.forward[0] + progress.backward[0];
    const total = progress.forward[1] + progress.backward[1];
    if (total > 0) listener?.(done / total);
  };
  const forward = channel(createWorker(), (done, total) => {
    progress.forward = [done, total];
    report();
  });
  const backward = channel(createWorker(), (done, total) => {
    progress.backward = [done, total];
    report();
  });
  const prepared = Promise.all([
    forward.request({ type: "prepare", surface: reference, points: compare }),
    backward.request({ type: "prepare", surface: compare, points: reference }),
  ]).then(([toReference, toCompare]) => ({
    compare: asMesh(toReference),
    reference: asMesh(toCompare),
    cap: Math.min(capOf(toReference), capOf(toCompare)),
  }));
  prepared.catch(() => {});
  return {
    prepared,
    async align() {
      await prepared;
      const reply = asAligned(await forward.request({ type: "align" }));
      return { matrix: reply.matrix, residual: reply.residual };
    },
    async measure(matrix, onProgress) {
      await prepared;
      listener = onProgress;
      progress.forward = [0, 0];
      progress.backward = [0, 0];
      const inverse = matrix === null ? null : new Matrix4().fromArray(matrix).invert().toArray();
      try {
        const [toReference, toCompare] = await Promise.all([
          forward.request({ type: "measure", matrix }),
          backward.request({ type: "measure", matrix: inverse }),
        ]);
        return { compare: asReadings(toReference), reference: asReadings(toCompare) };
      } finally {
        if (listener === onProgress) listener = undefined;
      }
    },
    dispose() {
      forward.close();
      backward.close();
    },
  };
}
