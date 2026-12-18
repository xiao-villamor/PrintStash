/**
 * The distinct corners of a triangle soup.
 *
 * The viewer meshes are expanded into one position per triangle corner, so a
 * surface point is repeated by every triangle that meets there, six times on
 * an ordinary mesh. Measuring a mesh against another visits each distinct
 * point once and copies the reading back to its corners. Corners are equal
 * when their coordinates are bit-identical, which every shared vertex of the
 * compact mesh and of an STL is.
 */

export interface WeldedCorners {
  /** Distinct points, xyz. */
  points: Float32Array<ArrayBuffer>;
  /** For every corner of the soup, the index of its point. */
  corners: Uint32Array<ArrayBuffer>;
}

const EMPTY = -1;
const NEGATIVE_ZERO = 0x8000_0000;

export function weldCorners(positions: Float32Array): WeldedCorners {
  if (positions.length % 3 !== 0) throw new Error("mesh_positions_not_xyz");
  const count = positions.length / 3;
  const bits = new Uint32Array(positions.buffer, positions.byteOffset, positions.length);
  let capacity = 1;
  while (capacity < count * 2) capacity *= 2;
  const mask = capacity - 1;
  const table = new Int32Array(capacity).fill(EMPTY);
  const firstCorner = new Uint32Array(count);
  const corners = new Uint32Array(count);
  let unique = 0;
  for (let corner = 0; corner < count; corner += 1) {
    const x = canonical(bits[corner * 3]);
    const y = canonical(bits[corner * 3 + 1]);
    const z = canonical(bits[corner * 3 + 2]);
    let slot =
      (Math.imul(x, 73_856_093) ^ Math.imul(y, 19_349_663) ^ Math.imul(z, 83_492_791)) & mask;
    for (;;) {
      const point = table[slot];
      if (point === EMPTY) {
        table[slot] = unique;
        firstCorner[unique] = corner;
        corners[corner] = unique;
        unique += 1;
        break;
      }
      const other = firstCorner[point] * 3;
      if (
        canonical(bits[other]) === x &&
        canonical(bits[other + 1]) === y &&
        canonical(bits[other + 2]) === z
      ) {
        corners[corner] = point;
        break;
      }
      slot = (slot + 1) & mask;
    }
  }
  const points = new Float32Array(unique * 3);
  for (let point = 0; point < unique; point += 1) {
    const corner = firstCorner[point] * 3;
    points[point * 3] = positions[corner];
    points[point * 3 + 1] = positions[corner + 1];
    points[point * 3 + 2] = positions[corner + 2];
  }
  return { points, corners };
}

/** Zero and negative zero are the same coordinate. */
function canonical(value: number): number {
  return value === NEGATIVE_ZERO ? 0 : value;
}
