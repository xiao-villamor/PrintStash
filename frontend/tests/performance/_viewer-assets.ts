/** Fixed local bytes for the same pair of Models in detail and comparison. */
import type { Page } from "@playwright/test";
import { createHash } from "node:crypto";
import { BoxGeometry, Mesh } from "three";
import { STLExporter } from "three/addons/exporters/STLExporter.js";
import { aMetadata, aModel, aRevision } from "../../src/test-support/factories";
import { aSimilarityCandidate, similarityStatus } from "../../src/test-support/similarity";

function box(id: number, size: number) {
  const geometry = new BoxGeometry(size, size / 2, size * 1.5, 32, 32, 32);
  const bytes = Buffer.from(new STLExporter().parse(new Mesh(geometry), { binary: true }).buffer);
  const file = aRevision({
    id,
    model_id: id,
    file_type: "stl",
    original_filename: `box-${size}.stl`,
    sha256: createHash("sha256").update(bytes).digest("hex"),
    size_bytes: bytes.length,
    metadata: aMetadata({
      bbox_x_mm: size,
      bbox_y_mm: size / 2,
      bbox_z_mm: size * 1.5,
      triangle_count: bytes.readUInt32LE(80),
    }),
  });
  return { bytes, file };
}

const left = box(1, 20);
const right = box(2, 40);
export const layers = 64;
const program = [
  "G90",
  "M83",
  "G1 X10 Y10",
  ...Array.from(
    { length: layers },
    (_, i) => `G1 Z${((i + 1) / 5).toFixed(1)}\nG1 X50 E1\nG1 Y30 E1\nG1 X10 E1\nG1 Y10 E1`,
  ),
].join("\n");
const revision = aRevision({
  id: 3,
  original_filename: "walls.gcode",
  is_recommended: true,
  gcode_revision_number: 1,
  size_bytes: Buffer.byteLength(program),
  sha256: createHash("sha256").update(program).digest("hex"),
});
export const assets = [left.file, right.file, revision].map((file) => ({
  name: file.original_filename,
  bytes: file.size_bytes,
  sha256: file.sha256,
}));

export async function serveViewers(page: Page) {
  const summary = {
    scale_factor: 2,
    transform: [
      [0.5, 0, 0, 0],
      [0, 0.5, 0, 0],
      [0, 0, 0.5, 0],
      [0, 0, 0, 1],
    ],
  };
  const candidate = aSimilarityCandidate({
    evidence_class: "rescaled",
    exact_equivalence: false,
    summary,
    primary_lineage_key: "whole",
    observations: [
      {
        id: 1,
        lineage_key: "whole",
        kind: "whole",
        evidence: summary,
        fingerprint_a_id: null,
        fingerprint_b_id: null,
        multiplicity_a: 1,
        multiplicity_b: 1,
        input_hash_a: left.file.sha256,
        input_hash_b: right.file.sha256,
      },
    ],
  });
  await page.route("**/similarity/runs", (route) =>
    route.fulfill({ json: { items: [], next_cursor: null } }),
  );
  await page.route("**/similarity/selection-preview", (route) =>
    route.fulfill({ json: { total: 1, by_class: { rescaled: 1 } } }),
  );
  await page.route("**/similarity/status", (route) => route.fulfill({ json: similarityStatus() }));
  await page.route("**/similarity/candidates?*", (route) =>
    route.fulfill({ json: { items: [candidate], next_cursor: null } }),
  );
  await page.route("**/similarity/candidates/1", (route) => route.fulfill({ json: candidate }));
  for (const [model, mesh, files] of [
    [candidate.model_a, left, [left.file, revision]],
    [candidate.model_b, right, [right.file]],
  ] as const) {
    await page.route(`**/models/${model.id}`, (route) =>
      route.fulfill({ json: aModel({ ...model, files: [...files] }) }),
    );
    await page.route(`**/models/${model.id}/print-jobs`, (route) => route.fulfill({ json: [] }));
    await page.route(`**/files/${mesh.file.id}/stl`, (route) =>
      route.fulfill({ contentType: "model/stl", body: mesh.bytes }),
    );
  }
  await page.route("**/files/3/toolpath", (route) =>
    route.fulfill({ contentType: "text/plain", body: program }),
  );
}
