/*
 * Measured meshes and readings travel through React props. React's
 * development build lists each enumerable value of a changed prop, three
 * levels deep, typed arrays element by element: a comparison's buffers once
 * held every control for seconds that way. They live in private fields.
 */
import { describe, expect, it } from "vitest";
import { DEVIATION_TOLERANCES, readDeviations } from "@/lib/deviation-levels";
import { MeasuredMesh, MeshReadings } from "@/lib/measured-mesh";

describe("MeasuredMesh and MeshReadings", () => {
  const positions = new Float32Array(9);
  const mesh = new MeasuredMesh(positions, {
    bounds: { min: [0, 0, 0], max: [1, 1, 1] },
    area: 2,
    volume: 0,
  });
  const distances = new Float32Array([0, 0.3, 0]);
  const { outside, ...facts } = readDeviations(distances, new Float32Array([1]));
  const readings = new MeshReadings(distances, outside, facts);

  it("hands out their buffers without listing them", () => {
    expect(mesh.positions).toBe(positions);
    expect(readings.distances).toBe(distances);
    expect(readings.outside).toBe(outside);
    // What React's development build lists of a prop: its own enumerable values.
    for (const held of [mesh, readings])
      expect(Object.values(held).filter((value) => ArrayBuffer.isView(value))).toEqual([]);
  });

  it("looks a tolerance's figures up", () => {
    expect(readings.at(0.2).outsideCorners).toBe(3);
    expect(readings.at(0.5).outsideCorners).toBe(0);
  });

  it("refuses readings without a level for every tolerance", () => {
    expect(
      () =>
        new MeshReadings(distances, outside, {
          ...facts,
          levels: facts.levels.slice(0, DEVIATION_TOLERANCES.length - 1),
        }),
    ).toThrow("deviation_levels_incomplete");
  });
});
