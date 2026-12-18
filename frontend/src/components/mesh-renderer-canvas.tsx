/**
 * The canvas every mesh scene draws in, with its renderer and its recovery.
 *
 * The preferred renderer is tried first. When it cannot start, or its device
 * is lost, the canvas starts again on WebGL once and says why through
 * `data-renderer-fallback`. A scene that cannot render at all shows the
 * shared failure instead of an empty frame.
 */
import React, { useCallback, useEffect, useRef, useState, type ReactNode } from "react";
import { Canvas } from "@react-three/fiber";
import { AlertTriangle } from "lucide-react";
import { uiText } from "@/lib/locale";
import { createMeshRenderer, type MeshRenderer, type RendererFallback } from "@/lib/mesh-renderer";
import {
  previewPixelRatio,
  usePreviewPreferences,
  type MeshRendererPreference,
} from "@/lib/preview-preferences";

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

function RendererCanvas({
  preference,
  onFailure,
  fallback,
  label,
  children,
}: {
  preference: MeshRendererPreference;
  onFailure: (reason: RendererFallback) => void;
  fallback: RendererFallback | null;
  label: string;
  children: (renderer: MeshRenderer) => ReactNode;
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
        aria-label={label}
        className="h-full w-full touch-none overscroll-contain"
        dpr={previewPixelRatio(usePreviewPreferences().previewQuality)}
        frameloop="demand"
        data-mesh-backend={renderer?.backend}
        data-renderer-fallback={renderer?.fallback ?? fallback ?? undefined}
        gl={factory}
      >
        {renderer && children(renderer)}
      </Canvas>
    </MeshErrorBoundary>
  );
}

/**
 * A mesh canvas on the preferred renderer that falls back to WebGL once.
 * `onRecover` runs before the canvas starts again, so a scene can show its
 * loading state instead of a frozen frame.
 */
export function MeshRendererCanvas({
  preference,
  label = uiText("3D model preview"),
  onRecover,
  children,
}: {
  preference: MeshRendererPreference;
  label?: string;
  onRecover?: () => void;
  children: (renderer: MeshRenderer) => ReactNode;
}) {
  const [recovered, setRecovered] = useState<RendererFallback | null>(null);
  const recover = useCallback(
    (reason: RendererFallback) => {
      if (!recovered && preference !== "webgl") {
        onRecover?.();
        setRecovered(reason);
      }
    },
    [recovered, preference, onRecover],
  );
  return (
    <RendererCanvas
      key={recovered ? "recovered" : "initial"}
      preference={recovered ? "webgl" : preference}
      onFailure={recover}
      fallback={recovered}
      label={label}
    >
      {children}
    </RendererCanvas>
  );
}
