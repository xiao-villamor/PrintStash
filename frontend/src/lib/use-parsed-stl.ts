import { useEffect, useState } from "react";
import { BufferGeometry, BufferAttribute } from "three";
import type { TriangleArrays } from "./plate-geometry";
import { parseStl, type MeshFormat, type StlWorkerFactory } from "./stl-parser";

/** Downloaded mesh bytes, usually a blob URL, and how to read them. */
export interface MeshBytes {
  url: string;
  format: MeshFormat;
}

export type ParsedStl =
  | { state: "loading" }
  | {
      state: "ready";
      url: string;
      format: MeshFormat;
      geometry: BufferGeometry;
      triangles: TriangleArrays;
      color?: string;
    }
  | { state: "failed"; url: string; format: MeshFormat; error: Error };

export function useParsedStl(source: MeshBytes | null, createWorker?: StlWorkerFactory): ParsedStl {
  const [result, setResult] = useState<ParsedStl>({ state: "loading" });
  const url = source?.url ?? null;
  const format = source?.format ?? "stl";
  useEffect(() => {
    if (url === null) return;
    const controller = new AbortController();
    let geometry: BufferGeometry | null = null;
    void parseStl(url, controller.signal, format, createWorker)
      .then((parsed) => {
        if (controller.signal.aborted) return;
        geometry = new BufferGeometry();
        geometry.setAttribute("position", new BufferAttribute(parsed.positions, 3));
        geometry.setAttribute("normal", new BufferAttribute(parsed.normals, 3));
        setResult({
          state: "ready",
          url,
          format,
          geometry,
          color: parsed.color,
          triangles: { positions: parsed.positions, normals: parsed.normals },
        });
      })
      .catch((error: Error) => {
        if (!controller.signal.aborted) setResult({ state: "failed", url, format, error });
      });
    return () => {
      controller.abort();
      geometry?.dispose();
    };
  }, [url, format, createWorker]);
  return result.state !== "loading" && result.url === url && result.format === format
    ? result
    : { state: "loading" };
}
