/**
 * The browser reads the compact mesh the server's encoder writes.
 *
 * `fixtures/tetrahedron.psvm` comes from `backend/rust/src/viewer_mesh.rs`,
 * and `backend/rust/tests/viewer_mesh.rs` fails when the encoder no longer
 * writes exactly these bytes, so both sides share one format.
 */
// @vitest-environment node
import { readFileSync } from "node:fs";
import { join } from "node:path";
import { MeshoptDecoder } from "meshoptimizer/decoder";
import { beforeAll, describe, expect, it } from "vitest";
import { decodeViewerMesh } from "../viewer-mesh-format";

const fixture = readFileSync(join(import.meta.dirname, "fixtures", "tetrahedron.psvm"));

function bytes(): ArrayBuffer {
  return fixture.buffer.slice(fixture.byteOffset, fixture.byteOffset + fixture.byteLength);
}

function triangles(positions: Float32Array): number[][][] {
  const result: number[][][] = [];
  for (let base = 0; base < positions.length; base += 9)
    result.push(
      [0, 3, 6].map((corner) => Array.from(positions.slice(base + corner, base + corner + 3))),
    );
  return result;
}

/** A triangle as its corners from the lowest, keeping the winding. */
function canonical(triangle: number[][]): string {
  const keys = triangle.map((corner) => corner.map((value) => Math.round(value * 1000)).join(","));
  const first = keys.indexOf([...keys].sort()[0]);
  return [0, 1, 2].map((step) => keys[(first + step) % 3]).join(" ");
}

beforeAll(async () => {
  await MeshoptDecoder.ready;
});

describe("decodeViewerMesh", () => {
  it("restores every triangle with its winding, without the sliver", () => {
    const mesh = decodeViewerMesh(bytes(), MeshoptDecoder);

    expect(triangles(mesh.positions).map(canonical).sort()).toEqual(
      [
        [
          [0, 0, 0],
          [0, 10, 0],
          [10, 0, 0],
        ],
        [
          [0, 0, 0],
          [10, 0, 0],
          [0, 0, 20],
        ],
        [
          [0, 0, 0],
          [0, 0, 20],
          [0, 10, 0],
        ],
        [
          [10, 0, 0],
          [0, 10, 0],
          [0, 0, 20],
        ],
      ]
        .map(canonical)
        .sort(),
    );
  });

  it("gives each triangle its outward unit normal", () => {
    const mesh = decodeViewerMesh(bytes(), MeshoptDecoder);
    const normals = triangles(mesh.normals).map((corners) => corners[0].map(Math.round));
    const corners = triangles(mesh.positions).map(canonical);

    expect(
      normals[
        corners.indexOf(
          canonical([
            [0, 0, 0],
            [0, 10, 0],
            [10, 0, 0],
          ]),
        )
      ],
    ).toEqual([0, 0, -1]);
    for (const [x, y, z] of triangles(mesh.normals).flat())
      expect(Math.hypot(x, y, z)).toBeCloseTo(1, 5);
  });

  it("carries the uniform colour as a hex string", () => {
    expect(decodeViewerMesh(bytes(), MeshoptDecoder).color).toBe("#e53042");
  });

  it.each([
    ["shorter than its header", (data: Uint8Array) => data.slice(0, 40), "viewer_mesh_truncated"],
    ["cut short", (data: Uint8Array) => data.slice(0, -1), "viewer_mesh_truncated"],
    [
      "another file",
      (data: Uint8Array) => Uint8Array.from(data, (byte, index) => (index === 0 ? 0x73 : byte)),
      "viewer_mesh_not_a_mesh",
    ],
    [
      "a newer format",
      (data: Uint8Array) => Uint8Array.from(data, (byte, index) => (index === 4 ? 2 : byte)),
      "viewer_mesh_format_unsupported",
    ],
  ])("refuses bytes %s", (_name, change, reason) => {
    const changed = change(new Uint8Array(bytes()));

    expect(() => decodeViewerMesh(changed.slice().buffer, MeshoptDecoder)).toThrow(reason);
  });

  it("refuses an index past the last vertex", () => {
    // The index stream is entropy coded, so stand in for a decoder that yields a bad index.
    const pastTheEnd = {
      decodeVertexBuffer: MeshoptDecoder.decodeVertexBuffer,
      decodeIndexBuffer: (...args: Parameters<typeof MeshoptDecoder.decodeIndexBuffer>) => {
        MeshoptDecoder.decodeIndexBuffer(...args);
        new DataView(args[0].buffer).setUint32(0, 0xffff_ffff, true);
      },
    };

    expect(() => decodeViewerMesh(bytes(), pastTheEnd)).toThrow("viewer_mesh_index_out_of_range");
  });
});
