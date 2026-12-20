/**
 * Messages between the page and a geometry comparison worker.
 *
 * One worker measures one direction: the points of one mesh against the
 * surface of the other. It keeps both meshes and the surface's index between
 * messages, so choosing another placement measures again without rebuilding.
 */
import type { DeviationReading } from "./deviation-levels";
import type { MeshBounds } from "./measured-mesh";

export type GeometryDiffRequest =
  | {
      type: "prepare";
      /** The mesh measured against, as a triangle soup. */
      surface: Float32Array<ArrayBuffer>;
      /** The mesh whose points are measured, as a triangle soup. */
      points: Float32Array<ArrayBuffer>;
    }
  /** Find the placement that lays the measured mesh onto the surface. */
  | { type: "align" }
  /** Measure with the measured mesh moved by `matrix`, column-major, or where it stands. */
  | { type: "measure"; matrix: number[] | null };

export type GeometryDiffReply =
  | {
      type: "prepared";
      /** The measured mesh with its long edges split: the triangles the readings belong to. */
      soup: Float32Array<ArrayBuffer>;
      bounds: MeshBounds;
      /** Surface area of the measured mesh. */
      area: number;
      /** Enclosed volume of the measured mesh. */
      volume: number;
      /** Distances at or beyond this read as `±cap`. */
      cap: number;
    }
  | { type: "aligned"; matrix: number[]; residual: number }
  | { type: "progress"; done: number; total: number }
  | ({
      type: "measured";
      /** Signed distance at every corner of the measured mesh. */
      distances: Float32Array<ArrayBuffer>;
    } & DeviationReading)
  | { type: "failed"; reason: string };
