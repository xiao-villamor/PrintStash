/**
 * What a geometry comparison hands the page: each mesh as measured and its
 * readings, with every buffer out of sight.
 *
 * React's development build lists each enumerable value of a changed prop,
 * typed arrays element by element, to label its performance track. Passed as
 * props, a few million readings held every control for seconds. Private
 * fields are not enumerable, so these objects pass through props at no cost
 * in either build.
 */
import {
  DEVIATION_TOLERANCES,
  type DeviationLevel,
  type DeviationTolerance,
} from "./deviation-levels";

export type Point = readonly [number, number, number];

export interface MeshBounds {
  min: Point;
  max: Point;
}

/** One mesh as measured: its long edges split, so the readings have somewhere to sit. */
export class MeasuredMesh {
  readonly #positions: Float32Array<ArrayBuffer>;
  readonly bounds: MeshBounds;
  /** Surface area, in square millimetres. */
  readonly area: number;
  /** Enclosed volume, in cubic millimetres. */
  readonly volume: number;

  constructor(
    positions: Float32Array<ArrayBuffer>,
    facts: { bounds: MeshBounds; area: number; volume: number },
  ) {
    this.#positions = positions;
    this.bounds = facts.bounds;
    this.area = facts.area;
    this.volume = facts.volume;
  }

  /** Triangle soup, xyz per corner. */
  get positions(): Float32Array<ArrayBuffer> {
    return this.#positions;
  }
}

/** One mesh's signed distances to the other, and what they amount to at each tolerance. */
export class MeshReadings {
  readonly #distances: Float32Array<ArrayBuffer>;
  readonly #outside: Uint32Array<ArrayBuffer>;
  /** Furthest any corner stands outside the other mesh. */
  readonly furthestOutside: number;
  /** Furthest any corner sits inside the other mesh, as a positive distance. */
  readonly furthestInside: number;
  /** One entry per tolerance, in the order of `DEVIATION_TOLERANCES`. */
  readonly levels: readonly DeviationLevel[];

  constructor(
    distances: Float32Array<ArrayBuffer>,
    outside: Uint32Array<ArrayBuffer>,
    facts: { furthestOutside: number; furthestInside: number; levels: readonly DeviationLevel[] },
  ) {
    if (facts.levels.length !== DEVIATION_TOLERANCES.length)
      throw new Error("deviation_levels_incomplete");
    this.#distances = distances;
    this.#outside = outside;
    this.furthestOutside = facts.furthestOutside;
    this.furthestInside = facts.furthestInside;
    this.levels = facts.levels;
  }

  /** Signed distance at every corner: positive outside the other mesh, negative inside. */
  get distances(): Float32Array<ArrayBuffer> {
    return this.#distances;
  }

  /**
   * Corner indices of the triangles standing outside the other mesh, furthest
   * first: those beyond a tolerance are a prefix, `outsideCorners` long.
   */
  get outside(): Uint32Array<ArrayBuffer> {
    return this.#outside;
  }

  at(tolerance: DeviationTolerance): DeviationLevel {
    return this.levels[DEVIATION_TOLERANCES.indexOf(tolerance)];
  }
}
