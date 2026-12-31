import { Suspense } from "react";
import { Grid2X2, Loader2, Maximize } from "lucide-react";

import { MeshPreviewGate } from "@/components/mesh-preview-gate";
import type { ViewerDisplayMode } from "@/components/stl-viewer";
import { STLViewer } from "@/components/stl-viewer-preload";
import { Button } from "@/components/ui/button";
import { getAssetUrl } from "@/lib/api";
import { getPublicDerivedBlob } from "@/lib/api/request";
import { uiText } from "@/lib/locale";
import { previewButtonClass, type MeshDisplay } from "@/lib/mesh-display";
import type { PreviewLook } from "@/types/config";

const DISPLAY_MODES: readonly ViewerDisplayMode[] = ["solid", "xray", "wireframe"];

export function MeshDisplayControls({ display }: { display: MeshDisplay }) {
  return (
    <div className="flex flex-wrap items-center gap-1.5 max-sm:w-full">
      <div className="flex flex-auto rounded-md border border-border bg-muted p-0.5">
        {DISPLAY_MODES.map((mode) => (
          <Button
            key={mode}
            type="button"
            variant="ghost"
            aria-pressed={display.mode === mode}
            onClick={() => display.setMode(mode)}
            className={previewButtonClass}
          >
            {mode === "wireframe"
              ? uiText("Wire")
              : mode === "xray"
                ? uiText("X-Ray")
                : uiText("Solid")}
          </Button>
        ))}
      </div>
      <div className="flex flex-auto gap-1.5">
        <Button
          type="button"
          variant="outline"
          aria-pressed={display.showGrid}
          onClick={() => display.setShowGrid((current) => !current)}
          className={previewButtonClass}
        >
          <Grid2X2 className="size-4" aria-hidden />
          {uiText("Grid")}
        </Button>
        <Button
          type="button"
          variant="outline"
          onClick={display.fit}
          className={previewButtonClass}
        >
          <Maximize className="size-4" aria-hidden />
          {uiText("Fit")}
        </Button>
      </div>
    </div>
  );
}

/** A mesh read without an account, through the paths of a share link. */
export function SharedMesh({
  display,
  stlUrl,
  meshUrl,
  sizeBytes,
  look,
  name,
}: {
  display: MeshDisplay;
  stlUrl: string;
  meshUrl: string | null | undefined;
  sizeBytes: number;
  look: PreviewLook;
  name: string;
}) {
  return (
    <Suspense
      fallback={
        <div className="flex h-full items-center justify-center">
          <Loader2 className="h-5 w-5 animate-spin text-on-surface-variant" />
        </div>
      }
    >
      <MeshPreviewGate sizeBytes={sizeBytes} posterUrl={null} posterAlt={name}>
        <STLViewer
          url={getAssetUrl(stlUrl)}
          meshUrl={meshUrl}
          look={look}
          previewFetcher={getPublicDerivedBlob}
          controls={display.onViewerReady}
          displayMode={display.mode}
          showGrid={display.showGrid}
          screenshotName={name}
        />
      </MeshPreviewGate>
    </Suspense>
  );
}
