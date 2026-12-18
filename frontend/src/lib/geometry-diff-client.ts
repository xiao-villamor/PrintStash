/**
 * Compare two meshes in two workers, one per direction.
 *
 * The compare mesh is measured against the reference to show where material
 * was added or moved; the reference is measured against the compare mesh to
 * find what was taken away, which the first direction cannot see (a removed
 * fin leaves a flat face that sits right on the old surface). Each worker
 * builds the index of its surface once. Aligning runs in the forward worker;
 * the backward one measures with the inverse placement.
 */
import { Matrix4 } from "three";
import type { GeometryDiffReply, GeometryDiffRequest } from "./geometry-diff-protocol";

export interface GeometryDiffWorker {
  onmessage: ((event: MessageEvent<GeometryDiffReply>) => void) | null;
  onerror: ((event: ErrorEvent) => void) | null;
  postMessage(message: GeometryDiffRequest, transfer?: Transferable[]): void;
  terminate(): void;
}

export type GeometryDiffWorkerFactory = () => GeometryDiffWorker;

export const createGeometryDiffWorker: GeometryDiffWorkerFactory = () =>
  new Worker(new URL("../workers/geometry-diff.worker.ts", import.meta.url), { type: "module" });

export interface PreparedMeshes {
  /** Both meshes as measured, long edges split; draw these with the readings. */
  referenceSoup: Float32Array<ArrayBuffer>;
  compareSoup: Float32Array<ArrayBuffer>;
  referenceAreas: Float32Array;
  compareAreas: Float32Array;
  referenceVolume: number;
  compareVolume: number;
  /** Readings at or beyond this distance are only known to be at least it. */
  cap: number;
}

export interface MeshDeviations {
  /** At every corner of the compare mesh, its signed distance to the reference. */
  compare: Float32Array;
  /** At every corner of the reference mesh, its signed distance to the compare mesh. */
  reference: Float32Array;
}

export interface GeometryDiffSession {
  prepared: Promise<PreparedMeshes>;
  /** The placement laying the compare mesh onto the reference, column-major. */
  align(): Promise<{ matrix: number[]; residual: number }>;
  measure(
    matrix: number[] | null,
    onProgress?: (fraction: number) => void,
  ): Promise<MeshDeviations>;
  dispose(): void;
}

type Terminal = Exclude<GeometryDiffReply, { type: "progress" }>;

/** One worker answering its requests in order. */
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
function asPrepared(reply: Terminal) {
  return reply.type === "prepared" ? reply : unexpected(reply);
}
function asAligned(reply: Terminal) {
  return reply.type === "aligned" ? reply : unexpected(reply);
}
function asMeasured(reply: Terminal) {
  return reply.type === "measured" ? reply : unexpected(reply);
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
  // Each worker receives its own copy: the page keeps both meshes to draw them.
  const prepared = Promise.all([
    forward.request({ type: "prepare", surface: reference, points: compare }),
    backward.request({ type: "prepare", surface: compare, points: reference }),
  ]).then(([toReference, toCompare]) => {
    const a = asPrepared(toReference);
    const b = asPrepared(toCompare);
    return {
      compareSoup: a.soup,
      referenceSoup: b.soup,
      compareAreas: a.areas,
      referenceAreas: b.areas,
      compareVolume: a.volume,
      referenceVolume: b.volume,
      cap: Math.min(a.cap, b.cap),
    };
  });
  // Closing before anyone awaited the preparation is not an unhandled failure.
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
        return {
          compare: asMeasured(toReference).distances,
          reference: asMeasured(toCompare).distances,
        };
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
