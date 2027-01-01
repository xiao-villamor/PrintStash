import { uiText } from "@/lib/locale";
import { ViewerGestures } from "@/components/viewer-gestures";
import { formatNumber } from "@/lib/format";
import { ApiError } from "@/lib/errors";
import { createPortal } from "react-dom";
import { Input } from "@/components/ui/input";
import { ToolpathLayout, type ToolpathControlContainers } from "@/components/toolpath-layout";
import { Button } from "@/components/ui/button";

import React, { useEffect, useMemo, useRef, useState, type ComponentType } from "react";
import { Canvas, useFrame, useThree } from "@react-three/fiber";
import { OrbitControls, PerspectiveCamera } from "@react-three/drei";
import type { OrbitControls as OrbitControlsImpl } from "three-stdlib";
import * as THREE from "three";
import {
  AlertTriangle,
  Check,
  ChevronLeft,
  ChevronRight,
  Layers,
  Loader2,
  Minus,
  Plus,
} from "lucide-react";
import "./gcode-viewer.css";
import { getDerivedText } from "@/lib/api/request";
import { subscribeEvents } from "@/lib/events";
import { useOptionalI18n, type MessageKey } from "@/lib/i18n";
import { previewPixelRatio, usePreviewPreferences } from "@/lib/preview-preferences";
import {
  fitCameraToBounds,
  viewerPresetDirection,
  VIEWER_POLE_MARGIN,
} from "@/lib/thumbnail-camera";
import { bedCentre, type ToolpathBed, type ToolpathData } from "@/lib/gcode";
import { TOOLPATH_FEATURE_COLOURS, type ToolpathFeature } from "@/lib/gcode-features";
import { useToolpathResources } from "./gcode-resources";
import { parseGcodeInWorker, ToolpathParseError } from "@/lib/gcode-worker-client";
import { useDarkTheme, useSceneColors } from "@/lib/theme-tokens";

import type { ViewerControls, ViewerCameraPreset } from "@/components/stl-viewer";

const FEATURE_LABELS = {
  outer_wall: "Outer wall",
  inner_wall: "Inner wall",
  overhang_wall: "Overhang wall",
  top_bottom: "Top and bottom",
  solid_infill: "Solid infill",
  sparse_infill: "Sparse infill",
  bridge: "Bridge",
  support: "Support",
  skirt_brim: "Skirt and brim",
  other: "Other",
} as const satisfies Record<ToolpathFeature, string>;

function featureSwatch(feature: ToolpathFeature): React.CSSProperties & {
  "--toolpath-feature": string;
} {
  return { "--toolpath-feature": TOOLPATH_FEATURE_COLOURS[feature] };
}

// ---- Three.js Scene ----

type MountBed = (target: THREE.Group, grid: boolean) => () => void;

function PrinterSurface({
  mount,
  grid,
  floorY,
  position,
}: {
  mount: MountBed;
  grid: boolean;
  floorY: number;
  position: { x: number; z: number };
}) {
  const group = useRef<THREE.Group>(null);
  const dark = useDarkTheme();
  const invalidate = useThree((state) => state.invalidate);
  React.useLayoutEffect(() => {
    if (!group.current) return;
    const unmount = mount(group.current, grid);
    invalidate();
    return unmount;
  }, [mount, grid, dark, invalidate]);
  useFrame(({ camera }) => {
    if (group.current) group.current.visible = camera.position.y >= floorY;
  });
  return (
    <group
      ref={group}
      position={[position.x, floorY, position.z]}
      rotation={[-Math.PI / 2, 0, 0]}
    />
  );
}

type Direction = readonly [number, number, number];

function toolpathDirection(preset: ViewerCameraPreset, isometric?: Direction) {
  return preset === "isometric" && isometric
    ? new THREE.Vector3(...isometric).normalize()
    : viewerPresetDirection(preset);
}

function ToolpathCamera({
  data,
  isometric,
  onControlsReady,
  onOrbit,
  screenshotName,
}: {
  data: ToolpathData;
  isometric?: Direction;
  onControlsReady: (controls: ViewerControls | null) => void;
  onOrbit: () => void;
  screenshotName: string;
}) {
  const { camera, gl, invalidate, scene, size } = useThree();
  const orbitRef = useRef<OrbitControlsImpl>(null);
  const interactionStart = useRef<THREE.Quaternion | null>(null);
  const presetRef = useRef<ViewerCameraPreset>("isometric");

  // One array per toolpath: R3F re-applies a changed `position` prop on every
  // render, so a fresh array would snap the camera back to its starting point
  // whenever a control or the layer slider re-rendered the scene.
  const initialCameraPosition = useMemo<[number, number, number]>(
    () =>
      toolpathDirection("isometric", isometric)
        .multiplyScalar(data.bounds.maxDim * 1.75)
        .toArray(),
    [data, isometric],
  );

  useEffect(() => {
    function setView(preset: ViewerCameraPreset) {
      presetRef.current = preset;
      camera.up.set(0, 1, 0);
      const direction = toolpathDirection(preset, isometric);
      const aspect = gl.domElement.clientWidth / Math.max(gl.domElement.clientHeight, 1);
      const fit = fitCameraToBounds(
        new THREE.Vector3(data.bounds.sizeX, data.bounds.sizeZ, data.bounds.sizeY),
        aspect,
        45,
        direction,
      );
      camera.position.copy(fit.position);
      orbitRef.current?.target.set(0, 0, 0);
      camera.lookAt(0, 0, 0);
      orbitRef.current?.update();
      invalidate();
    }
    function zoom(factor: number) {
      const target = orbitRef.current?.target ?? new THREE.Vector3();
      camera.position.sub(target).multiplyScalar(factor).add(target);
      orbitRef.current?.update();
      invalidate();
    }
    setView(presetRef.current);
    onControlsReady({
      setView,
      zoomIn: () => zoom(0.8),
      zoomOut: () => zoom(1.25),
      fit: () => setView("isometric"),
      resetView: () => setView("isometric"),
      screenshot: async () => {
        gl.render(scene, camera);
        const blob = await new Promise<Blob>((resolve, reject) =>
          gl.domElement.toBlob(
            (value) => (value ? resolve(value) : reject(new Error("screenshot_encoding_failed"))),
            "image/png",
          ),
        );
        const href = URL.createObjectURL(blob);
        const link = document.createElement("a");
        link.href = href;
        link.download = `${screenshotName}.png`;
        document.body.appendChild(link);
        link.click();
        link.remove();
        URL.revokeObjectURL(href);
      },
    });
    return () => onControlsReady(null);
  }, [
    data,
    camera,
    gl,
    invalidate,
    scene,
    screenshotName,
    isometric,
    onControlsReady,
    size.width,
    size.height,
  ]);

  return (
    <>
      <PerspectiveCamera
        makeDefault
        fov={45}
        near={0.1}
        far={10000}
        position={initialCameraPosition}
      />
      <OrbitControls
        ref={orbitRef}
        enablePan
        enableZoom
        enableRotate
        minPolarAngle={VIEWER_POLE_MARGIN}
        maxPolarAngle={Math.PI - VIEWER_POLE_MARGIN}
        onStart={() => {
          interactionStart.current = camera.quaternion.clone();
        }}
        onEnd={() => {
          interactionStart.current = null;
        }}
        onChange={() => {
          const start = interactionStart.current;
          if (start && 1 - Math.abs(start.dot(camera.quaternion)) > 1e-8) {
            interactionStart.current = null;
            onOrbit();
          }
        }}
      />
    </>
  );
}

function GcodeScene({
  data,
  currentLayer,
  onlyCurrentLayer,
  hiddenFeatures,
  showTravel,
  showBed,
  mountBed,
  isometric,
  printerBedMm,
  showGrid,
  onControlsReady,
  onOrbit,
  screenshotName,
}: {
  data: ToolpathData;
  currentLayer: number;
  onlyCurrentLayer: boolean;
  hiddenFeatures: ReadonlySet<ToolpathFeature>;
  showTravel: boolean;
  showBed: boolean;
  mountBed?: MountBed;
  isometric?: Direction;
  printerBedMm: ToolpathBed | null;
  showGrid: boolean;
  onControlsReady: (controls: ViewerControls | null) => void;
  onOrbit: () => void;
  screenshotName: string;
}) {
  const invalidate = useThree((state) => state.invalidate);
  const sceneColors = useSceneColors();
  const { extrusions, travelLines, bed } = useToolpathResources(
    data,
    mountBed ? null : printerBedMm,
    sceneColors.travel,
  );

  // Layers are counted in vertices; the tubes are drawn per segment (two vertices).
  useEffect(() => {
    const end = data.cumulativeVertices[currentLayer + 1] ?? data.extrudePositions.length / 3;
    const start = onlyCurrentLayer ? (data.cumulativeVertices[currentLayer] ?? 0) : 0;
    extrusions.showSegments(start / 2, Math.max(end, start) / 2);
    invalidate();
  }, [currentLayer, onlyCurrentLayer, data, extrusions, invalidate]);

  useEffect(() => {
    invalidate();
  }, [invalidate, showBed, showGrid, showTravel]);

  useEffect(() => {
    extrusions.hideFeatures(hiddenFeatures);
    invalidate();
  }, [hiddenFeatures, extrusions, invalidate]);

  const gridHalfSize =
    showBed && printerBedMm
      ? Math.max(printerBedMm.x, printerBedMm.y) * 0.6
      : (Math.max(data.bounds.sizeX, data.bounds.sizeY) / 2) * 1.1 || 10;
  const floorY = -(data.bounds.sizeZ / 2);
  const bedPosition = printerBedMm ? bedCentre(data.bounds, printerBedMm) : null;

  return (
    <>
      <ToolpathCamera
        data={data}
        isometric={isometric}
        onControlsReady={onControlsReady}
        onOrbit={onOrbit}
        screenshotName={screenshotName}
      />
      <ambientLight intensity={0.8} />
      <primitive object={extrusions.lines} />
      {showTravel && data.travelPositions.length > 0 && <primitive object={travelLines} />}

      {/* Bed platform (only in bed-fit mode) */}
      {showBed && mountBed && bedPosition && (
        <PrinterSurface
          mount={mountBed}
          grid={showGrid}
          floorY={floorY - 0.5}
          position={bedPosition}
        />
      )}
      {showBed && bed && printerBedMm && bedPosition && (
        <group
          position={[bedPosition.x, floorY - 0.5, bedPosition.z]}
          rotation={[-Math.PI / 2, 0, 0]}
        >
          <mesh geometry={bed.plane}>
            <meshStandardMaterial
              color={sceneColors.bed}
              transparent
              opacity={0.15}
              side={THREE.DoubleSide}
            />
          </mesh>
          <lineSegments geometry={bed.edges}>
            <lineBasicMaterial color={sceneColors.bed} transparent opacity={0.8} />
          </lineSegments>
          {showGrid && (
            <gridHelper
              args={[
                Math.max(printerBedMm.x, printerBedMm.y),
                10,
                sceneColors.gridMajor,
                sceneColors.grid,
              ]}
              rotation={[Math.PI / 2, 0, 0]}
            />
          )}
        </group>
      )}

      {/* Default floor grid (when not in bed-fit mode) */}
      {showGrid && (!showBed || !printerBedMm) && (
        <gridHelper
          args={[gridHalfSize * 2, 20, sceneColors.gridMajor, sceneColors.grid]}
          position={[0, floorY - 0.5, 0]}
        />
      )}
    </>
  );
}

// ---- Error Boundary ----

interface EBState {
  hasError: boolean;
}
class GcodeErrorBoundary extends React.Component<
  { children: React.ReactNode; renderFailed: string },
  EBState
> {
  constructor(props: { children: React.ReactNode; renderFailed: string }) {
    super(props);
    this.state = { hasError: false };
  }
  static getDerivedStateFromError(): EBState {
    return { hasError: true };
  }
  render() {
    if (this.state.hasError) {
      return (
        <div className="absolute inset-0 flex flex-col items-center justify-center gap-2 text-muted-foreground">
          <AlertTriangle className="h-5 w-5" />
          <span className="text-sm">{this.props.renderFailed}</span>
        </div>
      );
    }
    return this.props.children;
  }
}

function viewerCopy(
  i18n: ReturnType<typeof useOptionalI18n>,
  key: MessageKey,
  values?: Record<string, string>,
): string {
  return i18n?.t(key, values) ?? uiText(key, values);
}

// ---- Public Component ----

interface CanvasRendererProps {
  children: React.ReactNode;
  className: string;
  dpr: number;
  gl: { preserveDrawingBuffer: boolean };
}

function DefaultCanvasRenderer({ children, className, dpr, gl }: CanvasRendererProps) {
  return (
    <Canvas className={className} dpr={dpr} gl={gl} frameloop="demand">
      {children}
    </Canvas>
  );
}

interface ToolpathRequest {
  url: string;
  fetcher: typeof getDerivedText;
  parser: typeof parseGcodeInWorker;
  privateEventsEnabled: boolean;
}

const FAILURE_MESSAGES = {
  limit: "viewer.segmentLimit",
  resource: "viewer.resourceLimit",
  busy: "viewer.converterBusy",
  invalid: "viewer.invalidToolpath",
  source: "source_unavailable",
  load: "viewer.loadFailed",
  disabled: "viewer.processingDisabled",
} satisfies Record<string, MessageKey>;

type ToolpathFailure = keyof typeof FAILURE_MESSAGES;
type ToolpathLoad =
  | { status: "loading" }
  | { status: "preparing" }
  | { status: "ready"; data: ToolpathData }
  | { status: "failed"; cause: ToolpathFailure }
  | { status: "retrying" };

interface ToolpathAttempt {
  request: ToolpathRequest;
  load: ToolpathLoad;
}

// A fresh request object identifies each visit, including a return to the
// same URL and provider or a retry while the source stays selected.
function newAttempt(source: ToolpathRequest, status: "loading" | "retrying"): ToolpathAttempt {
  return { request: { ...source }, load: { status } };
}

function toolpathFailure(cause: unknown): ToolpathFailure {
  if (cause instanceof ToolpathParseError) return cause.code === "limit" ? "limit" : "invalid";
  if (!(cause instanceof ApiError)) return "load";
  if (cause.status === 409 && cause.code === "derivative_group_disabled") return "disabled";
  if (
    cause.status === 410 &&
    (cause.code === "file_blob_missing" || cause.code === "file_blob_unavailable")
  )
    return "source";
  if (cause.status === 413 || cause.status === 504) return "resource";
  if (cause.status === 429) return "busy";
  if (cause.status === 422) return "invalid";
  return "load";
}

/** How often a toolpath still being derived is checked again. */
const PREPARING_POLL_MS = 3_000;
const CAMERA_PRESETS = [
  "isometric",
  "front",
  "top",
] as const satisfies readonly ViewerCameraPreset[];
export interface GcodeViewerProps {
  url: string;
  printerBedMm?: ToolpathBed | null;
  mountBed?: MountBed;
  isometric?: Direction;
  maxPixelRatio?: number;
  screenshotName?: string;
  showGrid?: boolean;
  showDimensions?: boolean;
  onShowGridChange?: (visible: boolean) => void;
  onShowDimensionsChange?: (visible: boolean) => void;
  /** The parent supplies camera and shared overlay controls. */
  sharedControls?: boolean;
  /** Render controls beside the parent-owned source picker without remounting it. */
  controlsContainers?: ToolpathControlContainers;
  onControlsReady?: (controls: ViewerControls | null) => void;
  onOrbit?: () => void;
  canvasRenderer?: ComponentType<CanvasRendererProps>;
  toolpathParser?: typeof parseGcodeInWorker;
  toolpathFetcher?: typeof getDerivedText;
  privateEventsEnabled?: boolean;
}

export function GcodeViewer({
  url,
  printerBedMm = null,
  mountBed,
  isometric,
  maxPixelRatio = Infinity,
  screenshotName = "toolpath",
  showGrid: externalGrid,
  showDimensions: externalDimensions,
  onShowGridChange,
  onShowDimensionsChange,
  sharedControls = false,
  controlsContainers,
  onControlsReady,
  onOrbit,
  canvasRenderer,
  toolpathParser = parseGcodeInWorker,
  toolpathFetcher = getDerivedText,
  privateEventsEnabled = true,
}: GcodeViewerProps) {
  const i18n = useOptionalI18n();
  const previewPreferences = usePreviewPreferences();
  const CanvasRenderer = canvasRenderer ?? DefaultCanvasRenderer;
  const [grid, setGrid] = useState(externalGrid ?? true);
  const [dimensions, setDimensions] = useState(externalDimensions ?? true);
  const showGrid = externalGrid ?? grid;
  const showDimensions = externalDimensions ?? dimensions;
  const source = { url, fetcher: toolpathFetcher, parser: toolpathParser, privateEventsEnabled };
  const [{ request, load }, setAttempt] = useState(() => newAttempt(source, "loading"));
  if (
    request.url !== url ||
    request.fetcher !== toolpathFetcher ||
    request.parser !== toolpathParser ||
    request.privateEventsEnabled !== privateEventsEnabled
  ) {
    setAttempt(newAttempt(source, "loading"));
  }
  const [currentLayer, setCurrentLayer] = useState(0);
  const [layerEntry, setLayerEntry] = useState<string | null>(null);
  const [onlyCurrentLayer, setOnlyCurrentLayer] = useState(false);
  const [hiddenFeatures, setHiddenFeatures] = useState<ReadonlySet<ToolpathFeature>>(
    () => new Set(),
  );
  const [showTravel, setShowTravel] = useState(false);
  const [showBed, setShowBed] = useState(true);
  const localControls = useRef<ViewerControls | null>(null);
  const [cameraPreset, setCameraPreset] = useState<ViewerCameraPreset | null>("isometric");
  const connectControls = React.useCallback(
    (controls: ViewerControls | null) => {
      localControls.current = controls;
      onControlsReady?.(controls);
    },
    [onControlsReady],
  );

  useEffect(() => {
    const controller = new AbortController();
    const { signal } = controller;
    let recheck: ReturnType<typeof setTimeout> | undefined;
    function cancel() {
      clearTimeout(recheck);
      controller.abort();
    }
    const unsubscribe = request.privateEventsEnabled
      ? subscribeEvents((notice) => {
          if (notice.type !== "derivative_policy" && notice.type !== "resync") return;
          // Retire immediately. A pending fetch can resolve before React commits
          // the refresh and would otherwise start a parser for the old policy.
          cancel();
          setAttempt(newAttempt(request, "loading"));
        })
      : undefined;

    async function read() {
      try {
        const derived = await request.fetcher(request.url, signal);
        if (signal.aborted) return;
        if (!derived.ready) {
          setAttempt({ request, load: { status: "preparing" } });
          recheck = setTimeout(read, PREPARING_POLL_MS);
          return;
        }
        const data = await request.parser(derived.text, signal);
        if (signal.aborted) return;
        setAttempt({ request, load: { status: "ready", data } });
        if (data.totalLayers > 0) setCurrentLayer(data.totalLayers - 1);
        setLayerEntry(null);
      } catch (cause) {
        if (!signal.aborted)
          setAttempt({ request, load: { status: "failed", cause: toolpathFailure(cause) } });
      }
    }
    void read();
    return () => {
      unsubscribe?.();
      cancel();
    };
  }, [request]);

  const loadingCopy = viewerCopy(i18n, "viewer.loadingToolpath");
  const renderFailedCopy = viewerCopy(i18n, "viewer.renderFailed");

  const layout = (canvas: React.ReactNode, layers?: React.ReactNode, view?: React.ReactNode) =>
    controlsContainers === undefined ? (
      <ToolpathLayout layers={layers} view={view} viewAvailable={view !== undefined}>
        {canvas}
      </ToolpathLayout>
    ) : (
      <>
        {canvas}
        {controlsContainers.layers && createPortal(layers, controlsContainers.layers)}
        {controlsContainers.view && createPortal(view, controlsContainers.view)}
      </>
    );

  if (load.status === "loading" || load.status === "preparing") {
    return layout(
      <div role="status" className="toolpath-notice">
        <Loader2 className="h-5 w-5 animate-spin" />
        <span className="text-sm">
          {load.status === "preparing" ? viewerCopy(i18n, "viewer.preparingToolpath") : loadingCopy}
        </span>
      </div>,
    );
  }

  if (load.status === "failed" && load.cause === "disabled") {
    return layout(
      <div role="status" className="toolpath-notice">
        <span className="text-sm">{viewerCopy(i18n, FAILURE_MESSAGES.disabled)}</span>
      </div>,
    );
  }

  if (load.status === "failed" || load.status === "retrying") {
    const retrying = load.status === "retrying";
    return layout(
      <div role={retrying ? "status" : "alert"} className="toolpath-notice">
        {retrying ? (
          <Loader2 className="size-5 animate-spin" aria-hidden />
        ) : (
          <AlertTriangle className="size-5" aria-hidden />
        )}
        <span className="max-w-[32ch] text-sm text-balance">
          {retrying ? loadingCopy : viewerCopy(i18n, FAILURE_MESSAGES[load.cause])}
        </span>
        <Button
          variant="outline"
          className="h-auto min-h-11 max-w-full py-2 whitespace-normal"
          aria-disabled={retrying}
          onClick={() => {
            if (retrying) return;
            setAttempt(newAttempt(request, "retrying"));
          }}
        >
          {viewerCopy(i18n, "viewer.retry")}
        </Button>
      </div>,
    );
  }

  const { data } = load;
  if (data.totalLayers === 0) {
    return layout(
      <div className="toolpath-notice">
        <Layers className="h-5 w-5 opacity-40" />
        <span className="text-sm">{viewerCopy(i18n, "viewer.noToolpathFound")}</span>
      </div>,
    );
  }

  const selectLayer = (layer: number) => {
    setCurrentLayer(layer);
    setLayerEntry(null);
  };
  const commitLayer = () => {
    if (layerEntry === null) return;
    const number = Number(layerEntry);
    if (Number.isInteger(number) && number >= 1 && number <= data.totalLayers) {
      setCurrentLayer(number - 1);
    }
    setLayerEntry(null);
  };
  const toggle = (
    label: string,
    checked: boolean,
    change: (value: boolean) => void,
    description?: string,
  ) => (
    <Button
      variant="ghost"
      aria-label={label}
      aria-pressed={checked}
      onClick={() => change(!checked)}
      className={
        checked
          ? "toolpath-toggle bg-accent text-accent-foreground hover:bg-muted"
          : "toolpath-toggle hover:bg-muted hover:text-foreground"
      }
    >
      <span className="toolpath-toggle-copy">
        <span>{label}</span>
        {description && <span className="toolpath-toggle-description">{description}</span>}
      </span>
      <span className="toolpath-check" aria-hidden>
        {checked && <Check className="h-4 w-4" />}
      </span>
    </Button>
  );

  return layout(
    <div className="relative h-full w-full" title={uiText("Drag to orbit · Scroll to zoom")}>
      <GcodeErrorBoundary renderFailed={renderFailedCopy}>
        <CanvasRenderer
          className="h-full w-full"
          dpr={Math.min(maxPixelRatio, previewPixelRatio(previewPreferences.previewQuality))}
          gl={{ preserveDrawingBuffer: true }}
        >
          <GcodeScene
            data={data}
            currentLayer={currentLayer}
            onlyCurrentLayer={onlyCurrentLayer}
            hiddenFeatures={hiddenFeatures}
            showTravel={showTravel}
            showBed={showBed}
            mountBed={mountBed}
            isometric={isometric}
            printerBedMm={printerBedMm ?? null}
            showGrid={showGrid}
            onControlsReady={connectControls}
            onOrbit={() => {
              setCameraPreset(null);
              onOrbit?.();
            }}
            screenshotName={screenshotName}
          />
        </CanvasRenderer>
        <ViewerGestures />
      </GcodeErrorBoundary>
    </div>,
    <>
      <section className="toolpath-section" aria-label={uiText("Layers")}>
        <div className="flex items-center justify-between gap-2">
          <h3 className="toolpath-section-title">{uiText("Layers")}</h3>
          <span className="rounded-md bg-muted px-2 py-1 font-mono text-xs text-muted-foreground">
            {uiText("{value1} mm", {
              value1: formatNumber(data.layerRanges[currentLayer]?.z ?? 0, {
                maximumFractionDigits: 2,
              }),
            })}
          </span>
        </div>
        <div className="toolpath-layer-entry">
          <Button
            variant="outline"
            size="icon-sm"
            aria-label={uiText("Previous layer")}
            disabled={currentLayer <= 0}
            onClick={() => selectLayer(currentLayer - 1)}
          >
            <ChevronLeft className="h-4 w-4" aria-hidden />
          </Button>
          <Input
            type="number"
            inputMode="numeric"
            min={1}
            max={data.totalLayers}
            step={1}
            aria-label={uiText("Layer number")}
            value={layerEntry ?? currentLayer + 1}
            onChange={(event) => setLayerEntry(event.target.value)}
            onBlur={commitLayer}
            onKeyDown={(event) => {
              if (event.key === "Enter") {
                event.preventDefault();
                commitLayer();
              }
              if (event.key === "Escape") {
                event.preventDefault();
                setLayerEntry(null);
              }
            }}
            className="min-w-0 font-mono text-center"
          />
          <span className="whitespace-nowrap font-mono text-xs text-muted-foreground">
            / {data.totalLayers}
          </span>
          <Button
            variant="outline"
            size="icon-sm"
            aria-label={uiText("Next layer")}
            disabled={currentLayer >= data.totalLayers - 1}
            onClick={() => selectLayer(currentLayer + 1)}
          >
            <ChevronRight className="h-4 w-4" aria-hidden />
          </Button>
        </div>
        <input
          aria-label={viewerCopy(i18n, "viewer.currentLayer")}
          aria-valuetext={viewerCopy(i18n, "viewer.layer", {
            current: String(currentLayer + 1),
            total: String(data.totalLayers),
          })}
          type="range"
          min={0}
          max={data.totalLayers - 1}
          value={currentLayer}
          onChange={(event) => selectLayer(Number(event.target.value))}
          className="toolpath-layer-slider"
        />
        <p className="text-xs text-muted-foreground">
          {uiText("viewer.calculatedLayers", { count: data.totalLayers })}
          {data.declaredLayers !== null && data.declaredLayers !== data.totalLayers && (
            <span className="block">
              {uiText("viewer.declaredLayers", { count: data.declaredLayers })}
            </span>
          )}
        </p>
        {toggle(uiText("This layer"), onlyCurrentLayer, setOnlyCurrentLayer)}
      </section>
      {data.features.length > 0 && (
        <section className="toolpath-section" aria-label={uiText("Features")}>
          <div className="flex items-center justify-between gap-2">
            <h3 className="toolpath-section-title">{uiText("Features")}</h3>
            {hiddenFeatures.size > 0 && (
              <Button
                variant="link"
                size="sm"
                className="h-auto p-0 text-xs"
                onClick={() => setHiddenFeatures(new Set())}
              >
                {uiText("Show all")}
              </Button>
            )}
          </div>
          <ul className="toolpath-feature-list">
            {data.features.map((feature) => {
              const shown = !hiddenFeatures.has(feature);
              return (
                <li key={feature}>
                  <button
                    type="button"
                    aria-pressed={shown}
                    className="toolpath-feature"
                    onClick={() =>
                      setHiddenFeatures((previous) => {
                        const next = new Set(previous);
                        if (shown) next.add(feature);
                        else next.delete(feature);
                        return next;
                      })
                    }
                  >
                    <span
                      aria-hidden
                      className="toolpath-feature-swatch"
                      style={featureSwatch(feature)}
                    />
                    <span>{uiText(FEATURE_LABELS[feature])}</span>
                  </button>
                </li>
              );
            })}
          </ul>
        </section>
      )}
    </>,
    <>
      {!sharedControls && (
        <section className="toolpath-section" aria-label={uiText("Camera view")}>
          <label className="toolpath-field">
            <span className="toolpath-section-title">{uiText("Camera view")}</span>
            <select
              value={cameraPreset ?? "custom"}
              onChange={(event) => {
                const preset = CAMERA_PRESETS.find((item) => item === event.target.value);
                if (!preset) return;
                localControls.current?.setView(preset);
                setCameraPreset(preset);
              }}
            >
              {cameraPreset === null && (
                <option value="custom" disabled>
                  {uiText("Custom")}
                </option>
              )}
              {CAMERA_PRESETS.map((preset) => (
                <option key={preset} value={preset}>
                  {uiText(
                    preset === "isometric" ? "Isometric" : preset === "front" ? "Front" : "Top",
                  )}
                </option>
              ))}
            </select>
          </label>
          <div className="toolpath-camera-actions">
            <Button
              variant="outline"
              size="icon-sm"
              aria-label={uiText("Zoom out")}
              onClick={() => localControls.current?.zoomOut()}
            >
              <Minus className="h-4 w-4" aria-hidden />
            </Button>
            <Button
              variant="outline"
              size="sm"
              aria-label={uiText("Fit to view")}
              onClick={() => {
                const preset = cameraPreset ?? "isometric";
                localControls.current?.setView(preset);
                setCameraPreset(preset);
              }}
            >
              {uiText("Fit")}
            </Button>
            <Button
              variant="outline"
              size="icon-sm"
              aria-label={uiText("Zoom in")}
              onClick={() => localControls.current?.zoomIn()}
            >
              <Plus className="h-4 w-4" aria-hidden />
            </Button>
          </div>
        </section>
      )}
      <section className="toolpath-section" aria-label={uiText("Display")}>
        <h3 className="toolpath-section-title">{uiText("Display")}</h3>
        <div className="toolpath-option-group">
          {toggle(
            viewerCopy(i18n, "viewer.travel"),
            showTravel,
            setShowTravel,
            uiText("Non-printing moves"),
          )}
          {!sharedControls &&
            (externalGrid === undefined || onShowGridChange) &&
            toggle(uiText("Build plate grid"), showGrid, onShowGridChange ?? setGrid)}
          {printerBedMm &&
            toggle(
              viewerCopy(i18n, "viewer.bed", {
                x: String(printerBedMm.x),
                y: String(printerBedMm.y),
              }),
              showBed,
              setShowBed,
              printerBedMm.frontLeft ? undefined : uiText("Bed position is illustrative"),
            )}
          {!sharedControls &&
            (externalDimensions === undefined || onShowDimensionsChange) &&
            toggle(uiText("Dimensions"), showDimensions, onShowDimensionsChange ?? setDimensions)}
        </div>
        {!printerBedMm && (
          <p className="toolpath-view-note">
            {uiText("Printer bed size unknown; grid is illustrative")}
          </p>
        )}
      </section>
      {showDimensions && (
        <section className="toolpath-section" aria-label={uiText("Toolpath bounds")}>
          <div className="toolpath-bounds-heading">
            <h3 className="toolpath-section-title">{uiText("Toolpath bounds")}</h3>
            <span className="toolpath-bounds-unit">{uiText("mm")}</span>
          </div>
          <dl className="toolpath-bounds-grid">
            {(
              [
                ["X", data.bounds.sizeX],
                ["Y", data.bounds.sizeY],
                ["Z", data.bounds.sizeZ],
              ] as const
            ).map(([axis, value]) => (
              <div key={axis}>
                <dt>{axis}</dt>
                <dd>{formatNumber(value, { maximumFractionDigits: 1 })}</dd>
              </div>
            ))}
          </dl>
          <p className="toolpath-view-note">
            {uiText("Extrusion bounds (includes any purge; excludes travel)")}
          </p>
        </section>
      )}
    </>,
  );
}
