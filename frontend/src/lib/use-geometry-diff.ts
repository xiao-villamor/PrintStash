/**
 * The deviations between two meshes, measured off the page.
 *
 * A pair of meshes opens one comparison: two workers, each holding the index
 * of its surface. Each placement is measured once per pair in the same
 * workers and kept, so going back to one shows it again at once; the
 * alignment is searched once per pair. Leaving the pair or the page
 * terminates both workers, mid-measurement included.
 */
import { useEffect, useRef, useState } from "react";
import {
  openGeometryDiff,
  type GeometryDiffSession,
  type GeometryDiffWorkerFactory,
  type MeshDeviations,
  type PreparedMeshes,
} from "./geometry-diff-client";

export type GeometryPlacement = "original" | "aligned";

export interface MeasuredDiff {
  prepared: PreparedMeshes;
  deviations: MeshDeviations;
  /** Moves the compare mesh into the reference's frame; null where it stands. */
  matrix: number[] | null;
  /** Root mean square of the aligned fit; null where it stands. */
  residual: number | null;
}

export type GeometryDiffStep = "preparing" | "aligning" | "measuring";

export type GeometryDiff =
  | { state: "working"; step: GeometryDiffStep; progress: number | null }
  | ({ state: "ready" } & MeasuredDiff)
  | { state: "failed"; error: Error };

type Placed = Omit<MeasuredDiff, "prepared">;

interface Opened {
  reference: Float32Array;
  compare: Float32Array;
  createWorker: GeometryDiffWorkerFactory | undefined;
  session: GeometryDiffSession;
  /** One reading per placement, kept while the pair is open. */
  readings: Map<GeometryPlacement, Promise<Placed>>;
}

interface Reading {
  reference: Float32Array;
  compare: Float32Array;
  placement: GeometryPlacement;
  diff: GeometryDiff;
}

export function useGeometryDiff(
  reference: Float32Array<ArrayBuffer>,
  compare: Float32Array<ArrayBuffer>,
  placement: GeometryPlacement,
  createWorker?: GeometryDiffWorkerFactory,
): GeometryDiff {
  // The workers outlive a placement change and end with the pair or the page.
  const opened = useRef<Opened | null>(null);
  // Progress of the reading under way, for whichever placement waits on it.
  const progressed = useRef<((progress: number) => void) | null>(null);
  useEffect(
    () => () => {
      opened.current?.session.dispose();
      opened.current = null;
    },
    [],
  );
  const [reading, setReading] = useState<Reading | null>(null);
  useEffect(() => {
    let current = opened.current;
    if (
      current === null ||
      current.reference !== reference ||
      current.compare !== compare ||
      current.createWorker !== createWorker
    ) {
      current?.session.dispose();
      current = {
        reference,
        compare,
        createWorker,
        session: openGeometryDiff(reference, compare, createWorker),
        readings: new Map(),
      };
      opened.current = current;
    }
    const { session } = current;
    let live = true;
    const show = (diff: GeometryDiff) => {
      if (live) setReading({ reference, compare, placement, diff });
    };
    const pair = current;
    const measureAt = async (): Promise<Placed> => {
      let matrix: number[] | null = null;
      let residual: number | null = null;
      if (placement === "aligned") ({ matrix, residual } = await session.align());
      const deviations = await session.measure(matrix, (progress) =>
        progressed.current?.(progress),
      );
      return { deviations, matrix, residual };
    };
    const run = async () => {
      const prepared = await session.prepared;
      let reading = pair.readings.get(placement);
      if (reading === undefined) {
        reading = measureAt();
        pair.readings.set(placement, reading);
        // A failed reading is not kept: asking again measures again.
        reading.catch(() => pair.readings.delete(placement));
      }
      progressed.current = (progress) => show({ state: "working", step: "measuring", progress });
      show({
        state: "working",
        step: placement === "aligned" ? "aligning" : "measuring",
        progress: null,
      });
      const placed = await reading;
      show({ state: "ready", prepared, ...placed });
    };
    run().catch((error: Error) => show({ state: "failed", error }));
    return () => {
      live = false;
      progressed.current = null;
    };
  }, [reference, compare, placement, createWorker]);

  if (
    reading !== null &&
    reading.reference === reference &&
    reading.compare === compare &&
    reading.placement === placement
  )
    return reading.diff;
  return { state: "working", step: "preparing", progress: null };
}
