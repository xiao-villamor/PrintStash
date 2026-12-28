"use client";

import { uiText } from "@/lib/locale";
import { useUiLocale } from "@/lib/i18n";

import { type ComponentProps, type ReactNode, useEffect, useRef, useState } from "react";
import { Document, Page, pdfjs } from "react-pdf";
import { ChevronLeft, ChevronRight, Loader2, ZoomIn, ZoomOut } from "lucide-react";
import { Button } from "@/components/ui/button";
import { inputClasses } from "@/components/ui/input";
import { cn } from "@/lib/utils";

import "react-pdf/dist/Page/AnnotationLayer.css";
import "react-pdf/dist/Page/TextLayer.css";

// Use PDF.js's compatibility worker on every browser. Real Android browsers can
// fetch the modern worker successfully but still fail while starting it, and
// PDF.js cannot recover once that worker has failed on a page.
pdfjs.GlobalWorkerOptions.workerSrc =
  new URL("pdfjs-dist/legacy/build/pdf.worker.min.mjs", import.meta.url).toString() +
  "?cache=pdfjs-worker-compat-v1";

type DocumentRenderer = (props: ComponentProps<typeof Document>) => ReactNode;

const defaultDocumentRenderer: DocumentRenderer = (props) => <Document {...props} />;

export function PdfViewer({
  file,
  renderDocument = defaultDocumentRenderer,
}: {
  file: Blob;
  renderDocument?: DocumentRenderer;
}) {
  useUiLocale();
  const wrapRef = useRef<HTMLDivElement>(null);
  const [viewport, setViewport] = useState({ width: 0, height: 0 });
  const [pageAspect, setPageAspect] = useState<number | null>(null);
  const [numPages, setNumPages] = useState(0);
  const [page, setPage] = useState(1);
  const [scale, setScale] = useState(1);
  const [fit, setFit] = useState<"page" | "width">("page");
  const [drawn, setDrawn] = useState(false);
  const [loadError, setLoadError] = useState<string | null>(null);

  useEffect(() => {
    const el = wrapRef.current;
    if (!el) return;
    const ro = new ResizeObserver(() => {
      const { clientWidth: width, clientHeight: height } = el;
      setViewport((current) =>
        current.width === width && current.height === height ? current : { width, height },
      );
    });
    ro.observe(el);
    return () => ro.disconnect();
  }, []);

  const go = (d: number) => {
    wrapRef.current?.scrollTo(0, 0);
    setPage((p) => Math.min(numPages || 1, Math.max(1, p + d)));
  };
  const zoom = (d: number) => setScale((s) => Math.min(3, Math.max(0.5, +(s + d).toFixed(2))));

  const availableWidth = viewport.width - 32;
  const availableHeight = viewport.height - 32;
  const fittedWidth =
    fit === "page" && pageAspect
      ? Math.min(availableWidth, availableHeight * pageAspect)
      : availableWidth;
  const pageWidth = Math.floor(fittedWidth * scale);

  const handleLoadError = (error: Error) => {
    setLoadError(error.message || error.name);
  };

  return (
    <div className="flex min-h-0 flex-1 flex-col">
      <div className="flex shrink-0 flex-wrap items-center gap-2 border-b border-border px-4 py-2">
        <Button
          variant="outline"
          size="icon-sm"
          onClick={() => go(-1)}
          disabled={page <= 1}
          title={uiText("Previous page")}
          aria-label={uiText("Previous page")}
        >
          <ChevronLeft className="w-4 h-4" />
        </Button>
        <span className="text-xs font-mono text-muted-foreground tabular-nums">
          {page} / {numPages || "…"}
        </span>
        <Button
          variant="outline"
          size="icon-sm"
          onClick={() => go(1)}
          disabled={!numPages || page >= numPages}
          title={uiText("Next page")}
          aria-label={uiText("Next page")}
        >
          <ChevronRight className="w-4 h-4" />
        </Button>
        <div className="ml-auto flex items-center gap-2">
          <select
            aria-label={uiText("PDF page fit")}
            className={cn(inputClasses, "h-8 w-auto")}
            value={fit}
            onChange={(event) => {
              setFit(event.target.value === "page" ? "page" : "width");
              setScale(1);
              wrapRef.current?.scrollTo(0, 0);
            }}
          >
            <option value="page">{uiText("Fit page")}</option>
            <option value="width">{uiText("Fit width")}</option>
          </select>
          <Button
            variant="outline"
            size="icon-sm"
            onClick={() => zoom(-0.25)}
            disabled={scale <= 0.5}
            title={uiText("Zoom out")}
            aria-label={uiText("Zoom out")}
          >
            <ZoomOut className="w-4 h-4" />
          </Button>
          <span className="w-10 text-center font-mono text-xs text-muted-foreground tabular-nums max-sm:hidden">
            {Math.round(scale * 100)}%
          </span>
          <Button
            variant="outline"
            size="icon-sm"
            onClick={() => zoom(0.25)}
            disabled={scale >= 3}
            title={uiText("Zoom in")}
            aria-label={uiText("Zoom in")}
          >
            <ZoomIn className="w-4 h-4" />
          </Button>
        </div>
      </div>

      <div className="relative flex min-h-0 flex-1 flex-col">
        {!drawn && !loadError && (
          <div
            aria-busy="true"
            className="library-loading-placeholder pointer-events-none absolute inset-0 flex items-center justify-center text-muted-foreground"
          >
            <Loader2 className="size-5 animate-spin" aria-hidden />
          </div>
        )}
        <div
          ref={wrapRef}
          className="min-h-0 flex-1 overflow-auto bg-muted/40 [scrollbar-gutter:stable]"
          role="region"
          aria-label={uiText("PDF preview")}
        >
          <div className="flex w-max min-w-full justify-center p-4">
            {loadError ? (
              <div className="py-16 text-center text-sm text-muted-foreground">
                <p>{uiText("Could not render this PDF.")}</p>
                <p className="mt-2 max-w-md break-words font-mono text-xs">{loadError}</p>
              </div>
            ) : (
              renderDocument({
                file,
                onLoadError: handleLoadError,
                onSourceError: handleLoadError,
                onLoadSuccess: ({ numPages }) => {
                  setLoadError(null);
                  setNumPages(numPages);
                },
                loading: null,
                error: null,
                children:
                  pageWidth > 0 ? (
                    <Page
                      pageNumber={page}
                      width={pageWidth}
                      onLoadSuccess={(loadedPage) => {
                        const { width, height } = loadedPage.getViewport({ scale: 1 });
                        setPageAspect(width / height);
                      }}
                      onLoadError={() => setDrawn(true)}
                      onRenderSuccess={() => setDrawn(true)}
                      onRenderError={() => setDrawn(true)}
                      loading={null}
                      className={cn(
                        "shadow-lg transition-opacity duration-press ease-out [&>canvas]:rounded-sm",
                        !drawn && "opacity-0",
                      )}
                    />
                  ) : null,
              })
            )}
          </div>
        </div>
      </div>
    </div>
  );
}
