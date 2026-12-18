import { ArrowLeftRight, CircleCheck, Eye, GitCompareArrows, Layers, X } from "lucide-react";
import { lazy, Suspense, useMemo, useState } from "react";
import { MeshPreviewGate } from "@/components/mesh-preview-gate";
import { Button } from "@/components/ui/button";
import { Localized } from "@/components/ui/localized";
import { TabBar } from "@/components/ui/tabs";
import { getAssetUrl } from "@/lib/api/request";
import { createComparisonCamera } from "@/lib/comparison-camera";
import { uiText } from "@/lib/locale";
import { cardDimensions } from "@/features/library/card-detail";
import type { DesignVersionRead, FileRead } from "@/types";
import { formatPlateEstimate } from "../format-plate-estimate";
import { VersionStats } from "./design-history";
import { VersionStateChip } from "./version-state-chip";
import { versionName, versionTag } from "./version-format";

const STLViewer = lazy(() =>
  import("@/components/stl-viewer").then((module) => ({ default: module.STLViewer })),
);
// three-mesh-bvh and the comparison workers load only when the view opens.
const GeometryDiffPanel = lazy(() =>
  import("./geometry-diff").then((module) => ({ default: module.GeometryDiffPanel })),
);

type CompareView = "side" | "geometry";

function extent(version: DesignVersionRead) {
  const size = version.dimensions;
  return size ? Math.max(size.x_mm, size.y_mm, size.z_mm) : 0;
}

/** Sizes and estimates read as they do elsewhere on the Model page. */
function dimensions(version: DesignVersionRead) {
  return cardDimensions(version.dimensions) ?? uiText("designVersions.notMeasured");
}

function duration(version: DesignVersionRead) {
  return version.estimated_time_s === null
    ? "—"
    : formatPlateEstimate("estimated_time_s", version.estimated_time_s);
}

function signedGrams(value: number) {
  const sign = value > 0 ? "+" : value < 0 ? "−" : "";
  return `${sign}${formatPlateEstimate("filament_weight_g", Math.abs(value))}`;
}

/** Both estimates come from the slicer; a missing one is never treated as zero. */
function estimateDelta(left: DesignVersionRead, right: DesignVersionRead) {
  const missing = [left, right].filter(
    (version) => version.estimated_filament_g === null && version.estimated_time_s === null,
  );
  if (missing.length === 2) return uiText("designVersions.noEstimates");
  if (missing.length === 1) {
    return uiText("designVersions.noEstimateFor", { version: versionTag(missing[0]!) });
  }
  const parts: string[] = [];
  if (left.estimated_filament_g !== null && right.estimated_filament_g !== null) {
    parts.push(
      uiText("designVersions.filamentDelta", {
        delta: signedGrams(right.estimated_filament_g - left.estimated_filament_g),
      }),
    );
  }
  if (left.estimated_time_s !== null && right.estimated_time_s !== null) {
    parts.push(`${duration(left)} → ${duration(right)}`);
  }
  return parts.length ? parts.join(" · ") : uiText("designVersions.noEstimates");
}

function Pane({
  role,
  version,
  versions,
  file,
  referenceSizeMm,
  camera,
  showViewer,
  onChange,
  onActivate,
  onViewDetails,
  onViewGcode,
}: {
  role: "reference" | "compare";
  version: DesignVersionRead;
  versions: DesignVersionRead[];
  file: FileRead | undefined;
  referenceSizeMm: number;
  camera: ReturnType<typeof createComparisonCamera>;
  /** The geometry view draws both versions in one scene above the panes. */
  showViewer: boolean;
  onChange: (version: DesignVersionRead) => void;
  onActivate?: () => void;
  onViewDetails: () => void;
  onViewGcode: () => void;
}) {
  const comparison = useMemo(() => ({ referenceSizeMm }), [referenceSizeMm]);
  const heading = uiText(
    role === "reference" ? "designVersions.reference" : "designVersions.compare",
  );
  return (
    <section
      aria-label={`${heading}: ${versionName(version)}`}
      className="flex min-w-0 flex-col overflow-hidden rounded-lg border border-outline-variant bg-surface-container-lowest"
    >
      <header className="flex items-center justify-between gap-3 px-4 py-3">
        <h2 className="text-sm font-semibold">{heading}</h2>
        <select
          aria-label={heading}
          value={version.id}
          onChange={(event) => {
            const next = versions.find((item) => item.id === Number(event.target.value));
            if (next) onChange(next);
          }}
          className="h-9 max-w-64 rounded-md border border-input bg-field-surface px-3 text-sm"
        >
          {versions.map((item) => (
            <option key={item.id} value={item.id}>
              {versionName(item)}
            </option>
          ))}
        </select>
      </header>
      {showViewer && (
        <div className="h-72 border-y border-border bg-surface-container-low @5xl:h-96">
          {file ? (
            <Suspense
              fallback={
                <p role="status" className="p-4 text-sm text-muted-foreground">
                  {uiText("designVersions.loadingPreview")}
                </p>
              }
            >
              <MeshPreviewGate
                key={file.id}
                sizeBytes={file.size_bytes}
                posterUrl={null}
                posterAlt={versionName(version)}
              >
                <STLViewer
                  url={getAssetUrl(`/api/v1/files/${file.id}/stl`)}
                  meshUrl={file.viewer_mesh_url}
                  modelId={file.model_id}
                  comparison={comparison}
                  comparisonCamera={camera}
                />
              </MeshPreviewGate>
            </Suspense>
          ) : (
            <p className="flex h-full items-center justify-center p-4 text-sm text-muted-foreground">
              {uiText("designVersions.noGeometry")}
            </p>
          )}
        </div>
      )}
      <div className="space-y-4 p-5">
        <div className="flex items-start justify-between gap-2">
          <h3 className="text-base font-semibold">{versionName(version)}</h3>
          <VersionStateChip state={version.is_active ? "active" : null} />
        </div>
        {version.notes && (
          <p className="whitespace-pre-wrap text-sm text-muted-foreground">{version.notes}</p>
        )}
        <VersionStats version={version} />
        <dl className="grid grid-cols-2 gap-4 text-sm">
          <div>
            <dt className="text-xs text-muted-foreground">
              {uiText("designVersions.measuredSize")}
            </dt>
            <dd className="mt-1 tabular-nums">{dimensions(version)}</dd>
          </div>
          <div>
            <dt className="text-xs text-muted-foreground">
              {uiText("designVersions.timeEstimate")}
            </dt>
            <dd className="mt-1 tabular-nums">{duration(version)}</dd>
          </div>
        </dl>
        <div className="grid grid-cols-2 gap-2">
          {onActivate ? (
            <Button type="button" onClick={onActivate}>
              <CircleCheck className="size-4" aria-hidden />
              {uiText("designVersions.activate", { version: versionTag(version) })}
            </Button>
          ) : (
            <Button
              type="button"
              variant="outline"
              disabled={version.gcode_count === 0}
              onClick={onViewGcode}
            >
              <Layers className="size-4" aria-hidden />
              {uiText("designVersions.viewGcode")}
            </Button>
          )}
          <Button type="button" variant="outline" onClick={onViewDetails}>
            <Eye className="size-4" aria-hidden />
            {uiText("designVersions.viewDetails")}
          </Button>
        </div>
      </div>
    </section>
  );
}

/** Two versions side by side, one shared camera, every value labelled as measured or estimated. */
export function VersionCompare({
  versions,
  files,
  left,
  right,
  onChange,
  onActivate,
  onViewDetails,
  onViewGcode,
  onClose,
}: {
  versions: DesignVersionRead[];
  files: readonly FileRead[];
  left: DesignVersionRead;
  right: DesignVersionRead;
  onChange: (left: DesignVersionRead, right: DesignVersionRead) => void;
  onActivate?: (version: DesignVersionRead) => void;
  onViewDetails: (version: DesignVersionRead) => void;
  onViewGcode: (version: DesignVersionRead) => void;
  onClose: () => void;
}) {
  const camera = useMemo(() => createComparisonCamera(), []);
  const [view, setView] = useState<CompareView>("side");
  const referenceSizeMm = Math.max(extent(left), extent(right), 1);
  const fileOf = (version: DesignVersionRead) =>
    files.find((file) => file.id === version.primary_file_id);
  const pane = (role: "reference" | "compare", version: DesignVersionRead) => (
    <Pane
      role={role}
      version={version}
      versions={versions}
      file={fileOf(version)}
      referenceSizeMm={referenceSizeMm}
      camera={camera}
      showViewer={view === "side"}
      onChange={(next) => (role === "reference" ? onChange(next, right) : onChange(left, next))}
      onActivate={onActivate && !version.is_active ? () => onActivate(version) : undefined}
      onViewDetails={() => onViewDetails(version)}
      onViewGcode={() => onViewGcode(version)}
    />
  );
  return (
    <Localized>
      <div
        role="region"
        aria-label={uiText("designVersions.compareVersions")}
        className="@container flex min-h-0 flex-1 flex-col gap-4 overflow-y-auto px-5 pb-5"
      >
        <div className="flex items-center justify-between gap-2">
          <h2 className="flex items-center gap-2 text-sm font-semibold">
            <GitCompareArrows className="size-4" aria-hidden />
            {uiText("designVersions.compareVersions")}
          </h2>
          <Button type="button" variant="ghost" size="sm" onClick={onClose}>
            <X className="size-4" aria-hidden />
            {uiText("designVersions.closeCompare")}
          </Button>
        </div>
        <div className="border-b border-border">
          <TabBar
            variant="section"
            label={uiText("designVersions.compareViews")}
            className="-mb-px"
            active={view}
            tabs={[
              { key: "side", label: uiText("designVersions.viewSideBySide") },
              { key: "geometry", label: uiText("designVersions.viewGeometry") },
            ]}
            onChange={setView}
          />
        </div>
        {view === "geometry" && (
          <Suspense
            fallback={
              <p role="status" className="p-4 text-sm text-muted-foreground">
                {uiText("designVersions.loadingPreview")}
              </p>
            }
          >
            <GeometryDiffPanel files={files} reference={left} compare={right} />
          </Suspense>
        )}
        <div className="grid gap-4 @5xl:grid-cols-2">
          {pane("reference", left)}
          {pane("compare", right)}
        </div>
        <div className="flex flex-wrap items-center justify-between gap-3 rounded-lg bg-surface-container-low px-4 py-3 text-sm">
          <p className="flex flex-wrap items-center gap-2">
            <ArrowLeftRight className="size-4 text-muted-foreground" aria-hidden />
            <span className="font-semibold">
              {versionTag(left)} → {versionTag(right)}
            </span>
            <span className="text-muted-foreground">
              {uiText("designVersions.estimatesLabel")} {estimateDelta(left, right)}
            </span>
          </p>
          <Button type="button" variant="outline" size="sm" onClick={() => onChange(right, left)}>
            <ArrowLeftRight className="size-4" aria-hidden />
            {uiText("designVersions.swap")}
          </Button>
        </div>
      </div>
    </Localized>
  );
}
