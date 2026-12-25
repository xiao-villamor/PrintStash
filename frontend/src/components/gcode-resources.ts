import { useEffect, useMemo } from "react";
import * as THREE from "three";
import type { ToolpathData } from "@/lib/gcode";
import { createToolpathLines } from "@/lib/toolpath-lines";

/** Three resources supplied to R3F as primitives or geometry props stay ours.
 * A layer change only updates the extrusion uniforms. */
export function useToolpathResources(
  data: ToolpathData,
  printerBedMm: { x: number; y: number } | null,
  travelColor: string,
) {
  const extrusions = useMemo(() => createToolpathLines(data), [data]);
  useEffect(() => () => extrusions.dispose(), [extrusions]);

  const travelGeometry = useMemo(() => {
    const geometry = new THREE.BufferGeometry();
    geometry.setAttribute("position", new THREE.BufferAttribute(data.travelPositions, 3));
    return geometry;
  }, [data]);
  useEffect(() => () => travelGeometry.dispose(), [travelGeometry]);

  const travelMaterial = useMemo(
    () => new THREE.LineBasicMaterial({ color: travelColor, transparent: true, opacity: 0.2 }),
    [travelColor],
  );
  useEffect(() => () => travelMaterial.dispose(), [travelMaterial]);
  const travelLines = useMemo(
    () => new THREE.LineSegments(travelGeometry, travelMaterial),
    [travelGeometry, travelMaterial],
  );

  const width = printerBedMm?.x;
  const depth = printerBedMm?.y;
  const bed = useMemo(() => {
    if (width === undefined || depth === undefined) return null;
    const plane = new THREE.PlaneGeometry(width, depth);
    return { plane, edges: new THREE.EdgesGeometry(plane) };
  }, [width, depth]);
  useEffect(
    () => () => {
      bed?.plane.dispose();
      bed?.edges.dispose();
    },
    [bed],
  );

  return { extrusions, travelLines, bed };
}
