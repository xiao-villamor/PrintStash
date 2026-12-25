import { useEffect, useRef, useState } from "react";
import {
  openGeometryDiff,
  type GeometryDiffSession,
  type GeometryDiffWorkerFactory,
} from "./geometry-diff-client";
import type { MeasuredPair, MeshDeviations } from "./geometry-diff-summary";

export type GeometryPlacement = "original" | "aligned";

export interface MeasuredDiff {
  pair: MeasuredPair;
  deviations: MeshDeviations;
  matrix: number[] | null;
  residual: number | null;
}

export type GeometryDiffStep = "preparing" | "aligning" | "measuring";

export type GeometryDiff =
  | { state: "working"; step: GeometryDiffStep; progress: number | null }
  | ({ state: "ready" } & MeasuredDiff)
  | { state: "failed"; error: Error };

type Placed = Omit<MeasuredDiff, "pair">;

interface Opened {
  reference: Float32Array;
  compare: Float32Array;
  createWorker: GeometryDiffWorkerFactory | undefined;
  session: GeometryDiffSession;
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
  const opened = useRef<Opened | null>(null);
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
    const comparison = current;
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
      const pair = await session.prepared;
      let reading = comparison.readings.get(placement);
      if (reading === undefined) {
        reading = measureAt();
        comparison.readings.set(placement, reading);
        reading.catch(() => comparison.readings.delete(placement));
      }
      progressed.current = (progress) => show({ state: "working", step: "measuring", progress });
      show({
        state: "working",
        step: placement === "aligned" ? "aligning" : "measuring",
        progress: null,
      });
      const placed = await reading;
      show({ state: "ready", pair, ...placed });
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
