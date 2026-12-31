import type { DeviationReading } from "./deviation-levels";
import type { MeshBounds } from "./measured-mesh";

export type GeometryDiffRequest =
  | {
      type: "prepare";
      surface: Float32Array<ArrayBuffer>;
      points: Float32Array<ArrayBuffer>;
    }
  | { type: "align" }
  | { type: "measure"; matrix: number[] | null };

export type GeometryDiffReply =
  | {
      type: "prepared";
      soup: Float32Array<ArrayBuffer>;
      bounds: MeshBounds;
      area: number;
      volume: number;
      cap: number;
    }
  | { type: "aligned"; matrix: number[]; residual: number }
  | { type: "progress"; done: number; total: number }
  | ({
      type: "measured";
      distances: Float32Array<ArrayBuffer>;
    } & DeviationReading)
  | { type: "failed"; reason: string };
