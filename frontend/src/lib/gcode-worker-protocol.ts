/** Shared replies keep the worker independent of its browser-side controller. */
import type { HeightRamp, ToolpathData } from "./gcode";

export interface ToolpathWorkerRequest {
  text: string;
  heightRamp: HeightRamp;
  trackFilaments?: true;
}

export const TOOLPATH_ERROR_CODES = ["limit", "invalid"] as const;
export type ToolpathErrorCode = (typeof TOOLPATH_ERROR_CODES)[number];

export type ToolpathWorkerReply =
  | { kind: "ready"; data: ToolpathData }
  | { kind: "error"; code: ToolpathErrorCode };

// Structured cloning reconstructs the buffers in the receiving realm. Check
// their shape without walking the parser's potentially millions of vertices.
export function isToolpathWorkerReply(
  event: MessageEvent<unknown>,
): event is MessageEvent<ToolpathWorkerReply> {
  const reply = event.data;
  if (!(reply instanceof Object) || !("kind" in reply)) return false;
  if (reply.kind === "error")
    return "code" in reply && TOOLPATH_ERROR_CODES.some((code) => code === reply.code);
  if (reply.kind !== "ready" || !("data" in reply)) return false;
  const data = reply.data;
  if (!(data instanceof Object) || !("bounds" in data)) return false;
  const bounds = data.bounds;
  if (!(bounds instanceof Object)) return false;
  if ("filaments" in data) {
    const value = data.filaments;
    if (
      !(value instanceof Object) ||
      !("slots" in value) ||
      !(value.slots instanceof Uint8Array) ||
      !("mask" in value) ||
      !Number.isInteger(value.mask) ||
      Number(value.mask) < 1 ||
      Number(value.mask) > 15 ||
      !("extrudePositions" in data) ||
      !(data.extrudePositions instanceof Float32Array) ||
      value.slots.length * 6 !== data.extrudePositions.length
    )
      return false;
  }
  return (
    "extrudePositions" in data &&
    data.extrudePositions instanceof Float32Array &&
    "extrudeColors" in data &&
    data.extrudeColors instanceof Uint8Array &&
    "extrudeFeatures" in data &&
    data.extrudeFeatures instanceof Uint8Array &&
    "travelPositions" in data &&
    data.travelPositions instanceof Float32Array &&
    data.extrudePositions.length === data.extrudeFeatures.length * 3 &&
    data.extrudeColors.length === data.extrudeFeatures.length * 4 &&
    "features" in data &&
    Array.isArray(data.features) &&
    "layerRanges" in data &&
    Array.isArray(data.layerRanges) &&
    "totalLayers" in data &&
    data.totalLayers === data.layerRanges.length &&
    "declaredLayers" in data &&
    (data.declaredLayers === null || Number.isInteger(data.declaredLayers)) &&
    "cumulativeVertices" in data &&
    data.cumulativeVertices instanceof Uint32Array &&
    data.cumulativeVertices.length === data.totalLayers + 1 &&
    "sizeX" in bounds &&
    Number.isFinite(bounds.sizeX) &&
    "sizeY" in bounds &&
    Number.isFinite(bounds.sizeY) &&
    "sizeZ" in bounds &&
    Number.isFinite(bounds.sizeZ) &&
    "maxDim" in bounds &&
    Number.isFinite(bounds.maxDim) &&
    "minX" in bounds &&
    Number.isFinite(bounds.minX) &&
    "minY" in bounds &&
    Number.isFinite(bounds.minY) &&
    "centerX" in bounds &&
    Number.isFinite(bounds.centerX) &&
    "centerY" in bounds &&
    Number.isFinite(bounds.centerY)
  );
}
