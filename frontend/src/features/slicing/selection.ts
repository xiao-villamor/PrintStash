import { LineSegments2 } from "three/addons/lines/LineSegments2.js";
import { LineSegmentsGeometry } from "three/addons/lines/LineSegmentsGeometry.js";
import { LineMaterial } from "three/addons/lines/LineMaterial.js";
import { readColorToken } from "@/lib/theme-tokens";
import type { Piece } from "./placement";

function corners() {
  const points: number[] = [];
  for (const x of [-0.5, 0.5]) {
    for (const y of [-0.5, 0.5]) {
      for (const z of [-0.5, 0.5]) {
        points.push(x, y, z, x * 0.72, y, z, x, y, z, x, y * 0.72, z, x, y, z, x, y, z * 0.72);
      }
    }
  }
  return points;
}

export function selectionFrame() {
  const geometry = new LineSegmentsGeometry().setPositions(corners());
  const material = new LineMaterial({
    color: readColorToken("--scene-build-ink"),
    linewidth: 1.65,
    transparent: true,
    opacity: 0.95,
    depthWrite: false,
    depthTest: false,
  });
  const frame = new LineSegments2(geometry, material);
  frame.renderOrder = 1;
  function fit(piece: Piece) {
    frame.scale.set(piece.width + 2, piece.depth + 2, piece.height + 2);
    return frame;
  }
  function dispose() {
    geometry.dispose();
    material.dispose();
  }
  return { fit, dispose };
}
