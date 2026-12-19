import { ArrowLeft, ArrowLeftRight, ArrowRight, CircleCheck, FolderOpen } from "lucide-react";
import { lazy, Suspense, useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import { MeshPreviewGate } from "@/components/mesh-preview-gate";
import { Button } from "@/components/ui/button";
import { Localized } from "@/components/ui/localized";
import { TabBar } from "@/components/ui/tabs";
import { getAssetUrl } from "@/lib/api/request";
import { createComparisonCamera, type ComparisonCamera } from "@/lib/comparison-camera";
import { uiText } from "@/lib/locale";
import { cardDimensions } from "@/features/library/card-detail";
import type { DesignVersionRead, FileRead } from "@/types";
import { VersionStateChip } from "./version-state-chip";
import { printOutcome, slicerEstimate, versionName, versionTag } from "./version-format";

const STLViewer = lazy(() =>
  import("@/components/stl-viewer").then((module) => ({ default: module.STLViewer })),
);
// three-mesh-bvh and the comparison workers load only when the view opens.
const loadGeometryDiff = () => import("./geometry-diff");
const GeometryDiffPanel = lazy(() =>
  loadGeometryDiff().then((module) => ({ default: module.GeometryDiffPanel })),
);

type CompareView = "side" | "geometry";

function extent(version: DesignVersionRead) {
  const size = version.dimensions;
  return size ? Math.max(size.x_mm, size.y_mm, size.z_mm) : 0;
}

function VersionPicker({
  label,
  version,
  versions,
  onChange,
}: {
  label: string;
  version: DesignVersionRead;
  versions: DesignVersionRead[];
  onChange: (version: DesignVersionRead) => void;
}) {
  return (
    <label className="flex min-w-0 flex-col gap-1 text-xs text-muted-foreground">
      {label}
      <select
        value={version.id}
        onChange={(event) => {
          const next = versions.find((item) => item.id === Number(event.target.value));
          if (next) onChange(next);
        }}
        className="h-9 max-w-72 rounded-md border border-input bg-field-surface px-3 text-sm text-foreground"
      >
        {versions.map((item) => (
          <option key={item.id} value={item.id}>
            {versionName(item)}
          </option>
        ))}
      </select>
    </label>
  );
}

function Preview({
  version,
  file,
  referenceSizeMm,
  camera,
}: {
  version: DesignVersionRead;
  file: FileRead | undefined;
  referenceSizeMm: number;
  camera: ComparisonCamera;
}) {
  const comparison = useMemo(() => ({ referenceSizeMm }), [referenceSizeMm]);
  if (!file)
    return (
      <p className="flex h-full items-center justify-center p-4 text-center text-sm text-muted-foreground">
        {uiText("designVersions.noGeometry")}
      </p>
    );
  return (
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
  );
}

/**
 * Two versions read across one table: each row is one fact for both, in
 * words when a version has nothing to show. The previews share one camera.
 */
function FactsTable({
  pair,
  preview,
  onActivate,
  onViewDetails,
}: {
  pair: [DesignVersionRead, DesignVersionRead];
  preview: ((version: DesignVersionRead) => React.ReactNode) | null;
  onActivate?: (version: DesignVersionRead) => void;
  onViewDetails: (version: DesignVersionRead) => void;
}) {
  const row = (label: string, value: (version: DesignVersionRead) => React.ReactNode) => (
    <tr className="border-t border-border">
      <th
        scope="row"
        className="py-3 pe-4 text-start align-top text-xs font-normal text-muted-foreground"
      >
        {label}
      </th>
      {pair.map((version) => (
        <td key={version.id} className="py-3 pe-4 align-top tabular-nums">
          {value(version)}
        </td>
      ))}
    </tr>
  );
  return (
    <table className="w-full table-fixed text-sm">
      <caption className="sr-only">{uiText("designVersions.compareVersions")}</caption>
      <colgroup>
        <col className="w-32 @3xl:w-40" />
        <col />
        <col />
      </colgroup>
      <thead>
        <tr>
          <td />
          {pair.map((version) => (
            <th key={version.id} scope="col" className="pb-3 pe-4 text-start align-bottom">
              <span className="flex min-w-0 items-center gap-2">
                <span className="truncate text-base font-semibold">{versionName(version)}</span>
                <VersionStateChip state={version.is_active ? "active" : null} />
              </span>
            </th>
          ))}
        </tr>
      </thead>
      <tbody>
        {preview && (
          <tr className="border-t border-border">
            <th
              scope="row"
              className="py-3 pe-4 text-start align-top text-xs font-normal text-muted-foreground"
            >
              {uiText("designVersions.preview")}
            </th>
            {pair.map((version) => (
              <td key={version.id} className="py-3 pe-4">
                <div className="h-72 overflow-hidden rounded-lg border border-outline-variant bg-surface-container-low @5xl:h-96">
                  {preview(version)}
                </div>
              </td>
            ))}
          </tr>
        )}
        {row(uiText("designVersions.factNotes"), (version) =>
          version.notes ? (
            <p className="whitespace-pre-wrap">{version.notes}</p>
          ) : (
            <span className="text-muted-foreground">{uiText("designVersions.noNotes")}</span>
          ),
        )}
        {row(
          uiText("designVersions.measuredSize"),
          (version) => cardDimensions(version.dimensions) ?? uiText("designVersions.notMeasured"),
        )}
        {row(uiText("designVersions.factPrints"), printOutcome)}
        {row(uiText("designVersions.factEstimate"), slicerEstimate)}
      </tbody>
      <tfoot>
        <tr className="border-t border-border">
          <td />
          {pair.map((version) => (
            <td key={version.id} className="pt-3 pe-4">
              <div className="flex flex-wrap gap-2">
                <Button
                  type="button"
                  variant="outline"
                  size="sm"
                  onClick={() => onViewDetails(version)}
                >
                  <FolderOpen className="size-4" aria-hidden />
                  {uiText("designVersions.openVersion", { version: versionTag(version) })}
                </Button>
                {onActivate && !version.is_active && (
                  <Button
                    type="button"
                    variant="outline"
                    size="sm"
                    onClick={() => onActivate(version)}
                  >
                    <CircleCheck className="size-4" aria-hidden />
                    {uiText("designVersions.activate", { version: versionTag(version) })}
                  </Button>
                )}
              </div>
            </td>
          ))}
        </tr>
      </tfoot>
    </table>
  );
}

/** Two versions of one Model, chosen at the top and read across one table. */
export function VersionCompare({
  modelName,
  versions,
  files,
  left,
  right,
  onChange,
  onActivate,
  onViewDetails,
  onClose,
}: {
  modelName: string;
  versions: DesignVersionRead[];
  files: readonly FileRead[];
  left: DesignVersionRead;
  right: DesignVersionRead;
  onChange: (left: DesignVersionRead, right: DesignVersionRead) => void;
  onActivate?: (version: DesignVersionRead) => void;
  onViewDetails: (version: DesignVersionRead) => void;
  onClose: () => void;
}) {
  const camera = useMemo(() => createComparisonCamera(), []);
  const [view, setView] = useState<CompareView>("side");
  const heading = useRef<HTMLHeadingElement>(null);
  // Comparing replaces the detail, so the reader starts at its heading.
  useLayoutEffect(() => heading.current?.focus({ preventScroll: true }), []);
  // The geometry view's code is fetched while the previews load, so choosing
  // it starts measuring instead of downloading.
  useEffect(() => {
    const idle = window.requestIdleCallback?.(() => void loadGeometryDiff()) ?? null;
    return () => {
      if (idle !== null) window.cancelIdleCallback?.(idle);
    };
  }, []);
  const referenceSizeMm = Math.max(extent(left), extent(right), 1);
  const fileOf = (version: DesignVersionRead) =>
    files.find((file) => file.id === version.primary_file_id);
  return (
    <Localized>
      <div
        role="region"
        aria-label={uiText("designVersions.compareVersions")}
        className="@container flex min-h-0 flex-1 flex-col gap-4 overflow-y-auto px-5 pb-5"
      >
        <div className="flex flex-col items-start gap-1">
          <Button type="button" variant="ghost" size="sm" className="-ms-2.5" onClick={onClose}>
            <ArrowLeft className="size-4" aria-hidden />
            {uiText("designVersions.backTo", { model: modelName })}
          </Button>
          <h2
            ref={heading}
            tabIndex={-1}
            className="text-base font-semibold focus-visible:outline-none"
          >
            {uiText("designVersions.compareVersions")}
          </h2>
        </div>
        <div className="flex flex-wrap items-end gap-3">
          <VersionPicker
            label={uiText("designVersions.reference")}
            version={left}
            versions={versions}
            onChange={(next) => onChange(next, right)}
          />
          <ArrowRight className="mb-2.5 size-4 shrink-0 text-muted-foreground" aria-hidden />
          <VersionPicker
            label={uiText("designVersions.compare")}
            version={right}
            versions={versions}
            onChange={(next) => onChange(left, next)}
          />
          <Button type="button" variant="outline" onClick={() => onChange(right, left)}>
            <ArrowLeftRight className="size-4" aria-hidden />
            {uiText("designVersions.swap")}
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
        <FactsTable
          pair={[left, right]}
          preview={
            view === "side"
              ? (version) => (
                  <Preview
                    version={version}
                    file={fileOf(version)}
                    referenceSizeMm={referenceSizeMm}
                    camera={camera}
                  />
                )
              : null
          }
          onActivate={onActivate}
          onViewDetails={onViewDetails}
        />
      </div>
    </Localized>
  );
}
