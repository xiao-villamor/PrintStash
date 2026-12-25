"use client";

import { uiText } from "@/lib/locale";
import { ViewerGestureGuard, ViewerGestures } from "@/components/viewer-gestures";
import { useUiLocale } from "@/lib/i18n";

import React, { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import { Canvas, useThree } from "@react-three/fiber";
import { OrbitControls, PerspectiveCamera } from "@react-three/drei";
import * as THREE from "three";
import { type OrbitControls as OrbitControlsImpl } from "three-stdlib";
import {
  comparisonBounds,
  comparisonTransform,
  fitComparisonFrames,
  sharedScale,
  type ComparisonCamera,
  type MeshComparison,
} from "@/lib/comparison-camera";
import { AlertTriangle, Loader2 } from "lucide-react";
import { ReadFailure } from "@/components/read-failure";
import { userMessage, type ApiError } from "@/lib/errors";

import { geometryDimensions, trianglesOnPlate } from "@/lib/plate-geometry";
import { useParsedStl, type ParsedStl } from "@/lib/use-parsed-stl";
import { createMeshRenderer, type MeshRenderer, type RendererFallback } from "@/lib/mesh-renderer";
import type { CameraPose } from "@/lib/comparison-camera";
import type { MeshRendererPreference } from "@/lib/preview-preferences";
import {
  previewPixelRatio,
  usePreviewPreferences,
  type ScreenshotScale,
} from "@/lib/preview-preferences";
import {
  fitCameraToBounds,
  heroCameraDirection,
  viewerPresetDirection,
  VIEWER_POLE_MARGIN,
} from "@/lib/thumbnail-camera";
import { useViewerReadiness } from "@/lib/use-viewer-readiness";
import { useSceneColors } from "@/lib/theme-tokens";
import {
  useStlPreview,
  stlPreviewMessage,
  type StlPreview,
  type StlPreviewFailure,
} from "@/lib/use-stl-preview";
import { useViewerMesh } from "@/lib/use-viewer-mesh";
import type { PlateRegion } from "@/types";
import type { PreviewLook } from "@/types/config";
import { useQuery } from "@tanstack/react-query";
import { getPreviewLook } from "@/lib/api/config";
import { queryKeys } from "@/lib/query-client";
import { DEFAULT_PREVIEW_LOOK, studioMatcap } from "@/lib/studio-matcap";

export type ViewerDisplayMode = "solid" | "xray" | "wireframe";

export type ViewerCameraPreset = "isometric" | "front" | "top";

export interface ViewerControls {
  setView: (preset: ViewerCameraPreset) => void;
  zoomIn: () => void;
  zoomOut: () => void;
  resetView: () => void;
  fit: () => void;
  screenshot: () => Promise<void>;
}

export interface STLViewerControls extends ViewerControls {
  captureImage: () => Promise<Blob>;
}

export interface STLPreviewFeedback {
  url: string;
  reason: StlPreviewFailure | null;
}

export interface STLViewerProps {
  url: string;
  /** The compact mesh a read names once derived; the viewer reads it instead
   * of `url`, and falls back to `url` when it cannot. */
  meshUrl?: string | null;
  modelId?: number;
  previewFetcher?: NonNullable<Parameters<typeof useStlPreview>[2]>;
  onControlsReady?: (api: STLViewerControls) => void;
  onReadyChange?: (ready: boolean) => void;
  onFailureChange?: (feedback: STLPreviewFeedback) => void;
  /** Largest loaded dimension, before viewer normalization, in source units. */
  onGeometrySize?: (size: number) => void;
  onOrbit?: () => void;
  /** Bounds of the displayed mesh, in source coordinates before normalization. */
  onGeometryDimensions?: (dimensions: { x: number; y: number; z: number } | null) => void;
  displayMode?: ViewerDisplayMode;
  showGrid?: boolean;
  screenshotName?: string;
  comparison?: MeshComparison;
  comparisonCamera?: ComparisonCamera;
  overlay?: { url: string; comparison: MeshComparison };
  /** Show only the geometry over this plate of a multi-plate 3MF. */
  plate?: PlateRegion;
  /** The generated images' look; read from the library when omitted. */
  look?: PreviewLook;
}

// The camera needs both shapes: R3F takes the tuple as a JSX prop, the orbit
// maths needs a Vector3. Derive the vector from the tuple so they cannot drift.
const DEFAULT_CAMERA_VECTOR = heroCameraDirection().multiplyScalar(18);
const DEFAULT_CAMERA_POSITION: THREE.Vector3Tuple = DEFAULT_CAMERA_VECTOR.toArray();
const ZOOM_FACTOR = 0.75;
// Mesh is normalized so its largest dimension equals this many world units.
const NORMALIZED_SIZE = 10;
// The orbit reaches every side of the mesh but stops short of looking straight
// along the up axis, where the camera's heading is undefined.

const box = new THREE.Box3();
const sizeVec = new THREE.Vector3();
const centerVec = new THREE.Vector3();

function Mesh({
  geometry,
  displayMode,
  onSized,
  onRendered,
  onGeometrySize,
  comparison,
  overlay = false,
  look,
  color,
}: {
  look: PreviewLook;
  color?: string;
  geometry: THREE.BufferGeometry;
  displayMode: ViewerDisplayMode;
  onSized: (size: THREE.Vector3) => void;
  onRendered?: () => void;
  onGeometrySize?: (size: number) => void;
  comparison?: MeshComparison;
  overlay?: boolean;
}) {
  useUiLocale();
  const sceneColors = useSceneColors();
  const meshRef = useRef<THREE.Mesh>(null);
  const filamentColor = useMemo(() => {
    if (!color) return undefined;
    const material = new THREE.Color(color);
    // Filament black still reflects light. Lift very dark display colors without
    // changing the source color or washing out the rest of the palette.
    const luminance = 0.2126 * material.r + 0.7152 * material.g + 0.0722 * material.b;
    return material.addScalar(Math.max(0, 0.1 - luminance));
  }, [color]);
  const geometrySizeRef = useRef(onGeometrySize);
  useEffect(() => {
    geometrySizeRef.current = onGeometrySize;
  }, [onGeometrySize]);

  useEffect(() => {
    if (!meshRef.current) return;
    const mesh = meshRef.current;
    mesh.scale.setScalar(1);
    mesh.position.set(0, 0, 0);
    // 3D-print meshes are authored Z-up; stand them upright in this Y-up scene
    // (matches the thumbnail renderer) so the model rests on the grid instead of
    // lying on its back and being sliced through the middle.
    mesh.rotation.set(0, 0, 0);
    if (comparison) mesh.applyMatrix4(comparisonTransform(comparison));
    mesh.applyMatrix4(new THREE.Matrix4().makeRotationX(-Math.PI / 2));
    mesh.updateMatrixWorld();

    box.setFromObject(mesh);
    box.getSize(sizeVec);

    const maxDim = Math.max(sizeVec.x, sizeVec.y, sizeVec.z);
    if (Number.isFinite(maxDim) && maxDim > 0) geometrySizeRef.current?.(maxDim);
    const scale = comparison
      ? sharedScale(comparison.referenceSizeMm)
      : maxDim > 0
        ? NORMALIZED_SIZE / maxDim
        : 1;

    mesh.scale.multiplyScalar(scale);
    box.getCenter(centerVec);
    mesh.position.sub(centerVec.multiplyScalar(scale));

    onSized(sizeVec.clone().multiplyScalar(scale));
  }, [geometry, onSized, comparison]);

  return (
    <mesh ref={meshRef} geometry={geometry} onAfterRender={onRendered}>
      {overlay ? (
        <meshStandardMaterial
          color={sceneColors.overlay}
          roughness={0.45}
          metalness={0.1}
          wireframe={displayMode === "wireframe"}
          transparent
          opacity={0.42}
          depthWrite={false}
        />
      ) : filamentColor ? (
        <meshStandardMaterial
          color={filamentColor}
          roughness={0.75}
          wireframe={displayMode === "wireframe"}
          transparent={displayMode === "xray"}
          opacity={displayMode === "xray" ? 0.3 : 1}
          depthWrite={displayMode !== "xray"}
        />
      ) : (
        // The card thumbnails' studio shade, keyed by the camera-relative
        // normal, so the 3D view colours every surface like its thumbnail.
        <meshMatcapMaterial
          matcap={studioMatcap(look)}
          toneMapped={false}
          wireframe={displayMode === "wireframe"}
          transparent={displayMode === "xray"}
          opacity={displayMode === "xray" ? 0.3 : 1}
          depthWrite={displayMode !== "xray"}
        />
      )}
    </mesh>
  );
}

function Scene({
  url,
  geometry,
  overlayGeometry,
  renderer,
  restoredPose,
  rememberPose,
  onControlsReady,
  onLoadedChange,
  onGeometrySize,
  onOrbit,
  displayMode,
  showGrid,
  screenshotName,
  screenshotScale,
  comparison,
  comparisonCamera,
  overlay,
  look,
  color,
}: Required<
  Omit<
    STLViewerProps,
    | "meshUrl"
    | "modelId"
    | "previewFetcher"
    | "onControlsReady"
    | "onReadyChange"
    | "onFailureChange"
    | "onGeometrySize"
    | "onOrbit"
    | "onGeometryDimensions"
    | "comparison"
    | "comparisonCamera"
    | "overlay"
    | "plate"
  >
> &
  Pick<STLViewerProps, "comparison" | "comparisonCamera" | "overlay" | "onOrbit"> & {
    onControlsReady?: (api: STLViewerControls) => void;
    onLoadedChange?: (loaded: boolean) => void;
    onGeometrySize?: (size: number) => void;
    screenshotScale: ScreenshotScale;
    color?: string;
    geometry: THREE.BufferGeometry;
    overlayGeometry: THREE.BufferGeometry | null;
    renderer: MeshRenderer;
    restoredPose: React.RefObject<CameraPose | null>;
    rememberPose: (pose: CameraPose) => void;
  }) {
  useUiLocale();
  const sceneColors = useSceneColors();
  const orbitRef = useRef<OrbitControlsImpl>(null);
  const interactionStart = useRef<THREE.Quaternion | null>(null);
  const syncing = useRef(false);
  const poseApplied = useRef(false);
  const initialComparisonPose = useRef(restoredPose.current);
  const sender = useRef(Symbol("comparison-camera"));
  const cameraRef = useRef<THREE.PerspectiveCamera>(null);
  const { scene, camera, invalidate, size: canvasSize } = useThree();
  const [modelSize, setModelSize] = useState(
    () => new THREE.Vector3(NORMALIZED_SIZE, NORMALIZED_SIZE, NORMALIZED_SIZE),
  );
  const { loaded, setLoaded } = useViewerReadiness(url);
  useEffect(() => {
    invalidate();
  }, [invalidate, showGrid]);
  const overlayComparison = overlay?.comparison;
  const comparisonSize = useMemo(() => {
    if (!comparison) return null;
    const bounds = comparisonBounds(geometry, comparison);
    if (overlayComparison && overlayGeometry)
      bounds.max(comparisonBounds(overlayGeometry, overlayComparison));
    return bounds;
  }, [geometry, comparison, overlayComparison, overlayGeometry]);
  useEffect(() => () => comparisonCamera?.removeFrame(sender.current), [comparisonCamera]);
  useEffect(() => {
    if (!loaded || !comparisonSize || !cameraRef.current) return;
    comparisonCamera?.setFrame(sender.current, {
      size: comparisonSize.toArray(),
      aspect: canvasSize.width / Math.max(canvasSize.height, 1),
      verticalFov: cameraRef.current.fov,
    });
  }, [loaded, comparisonSize, comparisonCamera, canvasSize.width, canvasSize.height]);
  useEffect(
    () =>
      comparisonCamera?.subscribe((origin, pose) => {
        if (origin === sender.current || !cameraRef.current || !orbitRef.current) return;
        syncing.current = true;
        cameraRef.current.position.fromArray(pose.position);
        orbitRef.current.target.fromArray(pose.target);
        orbitRef.current.update();
        invalidate();
        syncing.current = false;
      }),
    [comparisonCamera, invalidate],
  );

  const visible = useRef(false);
  const loadedChangeRef = useRef(onLoadedChange);
  useEffect(() => {
    loadedChangeRef.current = onLoadedChange;
  }, [onLoadedChange]);
  // Ref so fit() always reads the latest size without stale closure
  const sizeRef = useRef(modelSize);
  useEffect(() => {
    sizeRef.current = modelSize;
  }, [modelSize]);

  const handleSized = useCallback(
    (nextSize: THREE.Vector3) => {
      sizeRef.current = nextSize;
      setModelSize((current) => (current.equals(nextSize) ? current : nextSize));
      setLoaded(true);
      invalidate();
    },
    [invalidate, setLoaded],
  );

  const handleRendered = useCallback(() => {
    if (loaded && !visible.current) {
      visible.current = true;
      loadedChangeRef.current?.(true);
    }
  }, [loaded]);

  const gridSize = Math.max(modelSize.x, modelSize.z) * 2.6 || NORMALIZED_SIZE * 2.6;
  const floorY = -modelSize.y / 2;

  const presetRef = useRef<ViewerCameraPreset>("isometric");
  const controlsApi: STLViewerControls = {
    setView: (preset) => {
      controlsApi.fit();
      presetRef.current = preset;
      const cam = cameraRef.current;
      if (!cam || preset === "isometric") return;
      const direction = viewerPresetDirection(preset);
      const aspect = canvasSize.width / Math.max(canvasSize.height, 1);
      cam.position.copy(fitCameraToBounds(sizeRef.current, aspect, cam.fov, direction).position);
      cam.lookAt(0, 0, 0);
      orbitRef.current?.update();
      invalidate();
    },
    zoomIn: () => {
      if (cameraRef.current) {
        cameraRef.current.position.multiplyScalar(ZOOM_FACTOR);
        orbitRef.current?.update();
        invalidate();
      }
    },
    zoomOut: () => {
      if (cameraRef.current) {
        cameraRef.current.position.multiplyScalar(1 / ZOOM_FACTOR);
        orbitRef.current?.update();
        invalidate();
      }
    },
    resetView: () => {
      controlsApi.fit();
    },
    fit: () => {
      presetRef.current = "isometric";
      const cam = cameraRef.current;
      if (!cam) return;
      if (comparisonSize && comparisonCamera) {
        comparisonCamera.fit();
        return;
      }
      const aspect = canvasSize.width / Math.max(canvasSize.height, 1);
      const position = comparisonSize
        ? new THREE.Vector3().fromArray(
            fitComparisonFrames([{ size: comparisonSize.toArray(), aspect, verticalFov: cam.fov }])
              .position,
          )
        : fitCameraToBounds(sizeRef.current, aspect, cam.fov).position;
      orbitRef.current?.target?.set(0, 0, 0);
      cam.up.set(0, 1, 0);
      cam.position.copy(position);
      cam.lookAt(0, 0, 0);
      orbitRef.current?.update();
      invalidate();
    },
    captureImage: async () => {
      if (!loaded) throw new Error("preview_not_ready");
      const sourceCanvas = renderer.renderer.domElement;
      let captured;
      try {
        captured = await renderer.capture(scene, camera, screenshotScale);
      } finally {
        invalidate();
      }
      const { width, height, pixels } = captured;
      const output = document.createElement("canvas");
      output.width = width;
      output.height = height;
      const context = output.getContext("2d");
      if (!context) throw new Error("screenshot_canvas_unavailable");
      context.putImageData(new ImageData(pixels, width, height), 0, 0);
      const blob = await new Promise<Blob>((resolve, reject) => {
        output.toBlob((value) => {
          if (value && value.size > 0) resolve(value);
          else reject(new Error("screenshot_encoding_failed"));
        }, "image/png");
      });
      // PNG encoding can outlive the source canvas even after readback succeeded.
      if (!sourceCanvas.isConnected) throw new Error("renderer_disposed");
      return blob;
    },
    screenshot: async () => {
      const blob = await controlsApi.captureImage();
      const dataUrl = URL.createObjectURL(blob);
      const link = document.createElement("a");
      link.href = dataUrl;
      link.download = `${screenshotName || "model"}.png`;
      document.body.appendChild(link);
      link.click();
      link.remove();
      URL.revokeObjectURL(dataUrl);
    },
  };

  useEffect(() => {
    onControlsReady?.(controlsApi);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [
    onControlsReady,
    modelSize,
    comparisonSize,
    comparisonCamera,
    loaded,
    canvasSize.width,
    canvasSize.height,
    renderer,
    screenshotScale,
  ]);

  useLayoutEffect(() => {
    visible.current = false;
    loadedChangeRef.current?.(false);
  }, [url]);

  // Re-fit when the source or viewport changes so tall/narrow layouts retain
  // the same safe framing as the generated thumbnail.
  useEffect(() => {
    if (loaded) {
      const pose = comparisonSize ? initialComparisonPose.current : restoredPose.current;
      if (!poseApplied.current && pose !== null && cameraRef.current && orbitRef.current) {
        poseApplied.current = true;
        cameraRef.current.position.fromArray(pose.position);
        orbitRef.current.target.fromArray(pose.target);
        orbitRef.current.update();
        invalidate();
      } else controlsApi.setView(presetRef.current);
      if (comparisonSize) poseApplied.current = true;
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [
    loaded,
    modelSize,
    geometry,
    comparisonSize,
    comparisonCamera,
    canvasSize.width,
    canvasSize.height,
    url,
  ]);

  return (
    <>
      <PerspectiveCamera ref={cameraRef} makeDefault position={DEFAULT_CAMERA_POSITION} />
      <ambientLight intensity={0.5} />
      <hemisphereLight args={[sceneColors.lightSky, sceneColors.lightGround, 0.65]} />
      <directionalLight position={[8, 12, 6]} intensity={1.2} castShadow />
      <directionalLight position={[-6, 3, -8]} intensity={0.5} />
      <directionalLight position={[0, -8, 0]} intensity={0.15} color={sceneColors.lightGround} />
      <>
        <Mesh
          key={url}
          look={look}
          color={color}
          geometry={geometry}
          displayMode={displayMode}
          onSized={handleSized}
          onRendered={handleRendered}
          onGeometrySize={onGeometrySize}
          comparison={comparison}
        />
        {overlay && overlayGeometry && (
          <Mesh
            look={look}
            geometry={overlayGeometry}
            displayMode="solid"
            onSized={() => {}}
            comparison={overlay.comparison}
            overlay
          />
        )}
      </>
      {showGrid && (
        <gridHelper
          args={[gridSize, 26, sceneColors.gridMajor, sceneColors.grid]}
          position={[0, floorY, 0]}
        />
      )}
      <OrbitControls
        ref={orbitRef}
        enablePan
        enableZoom
        enableRotate
        minPolarAngle={VIEWER_POLE_MARGIN}
        maxPolarAngle={Math.PI - VIEWER_POLE_MARGIN}
        onStart={() => {
          interactionStart.current = cameraRef.current?.quaternion.clone() ?? null;
        }}
        onEnd={() => {
          interactionStart.current = null;
        }}
        onChange={() => {
          invalidate();
          const start = interactionStart.current;
          const orientation = cameraRef.current?.quaternion;
          if (start && orientation && 1 - Math.abs(start.dot(orientation)) > 1e-8) {
            interactionStart.current = null;
            onOrbit?.();
          }
          if (cameraRef.current && orbitRef.current) {
            const pose = {
              position: cameraRef.current.position.toArray(),
              target: orbitRef.current.target.toArray(),
            };
            if (loaded) rememberPose(pose);
            if (!syncing.current) comparisonCamera?.publish(sender.current, pose);
          }
        }}
      />
    </>
  );
}

interface MeshErrorBoundaryProps {
  children: React.ReactNode;
  fallback?: React.ReactNode;
  onFailure?: () => void;
}

interface MeshErrorBoundaryState {
  hasError: boolean;
}

class MeshErrorBoundary extends React.Component<MeshErrorBoundaryProps, MeshErrorBoundaryState> {
  constructor(props: MeshErrorBoundaryProps) {
    super(props);
    this.state = { hasError: false };
  }

  static getDerivedStateFromError(): MeshErrorBoundaryState {
    return { hasError: true };
  }

  componentDidCatch() {
    this.props.onFailure?.();
  }

  render() {
    if (this.state.hasError) {
      return (
        this.props.fallback ?? (
          <div className="absolute inset-0 flex flex-col items-center justify-center gap-2 text-on-surface-variant">
            <AlertTriangle className="h-8 w-8" />
            <span className="font-mono text-xs">{uiText("Failed to load 3D preview")}</span>
          </div>
        )
      );
    }
    return this.props.children;
  }
}

type SceneProps = React.ComponentProps<typeof Scene>;

function RendererCanvas({
  preference,
  onFailure,
  fallback,
  onLoadedChange,
  ...props
}: Omit<SceneProps, "renderer"> & {
  preference: MeshRendererPreference;
  onFailure: (reason: RendererFallback) => void;
  fallback: RendererFallback | null;
}) {
  const [controller] = useState(() => new AbortController());
  const adapter = useRef<MeshRenderer | null>(null);
  const canvas = useRef<HTMLCanvasElement | null>(null);
  const [renderer, setRenderer] = useState<MeshRenderer | null>(null);
  useEffect(
    () => () => {
      // StrictMode replays effects while the same canvas remains mounted.
      if (canvas.current === null || canvas.current.isConnected) return;
      controller.abort();
      void adapter.current?.dispose().catch((error: Error) => {
        console.warn("Mesh renderer cleanup failed", error);
      });
    },
    [controller],
  );
  const factory = useCallback(
    async (defaults: { canvas: EventTarget }) => {
      if (!(defaults.canvas instanceof HTMLCanvasElement))
        throw new Error("mesh_canvas_unavailable");
      canvas.current = defaults.canvas;
      const created = await createMeshRenderer(defaults.canvas, preference, controller.signal, () =>
        onFailure("device_lost"),
      );
      adapter.current = created;
      setRenderer(created);
      return created.renderer;
    },
    [preference, controller, onFailure],
  );
  return (
    <MeshErrorBoundary onFailure={() => onFailure("initialization_failed")}>
      <Canvas
        aria-label={uiText("3D model preview")}
        className="h-full w-full touch-none overscroll-contain"
        dpr={previewPixelRatio(usePreviewPreferences().previewQuality)}
        frameloop="demand"
        data-mesh-backend={renderer?.backend}
        data-renderer-fallback={renderer?.fallback ?? fallback ?? undefined}
        gl={factory}
      >
        {renderer && <Scene {...props} renderer={renderer} onLoadedChange={onLoadedChange} />}
      </Canvas>
    </MeshErrorBoundary>
  );
}

function MeshCanvas(
  props: Omit<SceneProps, "renderer" | "restoredPose" | "rememberPose"> & {
    preference: MeshRendererPreference;
  },
) {
  const [recovered, setRecovered] = useState<RendererFallback | null>(null);
  const restoredPose = useRef<CameraPose | null>(null);
  const { preference, onLoadedChange } = props;
  const recover = useCallback(
    (reason: RendererFallback) => {
      if (!recovered && preference !== "webgl") {
        onLoadedChange?.(false);
        setRecovered(reason);
      }
    },
    [recovered, preference, onLoadedChange],
  );
  const rememberPose = useCallback((pose: CameraPose) => {
    restoredPose.current = pose;
  }, []);
  return (
    <RendererCanvas
      key={recovered ? "recovered" : "initial"}
      {...props}
      preference={recovered ? "webgl" : props.preference}
      onFailure={recover}
      fallback={recovered}
      restoredPose={restoredPose}
      rememberPose={rememberPose}
    />
  );
}

/** The parsed mesh, or only its triangles over ``region`` when one is chosen. */
function usePlateGeometry(
  parsed: ParsedStl,
  region: PlateRegion | undefined,
): THREE.BufferGeometry | null {
  const plate = useMemo(() => {
    if (parsed.state !== "ready" || region === undefined) return null;
    const kept = trianglesOnPlate(parsed.triangles, region);
    const geometry = new THREE.BufferGeometry();
    geometry.setAttribute("position", new THREE.BufferAttribute(kept.positions, 3));
    geometry.setAttribute("normal", new THREE.BufferAttribute(kept.normals, 3));
    return geometry;
  }, [parsed, region]);
  useEffect(() => () => plate?.dispose(), [plate]);
  if (parsed.state !== "ready") return null;
  return plate ?? parsed.geometry;
}

function isPreviewRequestError(error: ApiError) {
  return error.status >= 500 || error.code === "network_unreachable";
}

export function STLViewer({
  url,
  meshUrl = null,
  modelId,
  previewFetcher,
  onControlsReady,
  onReadyChange,
  onFailureChange,
  onGeometrySize,
  onOrbit,
  onGeometryDimensions,
  displayMode = "solid",
  showGrid = true,
  screenshotName = "model",
  comparison,
  comparisonCamera,
  overlay,
  plate,
  look,
}: STLViewerProps) {
  useUiLocale();
  const libraryLook = useQuery({
    queryKey: queryKeys.previewLook,
    queryFn: ({ signal }) => getPreviewLook({ signal }),
    enabled: look === undefined,
    staleTime: 5 * 60_000,
    retry: false,
  });
  const shownLook = look ?? libraryLook.data?.preview_look ?? DEFAULT_PREVIEW_LOOK;
  // Tracking *which* url has loaded, rather than a bare boolean, makes the url
  // swap reset the overlay during render instead of through a reset effect.
  const previewPreferences = usePreviewPreferences();
  // A mesh derived while the STL is on screen waits for the next visit: the
  // read refreshes when it is published, and the view must not reload then.
  const [source, setSource] = useState({ url, meshUrl });
  if (source.url !== url) setSource({ url, meshUrl });
  const compact = useViewerMesh(source.url === url ? source.meshUrl : meshUrl, previewFetcher);
  const stlPreview = useStlPreview(
    compact.mesh.state === "absent" ? url : null,
    modelId,
    previewFetcher,
  );
  const preview: StlPreview =
    compact.mesh.state === "absent"
      ? stlPreview
      : compact.mesh.state === "ready"
        ? { state: "ready", url: compact.mesh.url }
        : { state: "pending" };
  const { loaded: meshLoaded, setLoaded: setMeshLoaded } = useViewerReadiness(
    (preview.state === "ready" ? preview.url : url) + ":" + previewPreferences.meshRenderer,
  );
  const overlayPreview = useStlPreview(overlay?.url ?? null, undefined, previewFetcher);
  const parsed = useParsedStl(
    preview.state === "ready"
      ? { url: preview.url, format: compact.mesh.state === "ready" ? "viewer-mesh" : "stl" }
      : null,
  );
  const parsedOverlay = useParsedStl(
    overlayPreview.state === "ready" ? { url: overlayPreview.url, format: "stl" } : null,
  );
  // Compact bytes that do not decode are the server's mistake, not the
  // Artifact's: read the STL instead of reporting the file unreadable.
  const compactUnreadable = compact.mesh.state === "ready" && parsed.state === "failed";
  const { abandon } = compact;
  useEffect(() => {
    if (compactUnreadable) abandon();
  }, [compactUnreadable, abandon]);
  const parseFailed = parsed.state === "failed" && !compactUnreadable;
  const shownGeometry = usePlateGeometry(parsed, plate);
  const dimensions = useMemo(() => geometryDimensions(shownGeometry), [shownGeometry]);
  const dimensionsCallback = useRef(onGeometryDimensions);
  useEffect(() => {
    dimensionsCallback.current = onGeometryDimensions;
  }, [onGeometryDimensions]);
  useEffect(() => {
    dimensionsCallback.current?.(dimensions);
  }, [dimensions]);

  useEffect(() => {
    onReadyChange?.(meshLoaded && preview.state === "ready");
  }, [meshLoaded, onReadyChange, preview.state]);

  // The file row reports Artifact failures. Transient preview reads recover in the viewer.
  const primaryFailure =
    preview.state === "failed" && !isPreviewRequestError(preview.error)
      ? preview.reason
      : parseFailed
        ? "invalid_source"
        : null;
  useEffect(() => {
    onFailureChange?.({ url, reason: primaryFailure });
  }, [url, primaryFailure, onFailureChange]);

  const failure =
    preview.state === "failed"
      ? preview
      : overlay !== undefined && overlayPreview.state === "failed"
        ? overlayPreview
        : null;
  if (failure !== null)
    return (
      <div className="w-full min-w-0 px-4">
        <ReadFailure
          title={uiText("Failed to load 3D preview")}
          description={
            isPreviewRequestError(failure.error)
              ? userMessage(failure.error)
              : stlPreviewMessage(failure.reason)
          }
          onRetry={failure.retry}
        />
      </div>
    );
  if (parseFailed || (overlay !== undefined && parsedOverlay.state === "failed"))
    return (
      <div className="w-full min-w-0 px-4">
        <ReadFailure
          title={uiText("Failed to load 3D preview")}
          description={stlPreviewMessage("invalid_source")}
        />
      </div>
    );
  if (
    preview.state !== "ready" ||
    parsed.state !== "ready" ||
    shownGeometry === null ||
    (overlay !== undefined && (overlayPreview.state !== "ready" || parsedOverlay.state !== "ready"))
  )
    return (
      <div
        role="status"
        aria-label={uiText("Preparing 3D preview…")}
        className="flex h-full items-center justify-center gap-2 text-on-surface-variant"
      >
        <Loader2 className="h-8 w-8 animate-spin" aria-hidden />
        <span className="text-xs">{uiText("Preparing 3D preview…")}</span>
      </div>
    );

  if (shownGeometry.getAttribute("position").count === 0)
    return (
      <div
        role="status"
        className="flex h-full items-center justify-center text-sm text-on-surface-variant"
      >
        {uiText("Nothing is placed on this plate")}
      </div>
    );

  return (
    <div className="relative h-full w-full">
      <MeshCanvas
        key={`${preview.url}:${previewPreferences.meshRenderer}`}
        url={preview.url}
        geometry={shownGeometry}
        overlayGeometry={parsedOverlay.state === "ready" ? parsedOverlay.geometry : null}
        preference={previewPreferences.meshRenderer}
        onControlsReady={onControlsReady}
        onLoadedChange={setMeshLoaded}
        onGeometrySize={onGeometrySize}
        onOrbit={onOrbit}
        displayMode={displayMode}
        showGrid={showGrid}
        screenshotName={screenshotName}
        screenshotScale={previewPreferences.screenshotScale}
        comparison={comparison}
        comparisonCamera={comparisonCamera}
        look={shownLook}
        color={parsed.color}
        overlay={
          overlay !== undefined && overlayPreview.state === "ready"
            ? { ...overlay, url: overlayPreview.url }
            : undefined
        }
      />
      {meshLoaded ? <ViewerGestures /> : <ViewerGestureGuard />}
      {/* Keep a loading indicator until the mounted scene has fitted the mesh. */}
      {!meshLoaded && (
        <div
          role="status"
          aria-label={uiText("Loading 3D preview")}
          className="pointer-events-none absolute inset-0 flex items-center justify-center"
        >
          <Loader2 className="h-8 w-8 animate-spin text-on-surface-variant" />
        </div>
      )}
    </div>
  );
}
