"use client";

import { Button } from "@/components/ui/button";
import { SharedModelLayout } from "@/components/shared-page";
import { translate } from "@/lib/locale";
import { revisionStatusLabel } from "@/lib/revision-status";
import { uiText } from "@/lib/locale";
import { useI18n, useUiLocale } from "@/lib/i18n";

import { Suspense, lazy, useEffect, useMemo, useState } from "react";
import { useParams } from "@tanstack/react-router";
import { Box, Layers, Loader2 } from "lucide-react";

import { SharedFileCard } from "@/components/shared-file-card";
import { MeshDisplayControls, SharedMesh } from "@/components/shared-mesh";
import { MESH_TYPES, previewButtonClass, useMeshDisplay } from "@/lib/mesh-display";
import { sharedDownloadUrl, sharedGcodeUrl, sharedStlUrl } from "@/lib/api/share";
import { formatDuration } from "@/lib/format";
import type { PublicFileRead, PublicModelRead } from "@/types";
import { QueryClientProvider, useQuery } from "@tanstack/react-query";
import { parseApiError } from "@/lib/errors";
import { sharedModelOptions } from "@/lib/queries/share";
import { useDocumentTitle } from "@/lib/use-document-title";
import { usePageQueryClient } from "@/lib/use-page-query-client";
import { PageFailure } from "@/components/page-failure";
import { meshLoadPolicy } from "@/lib/mesh-load-policy";
import { preloadMeshPreview } from "@/components/stl-viewer-preload";
import { getPublicDerivedBlob, getPublicDerivedText } from "@/lib/api/request";

const GcodeViewer = lazy(() =>
  import("@/components/gcode-viewer").then((m) => ({ default: m.GcodeViewer })),
);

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
  const client = usePageQueryClient();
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
  useDocumentTitle(
    model
      ? translate(locale, "{value1} · Shared · PrintStash", { value1: String(model.name) })
      : translate(locale, "Shared model · PrintStash"),
  );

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
  if (query.isPending) {
    return (
      <div
        role="status"
        aria-label={t("Loading…")}
        className="min-h-screen flex items-center justify-center bg-surface"
      >
        <Loader2 className="h-5 w-5 animate-spin text-on-surface-variant" />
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
    <SharedModelLayout
      name={model.name}
      description={model.description}
      mesh={meshFile}
      metadata={
        gcodeFiles.length > 0 && (
          <p className="mt-1 text-pretty wrap-anywhere text-xs text-on-surface-variant">
            {meshFile
              ? uiText("{value1} source · ", { value1: String(meshFile.file_type.toUpperCase()) })
              : ""}
            {uiText("counts.revisions", { count: gcodeFiles.length })}
            {selectedGcode ? ` · ${revisionTitle(selectedGcode)}` : ""}
          </p>
        )
      }
      preview={
        <SharePreview
          token={token}
          model={model}
          meshFile={meshFile}
          selectedGcode={selectedGcode}
        />
      }
    >
      {selectedGcode && <SharedRevision selectedGcode={selectedGcode} />}
      <h2 className="text-base font-semibold">
        {uiText("Files ({value1})", { value1: String(model.files.length) })}
      </h2>
      {model.files.map((f) => (
        <SharedFileCard
          key={f.id}
          primary={model.files.length === 1}
          name={f.original_filename}
          type={f.file_type}
          sizeBytes={f.size_bytes}
          triangles={f.triangle_count}
          downloadUrl={model.allow_download ? sharedDownloadUrl(token, f.id) : null}
        >
          {f.file_type === "gcode" && (
            <div className="mt-1 flex items-center gap-1 text-xs font-medium text-on-surface-variant">
              <Layers className="h-3 w-3" />
              {revisionTitle(f)}
              {f.is_recommended ? uiText(" · Recommended") : ""}
            </div>
          )}
        </SharedFileCard>
      ))}
      {!model.allow_download && (
        <p className="text-xs text-on-surface-variant">
          {uiText("Downloads are disabled for this link — view only.")}
        </p>
      )}
    </SharedModelLayout>
  );
}

function SharePreview({
  token,
  model,
  meshFile,
  selectedGcode,
}: {
  token: string;
  model: PublicModelRead;
  meshFile: PublicFileRead | null;
  selectedGcode: PublicFileRead | null;
}) {
  const [viewerMode, setViewerMode] = useState<ShareViewerMode>("model");
  const display = useMeshDisplay();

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
  const canShowGcode = !!selectedGcode && model.allow_download === true;
  const activeViewerMode: ShareViewerMode | null =
    viewerMode === "gcode" && canShowGcode
      ? "gcode"
      : canShowModel
        ? "model"
        : canShowGcode
          ? "gcode"
          : null;

  const source = activeViewerMode === "gcode" ? selectedGcode : meshFile;
  return (
    <figure className="min-w-0 overflow-hidden rounded-lg border border-outline-variant bg-surface-container-low">
      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-border bg-card p-2">
        <div
          role="group"
          aria-label={uiText("Preview")}
          className="flex rounded-md border border-border bg-muted p-0.5 max-sm:w-full"
        >
          <Button
            variant="ghost"
            type="button"
            aria-pressed={activeViewerMode === "model"}
            onClick={() => setViewerMode("model")}
            disabled={!canShowModel}
            className={previewButtonClass}
            title={canShowModel ? uiText("3D model view") : uiText("No mesh in this share")}
          >
            <Box className="size-4" aria-hidden /> 3D
          </Button>
          <Button
            variant="ghost"
            type="button"
            aria-pressed={activeViewerMode === "gcode"}
            onClick={() => setViewerMode("gcode")}
            disabled={!canShowGcode}
            className={previewButtonClass}
            title={
              canShowGcode ? uiText("G-code toolpath preview") : uiText("No G-code in this share")
            }
          >
            <Layers className="size-4" aria-hidden /> G-code
          </Button>
        </div>
        {activeViewerMode === "model" && <MeshDisplayControls display={display} />}
      </div>
      <div
        className={
          activeViewerMode === "model"
            ? "relative h-[clamp(20rem,50svh,48rem)] md:h-[clamp(20rem,68svh,48rem)]"
            : "relative grid min-h-[clamp(20rem,50svh,48rem)] grid-cols-1"
        }
      >
        {activeViewerMode === "gcode" && selectedGcode ? (
          <Suspense
            fallback={
              <div className="flex h-full items-center justify-center">
                <Loader2 className="h-5 w-5 animate-spin text-on-surface-variant" />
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
          <SharedMesh
            key={meshFile.id}
            display={display}
            stlUrl={sharedStlUrl(token, meshFile.id)}
            meshUrl={meshFile.viewer_mesh_url}
            sizeBytes={meshFile.size_bytes}
            look={model.preview_look}
            name={model.name}
          />
        ) : (
          <div className="flex h-full flex-col items-center justify-center gap-2 p-4 text-center text-on-surface-variant">
            <Box className="h-5 w-5" />
            <p className="text-sm">{uiText("No previewable mesh or G-code in this share.")}</p>
          </div>
        )}
      </div>
      {source && (
        <figcaption className="flex flex-wrap items-baseline gap-x-3 gap-y-1 border-t border-border bg-card px-3 py-2 text-xs">
          <span className="text-muted-foreground">
            {activeViewerMode === "gcode" ? uiText("G-code toolpath") : uiText("Source model")}
          </span>
          <span className="min-w-0 wrap-anywhere font-mono">{source.original_filename}</span>
        </figcaption>
      )}
    </figure>
  );
}

function SharedRevision({ selectedGcode }: { selectedGcode: PublicFileRead }) {
  return (
    <div className="rounded-lg border border-outline-variant bg-surface-container-lowest p-3">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h2 className="text-xs font-medium text-on-surface-variant">{uiText("Shared revision")}</h2>
        <span className="text-xs font-medium text-primary">{uiText("G-code preview")}</span>
      </div>
      <p className="mt-2 text-sm font-medium text-on-surface">{revisionTitle(selectedGcode)}</p>
      {selectedGcode.revision_notes && (
        <p className="mt-1 text-xs text-on-surface-variant">{selectedGcode.revision_notes}</p>
      )}
      <div className="mt-3 grid grid-cols-2 gap-2 text-field">
        <div>
          <span className="block text-xs font-medium text-on-surface-variant">
            {uiText("Status")}
          </span>
          <span>{revisionStatusLabel(selectedGcode.revision_status)}</span>
        </div>
        <div>
          <span className="block text-xs font-medium text-on-surface-variant">
            {uiText("Print time")}
          </span>
          <span>{formatDuration(selectedGcode.estimated_time_s)}</span>
        </div>
        <div>
          <span className="block text-xs font-medium text-on-surface-variant">
            {uiText("Layer")}
          </span>
          <span>{value(selectedGcode.layer_height_mm, " mm")}</span>
        </div>
        <div>
          <span className="block text-xs font-medium text-on-surface-variant">
            {uiText("Nozzle")}
          </span>
          <span>{value(selectedGcode.nozzle_diameter_mm, " mm")}</span>
        </div>
        <div>
          <span className="block text-xs font-medium text-on-surface-variant">
            {uiText("Material")}
          </span>
          <span>{selectedGcode.material_type ?? "—"}</span>
        </div>
        <div>
          <span className="block text-xs font-medium text-on-surface-variant">
            {uiText("Filament")}
          </span>
          <span>{value(selectedGcode.filament_weight_g, " g")}</span>
        </div>
        <div className="col-span-2">
          <span className="block text-xs font-medium text-on-surface-variant">
            {uiText("Printer")}
          </span>
          <span>{selectedGcode.printer_model ?? "—"}</span>
        </div>
      </div>
    </div>
  );
}
