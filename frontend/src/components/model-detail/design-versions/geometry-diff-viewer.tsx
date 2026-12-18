/**
 * Two versions of a part in one scene, where they stand relative to each other.
 *
 * Unlike the side-by-side viewers, which centre each mesh on its own, both
 * meshes here share the reference's coordinates: a part that moved shows as
 * moved. The compare mesh takes the chosen placement. The deviation map
 * colours the compare mesh and shows the reference surface it no longer
 * covers as a translucent shell; the overlay shows the reference as a
 * translucent ghost over the compare mesh. Side by side draws each version in
 * its own viewer, both in the same frame with one camera: the reference
 * coloured by what was removed from it, the compare mesh by what was added.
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
import {
  type CameraPose,
  createComparisonCamera,
  type ComparisonCamera,
} from "@/lib/comparison-camera";
import { useDeviationColors } from "@/lib/theme-tokens";
import {
  fitCameraToBounds,
  frameBoxTightly,
  heroCameraDirection,
  VIEWER_POLE_MARGIN,
} from "@/lib/thumbnail-camera";

export type GeometryDiffView = "deviation" | "overlay" | "split";

export interface GeometryDiffViewerProps {
  /** Reference triangles, xyz per corner. */
  reference: Float32Array;
  /** Compare triangles, xyz per corner, before the placement. */
  compare: Float32Array;
  /** Column-major; moves the compare mesh into the reference's frame. */
  matrix: number[] | null;
  view: GeometryDiffView;
  /** RGBA bytes per compare corner, for the deviation map and side by side. */
  colors: Uint8Array | null;
  /** RGBA bytes per reference corner, for side by side. */
  referenceColors: Uint8Array | null;
  /** Captions for the two viewers side by side. */
  names: { reference: string; compare: string };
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

/** Refills a geometry's colour attribute in place as the scale changes. */
function useCornerColors(
  geometry: THREE.BufferGeometry | null,
  colors: Uint8Array | null,
  invalidate: () => void,
) {
  useEffect(() => {
    const attribute = geometry?.getAttribute("color");
    if (!(attribute instanceof THREE.BufferAttribute) || colors?.length !== attribute.array.length)
      return;
    attribute.copyArray(colors);
    attribute.needsUpdate = true;
    invalidate();
  }, [geometry, colors, invalidate]);
}

/** Which meshes one viewer draws: both in one scene, or one side of a pair. */
type Pane = "both" | "reference" | "compare";

interface SceneProps extends GeometryDiffViewerProps {
  pane: Pane;
  /** Keeps the cameras of two viewers side by side together. */
  camera: ComparisonCamera | null;
  onRendered: () => void;
}

function Scene({
  reference,
  compare,
  matrix,
  view,
  colors,
  referenceColors,
  removed,
  onFitReady,
  pane,
  camera: linked,
  onRendered,
}: SceneProps) {
  const palette = useDeviationColors();
  const { invalidate, size: canvas } = useThree();
  const cameraRef = useRef<THREE.PerspectiveCamera>(null);
  const orbitRef = useRef<OrbitControlsImpl>(null);
  const sender = useRef(Symbol("geometry-diff-pane"));
  const syncing = useRef(false);
  const referenceGeometry = useSoupGeometry(
    pane === "compare" ? null : reference,
    pane === "reference",
  );
  const compareGeometry = useSoupGeometry(pane === "reference" ? null : compare, true);
  const removedGeometry = useSoupGeometry(pane === "both" ? removed : null);
  const placement = useMemo(
    () => (matrix ? new THREE.Matrix4().fromArray(matrix) : new THREE.Matrix4()),
    [matrix],
  );
  useCornerColors(compareGeometry, colors, invalidate);
  useCornerColors(referenceGeometry, pane === "reference" ? referenceColors : null, invalidate);

  // Both meshes in the reference's frame, centred on what they span together.
  // Each viewer of a pair frames the pair, so a part that moved shows as moved.
  const frame = useMemo(() => {
    const bounds = new THREE.Box3()
      .setFromArray(reference)
      .union(new THREE.Box3().setFromArray(compare).applyMatrix4(placement));
    if (bounds.isEmpty()) return null;
    const size = bounds.getSize(new THREE.Vector3());
    const scale = NORMALIZED_SIZE / Math.max(size.x, size.y, size.z, 1e-6);
    const center = bounds.getCenter(new THREE.Vector3());
    // Meshes are authored Z-up; the scene is Y-up.
    return {
      scale,
      offset: center.multiplyScalar(-scale),
      upright: new THREE.Vector3(size.x, size.z, size.y).multiplyScalar(scale),
    };
  }, [reference, compare, placement]);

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
    linked?.publish(sender.current, pose(camera, orbitRef.current));
  }, [frame, canvas.width, canvas.height, invalidate, linked]);
  // Frame once per pair of meshes; a new placement keeps the person's view.
  const framed = useRef<Float32Array | null>(null);
  useLayoutEffect(() => {
    if (framed.current === compare) return;
    framed.current = compare;
    fit();
  }, [fit, compare]);
  useEffect(() => onFitReady?.(fit), [fit, onFitReady]);
  useEffect(() => invalidate(), [view, removedGeometry, placement, invalidate]);
  useEffect(
    () =>
      linked?.subscribe((origin, next) => {
        const camera = cameraRef.current;
        const orbit = orbitRef.current;
        if (origin === sender.current || !camera || !orbit) return;
        // The controls report the move they are told about; it is not a new one.
        syncing.current = true;
        camera.position.fromArray(next.position);
        orbit.target.fromArray(next.target);
        orbit.update();
        invalidate();
        syncing.current = false;
      }),
    [linked, invalidate],
  );
  const orbited = useCallback(() => {
    invalidate();
    const camera = cameraRef.current;
    if (!linked || syncing.current || !camera) return;
    linked.publish(sender.current, pose(camera, orbitRef.current));
  }, [linked, invalidate]);

  const shown = pane === "reference" ? referenceGeometry : compareGeometry;
  if (!shown || !frame) return null;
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
          {compareGeometry && (
            <mesh
              geometry={compareGeometry}
              matrix={placement}
              matrixAutoUpdate={false}
              onAfterRender={onRendered}
            >
              {/* Keyed: a material compiles its shader once, so turning vertex
                  colours on or off needs a new one, not a changed prop. */}
              {view === "overlay" ? (
                <meshStandardMaterial
                  key="overlay"
                  color={palette.same}
                  roughness={0.7}
                  metalness={0}
                />
              ) : (
                <meshStandardMaterial key="deviation" vertexColors roughness={0.7} metalness={0} />
              )}
            </mesh>
          )}
          {pane === "reference" && referenceGeometry && (
            <mesh geometry={referenceGeometry} onAfterRender={onRendered}>
              <meshStandardMaterial vertexColors roughness={0.7} metalness={0} />
            </mesh>
          )}
          {pane === "both" && view === "overlay" && referenceGeometry && (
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
        onChange={orbited}
      />
    </>
  );
}

function pose(camera: THREE.PerspectiveCamera, orbit: OrbitControlsImpl | null): CameraPose {
  return {
    position: camera.position.toArray(),
    target: orbit ? orbit.target.toArray() : [0, 0, 0],
  };
}

export function GeometryDiffViewer(props: GeometryDiffViewerProps) {
  // One link per pair of viewers; the single scene has nothing to follow.
  const camera = useMemo(() => createComparisonCamera(), []);
  if (props.view !== "split") return <Viewer {...props} pane="both" camera={null} />;
  return (
    <div className="grid h-full w-full grid-cols-2 divide-x divide-border">
      <Viewer {...props} pane="reference" camera={camera} caption={props.names.reference} />
      {/* The left viewer's fit moves both, so only it answers the fit button. */}
      <Viewer
        {...props}
        onFitReady={undefined}
        pane="compare"
        camera={camera}
        caption={props.names.compare}
      />
    </div>
  );
}

function Viewer({ caption, ...props }: Omit<SceneProps, "onRendered"> & { caption?: string }) {
  const preferences = usePreviewPreferences();
  const [rendered, setRendered] = useState(false);
  const markRendered = useCallback(() => setRendered(true), []);
  const recover = useCallback(() => setRendered(false), []);
  return (
    <div
      className="relative h-full w-full min-w-0"
      data-diff-rendered={rendered || undefined}
      data-diff-pane={props.pane}
    >
      <MeshRendererCanvas
        preference={preferences.meshRenderer}
        label={
          caption
            ? uiText("designVersions.geometryViewerOf", { version: caption })
            : uiText("designVersions.geometryViewer")
        }
        onRecover={recover}
      >
        {() => <Scene {...props} onRendered={rendered ? noop : markRendered} />}
      </MeshRendererCanvas>
      {caption && (
        <p className="pointer-events-none absolute bottom-3 left-3 rounded-md border border-border bg-card px-2 py-1 text-xs font-medium text-card-foreground">
          {caption}
        </p>
      )}
      {rendered && <ViewerGestures />}
    </div>
  );
}

function noop() {}
