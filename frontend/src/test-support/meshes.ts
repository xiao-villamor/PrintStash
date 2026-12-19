/** Triangle soups for the geometry comparison tests, wound outward. */
import { Matrix4, Vector3 } from "three";

type Point = readonly [number, number, number];

/** An axis-aligned box from `min` to `max`, 12 triangles facing out. */
export function boxSoup(min: Point, max: Point): Float32Array<ArrayBuffer> {
  const corner = (x: number, y: number, z: number): Point => [
    x ? max[0] : min[0],
    y ? max[1] : min[1],
    z ? max[2] : min[2],
  ];
  const faces: [Point, Point, Point, Point, Point][] = [
    [corner(1, 0, 0), corner(1, 1, 0), corner(1, 1, 1), corner(1, 0, 1), [1, 0, 0]],
    [corner(0, 0, 0), corner(0, 0, 1), corner(0, 1, 1), corner(0, 1, 0), [-1, 0, 0]],
    [corner(0, 1, 0), corner(0, 1, 1), corner(1, 1, 1), corner(1, 1, 0), [0, 1, 0]],
    [corner(0, 0, 0), corner(1, 0, 0), corner(1, 0, 1), corner(0, 0, 1), [0, -1, 0]],
    [corner(0, 0, 1), corner(1, 0, 1), corner(1, 1, 1), corner(0, 1, 1), [0, 0, 1]],
    [corner(0, 0, 0), corner(0, 1, 0), corner(1, 1, 0), corner(1, 0, 0), [0, 0, -1]],
  ];
  const values: number[] = [];
  for (const [a, b, c, d, out] of faces) {
    for (const triangle of [
      [a, b, c],
      [a, c, d],
    ]) {
      const [p, q, r] = triangle.map((point) => new Vector3(...point));
      const normal = new Vector3().subVectors(q, p).cross(new Vector3().subVectors(r, p));
      const ordered = normal.dot(new Vector3(...out)) >= 0 ? [p, q, r] : [p, r, q];
      for (const point of ordered) values.push(point.x, point.y, point.z);
    }
  }
  return new Float32Array(values);
}

/** Several soups as one. */
export function joinSoups(...soups: Float32Array[]): Float32Array<ArrayBuffer> {
  const joined = new Float32Array(soups.reduce((size, soup) => size + soup.length, 0));
  let at = 0;
  for (const soup of soups) {
    joined.set(soup, at);
    at += soup.length;
  }
  return joined;
}

/** A soup moved by `matrix`. */
export function moveSoup(soup: Float32Array, matrix: Matrix4): Float32Array<ArrayBuffer> {
  const moved = new Float32Array(soup.length);
  const point = new Vector3();
  for (let index = 0; index < soup.length; index += 3) {
    point.fromArray(soup, index).applyMatrix4(matrix);
    point.toArray(moved, index);
  }
  return moved;
}

/** A part with no symmetry: an L with a raised pad at one end. */
export function bracketSoup(): Float32Array<ArrayBuffer> {
  return joinSoups(
    boxSoup([0, 0, 0], [30, 10, 5]),
    boxSoup([0, 10, 0], [10, 25, 5]),
    boxSoup([20, 0, 5], [30, 10, 8]),
  );
}

/** A triangle wound to face `out`. */
function facing(points: Point[], out: Point): number[] {
  const [p, q, r] = points.map((point) => new Vector3(...point));
  const normal = new Vector3().subVectors(q, p).cross(new Vector3().subVectors(r, p));
  const ordered = normal.dot(new Vector3(...out)) >= 0 ? [p, q, r] : [p, r, q];
  return ordered.flatMap((point) => [point.x, point.y, point.z]);
}

/**
 * One closed solid: a 20 × 10 × 2 plate with a 4 mm wide rib of `rib` mm
 * standing on its middle, as a CAD union exports it. Without a rib it is the
 * plain plate. The plate's top face under the rib is not part of the solid.
 */
export function teeSoup(rib: number): Float32Array<ArrayBuffer> {
  const top = 2 + rib;
  // The profile in x and z, counter-clockwise seen from +y.
  const profile: [number, number][] =
    rib > 0
      ? [
          [0, 0],
          [20, 0],
          [20, 2],
          [12, 2],
          [12, top],
          [8, top],
          [8, 2],
          [0, 2],
        ]
      : [
          [0, 0],
          [20, 0],
          [20, 2],
          [12, 2],
          [8, 2],
          [0, 2],
        ];
  const values: number[] = [];
  for (let index = 0; index < profile.length; index += 1) {
    const [ax, az] = profile[index];
    const [bx, bz] = profile[(index + 1) % profile.length];
    const out: Point = [bz - az, 0, ax - bx];
    const a0: Point = [ax, 0, az];
    const a1: Point = [ax, 10, az];
    const b0: Point = [bx, 0, bz];
    const b1: Point = [bx, 10, bz];
    values.push(...facing([a0, b0, b1], out), ...facing([a0, b1, a1], out));
  }
  // Caps as rectangles that meet corner to corner, so no edge has a T-junction.
  const caps: [number, number, number, number][] = [
    [0, 0, 8, 2],
    [8, 0, 12, 2],
    [12, 0, 20, 2],
  ];
  if (rib > 0) caps.push([8, 2, 12, top]);
  for (const [x0, z0, x1, z1] of caps) {
    for (const [y, side] of [
      [0, -1],
      [10, 1],
    ] as const) {
      const out: Point = [0, side, 0];
      values.push(
        ...facing(
          [
            [x0, y, z0],
            [x1, y, z0],
            [x1, y, z1],
          ],
          out,
        ),
        ...facing(
          [
            [x0, y, z0],
            [x1, y, z1],
            [x0, y, z1],
          ],
          out,
        ),
      );
    }
  }
  return new Float32Array(values);
}
