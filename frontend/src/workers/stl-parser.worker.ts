import { MeshoptDecoder } from "meshoptimizer/decoder";
import { embeddedStlColor } from "@/lib/embedded-stl-color";
import type { StlParseReply, StlParseRequest } from "@/lib/stl-parser-types";
import { decodeViewerMesh, type DecodedViewerMesh } from "@/lib/viewer-mesh-format";

// The compact mesh needs only the decoder; three's STL reader, most of this
// worker's code, loads when an STL arrives.
async function parseStl(buffer: ArrayBuffer): Promise<DecodedViewerMesh> {
  const { STLLoader } = await import("three/addons/loaders/STLLoader.js");
  const geometry = new STLLoader().parse(buffer);
  try {
    return {
      positions: new Float32Array(geometry.getAttribute("position").array),
      normals: new Float32Array(geometry.getAttribute("normal").array),
      color: embeddedStlColor(buffer),
    };
  } finally {
    geometry.dispose();
  }
}

async function parse({ format, buffer }: StlParseRequest): Promise<DecodedViewerMesh> {
  if (format === "stl") return parseStl(buffer);
  await MeshoptDecoder.ready;
  return decodeViewerMesh(buffer, MeshoptDecoder);
}

function valid({ positions, normals }: DecodedViewerMesh): boolean {
  const length = positions.length;
  if (length === 0 || length % 9 !== 0 || normals.length !== length) return false;
  for (let i = 0; i < length; i += 1) {
    if (!Number.isFinite(positions[i]) || !Number.isFinite(normals[i])) return false;
  }
  return true;
}

// This module is bundled as a dedicated Worker; it never runs on Window. A
// rejection inside an async handler never reaches the page's `onerror`, so
// every refusal is a reply.
self.onmessage = async (event: MessageEvent<StlParseRequest>) => {
  let mesh: DecodedViewerMesh;
  try {
    mesh = await parse(event.data);
  } catch (error) {
    const reason = error instanceof Error ? error.message : "stl_geometry_invalid";
    self.postMessage({ state: "failed", reason } satisfies StlParseReply);
    return;
  }
  if (!valid(mesh)) {
    self.postMessage({ state: "failed", reason: "stl_geometry_invalid" } satisfies StlParseReply);
    return;
  }
  const { positions, normals, color } = mesh;
  const reply: StlParseReply = { state: "parsed", positions, normals, color };
  self.postMessage(reply, { transfer: [positions.buffer, normals.buffer] });
};
