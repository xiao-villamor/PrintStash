/**
 * The work of one geometry comparison worker, apart from the worker itself so
 * a test can drive the real protocol in-process.
 */
import { Matrix4 } from "three";
import type { GeometryDiffReply, GeometryDiffRequest } from "./geometry-diff-protocol";
import { alignMesh } from "./mesh-alignment";
import { readDeviations } from "./deviation-levels";
import {
  boundsDiagonal,
  enclosedVolume,
  meshSurface,
  soupBounds,
  signedDistances,
  triangleAreas,
  type DistanceLimits,
  type MeshSurface,
} from "./mesh-deviation";
import { refineSoup, refinementEdge } from "./mesh-refine";
import { weldCorners, type WeldedCorners } from "./mesh-weld";

/** Readings closer than this are the same surface: a micron, far under any tolerance. */
const FLOOR_MM = 0.002;
/** Splitting long edges stops here, so a huge flat part cannot grow without bound. */
const REFINE_BUDGET = 600_000;

interface Prepared {
  surface: MeshSurface;
  soup: Float32Array;
  /** Area of each triangle of `soup`. */
  areas: Float32Array;
  welded: WeldedCorners;
  limits: DistanceLimits;
}

export type GeometryDiffPost = (message: GeometryDiffReply, transfer?: Transferable[]) => void;

/** Handles one worker's requests in order; every refusal is a `failed` reply. */
export function geometryDiffEngine(
  reply: GeometryDiffPost,
): (request: GeometryDiffRequest) => void {
  let prepared: Prepared | null = null;
  function handle(request: GeometryDiffRequest) {
    if (request.type === "prepare") {
      if (!isSoup(request.surface) || !isSoup(request.points))
        throw new Error("geometry_diff_mesh_invalid");
      const surface = meshSurface(request.surface);
      // The surface stays exact; only the measured mesh gains readings.
      const soup = refineSoup(request.points, refinementEdge(request.points, REFINE_BUDGET));
      const welded = weldCorners(soup);
      const cap = Math.max(1, boundsDiagonal(request.surface) / 4);
      const areas = triangleAreas(soup);
      prepared = { surface, soup, areas, welded, limits: { floor: FLOOR_MM, cap } };
      let area = 0;
      for (const each of areas) area += each;
      const shown = soup.slice();
      reply(
        {
          type: "prepared",
          soup: shown,
          bounds: soupBounds(soup),
          area,
          volume: enclosedVolume(soup),
          cap,
        },
        [shown.buffer],
      );
      return;
    }
    if (prepared === null) throw new Error("geometry_diff_not_prepared");
    if (request.type === "align") {
      const { matrix, residual } = alignMesh(prepared.surface, prepared.soup);
      reply({ type: "aligned", matrix, residual });
      return;
    }
    const { surface, areas, welded, limits } = prepared;
    const transform = request.matrix === null ? null : new Matrix4().fromArray(request.matrix);
    const total = welded.points.length / 3;
    const atPoints = signedDistances(surface, welded.points, transform, limits, (done) =>
      reply({ type: "progress", done, total }),
    );
    const distances = new Float32Array(welded.corners.length);
    for (let corner = 0; corner < distances.length; corner += 1)
      distances[corner] = atPoints[welded.corners[corner]];
    // Every tolerance is read here, once, so the page never walks the readings.
    const reading = readDeviations(distances, areas);
    reply({ type: "measured", distances, ...reading }, [distances.buffer, reading.outside.buffer]);
  }
  return (request) => {
    try {
      handle(request);
    } catch (error) {
      reply({
        type: "failed",
        reason: error instanceof Error ? error.message : "geometry_diff_failed",
      });
    }
  };
}

/** Whole triangles of finite coordinates; anything else is refused before measuring. */
function isSoup(positions: Float32Array): boolean {
  return positions.length > 0 && positions.length % 9 === 0 && positions.every(Number.isFinite);
}
