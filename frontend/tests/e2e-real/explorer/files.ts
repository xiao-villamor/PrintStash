import { sha256 } from "../observer/api.ts";
import type { Artifact } from "../observer/world.ts";

const DOT = Buffer.from(
  "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg==",
  "base64",
);
const mesh = (file: string) => [
  `solid ${file}`,
  "facet normal 0 0 1",
  "outer loop",
  "vertex 0 0 0",
  "vertex 9 0 0",
  "vertex 0 9 0",
  "endloop",
  "endfacet",
  `endsolid ${file}`,
];
const slice = (file: string) => [`; ${file}`, "; filament used [g] = 6.8", "G28", "G1 Z0.2 F300"];

/** The bytes of a file the user has, which depend only on its name. */
export function contentOf(file: string): Buffer {
  if (file.endsWith(".png")) return Buffer.concat([DOT, Buffer.from(file)]);
  if (file.endsWith(".txt")) return Buffer.from(`Read ${file.slice(0, -4)} before printing`);
  const lines = file.endsWith(".stl") ? mesh(file) : slice(file);
  return Buffer.from(`${lines.join("\n")}\n`);
}

/** A file the user has, by its name. */
export const artifact = (name: string): Artifact => ({ name, sha256: sha256(contentOf(name)) });
