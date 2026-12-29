import { OrbitControls, PerspectiveCamera } from "@react-three/drei";
import { useThree } from "@react-three/fiber";
import {
  useCallback,
  useEffect,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
  type RefObject,
  useImperativeHandle,
  type Ref,
} from "react";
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

export interface SceneFit {
  run: () => void;
}

export interface GeometryDiffViewerProps {
  pair: MeasuredPair;
  deviations: MeshDeviations;
  matrix: number[] | null;
  view: GeometryDiffView;
  tolerance: DeviationTolerance;
  range: number;
  showRemoved: boolean;
  names: { reference: string; compare: string };
  fitControl?: Ref<SceneFit>;
}

const NORMALIZED_SIZE = 10;
const FRAME_FILL = 0.86;
const CAMERA_START = heroCameraDirection().multiplyScalar(18).toArray();

function surfaceGeometry(mesh: MeasuredMesh): THREE.BufferGeometry {
  const geometry = new THREE.BufferGeometry();
  geometry.setAttribute("position", new THREE.BufferAttribute(mesh.positions, 3));
  geometry.setAttribute(
    "uv",
    new THREE.BufferAttribute(new Float32Array(mesh.positions.length / 3), 1),
  );
  const { min, max } = mesh.bounds;
  geometry.boundingBox = new THREE.Box3(new THREE.Vector3(...min), new THREE.Vector3(...max));
  geometry.boundingSphere = geometry.boundingBox.getBoundingSphere(new THREE.Sphere());
  return geometry;
}

interface Shell {
  geometry: THREE.BufferGeometry;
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
      reference?.shell.geometry.dispose();
      reference?.surface.dispose();
    },
    [reference],
  );
  return { compare, reference };
}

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

function useShellIndex(shell: Shell | null, readings: MeshReadings, invalidate: () => void) {
  useEffect(() => {
    shell?.fill(readings);
    invalidate();
  }, [shell, readings, invalidate]);
}

interface Scale {
  texture: THREE.DataTexture;
  paint(tolerance: number, range: number, palette: DeviationPalette, mirrored: boolean): void;
}

function createScale(): Scale {
  const texels = new Uint8Array(RAMP_TEXELS * 4);
  const texture = new THREE.DataTexture(texels, RAMP_TEXELS, 1);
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

type Pane = "both" | "reference" | "compare";

interface SceneProps extends GeometryDiffViewerProps {
  pane: Pane;
  active: boolean;
  camera: ComparisonCamera | null;
  onRendered: () => void;
}

function usePalette() {
  const colors = useDeviationColors();
  const palette = useMemo<DeviationPalette>(
    () => ({
      same: linearRgb(colors.same),
      added: linearRgb(colors.added),
      removed: linearRgb(colors.removed),
    }),
    [colors],
  );
  return { colors, palette };
}

function sceneFrame(pair: MeasuredPair, placement: THREE.Matrix4) {
  const box = ({ min, max }: MeshBounds) =>
    new THREE.Box3(new THREE.Vector3(...min), new THREE.Vector3(...max));
  const bounds = box(pair.reference.bounds).union(box(pair.compare.bounds).applyMatrix4(placement));
  if (bounds.isEmpty()) return null;
  const size = bounds.getSize(new THREE.Vector3());
  const scale = NORMALIZED_SIZE / Math.max(size.x, size.y, size.z, 1e-6);
  const center = bounds.getCenter(new THREE.Vector3());
  return {
    scale,
    offset: center.multiplyScalar(-scale),
    upright: new THREE.Vector3(size.x, size.z, size.y).multiplyScalar(scale),
  };
}

function useLinkedCamera(
  linked: ComparisonCamera | null,
  cameraRef: RefObject<THREE.PerspectiveCamera | null>,
  orbitRef: RefObject<OrbitControlsImpl | null>,
  invalidate: () => void,
) {
  const sender = useRef(Symbol("geometry-diff-pane"));
  const syncing = useRef(false);
  useEffect(
    () =>
      linked?.subscribe((origin, next) => {
        const camera = cameraRef.current;
        const orbit = orbitRef.current;
        if (origin === sender.current || !camera || !orbit) return;
        syncing.current = true;
        camera.position.fromArray(next.position);
        orbit.target.fromArray(next.target);
        orbit.update();
        invalidate();
        syncing.current = false;
      }),
    [linked, invalidate, cameraRef, orbitRef],
  );
  const orbited = useCallback(() => {
    invalidate();
    const camera = cameraRef.current;
    if (!linked || syncing.current || !camera) return;
    linked.publish(sender.current, pose(camera, orbitRef.current));
  }, [linked, invalidate, cameraRef, orbitRef]);
  return { sender, orbited };
}

function Lights({ sky, ground }: { sky: string; ground: string }) {
  return (
    <>
      <ambientLight intensity={0.5} />
      <hemisphereLight args={[sky, ground, 0.65]} />
      <directionalLight position={[8, 12, 6]} intensity={1.2} />
      <directionalLight position={[-6, 3, -8]} intensity={0.5} />
      <directionalLight position={[0, -8, 0]} intensity={0.15} color={ground} />
    </>
  );
}

function Scene({
  pair,
  deviations,
  matrix,
  view,
  tolerance,
  range,
  showRemoved,
  fitControl,
  pane,
  active,
  camera: linked,
  onRendered,
}: SceneProps) {
  const { colors, palette } = usePalette();
  const { invalidate, size: canvas } = useThree();
  const cameraRef = useRef<THREE.PerspectiveCamera>(null);
  const orbitRef = useRef<OrbitControlsImpl>(null);
  const { sender, orbited } = useLinkedCamera(linked, cameraRef, orbitRef, invalidate);
  const geometries = useGeometries(pair, pane !== "compare");
  const reference = geometries.reference;
  const placement = useMemo(
    () => (matrix ? new THREE.Matrix4().fromArray(matrix) : new THREE.Matrix4()),
    [matrix],
  );
  useReadings(geometries.compare, deviations.compare, invalidate);
  useReadings(reference?.surface ?? null, deviations.reference, invalidate);
  useShellIndex(reference?.shell ?? null, deviations.reference, invalidate);
  const scale = useScale(tolerance, range, pane === "reference", palette, invalidate);
  const shellCorners =
    pane === "both" && view === "deviation" && showRemoved
      ? deviations.reference.at(tolerance).outsideCorners
      : 0;
  useEffect(() => {
    reference?.shell.geometry.setDrawRange(0, shellCorners);
    invalidate();
  }, [reference, shellCorners, invalidate]);

  const frame = useMemo(() => sceneFrame(pair, placement), [pair, placement]);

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
  }, [frame, canvas.width, canvas.height, invalidate, linked, sender]);
  const unframed = useRef(true);
  useLayoutEffect(() => {
    unframed.current = true;
  }, [pair, pane, active]);
  useLayoutEffect(() => {
    if (!unframed.current || !active || canvas.width === 0 || canvas.height === 0) return;
    unframed.current = false;
    fit();
  }, [fit, pair, pane, active, canvas.width, canvas.height]);
  useImperativeHandle(fitControl, () => ({ run: fit }), [fit]);
  useEffect(() => invalidate(), [view, pane, placement, invalidate]);

  if (!frame) return null;
  const compareShown = pane !== "reference";
  return (
    <>
      <PerspectiveCamera ref={cameraRef} makeDefault position={CAMERA_START} />
      <Lights sky={colors.lightSky} ground={colors.lightGround} />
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
      {paired && (
        <Viewer
          {...props}
          fitControl={undefined}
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
