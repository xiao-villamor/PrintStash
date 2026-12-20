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
import { cn } from "@/lib/utils";
import { usePreviewPreferences } from "@/lib/preview-preferences";
import {
  type CameraPose,
  createComparisonCamera,
  type ComparisonCamera,
} from "@/lib/comparison-camera";
import type { DeviationTolerance } from "@/lib/deviation-levels";
import {
  deviationRamp,
  linearRgb,
  RAMP_TEXELS,
  type DeviationPalette,
  type MeasuredPair,
  type MeshDeviations,
} from "@/lib/geometry-diff-summary";
import type { MeasuredMesh, MeshBounds, MeshReadings } from "@/lib/measured-mesh";
import { useDeviationColors } from "@/lib/theme-tokens";
import {
  fitCameraToBounds,
  frameBoxTightly,
  heroCameraDirection,
  VIEWER_POLE_MARGIN,
} from "@/lib/thumbnail-camera";

export type GeometryDiffView = "deviation" | "overlay" | "split";

export interface GeometryDiffViewerProps {
  pair: MeasuredPair;
  /** Both meshes' readings at the placement shown. */
  deviations: MeshDeviations;
  /** Column-major; moves the compare mesh into the reference's frame. */
  matrix: number[] | null;
  view: GeometryDiffView;
  tolerance: DeviationTolerance;
  /** End of the colour scale, in millimetres. */
  range: number;
  /** Shows the reference surface the compare mesh no longer covers, on the deviation map. */
  showRemoved: boolean;
  /** Captions for the two viewers side by side. */
  names: { reference: string; compare: string };
  /** Called with a function that frames both meshes again. */
  onFitReady?: (fit: () => void) => void;
}

const NORMALIZED_SIZE = 10;
/** Share of the viewer, edge to edge, the framed parts reach on their longer side. */
const FRAME_FILL = 0.86;
const CAMERA_START = heroCameraDirection().multiplyScalar(18).toArray();

/**
 * A mesh as measured, ready to colour: its distance at each corner rides in
 * the texture coordinate and looks the colour up in the scale. Flat shading
 * finds each face's normal on the GPU, so none is computed or uploaded.
 */
function surfaceGeometry(mesh: MeasuredMesh): THREE.BufferGeometry {
  const geometry = new THREE.BufferGeometry();
  geometry.setAttribute("position", new THREE.BufferAttribute(mesh.positions, 3));
  geometry.setAttribute(
    "uv",
    new THREE.BufferAttribute(new Float32Array(mesh.positions.length / 3), 1),
  );
  // The bounds come with the mesh, so three need not walk it to cull it.
  const { min, max } = mesh.bounds;
  geometry.boundingBox = new THREE.Box3(new THREE.Vector3(...min), new THREE.Vector3(...max));
  geometry.boundingSphere = geometry.boundingBox.getBoundingSphere(new THREE.Sphere());
  return geometry;
}

/**
 * The reference surface the compare mesh no longer covers: the reference's
 * own corners, drawn through an index the readings fill furthest first, so
 * each tolerance draws a prefix of it.
 */
interface Shell {
  geometry: THREE.BufferGeometry;
  /** Refills the index, in place, from a new measurement. */
  fill(readings: MeshReadings): void;
}

function shellGeometry(surface: THREE.BufferGeometry): Shell {
  const position = surface.getAttribute("position");
  const order = new Uint32Array(position.count);
  const index = new THREE.BufferAttribute(order, 1);
  const geometry = new THREE.BufferGeometry();
  geometry.setAttribute("position", position);
  geometry.setIndex(index);
  geometry.boundingBox = surface.boundingBox;
  geometry.boundingSphere = surface.boundingSphere;
  geometry.setDrawRange(0, 0);
  return {
    geometry,
    fill({ outside }) {
      order.set(outside);
      index.clearUpdateRanges();
      index.addUpdateRange(0, outside.length);
      index.needsUpdate = true;
    },
  };
}

interface ReferenceGeometry {
  surface: THREE.BufferGeometry;
  shell: Shell;
}

/** Owns the meshes' geometries for as long as the meshes live. */
function useGeometries(pair: MeasuredPair, withReference: boolean) {
  const compare = useMemo(() => surfaceGeometry(pair.compare), [pair.compare]);
  const reference = useMemo<ReferenceGeometry | null>(() => {
    if (!withReference) return null;
    const surface = surfaceGeometry(pair.reference);
    return { surface, shell: shellGeometry(surface) };
  }, [pair.reference, withReference]);
  useEffect(() => () => compare.dispose(), [compare]);
  useEffect(
    () => () => {
      // The shell shares the surface's corners; both go together.
      reference?.shell.geometry.dispose();
      reference?.surface.dispose();
    },
    [reference],
  );
  return { compare, reference };
}

/** Copies a mesh's readings into its geometry, in place, once per measurement. */
function useReadings(
  geometry: THREE.BufferGeometry | null,
  readings: MeshReadings | null,
  invalidate: () => void,
) {
  useEffect(() => {
    const attribute = geometry?.getAttribute("uv");
    if (!(attribute instanceof THREE.BufferAttribute) || !readings) return;
    if (attribute.array.length !== readings.distances.length)
      throw new Error("geometry_diff_readings_mismatched");
    attribute.copyArray(readings.distances);
    attribute.needsUpdate = true;
    invalidate();
  }, [geometry, readings, invalidate]);
}

/** Fills the shell's index from the readings, once per measurement. */
function useShellIndex(shell: Shell | null, readings: MeshReadings, invalidate: () => void) {
  useEffect(() => {
    shell?.fill(readings);
    invalidate();
  }, [shell, readings, invalidate]);
}

/** The colour scale as a one-row texture, repainted in place. */
interface Scale {
  texture: THREE.DataTexture;
  paint(tolerance: number, range: number, palette: DeviationPalette, mirrored: boolean): void;
}

/**
 * The texture's transform maps a distance in millimetres onto the scale, so a
 * new tolerance or range repaints a few thousand texels and leaves the meshes
 * alone.
 */
function createScale(): Scale {
  const texels = new Uint8Array(RAMP_TEXELS * 4);
  const texture = new THREE.DataTexture(texels, RAMP_TEXELS, 1);
  // The texels are sRGB-encoded; the GPU decodes them to linear light.
  texture.colorSpace = THREE.SRGBColorSpace;
  texture.magFilter = THREE.NearestFilter;
  texture.minFilter = THREE.NearestFilter;
  texture.generateMipmaps = false;
  texture.offset.set(0.5, 0);
  return {
    texture,
    paint(tolerance, range, palette, mirrored) {
      deviationRamp(tolerance, range, palette, mirrored, texels);
      texture.repeat.set(1 / (2 * range), 1);
      texture.needsUpdate = true;
    },
  };
}

function useScale(
  tolerance: number,
  range: number,
  mirrored: boolean,
  palette: DeviationPalette,
  invalidate: () => void,
): THREE.DataTexture {
  const scale = useMemo(() => createScale(), []);
  useEffect(() => () => scale.texture.dispose(), [scale]);
  useLayoutEffect(() => {
    scale.paint(tolerance, range, palette, mirrored);
    invalidate();
  }, [scale, tolerance, range, mirrored, palette, invalidate]);
  return scale.texture;
}

/** Which meshes one viewer draws: both in one scene, or one side of a pair. */
type Pane = "both" | "reference" | "compare";

interface SceneProps extends GeometryDiffViewerProps {
  pane: Pane;
  /** A hidden viewer keeps its scene and frames again when it shows. */
  active: boolean;
  /** Keeps the cameras of two viewers side by side together. */
  camera: ComparisonCamera | null;
  onRendered: () => void;
}

function Scene({
  pair,
  deviations,
  matrix,
  view,
  tolerance,
  range,
  showRemoved,
  onFitReady,
  pane,
  active,
  camera: linked,
  onRendered,
}: SceneProps) {
  const colors = useDeviationColors();
  const palette = useMemo<DeviationPalette>(
    () => ({
      same: linearRgb(colors.same),
      added: linearRgb(colors.added),
      removed: linearRgb(colors.removed),
    }),
    [colors],
  );
  const { invalidate, size: canvas } = useThree();
  const cameraRef = useRef<THREE.PerspectiveCamera>(null);
  const orbitRef = useRef<OrbitControlsImpl>(null);
  const sender = useRef(Symbol("geometry-diff-pane"));
  const syncing = useRef(false);
  // The first viewer turns from one scene into the reference side and back,
  // so it keeps both meshes and every material, and only changes what it
  // draws: nothing is rebuilt or compiled again on a change of view.
  const geometries = useGeometries(pair, pane !== "compare");
  const reference = geometries.reference;
  const placement = useMemo(
    () => (matrix ? new THREE.Matrix4().fromArray(matrix) : new THREE.Matrix4()),
    [matrix],
  );
  useReadings(geometries.compare, deviations.compare, invalidate);
  useReadings(reference?.surface ?? null, deviations.reference, invalidate);
  useShellIndex(reference?.shell ?? null, deviations.reference, invalidate);
  // The reference reads the other way round: its surface outside the new
  // version is what was removed, the part inside it is where material went on.
  const scale = useScale(tolerance, range, pane === "reference", palette, invalidate);
  const shellCorners =
    pane === "both" && view === "deviation" && showRemoved
      ? deviations.reference.at(tolerance).outsideCorners
      : 0;
  useEffect(() => {
    reference?.shell.geometry.setDrawRange(0, shellCorners);
    invalidate();
  }, [reference, shellCorners, invalidate]);

  // Both meshes in the reference's frame, centred on what they span together.
  // Each viewer of a pair frames the pair, so a part that moved shows as moved.
  const frame = useMemo(() => {
    const box = ({ min, max }: MeshBounds) =>
      new THREE.Box3(new THREE.Vector3(...min), new THREE.Vector3(...max));
    const bounds = box(pair.reference.bounds).union(
      box(pair.compare.bounds).applyMatrix4(placement),
    );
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
  }, [pair, placement]);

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
  // Frame once per pair of meshes, and again when the viewer changes role or
  // shows after hiding, once it has a size; a new placement keeps the view.
  const unframed = useRef(true);
  useLayoutEffect(() => {
    unframed.current = true;
  }, [pair, pane, active]);
  useLayoutEffect(() => {
    if (!unframed.current || !active || canvas.width === 0 || canvas.height === 0) return;
    unframed.current = false;
    fit();
  }, [fit, pair, pane, active, canvas.width, canvas.height]);
  useEffect(() => onFitReady?.(fit), [fit, onFitReady]);
  useEffect(() => invalidate(), [view, pane, placement, invalidate]);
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

  if (!frame) return null;
  const compareShown = pane !== "reference";
  return (
    <>
      <PerspectiveCamera ref={cameraRef} makeDefault position={CAMERA_START} />
      <ambientLight intensity={0.5} />
      <hemisphereLight args={[colors.lightSky, colors.lightGround, 0.65]} />
      <directionalLight position={[8, 12, 6]} intensity={1.2} />
      <directionalLight position={[-6, 3, -8]} intensity={0.5} />
      <directionalLight position={[0, -8, 0]} intensity={0.15} color={colors.lightGround} />
      <group rotation-x={-Math.PI / 2}>
        <group scale={frame.scale} position={frame.offset}>
          <group matrix={placement} matrixAutoUpdate={false}>
            <mesh
              geometry={geometries.compare}
              visible={compareShown && view !== "overlay"}
              onAfterRender={onRendered}
            >
              <meshStandardMaterial map={scale} flatShading roughness={0.7} metalness={0} />
            </mesh>
            <mesh
              geometry={geometries.compare}
              visible={compareShown && view === "overlay"}
              onAfterRender={onRendered}
            >
              <meshStandardMaterial color={colors.same} flatShading roughness={0.7} metalness={0} />
            </mesh>
          </group>
          {reference && (
            <>
              <mesh
                geometry={reference.surface}
                visible={pane === "reference"}
                onAfterRender={onRendered}
              >
                <meshStandardMaterial map={scale} flatShading roughness={0.7} metalness={0} />
              </mesh>
              <mesh geometry={reference.surface} visible={pane === "both" && view === "overlay"}>
                <meshStandardMaterial
                  color={colors.overlay}
                  flatShading
                  roughness={0.45}
                  metalness={0.1}
                  transparent
                  opacity={0.42}
                  depthWrite={false}
                />
              </mesh>
              <mesh geometry={reference.shell.geometry} visible={shellCorners > 0}>
                <meshStandardMaterial
                  color={colors.removed}
                  flatShading
                  roughness={0.6}
                  transparent
                  opacity={0.35}
                  depthWrite={false}
                  side={THREE.DoubleSide}
                />
              </mesh>
            </>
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
  // One link for the pair of viewers. A WebGL context is slow to make and to
  // lose, so the first viewer stays through every view and the second, once
  // opened for side by side, stays hidden until it is wanted again.
  const camera = useMemo(() => createComparisonCamera(), []);
  const split = props.view === "split";
  const [paired, setPaired] = useState(split);
  if (split && !paired) setPaired(true);
  return (
    <div className={cn("grid h-full w-full", split && "grid-cols-2 divide-x divide-border")}>
      <Viewer
        {...props}
        pane={split ? "reference" : "both"}
        active
        camera={camera}
        caption={split ? props.names.reference : undefined}
      />
      {/* The first viewer's fit moves both, so only it answers the fit button. */}
      {paired && (
        <Viewer
          {...props}
          onFitReady={undefined}
          pane="compare"
          active={split}
          camera={camera}
          caption={props.names.compare}
        />
      )}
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
      className={cn("relative h-full w-full min-w-0", !props.active && "hidden")}
      data-diff-rendered={rendered || undefined}
      data-diff-pane={props.active ? props.pane : undefined}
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
