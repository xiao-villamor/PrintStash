/**
 * Two versions of a part in one scene, where they stand relative to each other.
 *
 * Unlike the side-by-side viewers, which centre each mesh on its own, both
 * meshes here share the reference's coordinates: a part that moved shows as
 * moved. The compare mesh takes the chosen placement. The deviation map
 * colours the compare mesh and shows the reference surface it no longer
 * covers as a translucent shell; the overlay shows the reference as a
 * translucent ghost over the compare mesh.
 */
import { OrbitControls, PerspectiveCamera } from "@react-three/drei";
import { useThree } from "@react-three/fiber";
import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import * as THREE from "three";
import type { OrbitControls as OrbitControlsImpl } from "three-stdlib";
import { MeshRendererCanvas } from "@/components/mesh-renderer-canvas";
import { ViewerGestures } from "@/components/viewer-gestures";
import { uiText } from "@/lib/locale";
import { usePreviewPreferences } from "@/lib/preview-preferences";
import { useDeviationColors } from "@/lib/theme-tokens";
import {
  fitCameraToBounds,
  frameBoxTightly,
  heroCameraDirection,
  VIEWER_POLE_MARGIN,
} from "@/lib/thumbnail-camera";

export type GeometryDiffView = "deviation" | "overlay";

export interface GeometryDiffViewerProps {
  /** Reference triangles, xyz per corner. */
  reference: Float32Array;
  /** Compare triangles, xyz per corner, before the placement. */
  compare: Float32Array;
  /** Column-major; moves the compare mesh into the reference's frame. */
  matrix: number[] | null;
  view: GeometryDiffView;
  /** RGBA bytes per compare corner, for the deviation map. */
  colors: Uint8Array | null;
  /** Reference triangles the compare mesh no longer covers. */
  removed: Float32Array | null;
  /** Called with a function that frames both meshes again. */
  onFitReady?: (fit: () => void) => void;
}

const NORMALIZED_SIZE = 10;
/** Share of the viewer, edge to edge, the framed parts reach on their longer side. */
const FRAME_FILL = 0.86;
const CAMERA_START = heroCameraDirection().multiplyScalar(18).toArray();

/** A flat-shaded soup; `colored` adds an RGBA byte per corner for the deviation map. */
function soupGeometry(positions: Float32Array, colored: boolean): THREE.BufferGeometry {
  const geometry = new THREE.BufferGeometry();
  geometry.setAttribute("position", new THREE.BufferAttribute(positions, 3));
  geometry.computeVertexNormals();
  if (colored)
    geometry.setAttribute(
      "color",
      new THREE.BufferAttribute(new Uint8Array((positions.length / 3) * 4), 4, true),
    );
  return geometry;
}

/** Owns a geometry for as long as its input lives. */
function useSoupGeometry(
  positions: Float32Array | null,
  colored = false,
): THREE.BufferGeometry | null {
  const geometry = useMemo(
    () => (positions ? soupGeometry(positions, colored) : null),
    [positions, colored],
  );
  useEffect(() => () => geometry?.dispose(), [geometry]);
  return geometry;
}

function Scene({
  reference,
  compare,
  matrix,
  view,
  colors,
  removed,
  onFitReady,
  onRendered,
}: GeometryDiffViewerProps & { onRendered: () => void }) {
  const palette = useDeviationColors();
  const { invalidate, size: canvas } = useThree();
  const cameraRef = useRef<THREE.PerspectiveCamera>(null);
  const orbitRef = useRef<OrbitControlsImpl>(null);
  const referenceGeometry = useSoupGeometry(reference);
  const compareGeometry = useSoupGeometry(compare, true);
  const removedGeometry = useSoupGeometry(removed);
  const placement = useMemo(
    () => (matrix ? new THREE.Matrix4().fromArray(matrix) : new THREE.Matrix4()),
    [matrix],
  );

  // The compare mesh's colour attribute is refilled in place as the scale changes.
  useEffect(() => {
    const attribute = compareGeometry?.getAttribute("color");
    if (!(attribute instanceof THREE.BufferAttribute) || colors?.length !== attribute.array.length)
      return;
    attribute.copyArray(colors);
    attribute.needsUpdate = true;
    invalidate();
  }, [compareGeometry, colors, invalidate]);

  // Both meshes in the reference's frame, centred on what they span together.
  const frame = useMemo(() => {
    if (!referenceGeometry || !compareGeometry) return null;
    referenceGeometry.computeBoundingBox();
    compareGeometry.computeBoundingBox();
    const bounds = referenceGeometry
      .boundingBox!.clone()
      .union(compareGeometry.boundingBox!.clone().applyMatrix4(placement));
    const size = bounds.getSize(new THREE.Vector3());
    const scale = NORMALIZED_SIZE / Math.max(size.x, size.y, size.z, 1e-6);
    const center = bounds.getCenter(new THREE.Vector3());
    // Meshes are authored Z-up; the scene is Y-up.
    return {
      scale,
      offset: center.multiplyScalar(-scale),
      upright: new THREE.Vector3(size.x, size.z, size.y).multiplyScalar(scale),
    };
  }, [referenceGeometry, compareGeometry, placement]);

  const fit = useCallback(() => {
    const camera = cameraRef.current;
    if (!camera || !frame) return;
    const aspect = canvas.width / Math.max(canvas.height, 1);
    camera.position.copy(fitCameraToBounds(frame.upright, aspect, camera.fov).position);
    camera.up.set(0, 1, 0);
    orbitRef.current?.target.set(0, 0, 0);
    camera.lookAt(0, 0, 0);
    camera.aspect = aspect;
    camera.updateProjectionMatrix();
    frameBoxTightly(camera, frame.upright, FRAME_FILL);
    orbitRef.current?.update();
    invalidate();
  }, [frame, canvas.width, canvas.height, invalidate]);
  // Frame once per pair of meshes; a new placement keeps the person's view.
  const framed = useRef<THREE.BufferGeometry | null>(null);
  useLayoutEffect(() => {
    if (framed.current === compareGeometry) return;
    framed.current = compareGeometry;
    fit();
  }, [fit, compareGeometry]);
  useEffect(() => onFitReady?.(fit), [fit, onFitReady]);
  useEffect(() => invalidate(), [view, removedGeometry, placement, invalidate]);

  if (!referenceGeometry || !compareGeometry || !frame) return null;
  return (
    <>
      <PerspectiveCamera ref={cameraRef} makeDefault position={CAMERA_START} />
      <ambientLight intensity={0.5} />
      <hemisphereLight args={[palette.lightSky, palette.lightGround, 0.65]} />
      <directionalLight position={[8, 12, 6]} intensity={1.2} />
      <directionalLight position={[-6, 3, -8]} intensity={0.5} />
      <directionalLight position={[0, -8, 0]} intensity={0.15} color={palette.lightGround} />
      <group rotation-x={-Math.PI / 2}>
        <group scale={frame.scale} position={frame.offset}>
          <mesh
            geometry={compareGeometry}
            matrix={placement}
            matrixAutoUpdate={false}
            onAfterRender={onRendered}
          >
            {/* Keyed: a material compiles its shader once, so turning vertex
                colours on or off needs a new one, not a changed prop. */}
            {view === "deviation" ? (
              <meshStandardMaterial key="deviation" vertexColors roughness={0.7} metalness={0} />
            ) : (
              <meshStandardMaterial
                key="overlay"
                color={palette.same}
                roughness={0.7}
                metalness={0}
              />
            )}
          </mesh>
          {view === "overlay" && (
            <mesh geometry={referenceGeometry}>
              <meshStandardMaterial
                color={palette.overlay}
                roughness={0.45}
                metalness={0.1}
                transparent
                opacity={0.42}
                depthWrite={false}
              />
            </mesh>
          )}
          {view === "deviation" && removedGeometry && (
            <mesh geometry={removedGeometry}>
              <meshStandardMaterial
                color={palette.removed}
                roughness={0.6}
                transparent
                opacity={0.35}
                depthWrite={false}
                side={THREE.DoubleSide}
              />
            </mesh>
          )}
        </group>
      </group>
      <OrbitControls
        ref={orbitRef}
        enablePan
        enableZoom
        enableRotate
        minPolarAngle={VIEWER_POLE_MARGIN}
        maxPolarAngle={Math.PI - VIEWER_POLE_MARGIN}
        onChange={() => invalidate()}
      />
    </>
  );
}

export function GeometryDiffViewer(props: GeometryDiffViewerProps) {
  const preferences = usePreviewPreferences();
  const [rendered, setRendered] = useState(false);
  const markRendered = useCallback(() => setRendered(true), []);
  const recover = useCallback(() => setRendered(false), []);
  return (
    <div className="relative h-full w-full" data-diff-rendered={rendered || undefined}>
      <MeshRendererCanvas
        preference={preferences.meshRenderer}
        label={uiText("designVersions.geometryViewer")}
        onRecover={recover}
      >
        {() => <Scene {...props} onRendered={rendered ? noop : markRendered} />}
      </MeshRendererCanvas>
      {rendered && <ViewerGestures />}
    </div>
  );
}

function noop() {}
