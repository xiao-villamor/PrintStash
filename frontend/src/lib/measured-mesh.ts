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
  readonly area: number;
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

  get positions(): Float32Array<ArrayBuffer> {
    return this.#positions;
  }
}

/** One mesh's signed distances to the other, and what they amount to at each tolerance. */
export class MeshReadings {
  readonly #distances: Float32Array<ArrayBuffer>;
  readonly #outside: Uint32Array<ArrayBuffer>;
  readonly furthestOutside: number;
  readonly furthestInside: number;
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

  get distances(): Float32Array<ArrayBuffer> {
    return this.#distances;
  }

  get outside(): Uint32Array<ArrayBuffer> {
    return this.#outside;
  }

  at(tolerance: DeviationTolerance): DeviationLevel {
    return this.levels[DEVIATION_TOLERANCES.indexOf(tolerance)];
  }
}
