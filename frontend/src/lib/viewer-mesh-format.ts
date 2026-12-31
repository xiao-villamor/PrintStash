/**
 * Decode the compact mesh the server derives for the 3D viewer.
 *
 * `backend/rust/src/viewer_mesh.rs` owns the layout: a 52-byte header, then a
 * meshoptimizer vertex stream of 16-bit positions quantized over the mesh's
 * bounds and a meshoptimizer index stream. The viewer draws flat-shaded
 * triangles, so the indexed mesh is expanded into the same triangle soup an
 * STL parses to, with one face normal per triangle.
 */
import type { MeshoptDecoder } from "meshoptimizer/decoder";

export const VIEWER_MESH_MAGIC = "PSVM";
export const VIEWER_MESH_FORMAT = 1;
const HEADER_BYTES = 52;
const VERTEX_STRIDE = 8;
const QUANTIZED = 65_535;

export interface DecodedViewerMesh {
  positions: Float32Array<ArrayBuffer>;
  normals: Float32Array<ArrayBuffer>;
  color?: string;
}

type Decoder = Pick<typeof MeshoptDecoder, "decodeVertexBuffer" | "decodeIndexBuffer">;

export function decodeViewerMesh(buffer: ArrayBuffer, decoder: Decoder): DecodedViewerMesh {
  if (buffer.byteLength < HEADER_BYTES) throw new Error("viewer_mesh_truncated");
  const view = new DataView(buffer);
  const magic = String.fromCharCode(...new Uint8Array(buffer, 0, 4));
  if (magic !== VIEWER_MESH_MAGIC) throw new Error("viewer_mesh_not_a_mesh");
  if (view.getUint32(4, true) !== VIEWER_MESH_FORMAT)
    throw new Error("viewer_mesh_format_unsupported");
  const vertexCount = view.getUint32(8, true);
  const indexCount = view.getUint32(12, true);
  const lower = [0, 1, 2].map((axis) => view.getFloat32(16 + axis * 4, true));
  const extent = [0, 1, 2].map((axis) => view.getFloat32(28 + axis * 4, true));
  const vertexBytes = view.getUint32(44, true);
  const indexBytes = view.getUint32(48, true);
  if (
    vertexCount === 0 ||
    indexCount === 0 ||
    indexCount % 3 !== 0 ||
    HEADER_BYTES + vertexBytes + indexBytes !== buffer.byteLength ||
    ![...lower, ...extent].every(Number.isFinite)
  )
    throw new Error("viewer_mesh_truncated");

  const vertices = new Uint8Array(vertexCount * VERTEX_STRIDE);
  decoder.decodeVertexBuffer(
    vertices,
    vertexCount,
    VERTEX_STRIDE,
    new Uint8Array(buffer, HEADER_BYTES, vertexBytes),
  );
  const indexBuffer = new Uint8Array(indexCount * 4);
  decoder.decodeIndexBuffer(
    indexBuffer,
    indexCount,
    4,
    new Uint8Array(buffer, HEADER_BYTES + vertexBytes, indexBytes),
  );
  const quantized = new DataView(vertices.buffer);
  const indices = new DataView(indexBuffer.buffer);
  const scale = extent.map((size) => size / QUANTIZED);

  const positions = new Float32Array(indexCount * 3);
  for (let corner = 0; corner < indexCount; corner += 1) {
    const vertex = indices.getUint32(corner * 4, true);
    if (vertex >= vertexCount) throw new Error("viewer_mesh_index_out_of_range");
    for (let axis = 0; axis < 3; axis += 1)
      positions[corner * 3 + axis] =
        lower[axis] + quantized.getUint16(vertex * VERTEX_STRIDE + axis * 2, true) * scale[axis];
  }
  return {
    positions,
    normals: faceNormals(positions),
    color: view.getUint8(40) === 1 ? hexColor(view, 41) : undefined,
  };
}

/** One unit normal per triangle, repeated on its corners; zero when it has no area. */
function faceNormals(positions: Float32Array<ArrayBuffer>): Float32Array<ArrayBuffer> {
  const normals = new Float32Array(positions.length);
  for (let base = 0; base < positions.length; base += 9) {
    const abx = positions[base + 3] - positions[base];
    const aby = positions[base + 4] - positions[base + 1];
    const abz = positions[base + 5] - positions[base + 2];
    const acx = positions[base + 6] - positions[base];
    const acy = positions[base + 7] - positions[base + 1];
    const acz = positions[base + 8] - positions[base + 2];
    const x = aby * acz - abz * acy;
    const y = abz * acx - abx * acz;
    const z = abx * acy - aby * acx;
    const length = Math.hypot(x, y, z);
    if (length === 0) continue;
    for (let corner = 0; corner < 9; corner += 3) {
      normals[base + corner] = x / length;
      normals[base + corner + 1] = y / length;
      normals[base + corner + 2] = z / length;
    }
  }
  return normals;
}

function hexColor(view: DataView, offset: number): string {
  const channels = [0, 1, 2].map((channel) =>
    view
      .getUint8(offset + channel)
      .toString(16)
      .padStart(2, "0"),
  );
  return `#${channels.join("")}`;
}
