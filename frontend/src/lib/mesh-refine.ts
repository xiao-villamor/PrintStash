/**
 * A triangle soup with no edge longer than a limit, for measuring.
 *
 * A deviation is read at the corners and blended across each triangle. CAD
 * exports draw a flat face with a few long triangles, so a change at one end
 * of a face would colour all of it. Splitting every edge longer than the
 * limit at its midpoint keeps a reading at least every `maxEdge`.
 *
 * The split is conforming: a long edge is split wherever it appears, at the
 * same float32 midpoint whichever way round its triangles name it, so the
 * refined soup has no cracks and its shared corners still weld.
 */

const STACK_TRIANGLES = 256;

/** The edge limit for a soup: a hundredth of its size, coarser when the result would exceed `budget` triangles. */
export function refinementEdge(positions: Float32Array, budget: number): number {
  const lower = [Infinity, Infinity, Infinity];
  const upper = [-Infinity, -Infinity, -Infinity];
  let area = 0;
  for (let base = 0; base < positions.length; base += 9) {
    for (let corner = 0; corner < 9; corner += 1) {
      const axis = corner % 3;
      const value = positions[base + corner];
      if (value < lower[axis]) lower[axis] = value;
      if (value > upper[axis]) upper[axis] = value;
    }
    const abx = positions[base + 3] - positions[base];
    const aby = positions[base + 4] - positions[base + 1];
    const abz = positions[base + 5] - positions[base + 2];
    const acx = positions[base + 6] - positions[base];
    const acy = positions[base + 7] - positions[base + 1];
    const acz = positions[base + 8] - positions[base + 2];
    area += Math.hypot(aby * acz - abz * acy, abz * acx - abx * acz, abx * acy - aby * acx) / 2;
  }
  const diagonal = Math.hypot(upper[0] - lower[0], upper[1] - lower[1], upper[2] - lower[2]);
  // A right triangle with legs `edge` covers edge²/2 of the surface.
  return Math.max(diagonal / 100, Math.sqrt((2 * area) / Math.max(budget, 1)), 1e-6);
}

export function refineSoup(positions: Float32Array, maxEdge: number): Float32Array<ArrayBuffer> {
  const limit = maxEdge * maxEdge;
  let out = new Float32Array(Math.max(positions.length, 9));
  let size = 0;
  const stack = new Float64Array(STACK_TRIANGLES * 9);
  const emit = (top: number) => {
    if (size + 9 > out.length) {
      const grown = new Float32Array(out.length * 2);
      grown.set(out);
      out = grown;
    }
    for (let index = 0; index < 9; index += 1) out[size + index] = stack[top + index];
    size += 9;
  };
  for (let base = 0; base < positions.length; base += 9) {
    for (let index = 0; index < 9; index += 1) stack[index] = positions[base + index];
    let depth = 1;
    while (depth > 0) {
      depth -= 1;
      const top = depth * 9;
      const ab = squared(stack, top, top + 3);
      const bc = squared(stack, top + 3, top + 6);
      const ca = squared(stack, top + 6, top);
      const longest = Math.max(ab, bc, ca);
      // A full stack emits as is: only a degenerate sliver gets this deep.
      // `!(>)` also emits a triangle whose lengths are NaN instead of splitting it forever.
      if (!(longest > limit) || depth + 2 > STACK_TRIANGLES) {
        emit(top);
        continue;
      }
      // Corners: a at top, b at top+3, c at top+6. Split the longest edge at m
      // and keep the winding: ab → (a,m,c)(m,b,c); bc → (a,b,m)(a,m,c); ca → (a,b,m)(m,b,c).
      const edge = longest === ab ? 0 : longest === bc ? 1 : 2;
      const from = top + edge * 3;
      const to = top + ((edge + 1) % 3) * 3;
      const m = [0, 1, 2].map((axis) => Math.fround((stack[from + axis] + stack[to + axis]) / 2));
      const a = [stack[top], stack[top + 1], stack[top + 2]];
      const b = [stack[top + 3], stack[top + 4], stack[top + 5]];
      const c = [stack[top + 6], stack[top + 7], stack[top + 8]];
      const [first, second] =
        edge === 0
          ? [
              [a, m, c],
              [m, b, c],
            ]
          : edge === 1
            ? [
                [a, b, m],
                [a, m, c],
              ]
            : [
                [a, b, m],
                [m, b, c],
              ];
      stack.set(first.flat(), top);
      stack.set(second.flat(), top + 9);
      depth += 2;
    }
  }
  return out.slice(0, size);
}

function squared(values: Float64Array, from: number, to: number): number {
  const x = values[to] - values[from];
  const y = values[to + 1] - values[from + 1];
  const z = values[to + 2] - values[from + 2];
  return x * x + y * y + z * z;
}
