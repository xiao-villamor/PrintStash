import { useEffect, useId, useState } from "react";
import { Camera, ChevronDown, Grid2X2, Minus, Plus, Ruler } from "lucide-react";
import {
  readPreviewPreferences,
  usePreviewPreferences,
  writePreviewPreferences,
} from "@/lib/preview-preferences";
import { Button } from "@/components/ui/button";
import { formatNumber } from "@/lib/format";
import { filterValueText } from "@/lib/filter-labels";
import type { ArtifactFileType } from "@/types";
import { uiText } from "@/lib/locale";
import { useUiLocale } from "@/lib/i18n";
import { toast } from "sonner";
import type { ViewerControls, ViewerCameraPreset } from "@/components/stl-viewer";

import { ViewerModeSwitch, type ViewerMode } from "@/components/viewer-mode-switch";
import type { ToolpathAvailability } from "@/lib/toolpath-preview";

export type { ViewerMode } from "@/components/viewer-mode-switch";
const CAMERA_PRESETS: readonly ViewerCameraPreset[] = ["isometric", "front", "top"];

export function ViewerDimensions({
  label,
  x,
  y,
  z,
}: {
  label: string;
  x: number;
  y: number;
  z: number;
}) {
  useUiLocale();
  const options = { maximumFractionDigits: 1 };
  return (
    <div className="pointer-events-none absolute bottom-4 left-4 z-10 flex max-w-[calc(100%-2rem)] flex-wrap items-baseline gap-x-2 rounded-md border border-outline-variant bg-surface-container-lowest/90 px-2 py-1 text-xs text-on-surface backdrop-blur">
      <span>{label}:</span>
      <span className="wrap-anywhere font-mono text-field">
        {uiText("{value1}×{value2}×{value3} mm", {
          value1: formatNumber(x, options),
          value2: formatNumber(y, options),
          value3: formatNumber(z, options),
        })}
      </span>
    </div>
  );
}

type PreviewSource = { type: ArtifactFileType; label: string };

function PreviewHeading({ source }: { source?: PreviewSource }) {
  const [expanded, setExpanded] = useState(false);
  const labelId = useId();
  return (
    <div className="detail-preview-heading">
      <h2>{uiText("Model preview")}</h2>
      {source && (
        <>
          <Button
            type="button"
            variant="ghost"
            size="sm"
            className="detail-preview-format group min-h-11 min-w-11 gap-1 px-2 text-xs text-muted-foreground"
            data-preview-dismiss={expanded || undefined}
            aria-expanded={expanded}
            aria-controls={labelId}
            onClick={() => setExpanded(!expanded)}
            onKeyDown={(event) => {
              if (!expanded || event.key !== "Escape") return;
              event.preventDefault();
              event.stopPropagation();
              setExpanded(false);
            }}
          >
            <span className="sr-only">{uiText("Original filename")}</span>
            {filterValueText("file_type", source.type)}
            <ChevronDown className="size-4 group-aria-expanded:rotate-180" aria-hidden />
          </Button>
          <span
            id={labelId}
            className="detail-preview-filename min-w-0 truncate text-xs text-muted-foreground"
            title={source.label}
          >
            {source.label}
          </span>
        </>
      )}
    </div>
  );
}

export function ViewerToolbar({
  showGrid,
  setShowGrid,
  controls,
  viewerMode,
  setViewerMode,
  hasGcode,
  availability,
  gcodeOnly = false,
  viewerReady,
  source,
  showDimensions = true,
  onDimensions,
  notifyScreenshotError = toast.error,
  camera,
  setCamera,
}: {
  showGrid: boolean;
  setShowGrid: (visible: boolean) => void;
  controls: React.RefObject<ViewerControls | null>;
  viewerMode: ViewerMode;
  setViewerMode: (mode: ViewerMode) => void;
  hasGcode: boolean;
  availability?: ToolpathAvailability;
  gcodeOnly?: boolean;
  viewerReady: boolean;
  source?: PreviewSource;
  showDimensions?: boolean;
  onDimensions?: (visible: boolean) => void;
  notifyScreenshotError?: (message: string) => void;
  camera?: ViewerCameraPreset | null;
  setCamera?: (preset: ViewerCameraPreset) => void;
}) {
  useUiLocale();
  const { screenshotScale } = usePreviewPreferences();
  const [localCamera, setLocalCamera] = useState<ViewerCameraPreset>("isometric");
  const activeCamera = camera === undefined ? localCamera : camera;
  const chooseCamera = setCamera ?? setLocalCamera;
  useEffect(() => {
    if (viewerReady && activeCamera !== null) controls.current?.setView(activeCamera);
  }, [viewerReady, viewerMode, activeCamera, controls]);
  const buttonClass = (active: boolean) =>
    active
      ? "bg-accent text-accent-foreground hover:bg-muted"
      : "text-foreground hover:bg-muted hover:text-foreground";
  return (
    <div className="detail-viewer-controls" data-viewer-mode={viewerMode}>
      <PreviewHeading key={source?.label} source={source} />
      <div
        className="detail-viewer-commandbar"
        data-preview-controls
        tabIndex={-1}
        role="group"
        aria-label={uiText("Model preview")}
      >
        <ViewerModeSwitch
          className="detail-viewer-control-group detail-mode-switch"
          mode={viewerMode}
          onChange={setViewerMode}
          hasGcode={hasGcode}
          availability={availability}
          gcodeOnly={gcodeOnly}
        />
        <div
          className="detail-viewer-control-group detail-viewer-overlays"
          role="group"
          aria-label={uiText("Overlays")}
        >
          <Button
            size="sm"
            variant="ghost"
            disabled={!viewerReady}
            aria-label={uiText("Build plate grid")}
            aria-pressed={showGrid}
            className={buttonClass(showGrid)}
            onClick={() => setShowGrid(!showGrid)}
          >
            <Grid2X2 className="h-4 w-4" aria-hidden />
            {uiText("Grid")}
          </Button>
          {onDimensions && (
            <Button
              size="sm"
              variant="ghost"
              disabled={!viewerReady}
              aria-pressed={showDimensions}
              className={buttonClass(showDimensions)}
              onClick={() => onDimensions(!showDimensions)}
            >
              <Ruler className="h-4 w-4" aria-hidden />
              {uiText("Dimensions")}
            </Button>
          )}
        </div>
        <div className="detail-viewer-control-group detail-viewer-actions">
          {!gcodeOnly && (
            <select
              aria-label={uiText("Screenshot resolution")}
              title={uiText("Screenshot resolution")}
              className="h-8 px-2 text-xs text-foreground"
              value={screenshotScale}
              disabled={!viewerReady}
              onChange={(event) => {
                const scale = Number(event.target.value);
                if (scale === 1 || scale === 2 || scale === 3)
                  writePreviewPreferences({ ...readPreviewPreferences(), screenshotScale: scale });
              }}
            >
              {([1, 2, 3] as const).map((scale) => (
                <option key={scale} value={scale}>
                  {scale}×
                </option>
              ))}
            </select>
          )}
          <Button
            variant="ghost"
            size="icon-sm"
            aria-label={uiText("Screenshot")}
            title={uiText("Screenshot")}
            disabled={!viewerReady || gcodeOnly}
            onClick={() => {
              const result = controls.current?.screenshot();
              if (result)
                void result.catch(() =>
                  notifyScreenshotError(uiText("Screenshot could not be created")),
                );
            }}
          >
            <Camera className="size-4" aria-hidden />
          </Button>
        </div>
      </div>
      <div className="detail-viewer-dock">
        <div className="flex">
          {CAMERA_PRESETS.map((preset) => (
            <Button
              key={preset}
              size="sm"
              variant="ghost"
              disabled={!viewerReady}
              aria-pressed={activeCamera === preset}
              className={buttonClass(activeCamera === preset)}
              onClick={() => {
                controls.current?.setView(preset);
                chooseCamera(preset);
              }}
            >
              {preset === "isometric"
                ? uiText("Isometric")
                : preset === "front"
                  ? uiText("Front")
                  : uiText("Top")}
            </Button>
          ))}
        </div>
        <p>{uiText("Drag to orbit · Scroll to zoom")}</p>
        <div className="flex">
          <Button
            variant="ghost"
            size="icon-sm"
            disabled={!viewerReady}
            aria-label={uiText("Zoom out")}
            onClick={() => controls.current?.zoomOut()}
          >
            <Minus className="h-3 w-3" />
          </Button>
          <Button
            size="sm"
            variant="ghost"
            disabled={!viewerReady}
            aria-label={uiText("Fit to view")}
            onClick={() => {
              const preset = activeCamera ?? "isometric";
              controls.current?.setView(preset);
              chooseCamera(preset);
            }}
          >
            {uiText("Fit")}
          </Button>
          <Button
            variant="ghost"
            size="icon-sm"
            disabled={!viewerReady}
            aria-label={uiText("Zoom in")}
            onClick={() => controls.current?.zoomIn()}
          >
            <Plus className="h-3 w-3" />
          </Button>
        </div>
      </div>
    </div>
  );
}
