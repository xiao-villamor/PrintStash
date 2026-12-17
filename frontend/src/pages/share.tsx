"use client";

import { MarkdownView } from "@/components/markdown-view";
import { translate } from "@/lib/locale";
import { revisionStatusLabel } from "@/components/model-detail/presentation";
import { currentLocale } from "@/lib/locale";
import { uiText } from "@/lib/locale";
import { useI18n, useUiLocale } from "@/lib/i18n";

import { Suspense, lazy, useEffect, useMemo, useRef, useState } from "react";
import { useParams } from "@tanstack/react-router";
import { Box, Download, Layers, Loader2 } from "lucide-react";

import type { STLViewerControls, ViewerDisplayMode } from "@/components/stl-viewer";
import { getAssetUrl } from "@/lib/api";
import { sharedDownloadUrl, sharedGcodeUrl, sharedStlUrl } from "@/lib/api/share";
import { formatBytes, formatDuration } from "@/lib/format";
import { PublicFileRead } from "@/types";
import { QueryClient, QueryClientProvider, useQuery } from "@tanstack/react-query";
import { parseApiError } from "@/lib/errors";
import { sharedModelOptions } from "@/lib/queries/share";
import { PageFailure } from "@/components/page-failure";
import { MeshPreviewGate } from "@/components/mesh-preview-gate";
import { meshLoadPolicy } from "@/lib/mesh-load-policy";
import { preloadMeshPreview, STLViewer } from "@/components/stl-viewer-preload";
import { getPublicDerivedBlob, getPublicDerivedText } from "@/lib/api/request";

const GcodeViewer = lazy(() =>
  import("@/components/gcode-viewer").then((m) => ({ default: m.GcodeViewer })),
);

const MESH_TYPES = new Set(["stl", "3mf", "obj", "glb", "gltf", "ply", "3dm", "fbx", "step"]);
const DISPLAY_MODES: readonly ViewerDisplayMode[] = ["solid", "xray", "wireframe"];
type ShareViewerMode = "model" | "gcode";

function value(value: string | number | null | undefined, suffix = "") {
  if (value === null || value === undefined || value === "") return "—";
  return `${value}${suffix}`;
}

function revisionTitle(file: PublicFileRead) {
  return uiText("Rev {number}{label}", {
    number: file.gcode_revision_number ?? file.version,
    label: file.revision_label ? ` · ${file.revision_label}` : "",
  });
}

export default function SharePage() {
  const { token = "" } = useParams({ strict: false });
  return <ShareScope key={token} token={token} />;
}

function ShareScope({ token }: { token: string }) {
  const [client] = useState(() => new QueryClient());
  useEffect(() => () => client.clear(), [client]);
  return (
    <QueryClientProvider client={client}>
      <ShareContent token={token} />
    </QueryClientProvider>
  );
}

function ShareContent({ token }: { token: string }) {
  const locale = useUiLocale();
  const { t } = useI18n();
  const query = useQuery(sharedModelOptions(token));
  const model = query.isError ? undefined : query.data;
  const [viewerMode, setViewerMode] = useState<ShareViewerMode>("model");
  const [displayMode, setDisplayMode] = useState<ViewerDisplayMode>("solid");
  const [showGrid, setShowGrid] = useState(true);
  const viewerControls = useRef<STLViewerControls | null>(null);

  useEffect(() => {
    document.title = model
      ? translate(locale, "{value1} · Shared · PrintStash", { value1: String(model.name) })
      : translate(locale, "Shared model · PrintStash");
  }, [model, locale]);

  const meshFile = useMemo(
    () => model?.files.find((f) => MESH_TYPES.has(f.file_type)) ?? null,
    [model],
  );
  const gcodeFiles = useMemo(
    () => model?.files.filter((f) => f.file_type === "gcode") ?? [],
    [model],
  );
  const selectedGcode = useMemo(
    () => gcodeFiles.find((f) => f.is_recommended) ?? gcodeFiles[gcodeFiles.length - 1] ?? null,
    [gcodeFiles],
  );
  const canShowModel = !!meshFile;
  // Start the viewer's code and its compact mesh together, unless the gate will ask first.
  const automaticMesh =
    meshFile !== null && meshLoadPolicy(meshFile.size_bytes) === "automatic" ? meshFile : null;
  const automaticMeshId = automaticMesh?.id ?? null;
  const compactMesh = automaticMesh?.viewer_mesh_url ?? null;
  useEffect(() => {
    if (automaticMeshId !== null && viewerMode === "model")
      preloadMeshPreview(compactMesh, getPublicDerivedBlob);
  }, [automaticMeshId, compactMesh, viewerMode]);
  const canShowGcode = !!selectedGcode && model?.allow_download === true;
  const activeViewerMode: ShareViewerMode | null =
    viewerMode === "gcode" && canShowGcode
      ? "gcode"
      : canShowModel
        ? "model"
        : canShowGcode
          ? "gcode"
          : null;

  if (query.isPending) {
    return (
      <div
        role="status"
        aria-label={t("Loading…")}
        className="min-h-screen flex items-center justify-center bg-surface"
      >
        <Loader2 className="h-6 w-6 animate-spin text-on-surface-variant" />
      </div>
    );
  }

  if (query.isError) {
    const denied = [401, 403, 404, 410].includes(parseApiError(query.error).status);
    return (
      <div className="min-h-screen grid">
        <PageFailure
          kind={
            denied
              ? "not-found"
              : parseApiError(query.error).code === "network_unreachable"
                ? "offline"
                : "unavailable"
          }
          title={uiText("Share unavailable")}
          description={
            denied
              ? uiText("This share link is invalid, expired, or revoked.")
              : t("share.loadError")
          }
          onRetry={denied ? undefined : () => void query.refetch()}
          retrying={query.isFetching}
        />
      </div>
    );
  }

  if (!model) throw new Error("A successful public share requires its model");

  return (
    <div className="min-h-screen bg-surface text-on-surface">
      <header className="border-b border-outline-variant bg-surface-container-lowest px-6 py-4">
        <p className="font-mono text-3xs uppercase tracking-widest text-on-surface-variant">
          {uiText("Shared model · PrintStash")}
        </p>
        <div className="mt-0.5 flex flex-wrap items-end justify-between gap-3">
          <div className="min-w-0">
            <h1 className="text-xl font-semibold leading-tight truncate">{model.name}</h1>
            <p className="mt-1 font-mono text-2xs text-on-surface-variant">
              {meshFile
                ? uiText("{value1} source · ", { value1: String(meshFile.file_type.toUpperCase()) })
                : ""}
              {uiText("counts.revisions", { count: gcodeFiles.length })}
              {selectedGcode ? ` · ${revisionTitle(selectedGcode)}` : ""}
            </p>
          </div>
          <div className="flex rounded border border-outline-variant bg-surface-container-low overflow-hidden">
            <button
              type="button"
              onClick={() => setViewerMode("model")}
              disabled={!canShowModel}
              className={`h-9 px-3 inline-flex items-center gap-1.5 font-mono text-2xs uppercase tracking-wider transition-colors disabled:opacity-40 disabled:cursor-disabled ${
                activeViewerMode === "model"
                  ? "bg-accent text-accent-foreground"
                  : "text-on-surface-variant hover:bg-surface-container-high"
              }`}
              title={canShowModel ? uiText("3D model view") : uiText("No mesh in this share")}
            >
              <Box className="h-3.5 w-3.5" /> 3D
            </button>
            <button
              type="button"
              onClick={() => setViewerMode("gcode")}
              disabled={!canShowGcode}
              className={`h-9 px-3 inline-flex items-center gap-1.5 font-mono text-2xs uppercase tracking-wider transition-colors disabled:opacity-40 disabled:cursor-disabled ${
                activeViewerMode === "gcode"
                  ? "bg-accent text-accent-foreground"
                  : "text-on-surface-variant hover:bg-surface-container-high"
              }`}
              title={
                canShowGcode ? uiText("G-code toolpath preview") : uiText("No G-code in this share")
              }
            >
              <Layers className="h-3.5 w-3.5" /> G-code
            </button>
          </div>
        </div>
        {model.description && (
          <div className="text-sm text-on-surface-variant mt-1 max-w-2xl">
            <MarkdownView source={model.description} />
          </div>
        )}
      </header>

      <main className="p-4 md:p-6 grid gap-4 md:gap-6 lg:grid-cols-[minmax(0,1fr)_360px]">
        <div className="relative rounded-md border border-outline-variant bg-surface-container-low overflow-hidden min-h-[62vh]">
          {activeViewerMode === "gcode" && selectedGcode ? (
            <Suspense
              fallback={
                <div className="h-full min-h-[62vh] flex items-center justify-center">
                  <Loader2 className="h-6 w-6 animate-spin text-on-surface-variant" />
                </div>
              }
            >
              <GcodeViewer
                url={sharedGcodeUrl(token, selectedGcode.id)}
                toolpathFetcher={getPublicDerivedText}
                privateEventsEnabled={false}
                screenshotName={model.name}
              />
            </Suspense>
          ) : activeViewerMode === "model" && meshFile ? (
            <Suspense
              fallback={
                <div className="h-full min-h-[62vh] flex items-center justify-center">
                  <Loader2 className="h-6 w-6 animate-spin text-on-surface-variant" />
                </div>
              }
            >
              <MeshPreviewGate
                key={meshFile.id}
                sizeBytes={meshFile.size_bytes}
                posterUrl={null}
                posterAlt={model.name}
              >
                <STLViewer
                  url={getAssetUrl(sharedStlUrl(token, meshFile.id))}
                  meshUrl={meshFile.viewer_mesh_url}
                  look={model.preview_look}
                  previewFetcher={getPublicDerivedBlob}
                  onControlsReady={(api) => {
                    viewerControls.current = api;
                  }}
                  displayMode={displayMode}
                  showGrid={showGrid}
                  screenshotName={model.name}
                />
              </MeshPreviewGate>
            </Suspense>
          ) : (
            <div className="h-full min-h-[60vh] flex flex-col items-center justify-center gap-2 text-on-surface-variant">
              <Box className="h-8 w-8" />
              <p className="font-mono text-xs">
                {uiText("No previewable mesh or G-code in this share.")}
              </p>
            </div>
          )}

          {activeViewerMode === "model" && meshFile && (
            <div className="absolute top-4 left-4 z-10 flex flex-wrap items-center gap-1.5">
              <div className="flex rounded border border-outline-variant bg-surface-container-lowest/90 backdrop-blur overflow-hidden shadow-sm">
                {DISPLAY_MODES.map((mode) => (
                  <button
                    key={mode}
                    type="button"
                    onClick={() => setDisplayMode(mode)}
                    className={`h-9 px-2.5 font-mono text-2xs uppercase tracking-wider transition-colors ${
                      displayMode === mode
                        ? "bg-accent text-accent-foreground"
                        : "text-on-surface-variant hover:bg-surface-container-high"
                    }`}
                  >
                    {mode === "wireframe"
                      ? uiText("Wire")
                      : mode === "xray"
                        ? uiText("X-Ray")
                        : uiText("Solid")}
                  </button>
                ))}
              </div>
              <button
                type="button"
                onClick={() => setShowGrid((current) => !current)}
                className={`h-9 px-2.5 rounded border border-outline-variant bg-surface-container-lowest/90 backdrop-blur font-mono text-2xs uppercase tracking-wider shadow-sm transition-colors ${
                  showGrid ? "text-primary" : "text-on-surface-variant"
                }`}
              >
                {uiText("Grid")}
              </button>
              <button
                type="button"
                onClick={() => viewerControls.current?.fit()}
                className="h-9 px-2.5 rounded border border-outline-variant bg-surface-container-lowest/90 backdrop-blur font-mono text-2xs uppercase tracking-wider text-on-surface-variant shadow-sm hover:bg-surface-container-high"
              >
                {uiText("Fit")}
              </button>
            </div>
          )}

          {(meshFile || selectedGcode) && (
            <div className="absolute top-4 right-4 z-10 max-w-[min(70%,360px)]">
              <div className="rounded border border-outline-variant bg-surface-container-lowest/90 backdrop-blur px-2.5 py-1.5 text-right shadow-sm">
                <p className="font-mono text-2xs text-on-surface truncate">
                  {activeViewerMode === "gcode"
                    ? selectedGcode?.original_filename
                    : meshFile?.original_filename}
                </p>
                <p className="font-mono text-3xs uppercase tracking-wider text-on-surface-variant">
                  {activeViewerMode === "gcode"
                    ? uiText("G-code toolpath")
                    : uiText("Source model")}
                </p>
              </div>
            </div>
          )}
        </div>

        <aside className="space-y-3">
          {selectedGcode && (
            <div className="rounded border border-outline-variant bg-surface-container-lowest p-3">
              <div className="flex items-center justify-between gap-2">
                <h2 className="font-mono text-3xs uppercase tracking-widest text-on-surface-variant">
                  {uiText("Shared revision")}
                </h2>
                <span className="font-mono text-3xs uppercase text-primary">
                  {uiText("G-code preview")}
                </span>
              </div>
              <p className="mt-2 text-sm font-medium text-on-surface">
                {revisionTitle(selectedGcode)}
              </p>
              {selectedGcode.revision_notes && (
                <p className="mt-1 text-xs text-on-surface-variant">
                  {selectedGcode.revision_notes}
                </p>
              )}
              <div className="mt-3 grid grid-cols-2 gap-2 text-2xs">
                <div>
                  <span className="block font-mono text-3xs uppercase text-on-surface-variant">
                    {uiText("Status")}
                  </span>
                  <span>{revisionStatusLabel(selectedGcode.revision_status)}</span>
                </div>
                <div>
                  <span className="block font-mono text-3xs uppercase text-on-surface-variant">
                    {uiText("Print time")}
                  </span>
                  <span>{formatDuration(selectedGcode.estimated_time_s)}</span>
                </div>
                <div>
                  <span className="block font-mono text-3xs uppercase text-on-surface-variant">
                    {uiText("Layer")}
                  </span>
                  <span>{value(selectedGcode.layer_height_mm, " mm")}</span>
                </div>
                <div>
                  <span className="block font-mono text-3xs uppercase text-on-surface-variant">
                    {uiText("Nozzle")}
                  </span>
                  <span>{value(selectedGcode.nozzle_diameter_mm, " mm")}</span>
                </div>
                <div>
                  <span className="block font-mono text-3xs uppercase text-on-surface-variant">
                    {uiText("Material")}
                  </span>
                  <span>{selectedGcode.material_type ?? "—"}</span>
                </div>
                <div>
                  <span className="block font-mono text-3xs uppercase text-on-surface-variant">
                    {uiText("Filament")}
                  </span>
                  <span>{value(selectedGcode.filament_weight_g, " g")}</span>
                </div>
                <div className="col-span-2">
                  <span className="block font-mono text-3xs uppercase text-on-surface-variant">
                    {uiText("Printer")}
                  </span>
                  <span>{selectedGcode.printer_model ?? "—"}</span>
                </div>
              </div>
            </div>
          )}

          <h2 className="font-mono text-3xs uppercase tracking-widest text-on-surface-variant">
            {uiText("Files ({value1})", { value1: String(model.files.length ?? "") })}
          </h2>
          {model.files.map((f) => (
            <div
              key={f.id}
              className="rounded border border-outline-variant bg-surface-container-lowest p-3"
            >
              <div className="flex items-center justify-between gap-2">
                <span className="text-xs truncate">{f.original_filename}</span>
                <span className="font-mono text-3xs uppercase text-on-surface-variant shrink-0">
                  {f.file_type}
                </span>
              </div>
              {f.file_type === "gcode" && (
                <div className="mt-1 flex items-center gap-1 font-mono text-3xs uppercase tracking-wider text-on-surface-variant">
                  <Layers className="h-3 w-3" />
                  {revisionTitle(f)}
                  {f.is_recommended ? uiText(" · Recommended") : ""}
                </div>
              )}
              <div className="mt-1 flex items-center justify-between gap-2">
                <span className="font-mono text-3xs text-on-surface-variant">
                  {formatBytes(f.size_bytes)}
                  {f.triangle_count
                    ? uiText(" · {value1} tris", {
                        value1: String(f.triangle_count.toLocaleString(currentLocale())),
                      })
                    : ""}
                </span>
                {model.allow_download && (
                  <a
                    href={getAssetUrl(sharedDownloadUrl(token, f.id))}
                    className="inline-flex items-center gap-1 font-mono text-3xs uppercase tracking-wider text-primary hover:underline"
                  >
                    <Download className="h-3 w-3" />
                    {uiText(" Download")}
                  </a>
                )}
              </div>
            </div>
          ))}
          {!model.allow_download && (
            <p className="font-mono text-3xs text-on-surface-variant/70">
              {uiText("Downloads are disabled for this link — view only.")}
            </p>
          )}
        </aside>
      </main>
    </div>
  );
}
