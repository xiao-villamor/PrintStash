import { sha256 } from "../observer/api.ts";
import type { Artifact } from "../observer/world.ts";

/** The bytes of a file the user has, which depend only on its name. */
export function contentOf(file: string): Buffer {
  const lines = file.endsWith(".stl")
    ? [
        `solid ${file}`,
        "facet normal 0 0 1",
        "outer loop",
        "vertex 0 0 0",
        "vertex 9 0 0",
        "vertex 0 9 0",
        "endloop",
        "endfacet",
        `endsolid ${file}`,
      ]
    : [`; ${file}`, "; filament used [g] = 6.8", "G28", "G1 Z0.2 F300"];
  return Buffer.from(`${lines.join("\n")}\n`);
}

/** A file the user has, by its name. */
export const artifact = (name: string): Artifact => ({ name, sha256: sha256(contentOf(name)) });
